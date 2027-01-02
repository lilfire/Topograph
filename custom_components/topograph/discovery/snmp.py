"""Generic SNMP driver (BRIDGE-MIB) — also covers HP/Aruba 1810/1820.

Reads the standard MIBs every managed switch exposes and maps them onto the
driver contract:

* dot1dTpFdbPort + dot1dBasePortIfIndex + ifName -> :class:`HostEntry`
  (MAC -> switch port, resolved to an interface name)
* ipNetToMediaPhysAddress (ARP)                  -> :class:`LeaseEntry`
  (MAC -> IP; the docs' ARP fallback, no hostname)
* lldpRemSysName                                 -> :class:`NeighborEntry`
  (switch -> switch uplinks)

Use SNMP v2c or v3. Read scalar objects with GET and walk table columns
with GETNEXT. The MIB joins in :func:`parse_tables` are transport-independent.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from homeassistant.core import HomeAssistant
from pyasn1.error import PyAsn1Error
from pysnmp.error import PySnmpError
from pysnmp.hlapi.v3arch import asyncio as snmp
from pysnmp.proto import errind
from pysnmp.smi.view import MibViewController

from ..const import CONF_HOST, CONF_PORT
from ..models import (
    CableMedium,
    DriverResult,
    HostEntry,
    LeaseEntry,
    NeighborEntry,
)
from ..oui import normalize_mac
from .base import DriverAuthError, DriverConnectionError, DriverError, TopographDriver

_LOGGER = logging.getLogger(__name__)

CONF_COMMUNITY = "community"
CONF_VERSION = "version"
CONF_V3_USER = "v3_user"
CONF_V3_AUTH_KEY = "v3_auth_key"
CONF_V3_PRIV_KEY = "v3_priv_key"
DEFAULT_SNMP_PORT = 161

# Numeric OIDs (prefixes for walks).
OID_SYS_NAME = "1.3.6.1.2.1.1.5.0"
OID_SYS_DESCR = "1.3.6.1.2.1.1.1.0"
OID_FDB_PORT = "1.3.6.1.2.1.17.4.3.1.2"  # dot1dTpFdbPort
OID_BASEPORT_IFINDEX = "1.3.6.1.2.1.17.1.4.1.2"  # dot1dBasePortIfIndex
OID_IFNAME = "1.3.6.1.2.1.31.1.1.1.1"  # ifName
OID_IFHIGH_SPEED = "1.3.6.1.2.1.31.1.1.1.15"  # ifHighSpeed in Mbps
OID_IFDESCR = "1.3.6.1.2.1.2.2.1.2"  # ifDescr (fallback)
OID_IFTYPE = "1.3.6.1.2.1.2.2.1.3"
OID_IFOPER = "1.3.6.1.2.1.2.2.1.8"
OID_DEFAULT_IF = "1.3.6.1.2.1.4.21.1.2.0.0.0.0"  # ipRouteIfIndex, default route only
OID_DEFAULT_HOP = "1.3.6.1.2.1.4.21.1.7.0.0.0.0"  # ipRouteNextHop
OID_IF_MAU_TYPE = "1.3.6.1.2.1.26.2.1.1.3"  # ifMauType.<ifIndex>.<MAU index>
OID_MAU_TYPES = "1.3.6.1.2.1.26.4"
OID_POE_STATUS = "1.3.6.1.2.1.105.1.1.1.6"  # pethPsePortDetectionStatus.<group>.<port>
OID_ARP_PHYS = "1.3.6.1.2.1.4.22.1.2"  # ipNetToMediaPhysAddress
OID_LLDP_REM_SYSNAME = "1.0.8802.1.1.2.1.4.1.1.9"  # lldpRemSysName
OID_LLDP_LOC_PORTID = "1.0.8802.1.1.2.1.3.7.1.3"  # lldpLocPortId


def _mau_media(data: dict[str, Any], names: dict[int, str]) -> dict[str, CableMedium]:
    """RFC 4836 ifMauType values from IANA-MAU-MIB, not capability bits."""
    readings: dict[str, set[CableMedium]] = {}
    for oid, value in data.items():
        index = _suffix(oid, OID_IF_MAU_TYPE)
        if not index or len(index) != 2 or not (name := names.get(index[0])):
            continue
        raw = str(value).lstrip(".")
        code = raw.removeprefix(OID_MAU_TYPES + ".")
        if raw == code or not code.isdecimal() or len(code) > 4:
            continue
        kind = int(code)
        medium: CableMedium
        if kind in (5, 10, 11, 14, 15, 16, 19, 20, 29, 30, 54, 79, 94, 97, 103, 104, 105):
            medium = "copper"
        elif kind in (71, 75, 88, 89, 98, 117, 123, 131):  # BASE-CR
            medium = "dac"
        elif kind in (
            3, 6, 7, 8, 12, 13, 17, 18, 23, 24, 25, 26, 32, 34, 35, 36, 38, 39, 40,
            44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 55, 72, 73, 74, 76, 77, 78, 93,
            95, 102, 114, 115, 119, 120, 121, 122, 125, 126, 128, 129, 130, 133, 134,
        ):
            medium = "fiber"
        else:
            continue  # Generic BASE-X and BASE-R do not identify the medium.
        readings.setdefault(name, set()).add(medium)
    return {name: next(iter(kinds)) if len(kinds) == 1 else "unknown" for name, kinds in readings.items()}


def _poe_ports(data: dict[str, Any], names: dict[int, str]) -> dict[str, bool]:
    """Join RFC 3621 status to interfaces when the numbering is unambiguous.

    The RFC leaves port numbering to the vendor. Accept an ifIndex or a bridge
    port only if it fits every row, and is backed by the interface names or by
    numbers too high to be a plain 1..n port count.
    """
    rows = {}
    for oid, value in data.items():
        index = _suffix(oid, OID_POE_STATUS)
        if index and len(index) == 2:
            try:
                rows[index] = int(value)
            except (TypeError, ValueError):
                return {}
    if not rows or len({group for group, _ in rows}) != 1:
        return {}  # Port numbers repeat between stack members.
    status = {port: value for (_, port), value in rows.items()}
    types = _suffix_last_int(data, OID_IFTYPE)
    bridge = _suffix_last_int(data, OID_BASEPORT_IFINDEX)
    matches = []
    for table, direct in (({port: port for port in status}, True), (bridge, False)):
        joined = {
            port: names[table[port]] for port in status
            if table.get(port) in names and types.get(table[port]) == 6
        }
        if len(joined) != len(status) or len(set(joined.values())) != len(status):
            continue
        named = all(
            (number := re.search(r"(\d+)$", name)) and int(number[1]) == port
            for port, name in joined.items()
        )
        if named or (direct and min(status) > len(status)):
            matches.append(joined)
    if not matches or any(match != matches[0] for match in matches):
        return {}
    # 1 disabled, 2 searching, 3 deliveringPower, 4 fault, 5 test, 6 otherFault
    return {
        name: status[port] == 3 for port, name in matches[0].items()
        if status[port] in (1, 2, 3, 4, 6)
    }


def _mac_from_octets(octets: list[int]) -> str | None:
    """Canonical MAC from the trailing 6 integer sub-identifiers of an OID."""
    if len(octets) < 6:
        return None
    return normalize_mac(":".join(f"{o:02x}" for o in octets[-6:]))


def parse_tables(
    *,
    sys_name: str | None,
    sys_descr: str | None,
    device_id: str,
    device_ip: str | None,
    fdb: dict[tuple[int, ...], int],
    baseport_ifindex: dict[int, int],
    ifname: dict[int, str],
    arp: dict[str, str],
    lldp: dict[str, str],
    speeds: dict[int, int] | None = None,
) -> DriverResult:
    """Join raw SNMP tables into a :class:`DriverResult` (pure).

    Args:
        fdb: OID-suffix (MAC octets) -> bridge port number.
        baseport_ifindex: bridge port number -> ifIndex.
        ifname: ifIndex -> interface name.
        arp: canonical MAC -> IP.
        lldp: local interface name -> remote system name.
    """
    hosts: list[HostEntry] = []
    for suffix, bridge_port in fdb.items():
        mac = _mac_from_octets(list(suffix))
        if not mac or bridge_port <= 0:
            continue
        if_index = baseport_ifindex.get(bridge_port)
        port = ifname.get(if_index) if if_index is not None else None
        mbps = (speeds or {}).get(if_index, 0)
        speed = (f"{mbps/1000:g}G" if mbps >= 1000 else f"{mbps}M") if mbps else None
        hosts.append(HostEntry(mac=mac, port=port or f"port{bridge_port}", speed=speed))

    leases = [LeaseEntry(mac=mac, ip=ip) for mac, ip in arp.items() if mac and ip]

    neighbors = [
        NeighborEntry(local_port=port, remote_id=name)
        for port, name in lldp.items()
        if port and name
    ]

    return DriverResult(
        device_id=device_id,
        device_name=sys_name or device_ip or device_id,
        device_model=_model_from_descr(sys_descr),
        device_ip=device_ip,
        hosts=hosts,
        leases=leases,
        neighbors=neighbors,
        reachable=True,
    )


def _model_from_descr(sys_descr: str | None) -> str | None:
    """Best-effort short model name from sysDescr's first token/line."""
    if not sys_descr:
        return None
    first = sys_descr.splitlines()[0].strip()
    return first[:64] or None


