"""DataUpdateCoordinator: poll sources, build the tree, diff, keep stable ids.

Every cycle the coordinator fetches all drivers in parallel, builds a fresh
topology, then overlays *stale* nodes — devices seen recently but missing this
cycle — so a transient scrape failure greys a device for ``grace_period``
instead of making it vanish and reappear (the stability contract in
``docs/data-model.md``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from datetime import timedelta
from typing import Any, TypedDict

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .access import suggested_driver
from .builder import build_topology
from .const import DOMAIN, EVENT_TOPOLOGY_CHANGED, WAN_ID
from .discovery.base import TopographDriver
from .discovery.docker import DockerInventory
from .discovery.local import LocalDiscovery
from .history import PortHistory
from .models import DriverResult, Node

_LOGGER = logging.getLogger(__name__)


class TopographData(TypedDict):
    """Payload published each cycle (consumed by the sensor, entities, WS)."""

    root: Node
    tree: dict[str, Any]
    summary: dict[str, Any]
    changes: dict[str, list[str]]
    index: dict[str, Node]  # id -> node, for entity lookups


class TopographCoordinator(DataUpdateCoordinator[TopographData]):
    """Polls discovery drivers and publishes the topology tree."""

    def __init__(
        self,
        hass: HomeAssistant,
        drivers: list[TopographDriver],
        *,
        poll_interval: int,
        grace_period: int,
        overrides: list[dict] | None = None,
        manual_nodes: list[dict] | None = None,
        placements: dict[str, dict] | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=poll_interval),
        )
        self._drivers = drivers
        self.docker = DockerInventory()
        self.local: LocalDiscovery | None = None
        self.history: PortHistory | None = None
        self._forget_lock = asyncio.Lock()
        self.results: list[DriverResult] = [
            driver.startup_result for driver in drivers if driver.startup_result is not None
        ]
        self.map_node_id: str | None = None
        self._grace_period = grace_period
        self.overrides = overrides or []
        self.manual_nodes = manual_nodes or []
        self.placements = placements or {}
        # id -> last monotonic time the node was present in the tree.
        self._last_seen: dict[str, float] = {}
        # id -> detached copy (no children) of the last node seen, for revival.
        self._cache: dict[str, Node] = {}

    async def _async_update_data(self) -> TopographData:
        """Fetch every source, build the tree, and overlay stale nodes."""
        fetched = await asyncio.gather(
            *(self._safe_fetch(driver) for driver in self._drivers)
        )
        results = [r for group in fetched for r in group]

        self.results = results
        observations = None
        if self.local:
            observations = await self.local.async_collect()
            # Share the latest managed results without polling the same device twice.
            results = [
                replace(result, device_id=other.map_node_id)
                if other.map_node_id and len(other.results) == 1 else result
                for other in self.hass.data.get(DOMAIN, {}).values()
                if not other.local
                for result in other.results
            ]
        root = build_topology(
            results,
            observations=observations,
            overrides=self.overrides,
            manual_nodes=self.manual_nodes,
            placements=self.placements,
        )
        if self.local:
            self.local.fill_missing_ips(root)
        changes = self._apply_stale(root)
        if self.history:
            self.history.apply(root, results, self.placements)
        index = {node.id: node for node in root.walk()}
        if self.local:
            await self.docker.async_apply(index, self.placements)
            managed = {r.device_ip for r in results}
            for node in root.walk():
                node.access_driver = suggested_driver(node) if node.ip not in managed else None
        if any(changes.values()):
            self.hass.bus.async_fire(EVENT_TOPOLOGY_CHANGED, changes)
        summary = self._summarise(root, results)
        if self.local:
            summary["arp_listener"] = self.local.arp_status
        return TopographData(
            root=root,
            tree=root.to_dict(),
            summary=summary,
            changes=changes,
            index=index,
        )

    async def async_forget_device(self, node_id: str, last_seen: int) -> bool:
        """Forget the selected historical sighting, leaving manual edits intact."""
        async with self._forget_lock:
            node = self.data["index"].get(node_id) if self.data else None
            if (
                not self.local or not self.history or not node or not node.mac
                or node.last_seen != last_seen or not self.history.can_forget(node)
                or self.placements.get(node_id, {}).get("link")
            ):
                return False
            # Clear the grace window before yielding so a concurrent poll cannot
            # restore the old link. A genuinely new sample can be used immediately.
            self._cache.pop(node_id, None)
            self._last_seen.pop(node_id, None)
            await self.history.async_forget(node.mac)
            await self.async_refresh()
            return True

    async def _safe_fetch(self, driver: TopographDriver) -> list[DriverResult]:
        """Run one driver, normalising to a list and never raising.

        A driver may return one :class:`DriverResult` or several (a controller
        managing many switches/APs). A crash degrades to one empty result.
        """
        try:
            result = await driver.async_fetch()
        except Exception:  # A bad driver must not kill the poll.
            _LOGGER.exception("Driver %s crashed during fetch", driver.platform)
            if driver.startup_result is not None:
                return [replace(driver.startup_result, pending=False)]
            return [DriverResult(device_id=f"{driver.platform}_error", reachable=False)]
        rows = result if isinstance(result, list) else [result]
        # The local map can re-use this sample across multiple redraws.
        sampled_at = int(time.time())
        for row in rows:
            row.sampled_at = sampled_at
        return rows

    def _apply_stale(self, root: Node) -> dict[str, list[str]]:
        """Revive recently-missing nodes as stale; expire old ones.

        Returns the per-cycle diff (added / removed / stale node ids).
        """
        now = time.monotonic()
        present = {node.id: node for node in root.walk()}

        previously = set(self._last_seen)
        added = sorted(present.keys() - previously - {WAN_ID})
        missing = previously - present.keys()
        ips = {n.ip for n in present.values() if n.ip}
        macs = {n.mac for n in present.values() if n.mac}

        # Candidates to revive: missing but still inside the grace window.
        revived: list[str] = []
        expired: list[str] = []
        pending: list[Node] = []
        for node_id in missing:
            # A hardware address can supersede an IP-only discovery ID.
            cached = self._cache.get(node_id)
            if cached and (cached.ip in ips or cached.mac in macs):
                expired.append(node_id)
                continue
            if (
                cached and not cached.manual_link and cached.discovery != "manual"
                and cached.role not in ("Router", "Switch", "Access point")
                and root.excludes_client(cached.mac, cached.parent, cached.port, cached.link_type)
            ):
                expired.append(node_id)
                continue
            if now - self._last_seen[node_id] <= self._grace_period:
                if cached := self._cache.get(node_id):
                    pending.append(cached)
            else:
                expired.append(node_id)

        # Re-attach pending stale nodes to a parent that exists in the tree.
        # Loop to a fixed point so a revived switch can carry its revived leaves.
        index = dict(present)
        progress = True
        while pending and progress:
            progress = False
            for node in list(pending):
                parent = index.get(node.parent) if node.parent else None
                if parent is None:
                    continue
                stale = replace(node, children=[], ports={}, discovery="stale", status="warn")
                parent.children.append(stale)
                index[stale.id] = stale
                revived.append(stale.id)
                pending.remove(node)
                progress = True

        # Anything still pending couldn't be placed (parent gone) -> expire it.
        expired.extend(node.id for node in pending)

        # A router may retain an address after the bridge or radio stops
        # reporting the client. Keep the last measured link for the original
        # grace window only. A cached address must never restart that clock.
        for hint in list(root.children):
            if (
                hint.link_type != "unknown"
                or hint.status is not None
                or not hint.mac
                or hint.manual_link
                or hint.children
            ):
                continue
            last = self._cache.get(hint.id)
            if (
                not last
                or last.mac != hint.mac
                or last.manual_link
                or not last.port
                or last.link_type not in ("eth", "fiber", "wifi")
                or last.status != "up"
                or last.parent in (None, WAN_ID)
                or last.parent not in index
                or root.excludes_client(last.mac, last.parent, last.port, last.link_type)
                or now - self._last_seen[hint.id] > self._grace_period
            ):
                continue
            root.children.remove(hint)
            hint.parent, hint.port = last.parent, last.port
            hint.peer_port, hint.link_type, hint.band = last.peer_port, last.link_type, last.band
            hint.discovery, hint.status = "stale", "warn"
            index[last.parent].children.append(hint)
            revived.append(hint.id)

        # Update bookkeeping for the next cycle.
        for node_id in expired:
            self._last_seen.pop(node_id, None)
            self._cache.pop(node_id, None)
        for node in index.values():
            if node.id == WAN_ID or node.discovery == "stale":
                continue
            self._last_seen[node.id] = now
            self._cache[node.id] = replace(node, children=[])

        return {"added": added, "removed": sorted(expired), "stale": sorted(revived)}

    @staticmethod
    def _summarise(root: Node, results: list[DriverResult]) -> dict[str, Any]:
        """Compact summary used as the sensor state and for quick glances."""
        nodes = [node for node in root.walk() if node.id != WAN_ID]
        return {
            "device_count": len(nodes),
            "inferred": sum(1 for n in nodes if n.discovery == "inferred"),
            "online": sum(1 for n in nodes if n.status == "up"),
            "stale": sum(1 for n in nodes if n.discovery == "stale"),
            "sources": len(results),
            "sources_reachable": sum(1 for r in results if r.reachable),
        }
