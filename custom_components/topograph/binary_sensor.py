"""Per-device connectivity entities.

When ``register_entities`` is on (the default), every discovered node gets a
connectivity ``binary_sensor`` and an HA device, so ports/links/status can be
used in automations and the device registry. Entities are added as nodes are
discovered; nodes that later vanish turn unavailable rather than disappearing.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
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
    """Create connectivity entities and keep them in sync with discovery."""
    if not entry.options.get(CONF_REGISTER_ENTITIES, DEFAULT_REGISTER_ENTITIES):
        return

    coordinator: TopographCoordinator = hass.data[DOMAIN][entry.entry_id]
    known_conn: set[str] = set()
    known_poe: set[str] = set()

    @callback
    def _sync() -> None:
        data = coordinator.data
        if not data:
            return
        new: list[BinarySensorEntity] = []
        for node_id, node in data["index"].items():
            if node_id == WAN_ID:
                continue
            if node_id not in known_conn:
                known_conn.add(node_id)
                new.append(TopographConnectivity(coordinator, entry, node_id))
            # A PoE entity only where the source reports PoE on the port.
            if node.poe is not None and node_id not in known_poe:
                known_poe.add(node_id)
                new.append(TopographPoE(coordinator, entry, node_id))
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class TopographConnectivity(CoordinatorEntity[TopographCoordinator], BinarySensorEntity):
    """Connectivity of a single discovered node."""

    _attr_has_entity_name = True
    _attr_name = "Connectivity"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(
        self, coordinator: TopographCoordinator, entry: ConfigEntry, node_id: str
    ) -> None:
        super().__init__(coordinator)
        self._node_id = node_id
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{node_id}_connectivity"

    @property
    def _node(self) -> Node | None:
        data = self.coordinator.data
        return data["index"].get(self._node_id) if data else None

    @property
    def available(self) -> bool:
        return super().available and self._node is not None

    @property
    def is_on(self) -> bool | None:
        node = self._node
        if node is None or node.status not in ("up", "down"):
            return None
        return node.status == "up"

    @property
    def device_info(self) -> DeviceInfo:
        node = self._node
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._entry.entry_id}:{self._node_id}")},
            via_device=(DOMAIN, self._entry.entry_id),
            name=(node.name if node else None) or self._node_id,
            manufacturer=node.vendor if node else None,
            model=node.model if node else None,
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        node = self._node
        if not node:
            return {}
        attrs = {
            "ip": node.ip,
            "mac": node.mac,
            "port": node.port,
            "link_type": node.link_type,
            "discovery": node.discovery,
        }
        return {k: v for k, v in attrs.items() if v is not None}


class TopographPoE(CoordinatorEntity[TopographCoordinator], BinarySensorEntity):
    """Whether PoE is being delivered on a node's port."""

    _attr_has_entity_name = True
    _attr_name = "PoE"
    _attr_device_class = BinarySensorDeviceClass.POWER

    def __init__(
        self, coordinator: TopographCoordinator, entry: ConfigEntry, node_id: str
    ) -> None:
        super().__init__(coordinator)
        self._node_id = node_id
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{node_id}_poe"

    @property
    def _node(self) -> Node | None:
        data = self.coordinator.data
        return data["index"].get(self._node_id) if data else None

    @property
    def available(self) -> bool:
        node = self._node
        return super().available and node is not None and node.poe is not None

    @property
    def is_on(self) -> bool | None:
        node = self._node
        return bool(node.poe) if node and node.poe is not None else None

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._entry.entry_id}:{self._node_id}")}
        )