def resolve_lldp(
    rem_by_port: dict[int, str], loc_by_port: dict[int, str]
) -> dict[str, str]:
    """Join LLDP remote system names to local interface names.

    Args:
        rem_by_port: LLDP local port number -> remote system name
            (lldpRemSysName, keyed by the port number in its OID index).
        loc_by_port: LLDP local port number -> local port id/name
            (lldpLocPortId).

    Returns ``{local interface name: remote system name}``; falls back to
    ``port<n>`` when the local port id is unknown.
    """
    out: dict[str, str] = {}
    for port_num, remote in rem_by_port.items():
        local_name = loc_by_port.get(port_num) or f"port{port_num}"
        out[local_name] = remote
    return out


def _new_engine() -> snmp.SnmpEngine:
    """Load PySNMP's MIB files off Home Assistant's event loop."""
    engine = snmp.SnmpEngine()
    builder = engine.get_mib_builder()
    builder.load_modules()
    engine.cache["mibViewController"] = MibViewController(builder)
    return engine


_CommandArgs = tuple[
    snmp.SnmpEngine,
    snmp.CommunityData | snmp.UsmUserData,
    snmp.UdpTransportTarget,
    snmp.ContextData,
]


async def _walk(args: _CommandArgs, oid: str) -> dict[str, Any]:
    """Keep partial rows if a switch denies or stops serving a column."""
    rows = {}
    async for error, status, _, bindings in snmp.walk_cmd(
        *args,
        snmp.ObjectType(snmp.ObjectIdentity(oid)),
        lexicographicMode=False,
        lookupMib=False,
    ):
        if error or status:
            _LOGGER.debug("SNMP walk stopped for column %s", oid)
            break
        for name, value in bindings:
            rows[str(name)] = value
    return rows


