"""Synthetic network sightings; no Home Assistant registry or live network."""

import asyncio
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock


def test_route_and_complete_arp_only(tg, tmp_path):
    assert tg.local._read_neighbors(tmp_path) == []
    (tmp_path / "route").write_text("header\neth0 00000000 010200C0 0003\n")
    (tmp_path / "arp").write_text(
        "header\n"
        "192.0.2.1 0x1 0x2 00:00:5e:00:53:01 * eth0\n"
        "192.0.2.2 0x1 0x0 00:00:00:00:00:00 * eth0\n"
        "bad row\n"
    )
    items = tg.local._read_neighbors(tmp_path)
    root = tg.builder.build_topology([], observations=items)
    [router] = root.children
    assert router.ip == "192.0.2.1" and router.role == "Router"
    assert router.status is None and router.link_type == "unknown"
    assert router.to_dict()["observed_via"] == ["ARP", "Route"]


def test_mndp(tg):
    def field(key, value):
        return struct.pack("!HH", key, len(value)) + value

    packet = bytes(4) + field(1, bytes.fromhex("00005e005301"))
    packet += field(5, b"Lab") + field(12, b"CRS-test")
    item = tg.local._mndp(packet, "192.0.2.1")
    assert (item.role, item.name, item.mac) == ("Switch", "Lab", "00:00:5e:00:53:01")
    assert tg.local._mndp(packet[:-1], "192.0.2.1") is None
    assert tg.local._mndp(packet, "0.0.0.0") is None


def test_merge_without_inventing_ports(tg):
    m = tg.models
    mac = "00:00:5e:00:53:01"
    items = [
        m.Observation("192.0.2.1", "mDNS", name="Printer", role="Printer"),
        m.Observation("192.0.2.1", "ARP", mac=mac),
        m.Observation("192.0.2.1", "SSDP", vendor="Lab"),
    ]
    [found] = tg.builder.build_topology([], observations=items).children
    assert found.name == "Printer" and found.status == "up" and found.port is None
    source = m.DriverResult(device_id="sw", hosts=[m.HostEntry(mac, "port7")])
    [switch] = tg.builder.build_topology([source], observations=items).children
    [device] = switch.children
    assert device.id == found.id and device.port == "port7"
    assert device.discovery == "resolved" and device.ip == "192.0.2.1"
    assert device.role == "Printer" and device.vendor == "Lab"


def test_lease_only_does_not_imply_an_active_connection(tg):
    m = tg.models
    source = m.DriverResult(
        device_id="sw", leases=[m.LeaseEntry("00:00:5e:00:53:01", "192.0.2.8", "Tablet")]
    )
    root = tg.builder.build_topology([source], observations=[])
    [tablet] = [n for n in root.walk() if n.ip == "192.0.2.8"]
    assert tablet.name == "Tablet" and tablet.status is None and tablet.port is None


def test_router_arp_is_passive_and_bound_lease_wins(tg):
    m = tg.models
    mac = "00:00:5e:00:53:01"
    cache = m.DriverResult("sw", leases=[m.LeaseEntry(mac, "192.0.2.3", via="Router ARP")])
    dhcp = m.DriverResult("gw", leases=[m.LeaseEntry(mac, "192.0.2.4", "Tablet")])
    root = tg.builder.build_topology([cache], observations=[])
    [device] = [n for n in root.walk() if n.mac == mac]
    assert device.observed_via == ["Router ARP"] and device.status is None
    for results in ([cache, dhcp], [dhcp, cache]):
        root = tg.builder.build_topology(results, observations=[])
        [device] = [n for n in root.walk() if n.mac == mac]
        assert device.ip == "192.0.2.4" and device.name == "Tablet"


