"""Topology sensor.

Publishes one ``sensor.topograph_*`` per config entry. The state is the device
count (a compact value safe for recorder history); the full tree and the
per-cycle summary ride along as attributes so automations and templates can
react to topology changes.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_REGISTER_ENTITIES,
    DEFAULT_REGISTER_ENTITIES,
    DOMAIN,
    WAN_ID,
)
from .coordinator import TopographCoordinator
from .models import Node


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the topology sensor and (optionally) per-node link-speed sensors."""
    coordinator: TopographCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([TopographTopologySensor(coordinator, entry)])

    if not entry.options.get(CONF_REGISTER_ENTITIES, DEFAULT_REGISTER_ENTITIES):
        return

    known_speed: set[str] = set()

    @callback
    def _sync() -> None:
        data = coordinator.data
        if not data:
            return
        new: list[TopographLinkSpeed] = []
        for node_id, node in data["index"].items():
            # A speed sensor only where the source reports a negotiated speed.
            if node_id != WAN_ID and node.speed and node_id not in known_speed:
                known_speed.add(node_id)
                new.append(TopographLinkSpeed(coordinator, entry, node_id))
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


def _without_watts(node: dict[str, Any]) -> dict[str, Any]:
    """Keep a live reading out of recorder history. The card gets it by WebSocket."""
    copy = dict(node)
    if "ports" in node:
        copy["ports"] = {
            port: {k: v for k, v in facts.items() if k != "poe_watts"}
            for port, facts in node["ports"].items()
        }
    if "children" in node:
        copy["children"] = [_without_watts(child) for child in node["children"]]
    return copy


class TopographTopologySensor(CoordinatorEntity[TopographCoordinator], SensorEntity):
    """Exposes the discovered topology tree."""

    _attr_has_entity_name = True
    _attr_name = "Topology"
    _attr_icon = "mdi:lan"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "devices"

    def __init__(
        self, coordinator: TopographCoordinator, entry: ConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_topology"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Topograph",
        )

    @property
    def native_value(self) -> int | None:
        """Number of discovered devices (excludes the WAN root)."""
        if not self.coordinator.data:
            return None
        return self.coordinator.data["summary"]["device_count"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The full tree, summary, and latest diff."""
        data = self.coordinator.data
        if not data:
            return {}
        return {
            "tree": _without_watts(data["tree"]),
            "summary": data["summary"],
            "changes": data["changes"],
        }


class TopographLinkSpeed(CoordinatorEntity[TopographCoordinator], SensorEntity):
    """Negotiated link speed of a single node's connection (e.g. ``1G``)."""

    _attr_has_entity_name = True
    _attr_name = "Link speed"
    _attr_icon = "mdi:speedometer"

    def __init__(
        self, coordinator: TopographCoordinator, entry: ConfigEntry, node_id: str
    ) -> None:
        super().__init__(coordinator)
        self._node_id = node_id
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{node_id}_speed"

    @property
    def _node(self) -> Node | None:
        data = self.coordinator.data
        return data["index"].get(self._node_id) if data else None

    @property
    def available(self) -> bool:
        node = self._node
        return super().available and node is not None and node.speed is not None

    @property
    def native_value(self) -> str | None:
        node = self._node
        return node.speed if node else None

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._entry.entry_id}:{self._node_id}")}
        )
