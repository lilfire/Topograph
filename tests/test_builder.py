"""Topology builder: table joins, uplink nesting, and the override layer."""

import pytest


@pytest.fixture
def m(tg):
    return tg.models


def _find(root, nid):
    return next((n for n in root.walk() if n.id == nid), None)


def test_medium_from_both_ends_and_override_follows_moving_link(tg, m):
    core = m.DriverResult("core", port_count=48, neighbors=[m.NeighborEntry("sfp1","edge","51")])
    edge = m.DriverResult("edge", port_media={"51":"fiber"})
    def current(placements=None):
        return _find(tg.builder.build_topology([core,edge],placements=placements),"edge")
    assert current().medium == "fiber"
    core.port_media = {"sfp1":"dac","sfp2":"fiber"}
    assert current().medium == "unknown"
    saved = {"edge":{"medium_override":"copper"}}
    core.neighbors[0].local_port = "sfp2"
    node = current(saved)
    assert node.port == "sfp2" and node.peer_port == "51" and not node.manual_link
    assert node.to_dict()["medium"] == "fiber"
    assert node.to_dict()["medium_override"] == "copper"
    assert current().medium_override is None


def test_clients_on_one_radio_are_siblings(tg, m):
    router = m.DriverResult("gw", wifi=[
        m.WifiEntry(f"00:00:5e:00:53:0{i}", "wlan1") for i in range(4)
    ])
    root = tg.builder.build_topology([router])
    assert len(root.children[0].children) == 4
    assert all(not n.children and n.parent == "gw" for n in root.children[0].children)


def test_shared_neighbors_use_switch_table_in_any_order(tg, m):
    from itertools import permutations

    ids = ["gw", "sw", "east", "west"]
    macs = {k: f"00:00:5e:00:53:0{i}" for i, k in enumerate(ids)}
    results, observations = [], []
    for i, key in enumerate(ids):
        ip = f"192.0.2.{i+1}"
        role = ["Router", "Switch", "Access point", "Access point"][i]
        observations.append(m.Observation(ip, "ARP", mac=macs[key], role=role))
        r = m.DriverResult(key, device_ip=ip, device_name=key)
        if key == "sw":
            r.hosts = [
                m.HostEntry(macs["gw"], "sfp1"),
                m.HostEntry(macs["east"], "ether6"),
                m.HostEntry(macs["west"], "ether7"),
            ]
        else:
            port = "ether8" if key == "gw" else "ether1"
            r.neighbors = [m.NeighborEntry(port, peer, shared_segment=True)
                           for peer in ids if peer != key]
            r.hosts = [m.HostEntry(macs[peer], port) for peer in ids if peer != key]
        results.append(r)
    results[0].wifi = [
        m.WifiEntry("00:00:5e:00:53:11", "radio1", ap_identity="west", managed=True),
        m.WifiEntry("00:00:5e:00:53:12", "East 2,4", managed=True),
    ]
    for order in permutations(results):
        root = tg.builder.build_topology(order, observations=observations)
        assert [n.id for n in root.children] == ["gw"]
        sw = _find(root, "sw")
        assert (sw.parent, sw.port, sw.peer_port) == ("gw", "ether8", "sfp1")
        assert {(n.id, n.port, n.peer_port) for n in sw.children} == {
            ("east", "ether6", "ether1"), ("west", "ether7", "ether1")}
        assert _find(root, "00005e005311").parent == "west"
        assert _find(root, "00005e005312").parent == "east"
        assert _find(root, "00005e005312").discovery == "inferred"


def test_ambiguous_controller_radio_has_no_invented_link(tg, m):
    clients = [m.WifiEntry(f"00:00:5e:00:53:0{i}", "Lab 5GHz", managed=True) for i in (1, 2)]
    root = tg.builder.build_topology([
        m.DriverResult("gw", wifi=clients),
        m.DriverResult("a", device_name="Lab West", device_model="cAP ac"),
        m.DriverResult("b", device_name="Lab East", device_model="cAP ac"),
    ])
    assert len(root.children) == 5
    assert all(n.link_type == "unknown" for n in root.children if n.mac)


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
