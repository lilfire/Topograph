"""WebSocket command ``topograph/subscribe``.

The card subscribes to receive the topology once immediately and again on every
poll, without inflating recorder history the way a state attribute would. The
command is registered once, the first time any entry loads.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .const import CONF_PLACEMENTS, DOMAIN, WS_SET_PLACEMENT, WS_SUBSCRIBE
from .coordinator import TopographCoordinator

_REGISTERED_KEY = f"{DOMAIN}_ws_registered"


@callback
def async_register_websocket(hass: HomeAssistant) -> None:
    """Register the WebSocket commands once per HA run."""
    if hass.data.get(_REGISTERED_KEY):
        return
    hass.data[_REGISTERED_KEY] = True
    websocket_api.async_register_command(hass, _handle_subscribe)
    websocket_api.async_register_command(hass, _handle_set_placement)


def _payload(coordinator: TopographCoordinator) -> dict[str, Any]:
    """Shape one push message for the card."""
    data = coordinator.data
    if not data:
        return {"tree": None, "summary": {}, "changes": {}}
    return {
        "tree": data["tree"],
        "summary": data["summary"],
        "changes": data["changes"],
    }


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_SUBSCRIBE,
        vol.Optional("entry_id"): str,
    }
)
@callback
def _handle_subscribe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send the topology now and on every subsequent coordinator update."""
    coordinator = _resolve_coordinator(hass, msg.get("entry_id"))
    if coordinator is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "No Topograph source loaded"
        )
        return

    @callback
    def _forward() -> None:
        connection.send_message(
            websocket_api.event_message(msg["id"], _payload(coordinator))
        )

    connection.subscriptions[msg["id"]] = coordinator.async_add_listener(_forward)
    connection.send_result(msg["id"])
    _forward()  # initial snapshot


def _resolve_coordinator(
    hass: HomeAssistant, entry_id: str | None
) -> TopographCoordinator | None:
    """Pick the requested coordinator, or the first one loaded."""
    coordinators: dict[str, TopographCoordinator] = {
        key: value
        for key, value in hass.data.get(DOMAIN, {}).items()
        if isinstance(value, TopographCoordinator)
    }
    if entry_id:
        return coordinators.get(entry_id)
    return next((c for c in coordinators.values() if c.local), None) or next(
        iter(coordinators.values()), None
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_SET_PLACEMENT,
        vol.Optional("entry_id"): str,
        vol.Required("node_id"): str,
        vol.Optional("rack_unit"): vol.Any(None, int),
        vol.Optional("size_u"): vol.Any(None, int),
        vol.Optional("image"): vol.Any(None, str),
    }
)
@callback
def _handle_set_placement(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Persist a node's physical placement (written by the drag-to-place editor).

    Stored id-keyed in the entry's options; the options-update listener reloads
    the entry, so the next build picks the new placement up.
    """
    entry = _resolve_entry(hass, msg.get("entry_id"))
    if entry is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "No Topograph source loaded"
        )
        return

    placements = dict(entry.options.get(CONF_PLACEMENTS, {}))
    patch = {
        key: msg[key]
        for key in ("rack_unit", "size_u", "image")
        if key in msg and msg[key] is not None
    }
    if patch:
        placements[msg["node_id"]] = {**placements.get(msg["node_id"], {}), **patch}
    else:
        placements.pop(msg["node_id"], None)  # empty patch unplaces the node

    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_PLACEMENTS: placements}
    )
    connection.send_result(msg["id"], {"placements": placements})


def _resolve_entry(hass: HomeAssistant, entry_id: str | None) -> ConfigEntry | None:
    """Pick the requested config entry, or the first loaded Topograph entry."""
    if entry_id:
        entry = hass.config_entries.async_get_entry(entry_id)
        return entry if entry and entry.domain == DOMAIN else None
    selected = _resolve_coordinator(hass, None)
    return next(
        (
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if selected and hass.data[DOMAIN].get(entry.entry_id) is selected
        ),
        None,
    )