class SnmpDriver(TopographDriver):
    """Discovery driver for generic SNMP (BRIDGE-MIB) switches."""

    platform = "snmp"

    def __init__(self, hass: HomeAssistant, config: dict) -> None:
        super().__init__(hass, config)
        self._host: str = config[CONF_HOST]
        self._community: str = config.get(CONF_COMMUNITY, "public")
        self._version: str = str(config.get(CONF_VERSION, "2c"))
        self._port: int = int(config.get(CONF_PORT) or DEFAULT_SNMP_PORT)
        self._v3_user: str = config.get(CONF_V3_USER, "")
        self._v3_auth_key: str = config.get(CONF_V3_AUTH_KEY, "")
        self._v3_priv_key: str = config.get(CONF_V3_PRIV_KEY, "")

    @property
    def _device_id(self) -> str:
        return "snmp_" + self._host.strip().lower().replace(".", "_").replace(":", "_")

    async def async_validate(self) -> bool:
        """Test the system scalars without walking the switch tables."""
        await self._read(validate_only=True)
        return True

    async def async_fetch(self) -> DriverResult:
        """Read the switch and tolerate a temporarily unavailable source."""
        try:
            return self._parse(await self._read())
        except (DriverError, TypeError, ValueError) as err:
            reason = str(err) if isinstance(err, DriverError) else "Invalid table data"
            _LOGGER.warning("SNMP %s: %s", self._host, reason)
            return DriverResult(
                device_id=self._device_id, device_ip=self._host, reachable=False
            )

    def _parse(self, data: dict[str, Any]) -> DriverResult:
        """Convert numeric OIDs from this poll into the normalized tables."""
        names = _ifname_table(data, OID_IFNAME) or _ifname_table(data, OID_IFDESCR)
        result = parse_tables(
            sys_name=_scalar(data, OID_SYS_NAME),
            sys_descr=_scalar(data, OID_SYS_DESCR),
            device_id=self._device_id,
            device_ip=self._host,
            fdb=_suffix_ints(data, OID_FDB_PORT),
            baseport_ifindex=_suffix_last_int(data, OID_BASEPORT_IFINDEX),
            ifname=names,
            arp=_arp_table(data),
            speeds=_suffix_last_int(data, OID_IFHIGH_SPEED),
            lldp=resolve_lldp(_lldp_rem_by_port(data), _lldp_loc_by_port(data)),
        )
        result.port_media = _mau_media(data, names)
        types = _suffix_last_int(data, OID_IFTYPE)
        speeds = _suffix_last_int(data, OID_IFHIGH_SPEED)
        default = _scalar(data, OID_DEFAULT_IF)
        for idx, state in _suffix_last_int(data, OID_IFOPER).items():
            if idx not in names or types.get(idx) != 6:  # ethernetCsmacd, exclude VLANs and bridges
                continue
            mbps = speeds.get(idx, 0)
            speed = (f"{mbps/1000:g}G" if mbps >= 1000 else f"{mbps}M") if mbps else None
            result.port(names[idx], up=state == 1 if state in (1,2,6,7) else None,
                        route=True if str(idx) == default and state == 1 else None, speed=speed)
            if str(idx) == default and state == 1 and OID_DEFAULT_HOP in data:
                address = data[OID_DEFAULT_HOP]
                mac = _phys_to_mac(data.get(f"{OID_ARP_PHYS}.{idx}.{address}"))
                if mac:
                    result.gateway_macs[names[idx]] = mac
        for name, delivering in _poe_ports(data, names).items():
            result.port(name, poe=delivering)
        return result

    async def _read(self, *, validate_only: bool = False) -> dict[str, Any]:
        """Use one engine and transport per poll, including SNMPv3 discovery."""
        engine = None
        try:
            auth = self._auth_data()
            target = await snmp.UdpTransportTarget.create(
                (self._host, self._port), timeout=2, retries=1
            )
            engine = await self.hass.async_add_executor_job(_new_engine)
            args = (engine, auth, target, snmp.ContextData())
            data = await _get_system(args)
            if validate_only:
                return data

            for oid in (
                OID_FDB_PORT,
                OID_BASEPORT_IFINDEX,
                OID_ARP_PHYS,
                OID_IFHIGH_SPEED,
                OID_LLDP_REM_SYSNAME,
                OID_LLDP_LOC_PORTID,
            ):
                data.update(await _walk(args, oid))
            interfaces = await _walk(args, OID_IFNAME)
            data.update(interfaces or await _walk(args, OID_IFDESCR))
            try:
                async with asyncio.timeout(2):
                    data.update(await _walk(args, OID_IF_MAU_TYPE))
            except (OSError, PySnmpError, PyAsn1Error, ValueError):
                _LOGGER.debug("Optional SNMP MAU table unavailable")
            try:
                async with asyncio.timeout(3):
                    for oid in (OID_IFTYPE, OID_IFOPER):
                        data.update(await _walk(args, oid))
                    err, status, _, bindings = await snmp.get_cmd(
                        *args, snmp.ObjectType(snmp.ObjectIdentity(OID_DEFAULT_IF)),
                        snmp.ObjectType(snmp.ObjectIdentity(OID_DEFAULT_HOP)), lookupMib=False
                    )
                    if not err and not status and bindings and str(bindings[0][1]).isdecimal():
                        data[OID_DEFAULT_IF] = int(bindings[0][1])
                        if len(bindings) > 1 and hasattr(bindings[1][1], "prettyPrint"):
                            data[OID_DEFAULT_HOP] = bindings[1][1].prettyPrint()
            except (OSError, PySnmpError, PyAsn1Error, ValueError):
                _LOGGER.debug("Optional SNMP interface data unavailable")
            try:
                async with asyncio.timeout(2):
                    data.update(await _walk(args, OID_POE_STATUS))
            except (OSError, PySnmpError, PyAsn1Error, ValueError):
                _LOGGER.debug("Optional SNMP PoE table unavailable")
            return data
        except (OSError, PySnmpError, PyAsn1Error, ValueError) as err:
            # Never propagate the library message, which can contain credentials.
            raise DriverConnectionError(
                f"SNMP request failed ({type(err).__name__})"
            ) from None
        finally:
            if engine is not None:
                engine.close_dispatcher()

    def _auth_data(self) -> snmp.CommunityData | snmp.UsmUserData:
        """Validate v3 credentials before starting a network request."""
        if self._version == "2c":
            return snmp.CommunityData(self._community, mpModel=1)
        if self._version != "3" or not self._v3_user:
            raise DriverAuthError("Invalid SNMP version or missing v3 username")
        if self._v3_priv_key and not self._v3_auth_key:
            raise DriverAuthError("SNMPv3 privacy requires authentication")
        for key in (self._v3_auth_key, self._v3_priv_key):
            if key and len(key.encode()) < 8:
                raise DriverAuthError("SNMPv3 passphrases require at least 8 bytes")
        return snmp.UsmUserData(
            self._v3_user,
            authKey=self._v3_auth_key or None,
            privKey=self._v3_priv_key or None,
            authProtocol=snmp.USM_AUTH_HMAC96_SHA,
            privProtocol=snmp.USM_PRIV_CFB128_AES,
        )


