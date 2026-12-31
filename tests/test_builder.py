"""Topology builder: table joins, uplink nesting, and the override layer."""

import pytest


@pytest.fixture
def m(tg):
    return tg.models


def _find(root, nid):
    return next((n for n in root.walk() if n.id == nid), None)


def _single_source(m):
    return m.DriverResult(
        device_id="mt_192_0_2_1",
        device_name="Lab router",
        device_ip="192.0.2.1",
        hosts=[
            m.HostEntry(mac="aa:bb:cc:00:00:01", port="ether2"),
            m.HostEntry(mac="aa:bb:cc:00:00:02", port="wlan1"),
        ],
        leases=[
            m.LeaseEntry(mac="aa:bb:cc:00:00:01", ip="192.0.2.50", hostname="nas"),
            m.LeaseEntry(mac="dd:ee:ff:00:00:09", ip="198.51.100.31", hostname="tablet"),
        ],
        wifi=[m.WifiEntry(mac="dd:ee:ff:00:00:09", ap_id="wlan1", band="2.4")],
    )


def test_single_source_tree(tg, m):
    root = tg.builder.build_topology([_single_source(m)])
    assert root.id == "wan"
    assert len(root.children) == 1

    nas = _find(root, "aabbcc000001")
    assert nas.name == "nas" and nas.ip == "192.0.2.50" and nas.link_type == "eth"

    ap = _find(root, "aabbcc000002")
    tablet = next(c for c in ap.children if c.id == "ddeeff000009")
    assert tablet.link_type == "wifi" and tablet.band == "2.4" and tablet.name == "tablet"


def test_uplink_nesting(tg, m):
    core = m.DriverResult(
        device_id="mt_192_0_2_1", device_name="Core", device_ip="192.0.2.1",
        hosts=[m.HostEntry(mac="aa:aa:aa:aa:aa:aa", port="ether5")],
        neighbors=[m.NeighborEntry(local_port="ether5", remote_id="Edge")],
    )
    edge = m.DriverResult(
        device_id="mt_192_0_2_2", device_name="Edge", device_ip="192.0.2.2",
        hosts=[m.HostEntry(mac="bb:bb:bb:bb:bb:bb", port="ether3")],
        leases=[m.LeaseEntry(mac="bb:bb:bb:bb:bb:bb", ip="192.0.2.80", hostname="printer")],
        neighbors=[m.NeighborEntry(local_port="ether1", remote_id="Core")],
    )
    root = tg.builder.build_topology([core, edge])

    assert len(root.children) == 1  # edge nested under core, not under WAN
    core_node = root.children[0]
    edge_node = next(n for n in core_node.children if n.name == "Edge")
    assert any(n.name == "printer" for n in edge_node.walk())
    # The uplink host must not become a phantom device.
    assert _find(root, "aaaaaaaaaaaa") is None


def test_override_by_mac_and_placement(tg, m):
    root = tg.builder.build_topology(
        [_single_source(m)],
        overrides=[{"match": {"mac": "AA:BB:CC:00:00:01"}, "name": "NAS", "rack_unit": 5}],
        placements={"aabbcc000001": {"size_u": 4}},
    )
    nas = _find(root, "aabbcc000001")
    assert nas.name == "NAS" and nas.rack_unit == 5 and nas.size_u == 4


def test_manual_node_and_reparent_cycle_guard(tg, m):
    root = tg.builder.build_topology(
        [_single_source(m)],
        manual_nodes=[{"id": "printer", "name": "Printer", "parent": "mt_192_0_2_1",
                       "link_type": "wifi"}],
        overrides=[{"match": {"name": "Lab router"}, "parent": "printer"}],
    )
    printer = _find(root, "printer")
    assert printer is not None and printer.discovery == "manual"
    # Moving the source under its own new child would cycle -> refused.
    assert _find(root, "mt_192_0_2_1").parent == "wan"
