"""Core data structures for Topograph.

This module holds two groups of types:

* the **driver contract** (`HostEntry`, `LeaseEntry`, `WifiEntry`,
  `NeighborEntry`, `DriverResult`) exactly as documented in
  ``docs/supported-devices.md`` — the normalised tables every driver returns;
* the **topology node** (`Node`) the builder produces, matching the field list
  in ``docs/data-model.md``.

Keeping both here means drivers and the builder share one import and never
drift from the documented shapes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

LinkType = Literal["eth", "fiber", "wifi", "virt", "unknown"]
CableMedium = Literal["copper", "fiber", "dac", "unknown"]
Status = Literal["up", "down", "warn"]
Discovery = Literal["resolved", "inferred", "manual", "stale"]


# --------------------------------------------------------------------------- #
# Driver contract (normalised tables)                                         #
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class HostEntry:
    """One MAC seen on one switch port (bridge host / FDB)."""

    mac: str
    port: str
    speed: str | None = None


@dataclass(slots=True)
class LeaseEntry:
    """A DHCP lease: MAC -> IP + hostname."""

    mac: str
    ip: str
    hostname: str | None = None
    via: str = "Lease"


@dataclass(slots=True)
class WifiEntry:
    """A wireless client registered to an AP."""

    mac: str
    ap_id: str
    band: str | None = None
    signal: int | None = None
    ap_identity: str | None = None
    managed: bool = False


@dataclass(slots=True)
class NeighborEntry:
    """An LLDP/CDP neighbour (used to resolve switch<->switch uplinks)."""

    local_port: str
    remote_id: str
    remote_port: str | None = None
    shared_segment: bool = False


@dataclass(slots=True)
class VirtEntry:
    """A virtual machine / container hosted by a physical device."""

    name: str
    host_id: str  # stable id (or name) of the hosting node
    mac: str | None = None
    ip: str | None = None


@dataclass(slots=True)
class DriverResult:
    """Everything one source returns for a single poll.

    ``device_*`` describe the polled device itself so the builder can place it
    in the tree without a second round-trip. They extend the minimal contract
    in the docs; drivers may leave them ``None``.
    """

    device_id: str
    device_name: str | None = None
    device_model: str | None = None
    device_ip: str | None = None
    device_mac: str | None = None
    hosts: list[HostEntry] = field(default_factory=list)
    leases: list[LeaseEntry] = field(default_factory=list)
    wifi: list[WifiEntry] = field(default_factory=list)
    neighbors: list[NeighborEntry] = field(default_factory=list)
    neighbor_hints: list[Observation] = field(default_factory=list)
    virtual: list[VirtEntry] = field(default_factory=list)
    reachable: bool = True
    # False for a source that only contributes virtual children (a hypervisor):
    # the builder then skips creating a device node for it.
    provides_topology: bool = True
    port_count: int | None = None
    # Identity is known while the first background poll is still in flight.
    pending: bool = False
    sampled_at: int | None = None
    # Current, locally owned interface addresses, never learned client MACs.
    interface_macs: set[str] = field(default_factory=set)
    port_media: dict[str, CableMedium] = field(default_factory=dict)
    # Keyed by the same local interface names used in FDB and neighbour rows.
    ports: dict[str, dict] = field(default_factory=dict)
    # Next-hop identity is used only for joining switch tables, never published.
    gateway_macs: dict[str, str] = field(default_factory=dict)

    def port(self, name: str, **facts: Any) -> None:
        # ``poe`` is omitted when unknown, so a missing reading never means off.
        if name and len(name) <= 255:
            self.ports.setdefault(name, {}).update({k:v for k,v in facts.items() if v is not None})


# --------------------------------------------------------------------------- #
# Topology tree                                                               #
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class Observation:
    """A LAN sighting, without any assertion about the physical link."""

    ip: str
    via: str
    mac: str | None = None
    name: str | None = None
    vendor: str | None = None
    model: str | None = None
    role: str | None = None


@dataclass(slots=True)
class Node:
    """A single node in the topology tree (see docs/data-model.md)."""

    id: str
    name: str | None = None
    ip: str | None = None
    mac: str | None = None
    vendor: str | None = None
    model: str | None = None
    parent: str | None = None
    port: str | None = None
    peer_port: str | None = None
    speed: str | None = None
    link_type: LinkType | None = None
    medium: CableMedium | None = None
    medium_override: CableMedium | None = None
    ports: dict[str, dict] = field(default_factory=dict)
    band: str | None = None
    poe: bool | None = None
    status: Status | None = None
    discovery: Discovery | None = None
    last_seen: int | None = None
    last_ip: str | None = None
    last_ip_seen: int | None = None
    ip_observed_at: int | None = None  # Internal timestamp for a passive sender sample.
    role: str | None = None
    observed_via: list[str] = field(default_factory=list)
    # Physical placement — no wire signal, supplied by overrides (M4). Carried
    # on every node so the rack layout can read them once populated.
    rack_unit: int | None = None
    size_u: int | None = None
    face_color: str | None = None
    port_count: int | None = None
    manual_link: bool = False
    rack_hidden: bool = False
    is_vm: bool | None = None
    access_driver: str | None = None
    pending: bool = False
    image: str | None = None
    icon: str | None = None
    device_type: str | None = None
    vm_host: bool | None = None
    docker_host: bool | None = None
    drive_bays: int | None = None
    drive_columns: int | None = None
    guest_position: str | None = None
    vm_display: str | None = None
    docker_display: str | None = None
    location: str | None = None
    name_from_vendor: bool = False
    product: str | None = None
    children: list[Node] = field(default_factory=list)
    # Internal evidence on the root only. Both cache layers use the same
    # exclusions as the builder. Do not publish these in the sensor attributes.
    source_macs: frozenset[str] = frozenset()
    uplinks: frozenset[tuple[str, str]] = frozenset()

    def excludes_client(
        self, mac: str | None, parent: str | None, port: str | None, link_type: str | None
    ) -> bool:
        """Reject cached infrastructure aliases and wired transit sightings."""
        return mac in self.source_macs or (
            link_type in ("eth", "fiber") and (parent, port) in self.uplinks
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialise to the JSON shape the sensor attribute and card expect.

        ``None`` fields and empty children are dropped to keep the attribute
        payload compact (it is stored in recorder history).
        """
        data: dict[str, Any] = {"id": self.id}
        for key in (
            "name",
            "ip",
            "mac",
            "vendor",
            "product",
            "model",
            "parent",
            "port",
            "peer_port",
            "speed",
            "link_type",
            "medium",
            "medium_override",
            "band",
            "poe",
            "status",
            "discovery",
            "last_seen",
            "last_ip",
            "last_ip_seen",
            "role",
            "rack_unit",
            "is_vm",
            "size_u",
            "face_color",
            "port_count",
            "access_driver",
            "image",
            "icon",
            "device_type",
            "vm_host",
            "docker_host",
            "drive_bays",
            "drive_columns",
            "guest_position",
            "vm_display",
            "docker_display",
            "location",
        ):
            value = getattr(self, key)
            if value is not None:
                data[key] = value
        if self.children:
            data["children"] = [child.to_dict() for child in self.children]
        if self.ports:
            data["ports"] = self.ports
        if self.pending:
            data["pending"] = True
        if self.name_from_vendor:
            data["name_from_vendor"] = True
        if self.rack_hidden:
            data["rack_hidden"] = True
        if self.manual_link:
            data["manual_link"] = True
        if self.observed_via:
            data["observed_via"] = self.observed_via
        return data

    def walk(self):
        """Yield this node and every descendant, depth-first."""
        yield self
        for child in self.children:
            yield from child.walk()
