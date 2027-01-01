"""Validate rack moves against the current map and saved positions."""

from .const import WAN_ID


def entity_links(placements, index, can_read):
    """Send only links for visible nodes and readable entities, outside the sensor tree."""
    return {
        key: entity_id
        for key, saved in placements.items()
        if key in index and (entity_id := saved.get("linked_entity")) and can_read(entity_id)
    }


def bay_links(placements, index, can_read):
    """Filter each server's front-panel links independently of the sensor tree."""
    result = {}
    for key, saved in placements.items():
        if key not in index or not saved.get("bay_links"):
            continue
        links = {
            slot: eid for slot, eid in saved["bay_links"].items() if can_read(eid)
        }
        if links:
            result[key] = links
    return result


def _update_guests(placements, index, host, current, changes):
    """Keep ownership separate from measured switch ports and manual cabling."""
    guests = dict(current.get("guest_links", {}))
    occupied = {
        guest
        for owner, saved in placements.items() if owner != host
        for guest in saved.get("guest_links", {})
    }
    for key, kind in changes.items():
        if kind is None:
            guests.pop(key, None)
            continue
        if key in occupied:
            raise ValueError("Guest already assigned to another server")
        node = index.get(key)
        if (
            key in (host, WAN_ID) or not node or node.children or node.pending
            or node.manual_link or node.access_driver or node.link_type == "virt"
            or node.role in ("Switch", "Router", "Access point")
            or node.vm_host or node.docker_host or placements.get(key, {}).get("guest_links")
            or host in occupied
        ):
            raise ValueError("Guest unavailable for assignment")
        if kind not in ("vm", "docker") or not current.get(f"{kind}_host"):
            raise ValueError("Enable the matching server role first")
        guests[key] = kind
    if guests:
        current["guest_links"] = guests
    else:
        current.pop("guest_links", None)


def rack_reservations(placements, index):
    """Return only the saved rack footprints needed by the admin editor."""
    return {
        key: {
            "unit": saved["rack_unit"],
            "height": saved.get("size_u") or getattr(index.get(key), "size_u", None) or 1,
            "present": key in index,
        }
        for key, saved in placements.items()
        if saved.get("rack_unit")
    }


def _clear_unit(placements, node_id):
    """Keep all settings except the saved rack position."""
    remaining = dict(placements[node_id])
    del remaining["rack_unit"]
    if remaining:
        placements[node_id] = remaining
    else:
        del placements[node_id]


def _update_cable(placements, index, node_id, cable):
    """Bind the physical cable to its source jack, never to a learned MAC."""
    port = cable["port"]
    peers = [
        child for child in index[node_id].children
        if child.port == port and child.link_type in ("eth", "fiber")
        and child.discovery != "stale"
    ]
    if not any(n.id == cable["peer"] and n.peer_port == cable["peer_port"] for n in peers):
        raise ValueError("Cable endpoints changed")
    saved = dict(placements.get(node_id, {}))
    media = dict(saved.get("cable_media", {}))
    if cable["medium"] is None:
        media.pop(port, None)
    else:
        media[port] = cable["medium"]
    if media:
        saved["cable_media"] = media
    else:
        saved.pop("cable_media", None)
    if saved:
        placements[node_id] = saved
    else:
        placements.pop(node_id, None)
    # Retire earlier device-level choices for this cable only. Keep manual
    # endpoint assignments when reverting legacy fiber links to auto.
    for peer in peers:
        previous = dict(placements.get(peer.id, {}))
        previous.pop("medium_override", None)
        link = previous.get("link")
        if link and link["type"] == "fiber" and link["parent"] == node_id and link.get("port") == port:
            previous["link"] = {**link, "type": "eth"}
        if previous:
            placements[peer.id] = previous
        else:
            placements.pop(peer.id, None)


