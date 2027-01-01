"""Builder: virtual children, is_hub fan-out, and forced manual links (M4/M5)."""

import pytest


@pytest.fixture
def m(tg):
    return tg.models


def _find(root, nid):
    return next((n for n in root.walk() if n.id == nid), None)


def test_virtual_children_attach_to_host_by_id(tg, m):
    switch = m.DriverResult(
        device_id="sw", device_name="Switch", device_ip="192.0.2.2",
        hosts=[m.HostEntry(mac="aa:bb:cc:00:00:10", port="e8")],
        leases=[m.LeaseEntry(mac="aa:bb:cc:00:00:10", ip="192.0.2.30", hostname="server")],
    )
    hv = m.DriverResult(
        device_id="pve", provides_topology=False,
        virtual=[
            m.VirtEntry(name="Home Assistant", host_id="aabbcc000010",
                        mac="de:ad:be:ef:00:01"),
        ],
    )
    root = tg.builder.build_topology([switch, hv])

    # The hypervisor itself is NOT drawn as a switch node.
    assert _find(root, "pve") is None
    server = _find(root, "aabbcc000010")
    vm = next(c for c in server.children if c.name == "Home Assistant")
    assert vm.link_type == "virt" and vm.mac == "de:ad:be:ef:00:01"


def test_confirmed_guest_merges_with_switch_mac_under_discovered_host(tg, m):
    mac = "00:00:5e:00:53:11"
    switch = m.DriverResult(
        device_id="sw", hosts=[m.HostEntry(mac=mac, port="3")],
        leases=[m.LeaseEntry(mac=mac, ip="192.0.2.11", hostname="client")],
    )
    hv = m.DriverResult(
        device_id="hv", provides_topology=False,
        virtual=[m.VirtEntry(name="Guest", host_id="Compute", mac=mac)],
    )
    root = tg.builder.build_topology(
        [switch, hv], observations=[m.Observation("192.0.2.10", "SSDP", name="Compute")]
    )
    guest, = [n for n in root.walk() if n.mac == mac]
    assert guest.name == "Guest" and guest.ip == "192.0.2.11"
    assert guest.link_type == "virt" and guest.port is None
    assert _find(root, guest.parent).name == "Compute"


def test_virtual_children_attach_by_name(tg, m):
    switch = m.DriverResult(
        device_id="sw", device_name="Switch",
        hosts=[m.HostEntry(mac="aa:bb:cc:00:00:10", port="e8")],
        leases=[m.LeaseEntry(mac="aa:bb:cc:00:00:10", ip="192.0.2.30", hostname="server")],
    )
    hv = m.DriverResult(
        device_id="pve", provides_topology=False,
        virtual=[m.VirtEntry(name="VM1", host_id="server")],  # match by node name
    )
    root = tg.builder.build_topology([switch, hv])
    server = _find(root, "aabbcc000010")
    assert any(c.name == "VM1" for c in server.children)


def test_is_hub_fans_out_devices_on_a_port(tg, m):
    # Two MACs behind one dumb hub on ether7 of the switch.
    switch = m.DriverResult(
        device_id="sw", device_name="Switch",
        hosts=[
            m.HostEntry(mac="aa:00:00:00:00:01", port="ether7"),
            m.HostEntry(mac="aa:00:00:00:00:02", port="ether7"),
            m.HostEntry(mac="aa:00:00:00:00:03", port="ether2"),
        ],
    )
    root = tg.builder.build_topology(
        [switch],
        overrides=[{"match": {"port": "ether7"}, "is_hub": True,
                    "label": "ether7 · hub"}],
    )
    sw = _find(root, "sw")
    hub = next(c for c in sw.children if c.port == "ether7" and c.children)
    assert hub.name == "ether7 · hub" and hub.discovery == "manual"
    hub_macs = {c.id for c in hub.children}
    assert hub_macs == {"aa0000000001", "aa0000000002"}
    # The device on ether2 stays a direct child of the switch.
    assert any(c.id == "aa0000000003" for c in sw.children)
    # The fanned-out devices are no longer direct children of the switch.
    assert not any(c.id in hub_macs for c in sw.children)


def test_forced_manual_link(tg, m):
    # LLDP can't see the fiber uplink; force the edge switch under the core switch via override.
    core = m.DriverResult(
        device_id="core", device_name="Core switch", device_ip="192.0.2.2",
        hosts=[m.HostEntry(mac="aa:bb:cc:00:00:20", port="sfp1")],
        leases=[m.LeaseEntry(mac="aa:bb:cc:00:00:20", ip="192.0.2.12", hostname="edge")],
    )
    root = tg.builder.build_topology(
        [core],
        overrides=[{"match": {"name": "edge"}, "link_type": "fiber", "parent": "core",
                    "port": "sfp1", "peer_port": "24"}],
    )
    edge = _find(root, "aabbcc000020")
    assert edge.link_type == "fiber" and edge.peer_port == "24" and edge.parent == "core"
