"""Topology builder.

Joins the normalised tables from one or more :class:`DriverResult` objects into
a single tree ``WAN -> router/switch -> device -> wifi children`` (see
``docs/data-model.md`` and ``docs/discovery.md``). Drivers report tables only;
all tree logic lives here, so it stays vendor-neutral.

M1 scope: table joins, OUI enrichment, Wi-Fi client attachment, and
LLDP-neighbour uplink nesting between sources. YAML overrides and manual
nodes/links arrive in a later milestone.
"""

from __future__ import annotations

import hashlib
from collections import Counter

from .const import WAN_ID
from .models import DriverResult, Node, Observation
from .oui import lookup_vendor, mac_to_id


def build_topology(
    results: list[DriverResult],
    overrides: list[dict] | None = None,
    manual_nodes: list[dict] | None = None,
    placements: dict[str, dict] | None = None,
    observations: list[Observation] | None = None,
) -> Node:
    """Build the full topology tree from every source's tables.

    After discovery, the manual layer is applied in order (docs/configuration.md):
    ``manual_nodes`` are merged in, then match-based ``overrides`` (mac -> ip ->
    name -> port), then id-keyed ``placements`` written by the card editor.
    """
    root = Node(id=WAN_ID, name="Internett", discovery="resolved")
    if observations is not None:
        root.name = "Local network"

    # Merge DHCP leases across all sources: MAC -> (ip, hostname).
    leases: dict[str, tuple[str, str | None]] = {}
    for result in results:
        for lease in result.leases:
            leases.setdefault(lease.mac, (lease.ip, lease.hostname))

    # One node per source device, keyed by id and (lower-cased) name so
    # neighbour records can resolve either way.
    sources: dict[str, Node] = {}
    by_name: dict[str, str] = {}
    for result in results:
        if not result.provides_topology:
            continue
        node = Node(
            id=result.device_id,
            name=result.device_name or result.device_id,
            ip=result.device_ip,
            mac=result.device_mac,
            model=result.device_model,
            port_count=result.port_count,
            vendor=lookup_vendor(result.device_mac),
            status="up" if result.reachable else "down",
            discovery="resolved" if result.reachable else "stale",
        )
        sources[result.device_id] = node
        for alias in (node.name, node.ip, node.mac, node.id):
            if alias:
                key = alias.strip().lower()
                # Duplicate system names cannot identify a particular neighbor.
                if by_name.setdefault(key, result.device_id) != result.device_id:
                    by_name[key] = ""

    # Resolve source<->source uplinks from LLDP neighbours so switches nest
    # under the device that sees them. Records the uplink port on each side so
    # host entries on that port aren't mistaken for end devices.
    uplink_ports = _nest_sources(results, sources, by_name, root)

    # Filter out traffic learned via inter-switch links at either end.
    placed = {node.mac for node in sources.values() if node.mac}
    source_ips = {node.ip for node in sources.values() if node.ip}
    placed.update(item.mac for item in observations or () if item.ip in source_ips)
    placed.update(mac for mac, (ip, _) in leases.items() if ip in source_ips)
    wireless = {entry.mac for result in results for entry in result.wifi}

    # Prefer a dedicated access port to a port carrying many MACs, and
    # downstream switches to upstream sightings of the same client.
    port_load = Counter((r.device_id, h.port) for r in results for h in r.hosts)
    depth = {root.id: 0}
    for node in root.walk():
        if node.parent:
            depth[node.id] = depth[node.parent] + 1
    best = {}
    for result in results:
        for host in result.hosts:
            if host.port in uplink_ports.get(result.device_id, ()) or result.device_id not in sources:
                continue
            rank = (port_load[result.device_id, host.port], -depth[result.device_id], result.device_id, host.port)
            if host.mac not in best or rank < best[host.mac]:
                best[host.mac] = rank

    for result in results:
        source_node = sources.get(result.device_id)
        if source_node is None:
            continue
        ports_to_skip = uplink_ports.get(result.device_id, set())
        for host in result.hosts:
            if host.port in ports_to_skip or host.mac in placed or host.mac in wireless:
                continue
            if best[host.mac][2:] != (result.device_id, host.port):
                continue
            if host.mac in by_name:  # the far end is itself a source switch
                continue
            placed.add(host.mac)
            source_node.children.append(
                _device_node(
                    mac=host.mac,
                    leases=leases,
                    parent=source_node.id,
                    port=host.port,
                    speed=host.speed,
                    poe=host.poe,
                    link_type="eth",
                )
            )

    # Attach Wi-Fi clients under their AP (a host node on the AP's interface,
    # otherwise the source's own radio).
    for result in results:
        source_node = sources.get(result.device_id)
        if source_node is None:
            continue
        for entry in result.wifi:
            if entry.mac in placed or entry.mac in sources:
                continue
            placed.add(entry.mac)
            ap_node = _find_ap(source_node, entry.ap_id) or source_node
            ap_node.children.append(
                _device_node(
                    mac=entry.mac,
                    leases=leases,
                    parent=ap_node.id,
                    port=entry.ap_id,
                    link_type="wifi",
                    band=entry.band,
                )
            )

    # Attach virtual machines / containers under their host node (from a
    # hypervisor driver). The host is matched by node id, then by name.
    for result in results:
        for vm in result.virtual:
            host = _find(root, vm.host_id) or _find_by_name(root, vm.host_id)
            if host is None:
                continue
            host.children.append(
                Node(
                    id=_node_id(vm.mac, vm.ip) if (vm.mac or vm.ip) else f"vm_{vm.name}",
                    name=vm.name,
                    ip=vm.ip,
                    mac=vm.mac,
                    vendor=lookup_vendor(vm.mac),
                    parent=host.id,
                    link_type="virt",
                    status="up",
                    discovery="resolved",
                )
            )

    if observations is not None:
        lease_hints = [
            Observation(ip, "Lease", mac=mac, name=name)
            for mac, (ip, name) in leases.items()
            if ip
        ]
        neighbors = [hint for result in results for hint in result.neighbor_hints]
        _add_sightings(root, [*observations, *neighbors, *lease_hints])
    apply_overrides(root, overrides, manual_nodes, placements)
    return root


