"""OpenWrt driver (SSH).

Parses ``bridge fdb show`` (MAC -> bridge port) and ``/tmp/dhcp.leases``
(MAC -> IP/hostname). Parsers are pure and tested; SSH transport is shared and
fail-soft.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant

from ..const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from ..models import DriverResult, HostEntry, LeaseEntry, NeighborEntry, WifiEntry
from ..oui import normalize_mac
from ._ssh import run_commands
from .port_status import LINUX_COMMANDS, linux_ports
from .base import DriverConnectionError, TopographDriver

_LOGGER = logging.getLogger(__name__)

CMD_FDB = "bridge fdb show"
CMD_LEASES = "cat /tmp/dhcp.leases"
# One line per wireless interface, then that radio's associated stations.
CMD_WIFI = (
    "for d in $(iw dev 2>/dev/null | sed -n 's/\\tInterface //p'); "
    'do echo "IFACE $d"; iw dev $d station dump 2>/dev/null; done'
)
CMD_LLDP = "lldpcli show neighbors -f keyvalue 2>/dev/null"


def parse_fdb(text: str) -> list[HostEntry]:
    """Parse ``bridge fdb show``: '<mac> dev <port> ...' (skip self/permanent)."""
    hosts: list[HostEntry] = []
    seen: set[tuple[str, str]] = set()
    for line in text.splitlines():
        tokens = line.split()
        if len(tokens) < 3 or tokens[1] != "dev":
            continue
        if "self" in tokens or "permanent" in tokens:
            continue
        mac = normalize_mac(tokens[0])
        port = tokens[2]
        if mac and (mac, port) not in seen:
            seen.add((mac, port))
            hosts.append(HostEntry(mac=mac, port=port))
    return hosts


def parse_leases(text: str) -> list[LeaseEntry]:
    """Parse ``/tmp/dhcp.leases``: 'ts mac ip hostname clientid'."""
    leases: list[LeaseEntry] = []
    for line in text.splitlines():
        tokens = line.split()
        if len(tokens) < 3:
            continue
        mac = normalize_mac(tokens[1])
        ip = tokens[2]
        hostname = tokens[3] if len(tokens) > 3 and tokens[3] != "*" else None
        if mac and ip:
            leases.append(LeaseEntry(mac=mac, ip=ip, hostname=hostname))
    return leases


def parse_wifi(text: str) -> list[WifiEntry]:
    """Parse the per-interface ``iw ... station dump`` output.

    ``IFACE wlan0`` lines set the current radio; ``Station <mac> ...`` lines
    (or any line whose first token is a MAC) register a client on it.
    """
    wifi: list[WifiEntry] = []
    current = "wlan"
    for line in text.splitlines():
        tokens = line.split()
        if not tokens:
            continue
        if tokens[0] == "IFACE" and len(tokens) > 1:
            current = tokens[1]
            continue
        if tokens[0] == "Station" and len(tokens) > 1:
            mac = normalize_mac(tokens[1])
            if mac:
                wifi.append(WifiEntry(mac=mac, ap_id=current))
    return wifi


def parse_lldp(text: str) -> list[NeighborEntry]:
    """Parse ``lldpcli show neighbors -f keyvalue``.

    Keys look like ``lldp.<iface>.chassis.name=<remote>``.
    """
    neighbors: list[NeighborEntry] = []
    for line in text.splitlines():
        if "=" not in line or not line.startswith("lldp."):
            continue
        key, value = line.split("=", 1)
        parts = key.split(".")
        if len(parts) >= 4 and parts[2] == "chassis" and parts[3] == "name":
            neighbors.append(NeighborEntry(local_port=parts[1], remote_id=value.strip()))
    return neighbors


class OpenWrtDriver(TopographDriver):
    """Discovery driver for OpenWrt over SSH."""

    platform = "openwrt"

    def __init__(self, hass: HomeAssistant, config: dict) -> None:
        super().__init__(hass, config)
        self._host: str = config[CONF_HOST]
        self._user: str = config.get(CONF_USERNAME, "root")
        self._password: str = config.get(CONF_PASSWORD, "")

    @property
    def _device_id(self) -> str:
        return "openwrt_" + self._host.strip().lower().replace(".", "_")

    async def async_validate(self) -> bool:
        await run_commands(self._host, self._user, self._password, ["ubus list"])
        return True

    async def async_fetch(self) -> DriverResult:
        try:
            out = await run_commands(
                self._host,
                self._user,
                self._password,
                [CMD_FDB, CMD_LEASES, CMD_WIFI, CMD_LLDP],
                optional=LINUX_COMMANDS,
            )
        except DriverConnectionError as err:
            _LOGGER.warning("OpenWrt %s unreachable: %s", self._host, err)
            return DriverResult(
                device_id=self._device_id, device_ip=self._host, reachable=False
            )
        # A wireless client also shows in the bridge FDB; keep the Wi-Fi record
        # and drop the duplicate wired host so it renders on its radio.
        wifi = parse_wifi(out.get(CMD_WIFI, ""))
        wifi_macs = {w.mac for w in wifi}
        hosts = [h for h in parse_fdb(out.get(CMD_FDB, "")) if h.mac not in wifi_macs]
        result = DriverResult(
            device_id=self._device_id,
            device_name=self._host,
            device_ip=self._host,
            hosts=hosts,
            leases=parse_leases(out.get(CMD_LEASES, "")),
            wifi=wifi,
            neighbors=parse_lldp(out.get(CMD_LLDP, "")),
            reachable=True,
        )
        return linux_ports(result, out)
