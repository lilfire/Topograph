"""Driver registry.

Adding a vendor is self-contained: implement :class:`TopographDriver` in a new
module here and register its ``platform`` string in ``_DRIVERS`` below. Nothing
in the builder or card needs to change (see docs/supported-devices.md).
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from .base import (
    DriverAuthError,
    DriverConnectionError,
    DriverError,
    TopographDriver,
)
from .arubaoscx import ArubaOsCxDriver
from .cisco import CiscoDriver
from .edgeos import EdgeOsDriver
from .hypervisor import HypervisorDriver
from .mikrotik import MikroTikDriver
from .omada import OmadaDriver
from .openwrt import OpenWrtDriver
from .snmp import SnmpDriver
from .unifi import UniFiDriver

__all__ = [
    "DriverAuthError",
    "DriverConnectionError",
    "DriverError",
    "TopographDriver",
    "create_driver",
    "supported_platforms",
]

# platform string -> driver class.
_DRIVERS: dict[str, type[TopographDriver]] = {
    MikroTikDriver.platform: MikroTikDriver,
    SnmpDriver.platform: SnmpDriver,
    UniFiDriver.platform: UniFiDriver,
    OmadaDriver.platform: OmadaDriver,
    CiscoDriver.platform: CiscoDriver,
    OpenWrtDriver.platform: OpenWrtDriver,
    ArubaOsCxDriver.platform: ArubaOsCxDriver,
    EdgeOsDriver.platform: EdgeOsDriver,
    HypervisorDriver.platform: HypervisorDriver,
}


def supported_platforms() -> list[str]:
    """Return the platform keys that have a registered driver."""
    return sorted(_DRIVERS)


def create_driver(
    hass: HomeAssistant, platform: str, config: dict
) -> TopographDriver:
    """Instantiate the driver for ``platform``.

    Raises:
        KeyError: if no driver is registered for ``platform``.
    """
    return _DRIVERS[platform](hass, config)