def _add_sightings(root: Node, observations: list[Observation]) -> None:
    """Prefer authenticated port data and coalesce announcements by MAC or IP."""
    by_mac = {n.mac: n for n in root.walk() if n.mac}
    by_ip = {n.ip: n for n in root.walk() if n.ip}
    # Resolve hardware IDs before processing less specific IP-only adverts.
    for item in sorted(observations, key=lambda o: o.mac is None):
        node = by_mac.get(item.mac) or by_ip.get(item.ip)
        if node is None:
            node = Node(
                id=_node_id(item.mac, item.ip), ip=item.ip, parent=root.id,
                discovery="inferred", link_type="unknown",
            )
            root.children.append(node)
        if item.mac and node.mac and item.mac != node.mac:
            continue
        node.ip = node.ip or item.ip
        node.mac = node.mac or item.mac
        if node.mac:
            by_mac[node.mac] = node
        by_ip[item.ip] = node
        if item.name and node.name in (None, node.mac, node.ip, node.vendor):
            node.name = item.name
        node.model = node.model or item.model
        node.vendor = node.vendor or item.vendor or lookup_vendor(node.mac)
        if not node.role or item.role == "Router":
            node.role = item.role
        if item.via not in node.observed_via:
            node.observed_via.append(item.via)
        # Cached neighbors and a configured route do not prove availability.
        if node.discovery == "inferred" and item.via not in ("ARP", "Route", "Lease", "Neighbor"):
            node.status = "up"
    for node in root.children:
        if node.discovery == "inferred":
            node.name = node.name or node.model or node.vendor or node.role or node.ip


def _find_by_name(root: Node, name: str) -> Node | None:
    return next((n for n in root.walk() if n.name == name), None)


# --------------------------------------------------------------------------- #
# Manual layer: manual nodes, match-based overrides, id-keyed placements       #
# --------------------------------------------------------------------------- #
# Fields an override/manual entry may set on a node (besides structural
# parent/port which are handled specially).
_SETTABLE = (
    "name",
    "ip",
    "model",
    "vendor",
    "link_type",
    "band",
    "peer_port",
    "rack_unit",
    "rack_hidden",
    "size_u",
    "port_count",
    "image",
    "icon",
    "status",
)


