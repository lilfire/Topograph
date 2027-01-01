"""Ubiquiti EdgeOS driver (EdgeRouter / EdgeSwitch, SSH).

UniFi gear is handled by the controller driver (``unifi.py``); EdgeOS is
Ubiquiti's non-controller, Vyatta/Debian-based line. Over plain SSH it exposes
standard Linux tooling, so the normalised tables come from the same commands
and formats as OpenWrt — this driver reuses those pure, tested parsers rather
than duplicating them. SSH transport is shared and fail-soft.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant

from ..const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from ..models import DriverResult
from ._ssh import run_commands
from .port_status import LINUX_COMMANDS, linux_ports
from .base import DriverConnectionError, TopographDriver
from .openwrt import parse_fdb, parse_leases, parse_lldp

_LOGGER = logging.getLogger(__name__)

CMD_FDB = "bridge fdb show"
# EdgeOS writes dnsmasq leases to one of these depending on firmware.
CMD_LEASES = (
    "cat /var/run/dnsmasq/dnsmasq-dhcp.leases 2>/dev/null "
    "|| cat /var/lib/misc/dnsmasq.leases 2>/dev/null"
)
CMD_LLDP = "lldpcli show neighbors -f keyvalue 2>/dev/null"


class EdgeOsDriver(TopographDriver):
    """Discovery driver for Ubiquiti EdgeOS over SSH."""

    platform = "edgeos"

    def __init__(self, hass: HomeAssistant, config: dict) -> None:
        super().__init__(hass, config)
        self._host: str = config[CONF_HOST]
        self._user: str = config.get(CONF_USERNAME, "ubnt")
        self._password: str = config.get(CONF_PASSWORD, "")

    @property
    def _device_id(self) -> str:
        return "edgeos_" + self._host.strip().lower().replace(".", "_")

    async def async_validate(self) -> bool:
        await run_commands(self._host, self._user, self._password, ["uname -a"])
        return True

    async def async_fetch(self) -> DriverResult:
        try:
            out = await run_commands(
                self._host, self._user, self._password,
                [CMD_FDB, CMD_LEASES, CMD_LLDP],
                optional=LINUX_COMMANDS,
            )
        except DriverConnectionError as err:
            _LOGGER.warning("EdgeOS %s unreachable: %s", self._host, err)
            return DriverResult(
                device_id=self._device_id, device_ip=self._host, reachable=False
            )
        result = DriverResult(
            device_id=self._device_id,
            device_name=self._host,
            device_ip=self._host,
            hosts=parse_fdb(out.get(CMD_FDB, "")),
            leases=parse_leases(out.get(CMD_LEASES, "")),
            neighbors=parse_lldp(out.get(CMD_LLDP, "")),
            reachable=True,
        )
        return linux_ports(result, out)