async def _get_system(args: _CommandArgs) -> dict[str, Any]:
    """GET exact .0 instances. A walk would skip both scalar values."""
    error, status, _, bindings = await snmp.get_cmd(
        *args,
        snmp.ObjectType(snmp.ObjectIdentity(OID_SYS_NAME)),
        snmp.ObjectType(snmp.ObjectIdentity(OID_SYS_DESCR)),
        lookupMib=False,
    )
    if (
        isinstance(
            error,
            (
                errind.UnknownUserName,
                errind.UnknownSecurityName,
                errind.WrongDigest,
                errind.AuthenticationFailure,
                errind.DecryptionError,
                errind.UnsupportedSecurityLevel,
            ),
        )
        or status == 16
    ):  # authorizationError
        raise DriverAuthError("SNMP authentication failed")
    if error or status:
        raise DriverConnectionError("Could not read SNMP system information")
    data = {
        str(name): value
        for name, value in bindings
        if not isinstance(
            value, (snmp.NoSuchObject, snmp.NoSuchInstance, snmp.EndOfMibView)
        )
    }
    if not data:
        raise DriverConnectionError("Neither sysName nor sysDescr is available")
    return data


def _lldp_rem_by_port(table: dict[str, Any]) -> dict[int, str]:
    """lldpRemSysName -> {local port number: remote system name}.

    The OID index after the prefix is ``(timeMark, localPortNum, index)``.
    """
    out: dict[int, str] = {}
    for oid, value in table.items():
        suffix = _suffix(oid, OID_LLDP_REM_SYSNAME)
        if suffix and len(suffix) >= 2:
            out[suffix[1]] = str(value)
    return out


