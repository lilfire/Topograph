"""MikroTik RouterOS reference driver.

Talks to RouterOS over the binary API (``librouteros``) and maps its native
tables onto the Topograph driver contract:

* ``/interface/bridge/host``          -> :class:`HostEntry`  (MAC -> port)
* ``/ip/dhcp-server/lease``           -> :class:`LeaseEntry` (MAC -> IP/host)
* ``/interface/wifi|wireless/...``    -> :class:`WifiEntry`  (client -> AP)
* ``/ip/neighbor``                    -> :class:`NeighborEntry` (uplinks)

``librouteros`` is synchronous, so every network call runs in the executor.
The driver fails soft: on any transport error ``async_fetch`` returns a result
with ``reachable=False`` rather than raising.
"""

from __future__ import annotations

import logging
import re
import ssl
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    CONF_USE_TLS,
    DEFAULT_MIKROTIK_PORT,
    DEFAULT_MIKROTIK_TLS_PORT,
)
from ..models import (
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

_NON_ALNUM = re.compile(r"[^0-9a-z]+")

# Registration-table paths tried in order; RouterOS only answers the one its
# wireless package provides, so unsupported paths are skipped silently.
_WIFI_PATHS: tuple[tuple[str, ...], ...] = (
    ("interface", "wifi", "registration-table"),
    ("interface", "wireless", "registration-table"),
    ("caps-man", "registration-table"),
)


def _device_id(host: str) -> str:
    """Stable id for a RouterOS source derived from its host address."""
    return "mt_" + _NON_ALNUM.sub("_", host.strip().lower()).strip("_")


class MikroTikDriver(TopographDriver):
    """Discovery driver for MikroTik RouterOS."""

    platform = "mikrotik"

    def __init__(self, hass: HomeAssistant, config: dict) -> None:
        super().__init__(hass, config)
        self._host: str = config[CONF_HOST]
        self._username: str = config[CONF_USERNAME]
        self._password: str = config.get(CONF_PASSWORD, "")
        self._use_tls: bool = bool(config.get(CONF_USE_TLS, False))
        self._port: int = int(
            config.get(CONF_PORT)
            or (DEFAULT_MIKROTIK_TLS_PORT if self._use_tls else DEFAULT_MIKROTIK_PORT)
        )

    # -- config-flow validation -------------------------------------------- #
    async def async_validate(self) -> bool:
        """Open one session to confirm host + credentials."""
        await self.hass.async_add_executor_job(self._validate_blocking)
        return True

    def _validate_blocking(self) -> None:
        api = self._connect()
        try:
            # Identity is cheap and always present; proves we can issue commands.
            if not self._query(api, ("system", "identity")):
                raise DriverAuthError("RouterOS identity unavailable")
        finally:
            _close(api)

    # -- polling ----------------------------------------------------------- #
    async def async_fetch(self) -> DriverResult:
        """Fetch all tables for one poll, failing soft."""
        try:
            return await self.hass.async_add_executor_job(self._fetch_blocking)
        except (DriverAuthError, DriverConnectionError) as err:
            _LOGGER.warning("MikroTik %s unreachable: %s", self._host, err)
            return DriverResult(
                device_id=_device_id(self._host),
                device_ip=self._host,
                reachable=False,
            )

    def _fetch_blocking(self) -> DriverResult:
        api = self._connect()
        try:
            identity = self._query(api, ("system", "identity"))
            resource = self._query(api, ("system", "resource"))
            name = identity[0].get("name") if identity else None
            model = resource[0].get("board-name") if resource else None

            result = DriverResult(
                device_id=_device_id(self._host),
                device_name=name or self._host,
                device_model=model,
                device_ip=self._host,
                reachable=True,
            )
            ethernet = self._query(api, ("interface", "ethernet"))
            result.port_count = (
                sum(
                    str(row.get("default-name") or row.get("name")).startswith("ether")
                    for row in ethernet
                )
                or None
            )
            result.hosts = self._read_hosts(api)
            result.leases = self._read_leases(api)
            # Include static-address clients absent from the DHCP lease list.
            leased = {lease.mac for lease in result.leases}
            for row in self._query(api, ("ip", "arp")):
                mac = normalize_mac(row.get("mac-address"))
                if mac and mac not in leased and row.get("address"):
                    result.leases.append(LeaseEntry(mac=mac, ip=str(row["address"])))
                    leased.add(mac)
            result.wifi = self._read_wifi(api)
            result.neighbors = self._read_neighbors(api, result)
            return result
        finally:
            _close(api)

    # -- table readers ----------------------------------------------------- #
    def _read_hosts(self, api: Any) -> list[HostEntry]:
        hosts: list[HostEntry] = []
        for row in self._query(api, ("interface", "bridge", "host")):
            # Skip the bridge's own local entries; they aren't real neighbours.
            if _truthy(row.get("local")):
                continue
            mac = normalize_mac(row.get("mac-address"))
            port = row.get("on-interface") or row.get("interface")
            if not mac or not port:
                continue
            hosts.append(HostEntry(mac=mac, port=str(port)))
        return hosts

    def _read_leases(self, api: Any) -> list[LeaseEntry]:
        leases: list[LeaseEntry] = []
        for row in self._query(api, ("ip", "dhcp-server", "lease")):
            mac = normalize_mac(row.get("mac-address"))
            ip = row.get("address")
            if not mac or not ip:
                continue
            hostname = row.get("host-name") or row.get("comment") or None
            leases.append(LeaseEntry(mac=mac, ip=str(ip), hostname=hostname))
        return leases

    def _read_wifi(self, api: Any) -> list[WifiEntry]:
        for path in _WIFI_PATHS:
            rows = self._query(api, path)
            if not rows:
                continue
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
                    )
                )
            if wifi:
                return wifi
        return []

    def _read_neighbors(self, api: Any, result: DriverResult) -> list[NeighborEntry]:
        neighbors: list[NeighborEntry] = []
        for row in self._query(api, ("ip", "neighbor")):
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
                )
            )
        return neighbors

    # -- transport --------------------------------------------------------- #
    def _connect(self) -> Any:
        """Open a RouterOS API session (blocking)."""
        # Imported lazily so the module imports even before the requirement is
        # installed (e.g. during static analysis).
        from librouteros import connect
        from librouteros.exceptions import (  # noqa: PLC0415
            LibRouterosError,
            TrapError,
        )

        kwargs: dict[str, Any] = {
            "host": self._host,
            "username": self._username,
            "password": self._password,
            "port": self._port,
            "timeout": 10,
        }
        if self._use_tls:
            # Secure default context (verifies the chain and hostname). RouterOS
            # devices with their factory self-signed certificate will fail this
            # until a trusted certificate is installed; accepting a pinned or
            # self-signed cert is a planned config option, kept out of M1 so the
            # default never silently drops verification.
            kwargs["ssl_wrapper"] = lambda sock: (
                ssl.create_default_context().wrap_socket(
                    sock, server_hostname=self._host
                )
            )

        try:
            return connect(**kwargs)
        except TrapError as err:
            raise DriverAuthError(str(err)) from err
        except (LibRouterosError, OSError) as err:
            raise DriverConnectionError(str(err)) from err

    @staticmethod
    def _query(api: Any, path: tuple[str, ...]) -> list[dict]:
        """Read a RouterOS path, returning ``[]`` if it is unsupported."""
        from librouteros.exceptions import LibRouterosError  # noqa: PLC0415

        try:
            return list(api.path(*path))
        except (LibRouterosError, OSError) as err:
            _LOGGER.debug("RouterOS path %s not available: %s", "/".join(path), err)
            return []


def _close(api: Any) -> None:
    """Best-effort close of a RouterOS API session."""
    try:
        api.close()
    except Exception:  # noqa: BLE001 - closing must never raise
        pass


def _truthy(value: Any) -> bool:
    """RouterOS returns booleans as the strings ``'true'``/``'false'``."""
    return str(value).lower() in ("true", "yes", "1")


def _wifi_band(row: dict) -> str | None:
    """Best-effort 2.4/5 band label from a registration row."""
    raw = str(row.get("band") or row.get("tx-rate-set") or "")
    if "2.4" in raw or "2ghz" in raw.lower():
        return "2.4"
    if "5" in raw or "5ghz" in raw.lower():
        return "5"
    return None


def _wifi_signal(row: dict) -> int | None:
    """Parse a dBm signal value from the varied RouterOS field names."""
    raw = row.get("signal-strength") or row.get("signal") or row.get("rx-signal")
    if raw is None:
        return None
    match = re.search(r"-?\d+", str(raw))
    return int(match.group()) if match else None
