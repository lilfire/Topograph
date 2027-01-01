"""Identify management options from unsolicited announcements, without login."""

from .models import Node
from .oui import lookup_vendor


def suggested_driver(node: Node) -> str | None:
    """Only suggest a protocol from a relevant network observation."""
    if not node.ip or node.discovery == "stale" or not node.observed_via:
        return None
    model = (node.model or "").lower()
    vendor = (node.vendor or "").lower()
    if "MNDP" in node.observed_via and not model.startswith("css"):
        return "mikrotik"
    if "mDNS-SNMP" in node.observed_via or model.startswith("css"):
        return "snmp"
    if "Neighbor" in node.observed_via and "mikrotik" in vendor:
        return "mikrotik"
    # MNDP can disappear after a reboot. Offer an optional connection when
    # the same hardware is present in the HA neighbor cache and router data.
    # This does not identify a switch or establish a physical link.
    if (
        not node.role
        and node.mac
        and "ARP" in node.observed_via
        and ("Lease" in node.observed_via or "Router ARP" in node.observed_via)
        and lookup_vendor(node.mac) == "MikroTik"
    ):
        return "mikrotik"
    if node.role not in ("Router", "Switch", "Access point"):
        return None
    if "mikrotik" in vendor or "routeros" in model:
        return "mikrotik"
    if "openwrt" in vendor or "openwrt" in model:
        return "openwrt"
    if node.role == "Switch":
        return "snmp"
    return None
