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

from .const import CONF_PLACEMENTS, DOMAIN, WAN_ID, WS_SET_PLACEMENT, WS_SUBSCRIBE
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
        vol.Optional("rack_unit"): vol.Any(
            None, vol.All(int, vol.Range(min=1, max=60))
        ),
        vol.Optional("size_u"): vol.Any(None, vol.All(int, vol.Range(min=1, max=60))),
        vol.Optional("rack_hidden"): vol.Any(None, bool),
        vol.Optional("is_vm"): vol.Any(None, bool),
        vol.Optional("port_count"): vol.Any(
            None, vol.All(int, vol.Range(min=1, max=96))
        ),
        vol.Optional("name"): vol.Any(None, vol.All(str, vol.Length(min=1, max=96))),
        vol.Optional("link"): vol.Any(
            None,
            {
                vol.Required("parent"): str,
                vol.Required("type"): vol.In(["eth", "fiber", "wifi", "virt"]),
                vol.Optional("port"): vol.All(str, vol.Length(min=1, max=40)),
                vol.Optional("peer_port"): vol.All(str, vol.Length(min=1, max=40)),
            },
        ),
        vol.Optional("image"): vol.Any(None, str),
    }
)
@websocket_api.require_admin
@callback
def _handle_set_placement(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Merge only the changed fields. A null field removes its override."""
    entry = _resolve_entry(hass, msg.get("entry_id"))
    coordinator = _resolve_coordinator(hass, msg.get("entry_id"))
    node_id = msg["node_id"]
    index = coordinator.data["index"] if coordinator and coordinator.data else {}
    if not entry or node_id not in index or node_id == WAN_ID:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Device unavailable"
        )
        return
    placements = dict(entry.options.get(CONF_PLACEMENTS, {}))
    try:
        placements = _update_placements(placements, index, msg)
    except ValueError as exc:
        connection.send_error(msg["id"], "invalid_placement", str(exc))
        return
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_PLACEMENTS: placements}
    )
    connection.send_result(msg["id"], {"placements": placements})


def _update_placements(placements, index, msg):
    """Validate against saved positions even when a refresh is still pending."""
    node_id = msg["node_id"]
    current = dict(placements.get(node_id, {}))
    fields = {
        "rack_hidden",
        "is_vm",
        "rack_unit",
        "size_u",
        "port_count",
        "image",
        "name",
        "link",
    }
    if not fields.intersection(msg):  # Legacy cards sent an empty patch to unplace.
        current.pop("rack_unit", None)
    for key in fields.intersection(msg):
        if msg[key] is None:
            current.pop(key, None)
        else:
            current[key] = msg[key]

    if link := msg.get("link"):
        parent = link["parent"]
        if parent not in index or parent == WAN_ID:
            raise ValueError("Endpoint unavailable")
        if parent in {child.id for child in index[node_id].walk()}:
            raise ValueError("A device cannot connect to itself or its descendants")
        if link["type"] in ("eth", "fiber") and not link.get("port"):
            raise ValueError("Choose the port on the upstream device")

    start = current.get("rack_unit")
    if start and ("rack_unit" in msg or "size_u" in msg):
        end = start + (current.get("size_u") or index[node_id].size_u or 1)
        if end > 61:
            raise ValueError("The device extends beyond U60")
        for other in (set(index) | set(placements)) - {node_id, WAN_ID}:
            saved = placements.get(other, {})
            unit = saved.get("rack_unit", getattr(index.get(other), "rack_unit", None))
            height = (
                saved.get("size_u") or getattr(index.get(other), "size_u", None) or 1
            )
            if unit and start < unit + height and unit < end:
                raise ValueError(f"U{max(start, unit)} is occupied")

    if current:
        placements[node_id] = current
    else:
        placements.pop(node_id, None)
    return placements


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