def apply_overrides(
    root: Node,
    overrides: list[dict] | None,
    manual_nodes: list[dict] | None,
    placements: dict[str, dict] | None,
) -> None:
    """Mutate ``root`` in place with the manual configuration layer."""
    for manual in manual_nodes or []:
        _merge_manual_node(root, manual)

    # Hub overrides restructure the tree first, so later field overrides can
    # still target the fanned-out devices.
    for override in overrides or []:
        if override.get("is_hub"):
            _apply_hub(root, override)

    for override in overrides or []:
        if override.get("is_hub"):
            continue
        match = override.get("match") or {}
        for node in list(root.walk()):
            if node.id == WAN_ID or not _matches(node, match):
                continue
            _apply_fields(node, override)
            if "parent" in override and override["parent"]:
                _reparent(root, node, override["parent"], override.get("port"))

    for node_id, placement in (placements or {}).items():
        node = _find(root, node_id)
        if node is None or node is root:
            continue
        _apply_fields(node, placement)
        # Preserve discovery if a manually assigned endpoint is absent.
        link = placement.get("link")
        if link and (parent := _find(root, link["parent"])) is not None:
            if parent is root or _is_descendant(node, parent):
                continue
            _reparent(root, node, parent.id, link.get("port"))
            node.port = link.get("port")
            node.peer_port = link.get("peer_port")
            node.link_type = link["type"]
            node.manual_link = True


def _matches(node: Node, match: dict) -> bool:
    """Match precedence mac -> ip -> name -> port (first present key wins)."""
    if not match:
        return False
    if "mac" in match:
        return _norm(node.mac) == _norm(match["mac"])
    if "ip" in match:
        return node.ip == match["ip"]
    if "name" in match:
        return node.name == match["name"]
    if "port" in match:
        return node.port == match["port"]
    return False


def _norm(mac: str | None) -> str | None:
    return mac.lower() if isinstance(mac, str) else mac


def _apply_fields(node: Node, data: dict) -> None:
    """Copy settable fields from a config dict onto a node."""
    for key in _SETTABLE:
        if key in data and data[key] is not None:
            setattr(node, key, data[key])
    # A manual edit marks the node so the card can flag it (unless discovery
    # already says 'manual' for a declared node).
    if node.discovery != "manual":
        node.discovery = "manual" if data.get("_manual") else node.discovery


def _merge_manual_node(root: Node, manual: dict) -> None:
    """Insert a declared node under its parent (or WAN if none/unknown)."""
    node_id = manual.get("id") or mac_to_id(manual.get("mac")) or None
    if not node_id:
        return
    existing = _find(root, node_id)
    parent_id = manual.get("parent") or WAN_ID
    parent = _find(root, parent_id) or root
    if existing is not None:
        _apply_fields(existing, {**manual, "_manual": True})
        return
    node = Node(id=node_id, parent=parent.id, discovery="manual")
    _apply_fields(node, {**manual, "_manual": True})
    if manual.get("mac"):
        node.mac = manual["mac"]
    if manual.get("port"):
        node.port = manual["port"]
    parent.children.append(node)


def _reparent(root: Node, node: Node, new_parent_id: str, port: str | None) -> None:
    """Detach ``node`` from its current parent and attach under a new one."""
    new_parent = _find(root, new_parent_id)
    if new_parent is None or new_parent is node or _is_descendant(node, new_parent):
        return  # unknown target or would create a cycle
    _detach(root, node.id)
    node.parent = new_parent.id
    if port:
        node.port = port
    new_parent.children.append(node)


def _find(root: Node, node_id: str) -> Node | None:
    for node in root.walk():
        if node.id == node_id:
            return node
    return None


def _detach(root: Node, node_id: str) -> None:
    for parent in root.walk():
        for i, child in enumerate(parent.children):
            if child.id == node_id:
                parent.children.pop(i)
                return


def _is_descendant(node: Node, candidate: Node) -> bool:
    """True if ``candidate`` is within ``node``'s subtree."""
    return any(n is candidate for n in node.walk())


