"""Keep the most recent measured attachment per client on the local HA host."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from .const import WAN_ID
from .models import DriverResult, Node
from .oui import mac_to_id

if TYPE_CHECKING:
    from homeassistant.helpers.storage import Store


class PortHistory:
    """Remember measurements across restarts without extending their lifetime."""

    def __init__(self, store: Store, days: int) -> None:
        self.store = store
        self.retention = days * 86400
        self.records: dict[str, dict] = {}
        self.scheduled = False

    async def async_load(self) -> None:
        records = await self.store.async_load()
        if not isinstance(records, dict):
            return
        for mac, row in records.items():
            if (
                isinstance(row, dict)
                and isinstance(row.get("last_seen"), int)
                and isinstance(row.get("parent"), str)
                and isinstance(row.get("port"), str)
                and row.get("link_type") in ("eth", "fiber", "wifi")
                and mac_to_id(mac)
            ):
                self.records[mac] = row

    def _snapshot(self) -> dict:
        self.scheduled = False
        return self.records.copy()

    async def async_flush(self) -> None:
        if self.scheduled:
            await self.store.async_save(self._snapshot())

    def can_forget(self, node: Node) -> bool:
        """Only a missing client still backed by the displayed measurement."""
        if (
            node.discovery != "stale" or node.status not in (None, "warn")
            or not node.mac or node.id != mac_to_id(node.mac) or not node.last_seen
            or node.children or node.manual_link or node.pending
        ):
            return False
        row = self.records.get(node.mac)
        return bool(
            row and row["last_seen"] == node.last_seen
            and row["parent"] == node.parent and row["port"] == node.port
        )

    async def async_forget(self, mac: str) -> None:
        """Persist one removal immediately. No deny list or discovery filter."""
        row = self.records.pop(mac)
        try:
            await self.store.async_save(self._snapshot())
        except (Exception, asyncio.CancelledError):
            # A new measurement received during the write wins over the old row.
            self.records.setdefault(mac, row)
            self.scheduled = True
            self.store.async_delay_save(self._snapshot, 60)
            raise

    def apply(self, root: Node, results: list[DriverResult], placements: dict) -> None:
        """Prefer current observations. Restore only leaves with a known parent."""
        now = int(time.time())
        index = {n.id: n for n in root.walk()}
        by_mac = {n.mac: n for n in index.values() if n.mac}
        by_ip = {n.ip: n.mac for n in index.values() if n.ip}
        changed = False
        for source in results:
            stamp = source.sampled_at
            if not source.reachable or not stamp or not 0 <= now - stamp <= self.retention:
                continue
            # A forwarding entry is valid only at the selected switch and port.
            # A controller may report a radio on a different managed AP.
            for host in source.hosts:
                node = by_mac.get(host.mac)
                if (node and node.parent == source.device_id and node.port == host.port
                        and node.link_type in ("eth", "fiber")):
                    changed |= self._remember(node, stamp)
            for client in source.wifi:
                node = by_mac.get(client.mac)
                if node and node.port == client.ap_id and node.link_type == "wifi":
                    changed |= self._remember(node, stamp)

        for mac, row in list(self.records.items()):
            if not 0 <= now - row["last_seen"] <= self.retention:
                del self.records[mac]
                changed = True
                continue
            if root.excludes_client(mac, row["parent"], row["port"], row.get("link_type")):
                continue
            ip = row.get("ip")
            ip_seen = row.get("ip_seen", row["last_seen"])
            if ip and (
                not isinstance(ip, str) or not isinstance(ip_seen, int)
                or not 0 <= now - ip_seen <= self.retention
                or (ip in by_ip and by_ip[ip] != mac)
            ):
                # A fresh port reading must not prolong an old address.
                self.records[mac] = row = {**row, "ip": None, "ip_seen": None}
                ip = None
                changed = True
            node = by_mac.get(mac)
            if (node and node.port and not node.ip and ip and not node.manual_link
                    and node.discovery in ("resolved", "stale")):
                node.last_ip, node.last_ip_seen = ip, ip_seen
            parent = index.get(row["parent"])
            key = mac_to_id(mac)
            if not parent or parent is root or not key or placements.get(key, {}).get("link"):
                continue
            if node:
                if node is parent or node.id != key or node.manual_link or node.children or node.pending:
                    continue
                if node.discovery == "stale" and node.port:
                    if node.parent == parent.id and node.port == row["port"]:
                        node.last_seen = row["last_seen"]
                    continue
                if node.status is not None or node.parent != WAN_ID or node.link_type != "unknown":
                    continue
                root.children.remove(node)
            else:
                if key in index:
                    continue
                node = Node(id=key, mac=mac)
                saved = placements.get(key, {})
                for field in (
                    "name", "icon", "device_type", "rack_unit", "rack_hidden", "size_u", "is_vm",
                    "port_count", "face_color", "drive_bays", "location", "vm_host", "docker_host",
                    "vm_display", "docker_display",
                    "drive_columns", "guest_position", "medium_override",
                ):
                    if field in saved:
                        setattr(node, field, saved[field])
            if node.name in (None, node.ip, node.mac, node.vendor):
                name = row.get("name")
                if name and name != row.get("ip"):
                    node.name = name
                    node.name_from_vendor = bool(row.get("name_from_vendor"))
                node.name = node.name or node.ip or mac
            node.vendor = node.vendor or row.get("vendor")
            node.product = node.product or row.get("product")
            node.role = node.role or row.get("role")
            node.parent, node.port = parent.id, row["port"]
            node.link_type, node.band = row["link_type"], row.get("band")
            node.last_seen = row["last_seen"]
            if ip and not node.ip:
                node.last_ip, node.last_ip_seen = ip, ip_seen
            # A missing table row is not proof of a powered-off device.
            node.discovery, node.status = "stale", None
            parent.children.append(node)

        if changed and not self.scheduled:
            self.scheduled = True
            self.store.async_delay_save(self._snapshot, 60)

    def _remember(self, node: Node, stamp: int) -> bool:
        if (
            not node.mac or not node.port or not node.parent or node.parent == WAN_ID
            or node.id != mac_to_id(node.mac) or node.manual_link or node.children
            or node.discovery != "resolved" or node.status != "up"
            or node.role in ("Router", "Switch", "Access point")
        ):
            return False
        previous = self.records.get(node.mac)
        if previous and previous["last_seen"] > stamp:
            return False
        ip = node.ip
        ip_seen = (node.ip_observed_at or stamp) if ip else None
        if not ip and previous and previous.get("ip"):
            ip = previous["ip"]
            ip_seen = previous.get("ip_seen", previous["last_seen"])
        current = {
            "last_seen": stamp, "parent": node.parent, "port": node.port,
            "link_type": node.link_type, "band": node.band, "name": node.name,
            "ip": ip, "ip_seen": ip_seen, "vendor": node.vendor, "role": node.role,
        }
        if node.product:
            current["product"] = node.product
            current["name_from_vendor"] = node.name_from_vendor
        if current == previous:
            return False
        self.records[node.mac] = current
        return True
