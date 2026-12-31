"""Generic SNMP driver (BRIDGE-MIB) — also covers HP/Aruba 1810/1820.

Reads the standard MIBs every managed switch exposes and maps them onto the
driver contract:

* dot1dTpFdbPort + dot1dBasePortIfIndex + ifName -> :class:`HostEntry`
  (MAC -> switch port, resolved to an interface name)
* ipNetToMediaPhysAddress (ARP)                  -> :class:`LeaseEntry`
  (MAC -> IP; the docs' ARP fallback, no hostname)
* lldpRemSysName                                 -> :class:`NeighborEntry`
  (switch -> switch uplinks)

SNMP has no DHCP/Wi-Fi tables, so those stay empty. M5 implements SNMP v2c
(community); v3 is accepted structurally but not yet wired.

The MIB-join logic lives in :func:`parse_tables` (pure, unit-tested). The
``pysnmp`` transport is isolated in :meth:`_walk`, lazily imported and fully
fail-soft, because it cannot be exercised without a real device.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import CONF_HOST, CONF_PORT
from ..models import (
    DriverResult,
    HostEntry,
    LeaseEntry,
    NeighborEntry,
)
from ..oui import normalize_mac
from .base import DriverConnectionError, TopographDriver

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
OID_IFDESCR = "1.3.6.1.2.1.2.2.1.2"  # ifDescr (fallback)
OID_ARP_PHYS = "1.3.6.1.2.1.4.22.1.2"  # ipNetToMediaPhysAddress
OID_LLDP_REM_SYSNAME = "1.0.8802.1.1.2.1.4.1.1.9"  # lldpRemSysName
OID_LLDP_LOC_PORTID = "1.0.8802.1.1.2.1.3.7.1.3"  # lldpLocPortId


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
        if not mac:
            continue
        if_index = baseport_ifindex.get(bridge_port)
        port = ifname.get(if_index) if if_index is not None else None
        hosts.append(HostEntry(mac=mac, port=port or f"port{bridge_port}"))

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
        """Confirm the agent answers for sysName."""
        result = await self.hass.async_add_executor_job(self._fetch_blocking)
        if not result.reachable:
            raise DriverConnectionError(f"No SNMP response from {self._host}")
        return True

    async def async_fetch(self) -> DriverResult:
        """Walk the MIBs for one poll, failing soft."""
        try:
            return await self.hass.async_add_executor_job(self._fetch_blocking)
        except Exception as err:  # noqa: BLE001 - never raise from a poll
            _LOGGER.warning("SNMP %s unreachable: %s", self._host, err)
            return DriverResult(
                device_id=self._device_id, device_ip=self._host, reachable=False
            )

    def _fetch_blocking(self) -> DriverResult:
        scalars = self._walk(OID_SYS_NAME) | self._walk(OID_SYS_DESCR)
        sys_name = _scalar(scalars, OID_SYS_NAME)
        sys_descr = _scalar(scalars, OID_SYS_DESCR)
        if sys_name is None and not scalars:
            # Nothing answered: treat as unreachable (validation relies on this).
            return DriverResult(
                device_id=self._device_id, device_ip=self._host, reachable=False
            )

        return parse_tables(
            sys_name=sys_name,
            sys_descr=sys_descr,
            device_id=self._device_id,
            device_ip=self._host,
            fdb=_suffix_ints(self._walk(OID_FDB_PORT), OID_FDB_PORT),
            baseport_ifindex=_suffix_last_int(
                self._walk(OID_BASEPORT_IFINDEX), OID_BASEPORT_IFINDEX
            ),
            ifname=_ifname_table(self._walk(OID_IFNAME), OID_IFNAME)
            or _ifname_table(self._walk(OID_IFDESCR), OID_IFDESCR),
            arp=_arp_table(self._walk(OID_ARP_PHYS)),
            lldp=resolve_lldp(
                _lldp_rem_by_port(self._walk(OID_LLDP_REM_SYSNAME)),
                _lldp_loc_by_port(self._walk(OID_LLDP_LOC_PORTID)),
            ),
        )

    # -- transport (lazy, fail-soft) --------------------------------------- #
    def _walk(self, oid: str) -> dict[str, Any]:
        """Walk an OID subtree, returning ``{oid_string: value}`` or ``{}``.

        Isolated and defensive on purpose: any pysnmp/transport error degrades
        to an empty table so a partial scrape still yields a partial tree.
        """
        try:
            from pysnmp.hlapi import (  # noqa: PLC0415
                ContextData,
                ObjectIdentity,
                ObjectType,
                SnmpEngine,
                UdpTransportTarget,
                nextCmd,
            )
        except ImportError as err:  # pragma: no cover - requirement missing
            raise DriverConnectionError(f"pysnmp not available: {err}") from err

        out: dict[str, Any] = {}
        iterator = nextCmd(
            SnmpEngine(),
            self._auth_data(),
            UdpTransportTarget((self._host, self._port), timeout=2, retries=1),
            ContextData(),
            ObjectType(ObjectIdentity(oid)),
            lexicographicMode=False,
        )
        for error_indication, error_status, _idx, var_binds in iterator:
            if error_indication or error_status:
                break
            for name, value in var_binds:
                out[str(name)] = value
        return out

    def _auth_data(self) -> Any:
        """Build the pysnmp auth object for v2c (community) or v3 (USM)."""
        if self._version == "3":
            from pysnmp.hlapi import (  # noqa: PLC0415
                USM_AUTH_HMAC96_SHA,
                USM_PRIV_CFB128_AES,
                UsmUserData,
            )

            return UsmUserData(
                self._v3_user,
                authKey=self._v3_auth_key or None,
                privKey=self._v3_priv_key or None,
                authProtocol=USM_AUTH_HMAC96_SHA if self._v3_auth_key else None,
                privProtocol=USM_PRIV_CFB128_AES if self._v3_priv_key else None,
            )
        from pysnmp.hlapi import CommunityData  # noqa: PLC0415

        return CommunityData(self._community, mpModel=1)  # mpModel=1 => v2c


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
            out[suffix[-1]] = int(value)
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
    if not oid.startswith(prefix):
        return None
    rest = oid[len(prefix) :].strip(".")
    if not rest:
        return ()
    try:
        return tuple(int(part) for part in rest.split("."))
    except ValueError:
        return None
