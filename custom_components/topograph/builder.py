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
import re
from collections import Counter, defaultdict, deque

from .const import WAN_ID
from .models import DriverResult, Node, Observation, WifiEntry
from .oui import lookup_vendor, mac_to_id
from .ports import attach_ports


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
    lease_sources: dict[str, str] = {}
    for result in results:
        for lease in result.leases:
            if lease.mac not in leases or (
                lease_sources[lease.mac] == "Router ARP" and lease.via != "Router ARP"
            ):
                leases[lease.mac] = (lease.ip, lease.hostname)
                lease_sources[lease.mac] = lease.via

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
            status=None if result.pending else "up" if result.reachable else "down",
            discovery="inferred" if result.pending else "resolved" if result.reachable else "stale",
            pending=result.pending,
        )
        sources[result.device_id] = node
    hints = [hint for result in results for hint in result.neighbor_hints]
    if observations is not None:
        _register_shared_switches(sources, hints)
    for node in sources.values():
        for alias in (node.name, node.ip, node.mac, node.id):
            if alias:
                key = alias.strip().lower()
                # Duplicate system names cannot identify a particular neighbor.
                if by_name.setdefault(key, node.id) != node.id:
                    by_name[key] = ""

    # An adjacent switch can learn a port MAC instead of the management MAC.
    # Keep ambiguous aliases out of neighbour resolution, but never draw an
    # address reported as local by the hardware as a separate client.
    interface_macs = set()
    for result in results:
        if result.device_id not in sources:
            continue
        for mac in result.interface_macs:
            interface_macs.add(mac)
            if by_name.setdefault(mac, result.device_id) != result.device_id:
                by_name[mac] = ""

    # Resolve management MACs before matching the switch forwarding tables.
    for item in [*(observations or []), *hints, *(lease for r in results for lease in r.leases)]:
        sid = by_name.get(item.ip)
        if not sid:
            continue
        source = sources[sid]
        if item.mac:
            key = item.mac.lower()
            if by_name.setdefault(key, sid) != sid:
                by_name[key] = ""
        if isinstance(item, Observation):
            if item.via == "Neighbor" and item.name:
                if source.pending and source.name == source.ip:
                    source.name = item.name
                key = item.name.strip().lower()
                if by_name.setdefault(key, sid) != sid:
                    by_name[key] = ""
            source.model = source.model or item.model
            if not source.role or item.role == "Router":
                source.role = item.role
    for source in sources.values():
        if _hp_1810(source):
            _identify_hp(source)
        model = (source.model or "").lower().removeprefix("routerboard ").removeprefix("rb")
        if not source.role and model.startswith(("cap", "wap", "map", "audience")):
            source.role = "Access point"
        if not source.role and model.startswith(("crs", "css")):
            source.role = "Switch"

    uplink_ports = _nest_sources(results, sources, by_name, root)
    root.uplinks = frozenset((sid, port) for sid, ports in uplink_ports.items() for port in ports)

    # Filter out traffic learned via inter-switch links at either end.
    placed = {node.mac for node in sources.values() if node.mac} | interface_macs
    source_ips = {node.ip for node in sources.values() if node.ip}
    placed.update(item.mac for item in [*(observations or []), *hints] if item.mac and item.ip in source_ips)
    placed.update(mac for mac, (ip, _) in leases.items() if ip in source_ips)
    root.source_macs = frozenset(placed)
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
            if by_name.get(host.mac.lower()):  # the far end is itself a source switch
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

    # With a managed neighbor the upstream table was skipped above. Preserve
    # its remaining sightings when the neighbor returns only a partial table.
    if observations is not None:
        advertised_ips = {hint.ip for hint in hints if hint.via == "Neighbor"}
        for result in sorted(results, key=lambda r: -depth.get(r.device_id, 0)):
            source = sources.get(result.device_id)
            if not source or not result.hosts:
                continue
            for peer in source.children:
                if (
                    peer.id not in sources
                    or peer.ip not in advertised_ips
                    or not peer.port
                    or peer.port not in uplink_ports[source.id]
                    or peer.role in ("Router", "Access point")
                    or sum(n.port == peer.port for n in source.children) != 1
                ):
                    continue
                # Only carry forward traffic for a positively identified switch.
                if peer.role != "Switch" and not any(
                    h.ip == peer.ip and _hp_1810(h) for h in hints
                ):
                    continue
                for host in result.hosts:
                    if (
                        host.port != peer.port
                        or host.mac in placed
                        or host.mac in wireless
                        or by_name.get(host.mac.lower())
                    ):
                        continue
                    placed.add(host.mac)
                    client = _device_node(
                        mac=host.mac, leases=leases, parent=peer.id, port=None, link_type="unknown",
                    )
                    client.discovery = "inferred"
                    peer.children.append(client)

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
            ap_node = _find_ap(source_node, entry, sources, by_name)
            if not ap_node:
                ap_node = root if entry.managed else source_node
            client = _device_node(
                mac=entry.mac,
                leases=leases,
                parent=ap_node.id,
                port=entry.ap_id,
                link_type="wifi",
                band=entry.band,
            )
            if entry.managed and not by_name.get((entry.ap_identity or "").strip().lower()):
                client.discovery = "inferred"
            if ap_node is root:
                client.link_type = "unknown"
            ap_node.children.append(client)

    if observations is not None:
        lease_hints = [
            Observation(ip, lease_sources[mac], mac=mac, name=name)
            for mac, (ip, name) in leases.items()
            if ip
        ]
        _add_sightings(root, [*observations, *hints, *lease_hints])
        _downstream_switches(root, sources, results)

    # Attach virtual machines / containers under their host node (from a
    # hypervisor driver). The host is matched by node id, then by name.
    for result in results:
        for vm in result.virtual:
            host = _find(root, vm.host_id) or _find_by_name(root, vm.host_id)
            if host is None:
                continue
            key = _node_id(vm.mac, vm.ip) if (vm.mac or vm.ip) else f"vm_{vm.name}"
            existing = _find(root, key)
            if existing is not None:
                # A guest NIC may already be visible in the switch's MAC table.
                if (
                    existing is host or existing.children or existing.link_type == "virt"
                    or existing.role in ("Router", "Switch", "Access point")
                ):
                    continue
                _reparent(root, existing, host.id, None)
                existing.port = existing.peer_port = existing.speed = existing.band = None
                existing.poe = None
                existing.link_type = "virt"
                existing.name = vm.name
                existing.ip = vm.ip or existing.ip
                continue
            host.children.append(
                Node(
                    id=key,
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

    for node in root.walk():
        if node is not root and node.link_type != "virt":
            _finish_name(node)
    apply_overrides(root, overrides, manual_nodes, placements)
    # Keep the transport independent of the physical medium. The two ends of
    # an uplink can have entirely different port names and reporting support.
    media = {r.device_id: r.port_media for r in results}
    for node in root.walk():
        if node.link_type not in ("eth", "fiber"):
            continue
        if node.parent and node.port and placements:
            choice = placements.get(node.parent, {}).get("cable_media", {}).get(node.port)
            if choice:
                node.medium_override = choice
        readings = {
            media.get(device, {}).get(port)
            for device, port in ((node.parent, node.port), (node.id, node.peer_port))
            if device and port
        } - {None}
        known = readings - {"unknown"}
        if readings:
            node.medium = next(iter(known)) if len(known) == 1 else "unknown"
    attach_ports(root, results, placements or {})
    return root


def _register_shared_switches(sources: dict[str, Node], hints: list[Observation]) -> None:
    """Resolve interface aliases even before a switch has a configured source."""
    known = {source.ip for source in sources.values()}
    groups = defaultdict(list)
    for hint in hints:
        if hint.via == "Neighbor" and hint.ip and hint.ip not in known:
            groups[hint.ip].append(hint)
    for ip, reports in groups.items():
        first = reports[0]
        if (
            first.role != "Switch"
            or not first.name
            or not first.model
            or len({h.mac for h in reports if h.mac}) < 2
            or any((h.role, h.name, h.model) != (first.role, first.name, first.model) for h in reports)
        ):
            continue
        # A port MAC depends on the observing peer. Key the inferred chassis
        # by management address so its identity does not depend on poll order.
        sid = _node_id(None, ip)
        sources[sid] = Node(
            id=sid, name=first.name, ip=ip, model=first.model, role="Switch",
            vendor=first.vendor, discovery="inferred",
        )


def _hp_1810(device: Observation | Node) -> bool:
    """Match both the LLDP product number and the SNMP sysDescr model."""
    identity = " ".join(filter(None, (device.name, device.model)))
    return bool(re.search(r"\b(?:J9660A|V?1810-48G)\b", identity, re.IGNORECASE))


def _identify_hp(node: Node) -> None:
    node.role = "Switch"
    node.vendor = node.vendor or "HP"
    node.model = "HP 1810-48G"
    node.port_count = 48
    if node.name in (None, node.mac, node.ip, node.vendor) or (node.name or "").upper() == "J9660A":
        node.name = node.model


def _downstream_switches(root: Node, sources: dict[str, Node], results: list[DriverResult]) -> None:
    """Identify advertised switches before interpreting shared forwarding ports.

    A bridge tells us which uplink leads to the clients, but not the individual
    access ports on an unmanaged neighbor. Keep those port numbers unset.
    """
    by_ip = {n.ip: n for n in root.walk() if n.ip}
    advertised = defaultdict(set)
    for result in results:
        for hint in result.neighbor_hints:
            node = by_ip.get(hint.ip)
            if not node or (hint.mac and node.mac and hint.mac != node.mac):
                continue
            if _hp_1810(hint):
                _identify_hp(node)
            if node.role != "Switch" or node.id in sources or not hint.name:
                continue
            for neighbor in result.neighbors:
                if neighbor.remote_id == hint.name and not neighbor.local_port.lower().startswith("bridge"):
                    advertised[result.device_id, neighbor.local_port].add(node.id)
                    if (
                        node.parent == result.device_id
                        and node.port == neighbor.local_port
                        and neighbor.remote_port
                        and not neighbor.remote_port.lower().startswith("bridge")
                    ):
                        node.peer_port = neighbor.remote_port

    for source in sources.values():
        groups = defaultdict(list)
        for child in source.children:
            if child.port and child.link_type == "eth":
                groups[child.port].append(child)
        for port, members in groups.items():
            candidates = [n for n in members if n.role == "Switch" and "Neighbor" in n.observed_via]
            if len(candidates) != 1 or any(n.id in sources for n in members):
                continue
            switch = candidates[0]
            # Never pick between competing neighbors or conflict with a
            # direct advertisement from a different port of the same source.
            if advertised[source.id, port] - {switch.id} or any(
                switch.id in ids and sid == source.id and local != port
                for (sid, local), ids in advertised.items()
            ):
                continue
            for member in members:
                if member is switch or member.role in ("Router", "Switch", "Access point"):
                    continue
                source.children.remove(member)
                member.parent = switch.id
                member.link_type, member.discovery = "unknown", "inferred"
                member.port = member.peer_port = member.speed = member.poe = None
                switch.children.append(member)


_GENERIC = re.compile(
    r"(?:unknown|unnamed|device|espressif(?: inc\.?)?|esp(?:32|8266|home)?)(?:[-_ ][0-9a-f]{4,12})?(?:\.local\.?)?",
    re.IGNORECASE,
)


def _generic_name(node: Node, name: str | None) -> bool:
    """A bare vendor, address or firmware placeholder can yield to a product name."""
    return (
        not name or name in (node.mac, node.ip)
        or name.casefold() == (node.vendor or "").casefold()
        or bool(_GENERIC.fullmatch(name))
    )


def _finish_name(node: Node) -> None:
    """Resolve display fallbacks before applying explicit names."""
    node.vendor = node.vendor or lookup_vendor(node.mac)
    # A CU2 hostname alone can also belong to unrelated equipment. Check the
    # interface owner independently of advertised or overridden vendor names.
    if node.mac and re.fullmatch(r"cu2-[a-z0-9]+(?:[.-][a-z0-9]+)*\.?", node.name or "", re.IGNORECASE):
        owner = (lookup_vendor(node.mac) or "").casefold()
        if owner in {"securitas direct ab", "securitas direct", "verisure", "verisure ab"}:
            node.product = "verisure-cu2"
            node.name_from_vendor = True
            return
    if not _generic_name(node, node.name):
        return
    if node.model and not _generic_name(node, node.model):
        node.name = node.model
    elif node.vendor:
        node.name_from_vendor = True
        node.name = node.vendor
        if key := mac_to_id(node.mac):
            # Fit a stable, recognisable suffix even on narrow Wi-Fi cards.
            label = node.vendor if len(node.vendor) <= 15 else node.vendor.split()[0].rstrip(",.")
            node.name = f"{label} {key[-4:].upper()}"
    elif not node.name:
        node.name = node.model or node.role or node.ip or node.mac


def _add_sightings(root: Node, observations: list[Observation]) -> None:
    """Prefer authenticated port data and coalesce announcements by MAC or IP."""
    by_mac = {n.mac: n for n in root.walk() if n.mac}
    by_ip = {n.ip: n for n in root.walk() if n.ip}
    # Resolve hardware IDs before processing less specific IP-only adverts.
    for item in sorted(observations, key=lambda o: o.mac is None):
        node = by_mac.get(item.mac) or by_ip.get(item.ip)
        if node is None and item.mac in root.source_macs:
            continue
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
        generic = _generic_name(node, node.name)
        # Device announcements can identify the product behind a Wi-Fi module.
        if item.vendor and (not node.vendor or node.vendor == lookup_vendor(node.mac)):
            node.vendor = item.vendor
        node.vendor = node.vendor or lookup_vendor(node.mac)
        if generic and item.name and not _generic_name(node, item.name):
            node.name = item.name
        elif generic:
            node.name = node.vendor or node.name or item.name
        if item.model and _generic_name(node, node.model):
            node.model = item.model
        # The same endpoint can announce both Cast and Android TV, in any order.
        if not node.role or item.role == "Router" or (
            item.role == "Android TV" and node.role in ("Media player", "Media server")
        ):
            node.role = item.role
        if item.via not in node.observed_via:
            node.observed_via.append(item.via)
        # Cached neighbors and a configured route do not prove availability.
        if not node.pending and node.discovery == "inferred" and item.via not in ("ARP", "Router ARP", "Route", "Lease", "Neighbor"):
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
    "face_color",
    "medium_override",
    "is_vm",
    "size_u",
    "port_count",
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
            if override.get("parent"):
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
    if data.get("name") is not None:
        node.name_from_vendor = False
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
    # MNDP and FDB both see through bridges. An AP seeing all peers on
    # one interface cannot establish a direct link to each of those peers.
    learned = defaultdict(set)
    advertised = defaultdict(set)
    direct = set()
    for result in results:
        sid = result.device_id
        if sid not in sources:
            continue
        for host in result.hosts:
            peer = by_name.get(host.mac.lower())
            if peer and peer != sid:
                learned[sid, peer].add(host.port)
        for neighbor in result.neighbors:
            peer = by_name.get(str(neighbor.remote_id).strip().lower())
            if not peer or peer == sid:
                continue
            advertised[sid, peer].add(neighbor.local_port)
            if neighbor.remote_port:
                advertised[peer, sid].add(neighbor.remote_port)
            if not neighbor.shared_segment:
                direct.add(frozenset((sid, peer)))

    ports = {}
    for pair in learned.keys() | advertised.keys():
        choices = learned.get(pair) or advertised[pair]
        if len(choices) == 1:
            ports[pair] = next(iter(choices))
    load = Counter((sid, port) for (sid, _), port in ports.items())
    edges = defaultdict(dict)
    for (sid, peer), port in ports.items():
        if load[sid, port] > 1 and frozenset((sid, peer)) not in direct:
            continue
        reverse = ports.get((peer, sid))
        # A single forwarding table alone cannot identify the peer's
        # socket. Leave that end unset when it has not been observed.
        edges[sid][peer] = port
        edges[peer][sid] = reverse

    uplinks = {sid: set() for sid in sources}
    seen = set()
    # Orient each connected component from the gateway, independent of
    # the order in which HA finished loading the access points.
    def priority(sid):
        node = sources[sid]
        return (node.role != "Router", node.role == "Access point", -(node.port_count or 0))

    for start in sorted(sources, key=priority):
        if start in seen:
            continue
        sources[start].parent = root.id
        root.children.append(sources[start])
        seen.add(start)
        queue = deque([start])
        while queue:
            sid = queue.popleft()
            for peer in sorted(edges[sid], key=lambda key: (priority(key), key)):
                if peer in seen:
                    continue
                node = sources[peer]
                node.parent = sid
                node.port = edges[sid][peer]
                node.peer_port = edges[peer][sid]
                node.link_type = "eth"
                sources[sid].children.append(node)
                if node.port and node.role != "Access point":
                    uplinks[sid].add(node.port)
                if node.peer_port:
                    uplinks[peer].add(node.peer_port)
                seen.add(peer)
                queue.append(peer)
    return uplinks


def _find_ap(
    source: Node, entry: WifiEntry, sources: dict[str, Node], aliases: dict[str, str]
) -> Node | None:
    """Use a managed radio's owner or a unique AP name, never a Wi-Fi client."""
    if entry.managed:
        identity = (entry.ap_identity or "").strip().lower()
        if owner := aliases.get(identity):
            return sources[owner]
        # Some controllers only expose a user-assigned radio label. Strip
        # the band and require an unambiguous name or whole-word prefix.
        label = re.sub(r"(?i)[\s_-]+(?:2[.,]4|[56])\s*(?:g(?:hz)?)?$", "", entry.ap_id)
        tokens = re.findall(r"[^\W_]+", label.lower())
        matches = [
            node for node in sources.values()
            if node.role == "Access point" and tokens
            and re.findall(r"[^\W_]+", (node.name or "").lower())[:len(tokens)] == tokens
        ]
        return matches[0] if len(matches) == 1 else None
    wired = [
        child for child in source.children
        if child.port == entry.ap_id and child.link_type == "eth"
    ]
    return wired[0] if len(wired) == 1 else None


def _device_node(
    *,
    mac: str,
    leases: dict[str, tuple[str, str | None]],
    parent: str,
    port: str | None,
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