def test_expiration_and_unload(tg, monkeypatch):
    async def run():
        hass = SimpleNamespace(
            loop=asyncio.get_running_loop(),
            async_add_executor_job=AsyncMock(side_effect=lambda job: []),
        )
        listener = tg.local.LocalDiscovery(hass, AsyncMock())
        monkeypatch.setattr(tg.local, "monotonic", lambda: 0)
        key = ("MNDP", "sample")
        item = tg.models.Observation("192.0.2.7", "MNDP")
        listener._store(key, item, 15)
        assert await listener.async_collect() == [item]
        monkeypatch.setattr(tg.local, "monotonic", lambda: 16)
        assert await listener.async_collect() == []
        listener.close()
        listener._store(key, item)
        assert await listener.async_collect() == []
        assert listener._timer.cancelled()

    asyncio.run(run())

def test_management_hints_require_evidence(tg):
    from topograph.access import suggested_driver

    node = tg.models.Node(id="lab", ip="192.0.2.1", vendor="MikroTik", observed_via=["ARP"])
    assert suggested_driver(node) is None
    node.observed_via.append("MNDP")
    assert suggested_driver(node) == "mikrotik"
    node.model = "CSS-test"
    assert suggested_driver(node) == "snmp"
    node.discovery = "stale"
    assert suggested_driver(node) is None


def test_management_offer_survives_missing_mndp(tg, monkeypatch):
    from topograph import access

    m = tg.models
    mac = "00:00:5e:00:53:04"
    ip = "192.0.2.4"
    monkeypatch.setattr(access, "lookup_vendor", lambda addr: "MikroTik" if addr == mac else None)
    source = m.DriverResult(device_id="router", leases=[m.LeaseEntry(mac, ip)])
    tree = tg.builder.build_topology([source], observations=[m.Observation(ip, "ARP", mac=mac)])
    found = next(node for node in tree.walk() if node.ip == ip)
    assert access.suggested_driver(found) == "mikrotik"
    assert found.role is None and found.port is None and found.status is None
    found.observed_via = ["Lease"]
    assert access.suggested_driver(found) is None
    found.observed_via = ["ARP", "Lease"]
    found.mac = "00:00:5e:00:53:05"
    found.vendor = "MikroTik"
    assert access.suggested_driver(found) is None
    found.mac = mac
    found.discovery = "stale"
    assert access.suggested_driver(found) is None


def test_manual_cable_reset_and_cycle_protection(tg):
    m = tg.models
    r = m.DriverResult(device_id="lab", hosts=[m.HostEntry("00:00:5e:00:53:01", "ether1")])
    other = m.DriverResult(device_id="other")
    client = "00005e005301"
    layout = {client: {"link": {"parent": "other", "port": "48", "type": "fiber"}},
              "other": {"link": {"parent": client, "port": "2", "type": "eth"}}}
    root = tg.builder.build_topology([r, other], placements=layout)
    item = next(n for n in root.walk() if n.id == client)
    assert item.port == "48" and item.parent == "other" and item.manual_link
    root = tg.builder.build_topology([r, other])
    item = next(n for n in root.walk() if n.id == client)
    assert item.port == "ether1" and item.parent == "lab" and not item.manual_link


def test_reciprocal_uplinks_exclude_both_transit_ports(tg):
    m = tg.models
    mac = "00:00:5e:00:53:02"
    core = m.DriverResult(device_id="core", device_name="Core",
                          neighbors=[m.NeighborEntry("ether1", "Lab")],
                          hosts=[m.HostEntry(mac, "ether1")])
    lab = m.DriverResult(device_id="lab", device_name="Lab",
                         neighbors=[m.NeighborEntry("ether48", "Core")],
                         hosts=[m.HostEntry("00:00:5e:00:53:01", "ether48"),
                                m.HostEntry(mac, "ether12")])
    root = tg.builder.build_topology([core, lab])
    [child] = root.children[0].children
    assert child.port == "ether1" and child.peer_port == "ether48"
    [leaf] = child.children
    assert leaf.mac == mac and leaf.port == "ether12"