def _apply_hub(root: Node, override: dict) -> None:
    """Fan the devices on a port out under a synthetic hub node.

    A dumb hub/switch shows several MACs on one upstream port; this groups them
    beneath one node per (parent, port) so the diagram shows the hub explicitly.
    """
    match = override.get("match") or {}
    port = match.get("port")
    if not port:
        return

    # Group matched devices by their current parent (same port name can exist
    # on several switches — each gets its own hub).
    by_parent: dict[str, list[Node]] = {}
    for node in list(root.walk()):
        if node.id != WAN_ID and node.parent and _matches(node, match):
            by_parent.setdefault(node.parent, []).append(node)

    for parent_id, members in by_parent.items():
        parent = _find(root, parent_id)
        if parent is None:
            continue
        hub_id = f"hub_{parent_id}_{port}".replace(":", "").replace(".", "_")
        if _find(root, hub_id) is not None:
            continue
        hub = Node(
            id=hub_id,
            name=override.get("label") or f"{port} · hub",
            parent=parent_id,
            port=port,
            link_type="eth",
            status="up",
            discovery="manual",
        )
        member_ids = {m.id for m in members}
        parent.children = [c for c in parent.children if c.id not in member_ids]
        for member in members:
            member.parent = hub_id
            hub.children.append(member)
        parent.children.append(hub)


def _nest_sources(
    results: list[DriverResult],
    sources: dict[str, Node],
    by_name: dict[str, str],
    root: Node,
) -> dict[str, set[str]]:
    """Nest source devices under each other via neighbours; rest under WAN.

    Returns ``source_id -> {uplink ports}`` so host attachment can skip the
    ports that carry a switch-to-switch link.
    """
    parent_of: dict[str, str] = {}
    uplink_ports: dict[str, set[str]] = {sid: set() for sid in sources}

    for result in results:
        if result.device_id not in sources:
            continue
        for neighbor in result.neighbors:
            target = by_name.get(str(neighbor.remote_id).lower())
            if not target or target == result.device_id:
                continue
            uplink_ports[result.device_id].add(neighbor.local_port)
            if parent_of.get(result.device_id) == target:
                sources[result.device_id].peer_port = neighbor.local_port
                continue
            # Keep the first parent we see and never form a cycle.
            if target in parent_of or _would_cycle(parent_of, result.device_id, target):
                continue
            parent_of[target] = result.device_id
            sources[target].parent = result.device_id
            sources[target].port = neighbor.local_port
            sources[target].peer_port = neighbor.remote_port
            sources[target].link_type = "eth"
            if neighbor.remote_port:
                uplink_ports[target].add(neighbor.remote_port)

    for sid, node in sources.items():
        parent_id = parent_of.get(sid)
        if parent_id and parent_id in sources:
            sources[parent_id].children.append(node)
        else:
            node.parent = root.id
            root.children.append(node)

    return uplink_ports


def _would_cycle(parent_of: dict[str, str], new_parent: str, child: str) -> bool:
    """True if making ``child`` the parent of ``new_parent`` closes a loop."""
    cursor: str | None = new_parent
    while cursor is not None:
        if cursor == child:
            return True
        cursor = parent_of.get(cursor)
    return False


def _find_ap(source_node: Node, ap_id: str) -> Node | None:
    """Find a child of ``source_node`` connected on interface ``ap_id``."""
    for child in source_node.children:
        if child.port == ap_id:
            return child
    return None


def _device_node(
    *,
    mac: str,
    leases: dict[str, tuple[str, str | None]],
    parent: str,
    port: str,
    link_type: str,
    speed: str | None = None,
    poe: bool | None = None,
    band: str | None = None,
) -> Node:
    """Build a leaf/device node from a MAC plus any lease and OUI data."""
    ip, hostname = leases.get(mac, (None, None))
    vendor = lookup_vendor(mac)
    return Node(
        id=_node_id(mac, ip),
        name=hostname or vendor or mac,
        ip=ip,
        mac=mac,
        vendor=vendor,
        parent=parent,
        port=port,
        speed=speed,
        poe=poe,
        link_type=link_type,  # type: ignore[arg-type]
        band=band,
        status="up",
        discovery="resolved",
    )


def _node_id(mac: str | None, ip: str | None) -> str:
    """Stable node id: MAC preferred, then IP, then a hash of what we have."""
    if from_mac := mac_to_id(mac):
        return from_mac
    if ip:
        return "ip_" + ip.replace(".", "_").replace(":", "_")
    digest = hashlib.sha1((mac or ip or "").encode()).hexdigest()[:12]
    return "n_" + digest
