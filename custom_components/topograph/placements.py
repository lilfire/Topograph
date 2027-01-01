"""Validate rack moves against the current map and saved positions."""

from .const import WAN_ID


def entity_links(placements, index, can_read):
    """Send only links for visible nodes and readable entities, outside the sensor tree."""
    return {
        key: entity_id
        for key, saved in placements.items()
        if key in index and (entity_id := saved.get("linked_entity")) and can_read(entity_id)
    }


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


def update_placements(placements, index, msg):
    """Validate against saved positions even when a refresh is still pending."""
    node_id = msg["node_id"]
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
        "icon",
        "device_type",
        "vm_host",
        "docker_host",
        "drive_bays",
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