def update_placements(placements, index, msg):
    """Validate against saved positions even when a refresh is still pending."""
    node_id = msg["node_id"]
    if "wan_port" in msg:
        if msg.keys() - {"id", "type", "entry_id", "node_id", "wan_port"}:
            raise ValueError("Edit the port separately")
        rule = msg["wan_port"]
        port = rule["port"].strip()
        mode = rule["mode"]
        if not port or mode not in ("auto", "lan", "wan"):
            raise ValueError("Invalid WAN port")
        saved = dict(placements.get(node_id, {}))
        rules = dict(saved.get("wan_ports", {}))
        if mode == "auto":
            rules.pop(port, None)
        else:
            rules[port] = {"mode": mode}
            if mode == "wan" and (name := rule.get("name", "").strip()):
                rules[port]["name"] = name
        if len(rules) > 128:
            raise ValueError("Too many port settings")
        if rules:
            saved["wan_ports"] = rules
        else:
            saved.pop("wan_ports", None)
        if "medium" in rule:
            media = dict(saved.get("cable_media", {}))
            if rule["medium"] is None:
                media.pop(port, None)
            else:
                media[port] = rule["medium"]
            if media:
                saved["cable_media"] = media
            else:
                saved.pop("cable_media", None)
        if saved:
            placements[node_id] = saved
        else:
            placements.pop(node_id, None)
        return placements
    if "cable" in msg:
        if msg.keys() - {"id", "type", "entry_id", "node_id", "cable"}:
            raise ValueError("Edit the cable separately")
        _update_cable(placements, index, node_id, msg["cable"])
        return placements
    if "clear_reservation" in msg:
        if msg.keys() - {"id", "type", "entry_id", "node_id", "clear_reservation"}:
            raise ValueError("Clear a rack position separately from other edits")
        slot = rack_reservations(placements, index).get(node_id)
        if not slot or slot != msg["clear_reservation"]:
            raise ValueError("Rack positions changed")
        _clear_unit(placements, node_id)
        return placements

    current = dict(placements.get(node_id, {}))
    fields = {
        "rack_hidden",
        "face_color",
        "medium_override",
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
        "linked_entity",
        "is_vm",
        "rack_unit",
        "size_u",
        "port_count",
        "image",
        "name",
        "link",
    }
    if "bay_links" in msg:
        # A patch touches only edited slots. Keep temporarily hidden bays on resize.
        links = dict(current.get("bay_links", {}))
        for slot, eid in msg["bay_links"].items():
            if eid is None:
                links.pop(slot, None)
            else:
                links[slot] = eid
        if links:
            current["bay_links"] = links
        else:
            current.pop("bay_links", None)
    elif not fields.intersection(msg) and "guest_links" not in msg:
        # Legacy cards sent an empty patch to unplace.
        current.pop("rack_unit", None)
    for key in fields.intersection(msg):
        if msg[key] is None:
            current.pop(key, None)
        else:
            current[key] = msg[key]

    if "guest_links" in msg:
        _update_guests(placements, index, node_id, current, msg["guest_links"])

    if link := msg.get("link"):
        parent = link["parent"]
        if parent not in index or parent == WAN_ID:
            raise ValueError("Endpoint unavailable")
        if parent in {child.id for child in index[node_id].walk()}:
            raise ValueError("A device cannot connect to itself or its descendants")
        if link["type"] in ("eth", "fiber") and not link.get("port"):
            raise ValueError("Choose the port on the upstream device")

    release = msg.get("release", {})
    if release and not msg.get("rack_unit"):
        raise ValueError("A release requires a destination")
    start = current.get("rack_unit")
    if start and ("rack_unit" in msg or "size_u" in msg):
        end = start + (current.get("size_u") or index[node_id].size_u or 1)
        if end > 61:
            raise ValueError("The device extends beyond U60")
        reservations = rack_reservations(placements, index)
        conflicts = {}
        for other in (set(index) | set(placements)) - {node_id, WAN_ID}:
            saved = placements.get(other, {})
            unit = saved.get("rack_unit", getattr(index.get(other), "rack_unit", None))
            height = (
                saved.get("size_u") or getattr(index.get(other), "size_u", None) or 1
            )
            if unit and start < unit + height and unit < end:
                if other not in reservations or other not in release:
                    raise ValueError(f"U{max(start, unit)} is occupied")
                conflicts[other] = reservations[other]
        # Only release the exact rows the user confirmed. Recheck the whole
        # move before changing any positions, including multi-unit overlaps.
        if release != conflicts:
            raise ValueError("Rack positions changed")
        for other in conflicts:
            _clear_unit(placements, other)

    if current:
        placements[node_id] = current
    else:
        placements.pop(node_id, None)
    return placements
