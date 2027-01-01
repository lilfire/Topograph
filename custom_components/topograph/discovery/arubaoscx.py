"""Aruba/HPE ArubaOS-CX driver (SSH CLI).

Parses ``show mac-address-table`` and ``show lldp neighbor-info`` into the
driver contract. Parsers are pure and tested; SSH transport is shared and
fail-soft.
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

CMD_MAC = "show mac-address-table"
CMD_STATUS = "show interface brief"
CMD_ROUTE = "show ip route 0.0.0.0/0"
CMD_LLDP = "show lldp neighbor-info"
CMD_POE = "show power-over-ethernet brief"


def parse_mac_table(text: str) -> list[HostEntry]:
    """Parse ArubaOS-CX ``show mac-address-table`` (MAC VLAN Type Port)."""
    hosts: list[HostEntry] = []
    for line in text.splitlines():
        raw = find_mac(line)
        if not raw:
            continue
        mac = normalize_mac(raw)
        tokens = line.split()
        if mac and len(tokens) >= 4:
            hosts.append(HostEntry(mac=mac, port=tokens[-1]))
    return hosts


def parse_lldp(text: str) -> list[NeighborEntry]:
    """Parse ``show lldp neighbor-info`` (local Port … Neighbor Name last)."""
    neighbors: list[NeighborEntry] = []
    for line in text.splitlines():
        tokens = line.split()
        # Data rows start with an ArubaOS-CX port like 1/1/5.
        if len(tokens) >= 2 and tokens[0].count("/") >= 1 and tokens[0][0].isdigit():
            neighbors.append(NeighborEntry(local_port=tokens[0], remote_id=tokens[-1]))
    return neighbors


def parse_poe(text: str) -> dict[str, bool]:
    """Parse ``show power-over-ethernet brief``: port -> delivering power.

    Rows start with an ArubaOS-CX port (e.g. ``1/1/5``); a status token of
    ``delivering`` means PoE is on.
    """
    poe: dict[str, bool] = {}
    for line in text.splitlines():
        tokens = line.split()
        if not tokens or tokens[0].count("/") < 1 or not tokens[0][0].isdigit():
            continue
        lowered = [t.lower() for t in tokens]
        if "delivering" in lowered:
            poe[tokens[0]] = True
        elif any(s in lowered for s in ("searching", "disabled", "off", "denied")):
            poe[tokens[0]] = False
    return poe


def _merge_poe(hosts: list[HostEntry], poe: dict[str, bool]) -> None:
    for host in hosts:
        if host.port in poe:
            host.poe = poe[host.port]


class ArubaOsCxDriver(TopographDriver):
    """Discovery driver for ArubaOS-CX over SSH."""

    platform = "arubaoscx"

    def __init__(self, hass: HomeAssistant, config: dict) -> None:
        super().__init__(hass, config)
        self._host: str = config[CONF_HOST]
        self._user: str = config[CONF_USERNAME]
        self._password: str = config.get(CONF_PASSWORD, "")

    @property
    def _device_id(self) -> str:
        return "arubacx_" + self._host.strip().lower().replace(".", "_")

    async def async_validate(self) -> bool:
        await run_commands(self._host, self._user, self._password, ["show system"])
        return True

    async def async_fetch(self) -> DriverResult:
        try:
            out = await run_commands(
                self._host, self._user, self._password, [CMD_MAC, CMD_LLDP, CMD_POE],
                optional=(CMD_STATUS, CMD_ROUTE),
            )
        except DriverConnectionError as err:
            _LOGGER.warning("ArubaOS-CX %s unreachable: %s", self._host, err)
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
