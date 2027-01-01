"""WebSocket command ``topograph/subscribe``.

The card subscribes to receive the topology once immediately and again on every
poll, without inflating recorder history the way a state attribute would. The
command is registered once, the first time any entry loads.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv

from .const import (
    CONF_PLACEMENTS,
    DOMAIN,
    WAN_ID,
    WS_FORGET_DEVICE,
    WS_SET_PLACEMENT,
    WS_SUBSCRIBE,
)
from .coordinator import TopographCoordinator
from .placements import bay_links, entity_links, rack_reservations, update_placements

_REGISTERED_KEY = f"{DOMAIN}_ws_registered"
_GUEST_DISPLAY = vol.Any(None, vol.In(("count", "names", "details", "icons", "hidden")))
_DISPLAY_KEY = vol.Any(None, vol.All(str, vol.Match(r"^[a-z][a-z0-9-]{0,39}\Z")))
_RESERVATION = {
    vol.Required("unit"): int,
    vol.Required("height"): int,
    vol.Required("present"): bool,
}


@callback
def async_register_websocket(hass: HomeAssistant) -> None:
    """Register the WebSocket commands once per HA run."""
    if hass.data.get(_REGISTERED_KEY):
        return
    hass.data[_REGISTERED_KEY] = True
    websocket_api.async_register_command(hass, _handle_subscribe)
    websocket_api.async_register_command(hass, _handle_set_placement)
    websocket_api.async_register_command(hass, _handle_forget_device)
    websocket_api.async_register_command(hass, _handle_docker_ssh)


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
        payload = _payload(coordinator)
        if coordinator.data:
            def can_read(eid: str) -> bool:
                return connection.user.permissions.check_entity(eid, POLICY_READ)

            index = coordinator.data["index"]
            payload["entity_links"] = entity_links(coordinator.placements, index, can_read)
            payload["bay_links"] = bay_links(coordinator.placements, index, can_read)
            payload["guest_links"] = {
                key: {
                    guest: kind for guest, kind in links.items()
                    if connection.user.is_admin or guest in index
                }
                for key, saved in coordinator.placements.items()
                if (links := saved.get("guest_links"))
                and (connection.user.is_admin or key in index)
            }
        if connection.user.is_admin and coordinator.data:
            if coordinator.local and coordinator.history:
                payload["forgettable"] = {
                    node.id: node.last_seen for node in coordinator.data["index"].values()
                    if coordinator.history.can_forget(node)
                }
            payload["reservations"] = rack_reservations(
                coordinator.placements, coordinator.data["index"]
            )
        connection.send_message(
            websocket_api.event_message(msg["id"], payload)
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
        vol.Optional("release"): {str: _RESERVATION},
        vol.Optional("clear_reservation"): _RESERVATION,
        vol.Optional("rack_unit"): vol.Any(
            None, vol.All(int, vol.Range(min=1, max=60))
        ),
        vol.Optional("size_u"): vol.Any(None, vol.All(int, vol.Range(min=1, max=60))),
        vol.Optional("rack_hidden"): vol.Any(None, bool),
        vol.Optional("face_color"): vol.Any(None, vol.All(str, vol.Match(r"^#[0-9a-fA-F]{6}\Z"))),
        vol.Optional("is_vm"): vol.Any(None, bool),
        vol.Optional("icon"): _DISPLAY_KEY,
        vol.Optional("device_type"): _DISPLAY_KEY,
        vol.Optional("vm_host"): vol.Any(None, bool),
        vol.Optional("docker_host"): vol.Any(None, bool),
        vol.Optional("vm_display"): _GUEST_DISPLAY,
        vol.Optional("docker_display"): _GUEST_DISPLAY,
        vol.Optional("guest_links"): {str: vol.Any(None, vol.In(("vm", "docker")))},
        vol.Optional("drive_bays"): vol.Any(None, vol.All(int, vol.Range(min=0, max=16))),
        vol.Optional("drive_columns"): vol.Any(None, vol.All(int, vol.Range(min=1, max=16))),
        vol.Optional("guest_position"): vol.Any(None, vol.In(("left", "right", "above", "below"))),
        vol.Optional("medium_override"): vol.Any(None, vol.In(("copper", "fiber", "dac", "unknown"))),
        vol.Optional("wan_port"): {
            vol.Required("port"): vol.All(str, vol.Length(min=1, max=255)),
            vol.Required("mode"): vol.In(("auto", "lan", "wan")),
            vol.Optional("name"): vol.All(str, vol.Length(max=64)),
            vol.Optional("medium"): vol.Any(None, vol.In(("copper", "fiber", "dac", "unknown"))),
        },
        vol.Optional("cable"): {
            vol.Required("port"): vol.All(str, vol.Length(min=1, max=255)),
            vol.Required("peer"): str,
            vol.Required("peer_port"): vol.Any(None, str),
            vol.Required("medium"): vol.Any(None, vol.In(("copper", "fiber", "dac", "unknown"))),
        },
        vol.Optional("bay_links"): {
            vol.In(tuple(str(i) for i in range(1, 17))): vol.Any(None, cv.entity_id)
        },
        vol.Optional("location"): vol.Any(None, vol.All(str, vol.Length(min=1, max=48))),
        vol.Optional("linked_entity"): vol.Any(None, cv.entity_id),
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
    if (
        not entry or not coordinator or not coordinator.data or node_id == WAN_ID
        or (node_id not in index and "clear_reservation" not in msg)
    ):
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Device unavailable"
        )
        return
    requested = [msg.get("linked_entity"), *msg.get("bay_links", {}).values()]
    if any(
        not connection.user.permissions.check_entity(eid, POLICY_READ)
        or hass.states.get(eid) is None
        for eid in requested if eid
    ):
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Entity unavailable")
        return
    placements = dict(entry.options.get(CONF_PLACEMENTS, {}))
    try:
        placements = update_placements(placements, index, msg)
    except ValueError as exc:
        connection.send_error(msg["id"], "invalid_placement", str(exc))
        return
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_PLACEMENTS: placements}
    )
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_FORGET_DEVICE,
        vol.Optional("entry_id"): str,
        vol.Required("node_id"): str,
        vol.Required("last_seen"): vol.All(int, vol.Range(min=1)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _handle_forget_device(hass, connection, msg):
    """A stale dialog cannot remove a new observation of the same client."""
    coordinator = _resolve_coordinator(hass, msg.get("entry_id"))
    if not coordinator or not await coordinator.async_forget_device(msg["node_id"], msg["last_seen"]):
        connection.send_error(msg["id"], "device_changed", "Device is no longer eligible")
        return
    connection.send_result(msg["id"])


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


@websocket_api.websocket_command(
    {
        vol.Required("type"): "topograph/docker_ssh",
        vol.Optional("entry_id"): str,
        vol.Required("node_id"): str,
        vol.Required("action"): vol.In(["prepare", "enable", "forget"]),
        vol.Optional("username"): vol.All(str, vol.Length(max=64)),
        vol.Optional("port"): vol.All(int, vol.Range(min=1, max=65535)),
        vol.Optional("server_key"): vol.All(str, vol.Length(min=20, max=4096)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def _handle_docker_ssh(hass, connection, msg):
    """Only a selected Docker host can be paired. No client-supplied SSH command or IP."""
    coordinator = _resolve_coordinator(hass, msg.get("entry_id"))
    host = (coordinator.data["index"].get(msg["node_id"])
            if coordinator and coordinator.local and coordinator.data else None)
    if not host or not host.docker_host:
        connection.send_error(msg["id"], "not_found", "Select a Docker host first")
        return
    try:
        result = await coordinator.docker.async_configure(hass, host, msg["action"], msg)
    except Exception:  # noqa: BLE001 - Never expose SSH exception details to the client.
        connection.send_error(msg["id"], "docker_ssh_failed", "Check host key, login and Docker access")
        return
    connection.send_result(msg["id"], result)
    if msg["action"] != "prepare":
        await coordinator.async_request_refresh()
