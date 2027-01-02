"""MikroTik RouterOS reference driver.

Talks to RouterOS over the binary API (``librouteros``) and maps its native
tables onto the Topograph driver contract:

* ``/interface/bridge/host``          -> :class:`HostEntry`  (MAC -> port)
* ``/ip/dhcp-server/lease``           -> :class:`LeaseEntry` (MAC -> IP/host)
* ``/interface/wifi|wireless/...``    -> :class:`WifiEntry`  (client -> AP)
* ``/ip/neighbor``                    -> :class:`NeighborEntry` (uplinks)
* ``/interface/ethernet/poe``         -> power delivered on each port

Each read has its own deadline. A timed-out connection is never reused.
The bridge table is read first and optional system information is read last.
"""

from __future__ import annotations

import asyncio
import logging
import re
import ssl
from collections.abc import Iterable, Iterator
from time import monotonic

from homeassistant.core import HomeAssistant
from librouteros import AsyncApi, async_connect, async_plain
from librouteros.exceptions import LibRouterosError, MultiTrapError, TrapError

from ..const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USE_TLS,
    CONF_USERNAME,
    DEFAULT_MIKROTIK_PORT,
    DEFAULT_MIKROTIK_TLS_PORT,
)
from ..models import (
    CableMedium,
    DriverResult,
    HostEntry,
    LeaseEntry,
    NeighborEntry,
    Observation,
    WifiEntry,
)
from ..oui import normalize_mac
from .base import DriverAuthError, DriverConnectionError, TopographDriver

_LOGGER = logging.getLogger(__name__)

_COMMAND_TIMEOUT = 4.0
_SYSTEM_TIMEOUT = 1.5
_CONNECT_TIMEOUT = 8.0
_LOGIN_TIMEOUT = 120.0
_METADATA_INTERVAL = 1800

_NON_ALNUM = re.compile(r"[^0-9a-z]+")

# Registration-table paths tried in order; RouterOS only answers the one its
# wireless package provides, so unsupported paths are skipped silently.
_WIFI_PATHS: tuple[tuple[str, ...], ...] = (
    ("interface", "wifi", "registration-table"),
    ("interface", "wireless", "registration-table"),
    ("caps-man", "registration-table"),
)


# Controller faults and unlisted states say nothing about delivery, so they stay unknown.
_POE_STATUS = {
    "powered-on": True,
    "power-on": True,  # RouterOS 6
    **dict.fromkeys((
        "disabled", "waiting-for-load", "overload", "short-circuit", "voltage-too-low",
        "current-too-low", "power-cycle", "voltage-too-high", "voltage-on-poe-in",
        "no-valid-psu", "no-valid-PSU", "low-voltage-too-low", "lldp-power-off",
        "low-voltage-pd-detected",
    ), False),
}


def _device_id(host: str) -> str:
    """Stable id for a RouterOS source derived from its host address."""
    return "mt_" + _NON_ALNUM.sub("_", host.strip().lower()).strip("_")