def _lldp_loc_by_port(table: dict[str, Any]) -> dict[int, str]:
    """lldpLocPortId -> {local port number: local interface name}."""
    out: dict[int, str] = {}
    for oid, value in table.items():
        suffix = _suffix(oid, OID_LLDP_LOC_PORTID)
        if suffix:
            out[suffix[-1]] = str(value)
    return out


def _scalar(table: dict[str, Any], oid: str) -> str | None:
    value = table.get(oid)
    return str(value) if value is not None else None


def _suffix_ints(table: dict[str, Any], prefix: str) -> dict[tuple[int, ...], int]:
    """Rows keyed by the full integer suffix after ``prefix`` -> int value."""
    out: dict[tuple[int, ...], int] = {}
    for oid, value in table.items():
        suffix = _suffix(oid, prefix)
        if suffix is not None:
            out[suffix] = int(value)
    return out


def _suffix_last_int(table: dict[str, Any], prefix: str) -> dict[int, int]:
    """Rows keyed by the last suffix integer -> int value."""
    out: dict[int, int] = {}
    for oid, value in table.items():
        suffix = _suffix(oid, prefix)
        if suffix:
            try:
                out[suffix[-1]] = int(value)
            except (ValueError, TypeError):
                continue
    return out


def _ifname_table(table: dict[str, Any], prefix: str) -> dict[int, str]:
    """ifIndex -> name."""
    out: dict[int, str] = {}
    for oid, value in table.items():
        suffix = _suffix(oid, prefix)
        if suffix:
            out[suffix[-1]] = str(value)
    return out


def _arp_table(table: dict[str, Any]) -> dict[str, str]:
    """ipNetToMediaPhysAddress -> {canonical MAC: IP} (IP is the last 4 suffix ints)."""
    out: dict[str, str] = {}
    for oid, value in table.items():
        suffix = _suffix(oid, OID_ARP_PHYS)
        if not suffix or len(suffix) < 4:
            continue
        ip = ".".join(str(n) for n in suffix[-4:])
        mac = _phys_to_mac(value)
        if mac:
            out[mac] = ip
    return out


def _phys_to_mac(value: Any) -> str | None:
    """Convert an SNMP OctetString physical address to a canonical MAC."""
    raw = getattr(value, "asOctets", None)
    octets = raw() if callable(raw) else bytes(value) if value is not None else b""
    if len(octets) != 6:
        return None
    return normalize_mac(":".join(f"{b:02x}" for b in octets))


def _suffix(oid: str, prefix: str) -> tuple[int, ...] | None:
    """Integer tuple of the part of ``oid`` after ``prefix`` (``None`` if no match)."""
    if oid != prefix and not oid.startswith(prefix + "."):
        return None
    rest = oid[len(prefix) :].strip(".")
    if not rest:
        return ()
    try:
        return tuple(int(part) for part in rest.split("."))
    except ValueError:
        return None
