"""Cisco IOS / NX-OS driver (SSH CLI).

Parses ``show mac address-table`` and ``show lldp neighbors`` into the driver
contract. The parsers are pure and tested; SSH transport is shared and
fail-soft (see ``_ssh.py``).
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant

from ..const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from ..models import DriverResult, HostEntry, NeighborEntry
from ..oui import normalize_mac
from ._ssh import find_mac, run_commands
from .port_status import switch_ports
from .base import DriverConnectionError, TopographDriver

_LOGGER = logging.getLogger(__name__)

CMD_MAC = "show mac address-table"
CMD_STATUS = "show interfaces status"
CMD_ROUTE = "show ip route 0.0.0.0 0.0.0.0"
CMD_LLDP = "show lldp neighbors"
CMD_POE = "show power inline"


def parse_mac_table(text: str) -> list[HostEntry]:
    """Parse ``show mac address-table``; port is the last token on a MAC line."""
    hosts: list[HostEntry] = []
    for line in text.splitlines():
        raw = find_mac(line)
        if not raw:
            continue
        mac = normalize_mac(raw)
        tokens = line.split()
        if mac and tokens:
            port = tokens[-1]
            if port.lower() not in ("dynamic", "static"):  # guard odd layouts
                hosts.append(HostEntry(mac=mac, port=port))
    return hosts


def parse_lldp(text: str) -> list[NeighborEntry]:
    """Parse ``show lldp neighbors`` (Device ID … Local Intf …)."""
    neighbors: list[NeighborEntry] = []
    header_seen = False
    for line in text.splitlines():
        tokens = line.split()
        if not tokens:
            continue
        if tokens[0].lower().startswith("device"):
            header_seen = True
            continue
        if not header_seen or len(tokens) < 2:
            continue
        if tokens[0].lower().startswith(("total", "capability")):
            continue
        neighbors.append(NeighborEntry(local_port=tokens[1], remote_id=tokens[0]))
    return neighbors


def parse_poe(text: str) -> dict[str, bool]:
    """Parse ``show power inline``: port -> whether PoE is being delivered.

    Rows look like ``Gi1/0/5  auto  on  15.4 ...``; the Oper column is on/off.
    """
    poe: dict[str, bool] = {}
    for line in text.splitlines():
        tokens = line.split()
        if len(tokens) < 3:
            continue
        port, oper = tokens[0], tokens[2].lower()
        if oper in ("on", "off"):
            poe[port] = oper == "on"
    return poe


def _merge_poe(hosts: list[HostEntry], poe: dict[str, bool]) -> None:
    for host in hosts:
        if host.port in poe:
            host.poe = poe[host.port]


class CiscoDriver(TopographDriver):
    """Discovery driver for Cisco IOS/NX-OS over SSH."""

    platform = "cisco"

    def __init__(self, hass: HomeAssistant, config: dict) -> None:
        super().__init__(hass, config)
        self._host: str = config[CONF_HOST]
        self._user: str = config[CONF_USERNAME]
        self._password: str = config.get(CONF_PASSWORD, "")

    @property
    def _device_id(self) -> str:
        return "cisco_" + self._host.strip().lower().replace(".", "_")

    async def async_validate(self) -> bool:
        await run_commands(self._host, self._user, self._password, ["show version"])
        return True

    async def async_fetch(self) -> DriverResult:
        try:
            out = await run_commands(
                self._host, self._user, self._password, [CMD_MAC, CMD_LLDP, CMD_POE],
                optional=(CMD_STATUS, CMD_ROUTE),
            )
        except DriverConnectionError as err:
            _LOGGER.warning("Cisco %s unreachable: %s", self._host, err)
            return DriverResult(
                device_id=self._device_id, device_ip=self._host, reachable=False
            )
        hosts = parse_mac_table(out.get(CMD_MAC, ""))
        _merge_poe(hosts, parse_poe(out.get(CMD_POE, "")))
        result = DriverResult(
            device_id=self._device_id,
            device_name=self._host,
            device_ip=self._host,
            hosts=hosts,
            neighbors=parse_lldp(out.get(CMD_LLDP, "")),
            reachable=True,
        )
        return switch_ports(result, out, CMD_STATUS, CMD_ROUTE)