class RouterOSConnectionError(DriverConnectionError):
    """A safe, translatable reason for a failed RouterOS connection."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class RouterOSTLSError(RouterOSConnectionError):
    """A secure connection could not be negotiated."""


async def _close(api: AsyncApi | None) -> None:
    if api is None:
        return
    try:
        async with asyncio.timeout(1):
            await api.close()
    except Exception as exc:
        _LOGGER.debug("RouterOS close failed (%s)", type(exc).__name__)


class _Poll:
    """Use one connection while its replies are synchronized."""

    def __init__(self, driver: MikroTikDriver) -> None:
        self.driver = driver
        self.api: AsyncApi | None = None
        self.read_any = False

    async def read(self, *path: str, timeout: float | None = None, words: tuple[str,...] = (), **params: str) -> list[dict]:
        if self.api is None:
            self.api = await self.driver._connect()
        try:
            async with asyncio.timeout(
                timeout if timeout is not None else _COMMAND_TIMEOUT
            ):
                if words:
                    response = self.api.rawCmd("/" + "/".join(path) + "/print", *words)
                else:
                    response = self.api("/" + "/".join(path), **params) if params else self.api.path(*path)
                rows = [row async for row in response]
            self.read_any = True
            return rows
        except (TrapError, MultiTrapError):
            # librouteros has consumed !done. Unsupported radio tables and
            # denied reads don't invalidate the authenticated session.
            _LOGGER.debug("RouterOS rejected /%s", "/".join(path))
        except Exception as exc:
            # A late reply must never become the next command's result.
            _LOGGER.debug(
                "RouterOS /%s failed (%s)", "/".join(path), type(exc).__name__
            )
            broken, self.api = self.api, None
            await _close(broken)
        return []


class MikroTikDriver(TopographDriver):
    """Discovery driver for MikroTik RouterOS."""

    platform = "mikrotik"

    def __init__(self, hass: HomeAssistant, config: dict) -> None:
        super().__init__(hass, config)
        self._host: str = config[CONF_HOST]
        # Other drivers may see a different interface MAC for each link to
        # this chassis while the RouterOS login is waiting in the background.
        self.startup_result = DriverResult(
            device_id=_device_id(self._host), device_ip=self._host,
            device_name=self._host, reachable=False, pending=True,
        )
        self._username: str = config[CONF_USERNAME]
        self._password: str = config.get(CONF_PASSWORD, "")
        self._use_tls: bool = bool(config.get(CONF_USE_TLS, False))
        self._port: int = int(
            config.get(CONF_PORT)
            or (DEFAULT_MIKROTIK_TLS_PORT if self._use_tls else DEFAULT_MIKROTIK_PORT)
        )

        self._name: str | None = None
        self._model: str | None = None
        self._next_metadata = 0.0
        self._ssl_context: ssl.SSLContext | None = None

    async def _connect(self) -> AsyncApi:
        """Distinguish opening the transport from waiting for RouterOS login."""
        login_started = False

        async def login(api: AsyncApi, username: str, password: str) -> None:
            nonlocal login_started
            login_started = True
            deadline.reschedule(asyncio.get_running_loop().time() + _LOGIN_TIMEOUT)
            await async_plain(api, username, password)

        try:
            if self._use_tls and self._ssl_context is None:
                self._ssl_context = await self.hass.async_add_executor_job(
                    ssl.create_default_context
                )
            async with asyncio.timeout(_CONNECT_TIMEOUT) as deadline:
                return await async_connect(
                    host=self._host,
                    port=self._port,
                    username=self._username,
                    password=self._password,
                    timeout=_LOGIN_TIMEOUT,
                    ssl_wrapper=self._ssl_context,
                    login_method=login,
                )
        except (TrapError, MultiTrapError):
            raise DriverAuthError("RouterOS login rejected") from None
        except ssl.SSLError:
            raise RouterOSTLSError("routeros_tls") from None
        except TimeoutError:
            if login_started:
                raise RouterOSConnectionError("routeros_login_timeout") from None
            raise RouterOSConnectionError("routeros_connect_timeout") from None
        except ConnectionRefusedError:
            raise RouterOSConnectionError("routeros_refused") from None
        except UnicodeEncodeError:
            raise RouterOSConnectionError("routeros_encoding") from None
        except (LibRouterosError, OSError, ValueError, EOFError):
            if login_started:
                raise RouterOSConnectionError("routeros_login_interrupted") from None
            raise DriverConnectionError("RouterOS connection failed") from None

    async def async_validate(self) -> bool:
        await _close(await self._connect())
        return True

    async def async_fetch(self) -> DriverResult:
        """Keep complete tables even if a later command or reconnect fails."""
        result = DriverResult(device_id=_device_id(self._host), device_ip=self._host)
        poll = _Poll(self)
        try:
            bridge = await poll.read("interface", "bridge", "host")
            result.hosts = self._read_hosts(bridge)
            result.interface_macs.update(_interface_macs(row for row in bridge if _truthy(row.get("local"))))
            result.leases = self._read_leases(
                await poll.read("ip", "dhcp-server", "lease")
            )
            leased = {lease.mac for lease in result.leases}
            arp = await poll.read("ip", "arp")
            for row in arp:
                if (
                    _truthy(row.get("disabled"))
                    or row.get("status") in ("failed", "incomplete")
                    or ("complete" in row and not _truthy(row["complete"]))
                ):
                    continue
                mac = normalize_mac(row.get("mac-address"))
                if mac and mac != "00:00:00:00:00:00" and mac not in leased and row.get("address"):
                    result.leases.append(
                        LeaseEntry(mac=mac, ip=str(row["address"]), via="Router ARP")
                    )
                    leased.add(mac)

            result.neighbors = self._read_neighbors(
                await poll.read("ip", "neighbor"), result
            )
            ethernet = await poll.read("interface", "ethernet")
            result.interface_macs.update(_interface_macs(ethernet))
            monitor_ports = {}
            for row in ethernet:
                name = str(row.get("name") or "")
                default = str(row.get("default-name") or "")
                if not name:
                    continue
                disabled = _truthy(row.get("disabled"))
                up = _truthy(row["running"]) if "running" in row else None
                result.port(name, slot=default or name, up=False if disabled else up)
                if re.fullmatch(r"ether\d+", default):
                    result.port_media[name] = "copper"
                    if up and not disabled:
                        monitor_ports[str(row.get(".id") or name)] = name
                elif re.match(r"^(?:q?sfp|combo)", default or name, re.I):
                    result.port_media[name] = "unknown"
                    if not _truthy(row.get("disabled")):
                        monitor_ports[str(row.get(".id") or name)] = name
            result.port_count = (
                sum(
                    str(row.get("default-name") or row.get("name")).startswith("ether")
                    for row in ethernet
                )
                or None
            )
            for path in _WIFI_PATHS:
                rows = await poll.read(*path)
                if rows:
                    managed = path[0] == "caps-man"
                    owners = {}
                    if managed or path[1] == "wifi":
                        radios = await poll.read(*path[:-1], "radio")
                        caps = []
                        if managed and any(r.get("remote-cap-name") for r in radios):
                            caps = await poll.read("caps-man", "remote-cap")
                        owners = _radio_owners(radios, caps)
                    result.wifi = self._read_wifi(rows, owners, managed)
                    break

            if monotonic() >= self._next_metadata:
                self._next_metadata = monotonic() + _METADATA_INTERVAL
                identity = await poll.read(
                    "system", "identity", timeout=_SYSTEM_TIMEOUT
                )
                if identity:
                    self._name = identity[0].get("name") or self._name
                resource = await poll.read(
                    "system", "resource", timeout=_SYSTEM_TIMEOUT
                )
                if resource:
                    self._model = resource[0].get("board-name") or self._model
            if poll.api is not None and ethernet:
                await _read_routes(poll, result, arp)
            # One bounded, one-shot read for transceiver details and link rates.
            if monitor_ports and poll.api is not None:
                monitors = await poll.read(
                    "interface", "ethernet", "monitor",
                    numbers=",".join(monitor_ports), once="", timeout=_SYSTEM_TIMEOUT,
                )
                for row in monitors:
                    name = row.get("name") or monitor_ports.get(str(row.get(".id")))
                    if not name and len(monitor_ports) == 1 and len(monitors) == 1:
                        name = next(iter(monitor_ports.values()))
                    if name in monitor_ports.values():
                        if result.port_media[name] != "copper":
                            result.port_media[name] = _module_medium(row)
                        if row.get("status") in ("link-ok", "no-link"):
                            result.port(name, up=row["status"] == "link-ok", speed=row.get("rate"))
            # Last, so an unsupported or slow PoE table cannot cost other data.
            if ethernet and poll.api is not None:
                await _read_poe(poll, result)
        except (DriverAuthError, DriverConnectionError) as exc:
            # A failed login is a session failure. Do not retry credentials for
            # each remaining command. Preserve anything already read.
            _LOGGER.warning("RouterOS session unavailable (%s)", type(exc).__name__)
        finally:
            await _close(poll.api)
        result.device_name = self._name or self._host
        result.device_model = self._model
        result.reachable = poll.read_any
        return result

    # -- table readers ----------------------------------------------------- #
    def _read_hosts(self, rows: list[dict]) -> list[HostEntry]:
        hosts: list[HostEntry] = []
        for row in rows:
            # Skip the bridge's own local entries; they aren't real neighbours.
            if _truthy(row.get("local")):
                continue
            mac = normalize_mac(row.get("mac-address"))
            port = row.get("on-interface") or row.get("interface")
            if not mac or not port:
                continue
            hosts.append(HostEntry(mac=mac, port=str(port)))
        return hosts

    def _read_leases(self, rows: list[dict]) -> list[LeaseEntry]:
        leases: list[LeaseEntry] = []
        for row in rows:
            if _truthy(row.get("disabled")) or row.get("status", "bound") != "bound":
                continue
            mac = normalize_mac(row.get("active-mac-address") or row.get("mac-address"))
            ip = row.get("active-address") or row.get("address")
            if not mac or mac == "00:00:00:00:00:00" or not ip or ip == "0.0.0.0":
                continue
            hostname = row.get("host-name") or row.get("comment") or None
            leases.append(LeaseEntry(mac=mac, ip=str(ip), hostname=hostname))
        return leases

    def _read_wifi(self, rows: list[dict], owners=None, managed=False) -> list[WifiEntry]:
        wifi: list[WifiEntry] = []
        for row in rows:
            mac = normalize_mac(row.get("mac-address"))
            ap_id = row.get("interface")
            if not mac or not ap_id:
                continue
            wifi.append(
                WifiEntry(
                    mac=mac,
                    ap_id=str(ap_id),
                    band=_wifi_band(row),
                    signal=_wifi_signal(row),
                    ap_identity=(owners or {}).get(str(ap_id)),
                    managed=managed or str(ap_id) in (owners or {}),
                )
            )
        return wifi

    def _read_neighbors(
        self, rows: list[dict], result: DriverResult
    ) -> list[NeighborEntry]:
        neighbors: list[NeighborEntry] = []
        for row in rows:
            local_port = row.get("interface")
            # Prefer a stable far-end identity; fall back to its MAC.
            remote = row.get("identity") or normalize_mac(row.get("mac-address"))
            if not local_port or not remote:
                continue
            # Advertised management addresses can lead to a second switch
            # outside the HA host's multicast segment.
            address = row.get("address")
            if address and row.get("identity"):
                from ipaddress import IPv4Address

                try:
                    ip = IPv4Address(address)
                except ValueError:
                    ip = None
                platform = str(row.get("platform") or "")
                board = str(row.get("board") or "")
                is_switch = "switch" in platform.lower() or board.startswith(
                    ("CRS", "CSS")
                )
                if (
                    ip
                    and ip.is_private
                    and not (ip.is_loopback or ip.is_unspecified or ip.is_reserved)
                ):
                    result.neighbor_hints.append(
                        Observation(
                            str(ip),
                            "Neighbor",
                            mac=normalize_mac(row.get("mac-address")),
                            name=str(remote),
                            vendor=platform,
                            model=board,
                            role="Switch" if is_switch else None,
                        )
                    )
            neighbors.append(
                NeighborEntry(
                    local_port=str(local_port).split(",")[0],
                    remote_id=str(remote),
                    remote_port=row.get("interface-name"),
                    shared_segment=True,
                )
            )
        return neighbors


async def _read_poe(poll: _Poll, result: DriverResult) -> None:
    """Read PoE output once. Boards without PoE reject the menu."""
    ports = {
        str(row.get(".id") or row["name"]): str(row["name"])
        for row in await poll.read("interface", "ethernet", "poe", timeout=_SYSTEM_TIMEOUT)
        if row.get("name") in result.ports and "poe-out" in row
    }
    if not ports or poll.api is None:
        return
    rows = await poll.read(
        "interface", "ethernet", "poe", "monitor",
        numbers=",".join(ports), once="", timeout=_SYSTEM_TIMEOUT,
    )
    for row in rows:
        name = row.get("name") or ports.get(str(row.get(".id")))
        if not name and len(ports) == 1 and len(rows) == 1:
            name = next(iter(ports.values()))
        if name in ports.values():
            delivering = _POE_STATUS.get(str(row.get("poe-out-status")))
            result.port(name, poe=delivering, poe_watts=_poe_watts(row) if delivering else None)


def _poe_watts(row: dict) -> float | None:
    """Return watts from either formatted values or raw tenths.

    The terminal prints ``26.5V`` and ``6.0W`` where scripts can see ``265``
    and ``60``. PoE never exceeds 57 V, so the voltage reveals the scale.
    """
    power, volts = (
        re.fullmatch(r"(\d+(?:\.\d+)?)\s*([VW]?)", str(row.get(key, "")))
        for key in ("poe-out-power", "poe-out-voltage")
    )
    if not power:
        return None
    watts = float(power[1])
    if not power[2] and "." not in power[1]:
        if not volts:
            return None
        if float(volts[1]) >= 100:
            watts /= 10
    return round(watts, 1)


async def _read_routes(poll: _Poll, result: DriverResult, arp: list[dict]) -> None:
    """Read only default routes. Never request PPPoE credentials or a full routing table."""
    routes = []
    for family, prefix in (("ip", "0.0.0.0/0"), ("ipv6", "::/0")):
        if poll.api is None:
            break
        routes.extend(await poll.read(family, "route", timeout=_SYSTEM_TIMEOUT, words=(
            "=.proplist=dst-address,active,disabled,gateway,immediate-gw,gateway-status,routing-table,routing-mark",
            "?dst-address=" + prefix,
        )))
    vlans, ppp = [], []
    if routes and poll.api is not None:
        vlans = await poll.read("interface","vlan",timeout=_SYSTEM_TIMEOUT,
                                words=("=.proplist=name,interface,vlan-id",))
        # PPPoE clients can be renamed. Request only their interface mapping.
        if poll.api is not None:
            ppp = await poll.read("interface","pppoe-client",timeout=_SYSTEM_TIMEOUT,
                                  words=("=.proplist=name,interface",))
    _resolve_routes(result, routes, arp, vlans + ppp)
    if poll.api is not None:
        members = await poll.read("interface", "list", "member", timeout=_SYSTEM_TIMEOUT,
                                  words=("=.proplist=list,interface,disabled", "?list=WAN"))
        for row in members:
            name = row.get("interface")
            if row.get("list") == "WAN" and name in result.ports and not _truthy(row.get("disabled")):
                result.port(name, wan_list=True)


def _resolve_routes(result: DriverResult, routes: list[dict], arp: list[dict], interfaces: list[dict]) -> None:
    parents = {str(row["name"]): row for row in interfaces if row.get("name") and row.get("interface")}
    neighbors = {str(r["address"]):r for r in arp if r.get("address") and r.get("interface")
                 and r.get("status") not in ("failed", "incomplete") and not _truthy(r.get("disabled"))}
    physical = set(result.ports)
    for row in routes:
        if (row.get("dst-address") not in ("0.0.0.0/0","::/0") or not _truthy(row.get("active"))
                or _truthy(row.get("disabled")) or (row.get("routing-table") or row.get("routing-mark") or "main") != "main"):
            continue
        for hop in str(row.get("immediate-gw") or row.get("gateway") or "").split(","):
            ip, _, interface = hop.strip().partition("%")
            neighbor = neighbors.get(ip, {})
            if not interface:
                if ip in physical or ip in parents:
                    interface = ip
                else:
                    match = re.search(r"\breachable via (.+)$", str(row.get("gateway-status","")))
                    interface = match[1] if match else neighbor.get("interface")
            if not interface:
                continue
            port, vlan = str(interface), None
            for _ in range(4):
                if port not in parents:
                    break
                parent = parents[port]
                vlan = parent.get("vlan-id") or vlan
                port = str(parent["interface"])
            if port not in physical and not vlan:
                continue
            result.port(port, route=True, vlan=vlan, logical=True if port not in physical else None)
            if neighbor.get("interface") == interface and (mac := normalize_mac(neighbor.get("mac-address"))):
                result.gateway_macs[port] = mac


def _module_medium(row: dict) -> CableMedium:
    """Use transceiver evidence, never infer optical media from cage or speed."""
    if row.get("combo-state") == "copper":
        return "copper"
    if "sfp-module-present" in row and not _truthy(row["sfp-module-present"]):
        return "unknown"
    connector = str(row.get("sfp-connector-type") or "").strip().lower()
    if connector in ("rj45", "rj-45"):
        return "copper"
    if connector == "copper-pigtail":
        return "dac"
    if connector in ("lc", "sc", "mpo", "optical-pigtail") or connector.startswith("multifiber-parallel-optic"):
        return "fiber"
    wavelength = re.fullmatch(r"(\d{3,4})(?:\.\d+)?(?:\s*nm)?", str(row.get("sfp-wavelength") or ""), re.I)
    if wavelength and 700 <= int(wavelength[1]) <= 1700:
        return "fiber"
    return "unknown"


def _interface_macs(rows: Iterable[dict]) -> Iterator[str]:
    """Use the active MAC, never the factory address or an inferred range."""
    for row in rows:
        mac = normalize_mac(row.get("mac-address"))
        if mac and mac != "00:00:00:00:00:00" and not int(mac[:2], 16) & 1:
            yield mac


def _truthy(value: object) -> bool:
    """RouterOS returns booleans as the strings ``'true'``/``'false'``."""
    return str(value).lower() in ("true", "yes", "1")


def _radio_owners(radios: list[dict], caps: list[dict]) -> dict[str, str]:
    """Join CAPsMAN interface and remote CAP without guessing from client MACs."""
    identities = {r["name"]: r["identity"] for r in caps if r.get("name") and r.get("identity")}
    owners = {}
    for row in radios:
        name = row.get("remote-cap-name")
        identity = row.get("remote-cap-identity") or identities.get(name) or row.get("cap") or name
        if identity and row.get("interface"):
            owners[str(row["interface"])] = str(identity).strip("[]")
    return owners


def _wifi_band(row: dict) -> str | None:
    """A rate containing the digit 5 says nothing about the radio frequency."""
    for key in ("band", "interface"):
        raw = str(row.get(key) or "").lower().replace(",", ".")
        match = re.search(r"(?<![\d.])(2\.4|[256])\s*(?:g(?:hz)?\b|ghz|$)", raw)
        if match and (key == "band" or "g" in match[0] or match[1] == "2.4"):
            return "2.4" if match[1] == "2" else match[1]
    return None


def _wifi_signal(row: dict) -> int | None:
    """Parse a dBm signal value from the varied RouterOS field names."""
    raw = row.get("signal-strength") or row.get("signal") or row.get("rx-signal")
    if raw is None:
        return None
    match = re.search(r"-?\d+", str(raw))
    return int(match.group()) if match else None
