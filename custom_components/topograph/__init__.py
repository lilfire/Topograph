"""The Topograph integration.

Self-discovering network topology for Home Assistant. Each config entry wires
one source driver into a :class:`TopographCoordinator`, exposes the topology as
``sensor.topograph_*`` and over the ``topograph/subscribe`` WebSocket command,
and registers the ``topograph.refresh`` service.
"""

from __future__ import annotations

import asyncio
import logging

import voluptuous as vol
from homeassistant.config_entries import SOURCE_DISCOVERY, ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_GRACE_PERIOD,
    CONF_HISTORY_DAYS,
    CONF_MANUAL_NODES,
    CONF_OVERRIDES,
    CONF_PLACEMENTS,
    CONF_PLATFORM,
    CONF_POLL_INTERVAL,
    DEFAULT_GRACE_PERIOD,
    DEFAULT_HISTORY_DAYS,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    PLATFORM_LOCAL,
    PLATFORM_MIKROTIK,
    SERVICE_REFRESH,
)
from .coordinator import TopographCoordinator
from .discovery import create_driver
from .discovery.local import LocalDiscovery
from .frontend import async_register_card
from .history import PortHistory
from .oui import _oui_table, async_load_vendors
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
    await hass.async_add_executor_job(_oui_table)
    await async_load_vendors()
    hass.data[_YAML_KEY] = {
        CONF_OVERRIDES: domain_conf.get(CONF_OVERRIDES, []),
        CONF_MANUAL_NODES: domain_conf.get(CONF_MANUAL_NODES, []),
    }
    return True


def _history_store(hass: HomeAssistant, entry: ConfigEntry) -> Store:
    return Store(hass, 1, f"{DOMAIN}.ports.{entry.entry_id}", private=True, atomic_writes=True)


def _docker_store(hass: HomeAssistant, entry: ConfigEntry) -> Store:
    return Store(hass, 1, f"{DOMAIN}.docker.{entry.entry_id}", private=True, atomic_writes=True)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete saved addresses when the local map is removed."""
    if entry.data[CONF_PLATFORM] == PLATFORM_LOCAL:
        await _history_store(hass, entry).async_remove()
        await _docker_store(hass, entry).async_remove()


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
    coordinator.map_node_id = entry.data.get("map_node_id")
    if platform == PLATFORM_LOCAL:
        await coordinator.docker.async_load(_docker_store(hass, entry))
        days = options.get(CONF_HISTORY_DAYS, DEFAULT_HISTORY_DAYS)
        store = _history_store(hass, entry)
        if days:
            coordinator.history = PortHistory(store, days)
            await coordinator.history.async_load()
        else:
            await store.async_remove()
        local = LocalDiscovery(hass, coordinator.async_request_refresh)
        coordinator.local = local
        entry.async_on_unload(local.close)
        await local.async_start()
    if platform != PLATFORM_MIKROTIK:
        await coordinator.async_config_entry_first_refresh()

    domain_data = hass.data.setdefault(DOMAIN, {})
    domain_data[entry.entry_id] = coordinator
    _async_register_services_once(hass)
    async_register_websocket(hass)
    await async_register_card(hass)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if coordinator.local:
        _listen_for_devices(hass, entry, coordinator)
    else:
        async def _publish_initial_data() -> None:
            # A slow login must not hold up startup or other sources.
            if platform == PLATFORM_MIKROTIK:
                await coordinator.async_refresh()
            for other in list(domain_data.values()):
                if other.local:
                    await other.async_request_refresh()

        entry.async_create_background_task(
            hass, _publish_initial_data(), "Topograph initial map refresh"
        )

    # Replacing the coordinator on a drop would strand open subscriptions
    # and clear the LAN observations. Only other options require a reload.
    initial_options = {k: v for k, v in options.items() if k != CONF_PLACEMENTS}

    async def _options_changed(hass: HomeAssistant, updated: ConfigEntry) -> None:
        other = {k: v for k, v in updated.options.items() if k != CONF_PLACEMENTS}
        if other != initial_options:
            await hass.config_entries.async_reload(updated.entry_id)
            return
        coordinator.placements = updated.options.get(CONF_PLACEMENTS, {})
        await coordinator.async_refresh()

    entry.async_on_unload(entry.add_update_listener(_options_changed))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        removed = hass.data[DOMAIN].pop(entry.entry_id, None)
        if removed and removed.history:
            await removed.history.async_flush()
        for coordinator in list(hass.data[DOMAIN].values()):
            if coordinator.local:
                await coordinator.async_refresh()
    return unloaded


@callback
def _async_register_services_once(hass: HomeAssistant) -> None:
    """Register ``topograph.refresh`` the first time any entry loads."""
    if hass.services.has_service(DOMAIN, SERVICE_REFRESH):
        return

    async def _handle_refresh(_call: ServiceCall) -> None:
        """Trigger an immediate poll on every loaded coordinator."""
        sources = list(hass.data.get(DOMAIN, {}).values())
        await asyncio.gather(
            *(source.async_request_refresh() for source in sources if not source.local)
        )
        for source in sources:
            if source.local:
                await source.async_request_refresh()

    hass.services.async_register(DOMAIN, SERVICE_REFRESH, _handle_refresh)


@callback
def _listen_for_devices(hass, entry, coordinator):
    """Offer access under Discovered once per host, without contacting it."""
    offered: set[str] = set()

    @callback
    def _offer():
        if not coordinator.data:
            return
        known = {e.data.get("host") for e in hass.config_entries.async_entries(DOMAIN)}
        for node in coordinator.data["index"].values():
            if not node.access_driver or node.ip in known or node.ip in offered:
                continue
            # Bound automatic prompts even on a noisy segment. All candidates
            # remain selectable from Add entry.
            if len(offered) >= 16:
                break
            offered.add(node.ip)
            hass.async_create_task(
                hass.config_entries.flow.async_init(
                    DOMAIN, context={"source": SOURCE_DISCOVERY}, data={"host": node.ip}
                )
            )

    entry.async_on_unload(coordinator.async_add_listener(_offer))
    _offer()
