"""The Topograph integration.

Self-discovering network topology for Home Assistant. Each config entry wires
one source driver into a :class:`TopographCoordinator`, exposes the topology as
``sensor.topograph_*`` and over the ``topograph/subscribe`` WebSocket command,
and registers the ``topograph.refresh`` service.
"""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_GRACE_PERIOD,
    CONF_MANUAL_NODES,
    CONF_OVERRIDES,
    CONF_PLACEMENTS,
    CONF_PLATFORM,
    CONF_POLL_INTERVAL,
    DEFAULT_GRACE_PERIOD,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    PLATFORM_LOCAL,
    SERVICE_REFRESH,
)
from .coordinator import TopographCoordinator
from .discovery import create_driver
from .discovery.local import LocalDiscovery
from .frontend import async_register_card
from .oui import _oui_table
from .websocket_api import async_register_websocket

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]

_YAML_KEY = f"{DOMAIN}_yaml"

# The YAML layer (optional) carries global overrides + manual nodes. Entries
# are set up via the UI; the dicts here are intentionally loose (their keys are
# validated where they're applied, in the builder).
CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Optional(CONF_OVERRIDES, default=list): [dict],
                vol.Optional(CONF_MANUAL_NODES, default=list): [dict],
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Stash the optional YAML override layer for entries to pick up."""
    domain_conf = config.get(DOMAIN) or {}
    hass.data[_YAML_KEY] = {
        CONF_OVERRIDES: domain_conf.get(CONF_OVERRIDES, []),
        CONF_MANUAL_NODES: domain_conf.get(CONF_MANUAL_NODES, []),
    }
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Topograph from a config entry."""
    options = entry.options
    yaml_layer = hass.data.get(_YAML_KEY, {})
    platform = entry.data[CONF_PLATFORM]
    drivers = (
        []
        if platform == PLATFORM_LOCAL
        else [create_driver(hass, platform, dict(entry.data))]
    )
    await hass.async_add_executor_job(_oui_table)
    coordinator = TopographCoordinator(
        hass,
        drivers,
        poll_interval=options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
        grace_period=options.get(CONF_GRACE_PERIOD, DEFAULT_GRACE_PERIOD),
        overrides=[
            *yaml_layer.get(CONF_OVERRIDES, []),
            *options.get(CONF_OVERRIDES, []),
        ],
        manual_nodes=[
            *yaml_layer.get(CONF_MANUAL_NODES, []),
            *options.get(CONF_MANUAL_NODES, []),
        ],
        placements=options.get(CONF_PLACEMENTS, {}),
    )
    if platform == PLATFORM_LOCAL:
        local = LocalDiscovery(hass, coordinator.async_request_refresh)
        coordinator.local = local
        entry.async_on_unload(local.close)
        await local.async_start()
    await coordinator.async_config_entry_first_refresh()

    domain_data = hass.data.setdefault(DOMAIN, {})
    domain_data[entry.entry_id] = coordinator
    if not coordinator.local:
        for other in domain_data.values():
            if other.local:
                hass.async_create_task(other.async_request_refresh())

    _async_register_services_once(hass)
    async_register_websocket(hass)
    await async_register_card(hass)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        for coordinator in list(hass.data[DOMAIN].values()):
            if coordinator.local:
                await coordinator.async_refresh()
    return unloaded


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when its options change (new poll/grace timings)."""
    await hass.config_entries.async_reload(entry.entry_id)


@callback
def _async_register_services_once(hass: HomeAssistant) -> None:
    """Register ``topograph.refresh`` the first time any entry loads."""
    if hass.services.has_service(DOMAIN, SERVICE_REFRESH):
        return

    async def _handle_refresh(_call: ServiceCall) -> None:
        """Trigger an immediate poll on every loaded coordinator."""
        for coordinator in sorted(
            hass.data.get(DOMAIN, {}).values(), key=lambda c: bool(c.local)
        ):
            await coordinator.async_request_refresh()

    hass.services.async_register(DOMAIN, SERVICE_REFRESH, _handle_refresh)
