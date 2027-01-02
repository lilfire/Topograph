"""Synthetic network sightings; no Home Assistant registry or live network."""

import asyncio
import struct
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock


def test_advertised_hp_switch_and_forwarding_table(tg):
    from topograph.access import suggested_driver

    m = tg.models
    hp = "00:00:5e:00:53:04"
    endpoint = "00:00:5e:00:53:05"
    uplink = "sfp-sfpplus3"
    core = m.DriverResult(
        "core", device_model="CRS-test", port_count=49,
        hosts=[m.HostEntry(hp, uplink), m.HostEntry(endpoint, uplink, "1G")],
        ports={uplink: {"poe": True}},
        leases=[m.LeaseEntry(endpoint, "192.0.2.5", "Office")],
        neighbor_hints=[m.Observation("192.0.2.4", "Neighbor", mac=hp, name="J9660A", vendor="HP")],
        neighbors=[m.NeighborEntry(uplink, "J9660A", shared_segment=True)],
    )
    root = tg.builder.build_topology([core], observations=[])
    [switch] = root.children[0].children
    assert switch.role == "Switch" and switch.name == switch.model == "HP 1810-48G"
    painted = tg.builder.build_topology(
        [core], observations=[], placements={switch.id: {"face_color": "#20252a"}}
    )
    assert painted.children[0].children[0].to_dict()["face_color"] == "#20252a"
    assert "face_color" not in switch.to_dict()
    assert switch.port == uplink and switch.peer_port is None
    assert switch.port_count == 48 and suggested_driver(switch) == "snmp"
    [client] = switch.children
    assert (client.name, client.ip, client.parent) == ("Office", "192.0.2.5", switch.id)
    assert client.discovery == "inferred" and client.link_type == "unknown"
    assert client.status == "up" and client.port is client.speed is client.poe is None

    # A managed source now reports its own forwarding table.
    managed = m.DriverResult(
        "edge", device_ip="192.0.2.4", device_name="Storage switch",
        hosts=[m.HostEntry(endpoint, "port21", "100M")],
        neighbors=[m.NeighborEntry("51", "core")],
    )
    root = tg.builder.build_topology([managed, core], observations=[])
    [switch] = root.children[0].children
    assert (switch.name, switch.port, switch.peer_port) == ("Storage switch", uplink, "51")
    [client] = switch.children
    assert (client.parent, client.port, client.speed) == ("edge", "port21", "100M")
    assert client.discovery == "resolved"

    managed.hosts.clear()
    root = tg.builder.build_topology([core, managed], observations=[])
    [client] = root.children[0].children[0].children
    assert client.parent == "edge" and client.port is None and client.name == "Office"
    assert client.discovery == "inferred"
    manual = {client.id: {"link": {"parent": "edge", "port": "port7", "type": "eth"}}}
    root = tg.builder.build_topology([core, managed], observations=[], placements=manual)
    [client] = root.children[0].children[0].children
    assert client.manual_link and client.port == "port7"


def test_snmp_switch_identifies_itself_even_with_a_different_lldp_mac(tg):
    m = tg.models
    host = "192.0.2.44"
    sw = m.DriverResult(
        "edge", device_ip=host, device_name="Lab", device_model="HP V1810-48G, firmware",
        hosts=[m.HostEntry("00:00:5e:00:53:aa", "7")],
    )
    core = m.DriverResult(
        "core", device_model="CRS-test", port_count=49,
        neighbor_hints=[m.Observation(host, "Neighbor", name="J9660A", mac="00:00:5e:00:53:01")],
        neighbors=[m.NeighborEntry("sfp1", "J9660A", "51")],
    )
    root = tg.builder.build_topology(
        [core, sw], observations=[m.Observation(host, "ARP", mac="00:00:5e:00:53:02")],
    )
    [edge] = [n for n in root.walk() if n.ip == host]
    assert (edge.name, edge.model, edge.role, edge.port_count) == ("Lab", "HP 1810-48G", "Switch", 48)
    assert (edge.parent, edge.peer_port, edge.children[0].port) == ("core", "51", "7")


def test_virtual_override_preserves_measured_port(tg):
    m = tg.models
    result = m.DriverResult("edge", hosts=[m.HostEntry("00:00:5e:00:53:04", "7")])
    for flag in (True, False, None):
        placement = {"00005e005304": {"is_vm": flag, "icon": "camera", "device_type": "tablet"}}
        root = tg.builder.build_topology([result], placements=placement)
        [node] = root.children[0].children
        assert node.to_dict().get("is_vm") is flag
        assert node.to_dict()["icon"] == "camera"
        assert node.to_dict()["device_type"] == "tablet"
        assert node.link_type == "eth" and node.port == "7" and node.parent == "edge"


def test_multiple_switches_do_not_claim_each_others_clients(tg):
    m = tg.models
    macs = [f"00:00:5e:00:53:0{i}" for i in range(1, 4)]
    core = m.DriverResult(
        "core", hosts=[m.HostEntry(mac, "port1") for mac in macs],
        neighbor_hints=[
            m.Observation(f"192.0.2.{i}", "Neighbor", mac=mac, name="J9660A")
            for i, mac in enumerate(macs[:2], 1)
        ],
    )
    root = tg.builder.build_topology([core], observations=[])
    assert len(root.children[0].children) == 3
    assert all(n.parent == "core" and n.port == "port1" for n in root.children[0].children)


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


def test_android_tv_and_cast_share_one_port_in_any_order(tg):
    m = tg.models
    mac, ip = "00:00:5e:00:53:01", "192.0.2.10"
    source = m.DriverResult("edge", hosts=[m.HostEntry(mac, "7")],
                            leases=[m.LeaseEntry(mac, ip, "Studio")])
    remote = tg.local._mdns_observation(
        ip, "_androidtvremote2._tcp.local.", "Lab._androidtvremote2._tcp.local.", {}
    )
    cast = tg.local._mdns_observation(
        ip, "_googlecast._tcp.local.", "Lab._googlecast._tcp.local.", {b"md": b"55PUS1234/12"}
    )
    for sightings in ([cast, remote], [remote, cast]):
        [switch] = tg.builder.build_topology([source], observations=sightings).children
        [device] = switch.children
        assert (device.role, device.model, device.port) == ("Android TV", "55PUS1234/12", "7")
        assert device.name == "Studio"


def test_ssdp_sender_uses_transport_metadata_only(tg):
    sender = tg.local._ssdp_sender
    assert sender({"_host": "192.0.2.4"}) == "192.0.2.4"
    assert sender({"_remote_addr": ("192.0.2.3", 1900), "_host": "192.0.2.4"}) == "192.0.2.3"
    assert sender({"HOST": "192.0.2.4", "_local_addr": ("192.0.2.4", 1900)}) is None
    for remote in (
        (), "192.0.2.4", (42, 1900), ("::1", 1900, 0, 0),
        ("127.0.0.1", 1900), ("239.255.255.250", 1900),
    ):
        assert sender({"_remote_addr": remote}) is None


def test_ssdp_other_interface_keeps_one_device_on_measured_port(tg, monkeypatch):
    m = tg.models
    changes = SimpleNamespace(ALIVE=object(), BYEBYE=object())
    monkeypatch.setitem(
        sys.modules, "homeassistant.components.ssdp", SimpleNamespace(SsdpChange=changes)
    )
    listener = tg.local.LocalDiscovery(SimpleNamespace(loop=Mock()), AsyncMock())
    ip, other = "192.0.2.10", "192.0.2.20"
    mac = "00:00:5e:00:53:01"
    info = SimpleNamespace(
        ssdp_usn="uuid:lab",
        ssdp_st="upnp:rootdevice",
        ssdp_headers={},
        ssdp_location=f"http://{other}/description.xml",
        upnp={"friendlyName": "Unrelated", "deviceType": "InternetGatewayDevice", "modelNumber": "Lab-1"},
    )
    listener._ssdp(info, changes.ALIVE)
    assert not listener._records
    info.ssdp_headers = {"_remote_addr": (ip, 1900)}
    listener._ssdp(info, changes.ALIVE)
    [(item, _)] = listener._records.values()
    assert item == m.Observation(ip, "SSDP")
    source = m.DriverResult(
        "edge", hosts=[m.HostEntry(mac, "7")], leases=[m.LeaseEntry(mac, ip, "Lab")]
    )
    [switch] = tg.builder.build_topology([source], observations=[item]).children
    [device] = switch.children
    assert (device.mac, device.ip, device.name, device.port) == (mac, ip, "Lab", "7")
    assert "SSDP" in device.observed_via

    # An independent sighting at the advertised address stays independent.
    other_item = m.Observation(other, "ARP", mac="00:00:5e:00:53:02")
    tree = tg.builder.build_topology([source], observations=[item, other_item])
    [peer] = [n for n in tree.walk() if n.ip == other]
    assert peer.observed_via == ["ARP"] and peer.status is None

    for location in (None, "http://[invalid", "http://lab.local/"):
        info.ssdp_location = location
        listener._ssdp(info, changes.ALIVE)
        [(updated, _)] = listener._records.values()
        assert updated == item
    info.ssdp_location = f"http://{ip}/description.xml"
    listener._ssdp(info, changes.ALIVE)
    [(updated, _)] = listener._records.values()
    assert updated.ip == ip and updated.name == "Unrelated" and updated.role == "Router"
    assert updated.model == "Lab-1"
    listener._ssdp(SimpleNamespace(ssdp_usn=info.ssdp_usn), changes.BYEBYE)
    assert not listener._records


def test_generic_dhcp_names_use_prefix_owner_and_preserve_manual_names(tg, monkeypatch):
    m = tg.models
    monkeypatch.setattr(tg.builder, "lookup_vendor", lambda mac: "Demo Industrial Ltd" if mac else None)
    macs = ["00:00:5e:00:53:01", "00:00:5e:00:53:02"]
    ap = m.DriverResult(
        "ap", wifi=[m.WifiEntry(mac, "radio") for mac in macs],
        leases=[m.LeaseEntry(mac, f"192.0.2.{i}", "espressif") for i, mac in enumerate(macs, 1)],
    )
    a, b = tg.builder.build_topology([ap], observations=[]).children[0].children
    assert a.name == "Demo 5301" and b.name == "Demo 5302"
    assert a.vendor == "Demo Industrial Ltd" and a.to_dict()["name_from_vendor"]
    tree = tg.builder.build_topology([ap], observations=[], placements={a.id: {"name": "Lab"}})
    renamed = tree.children[0].children[0]
    assert renamed.name == "Lab" and "name_from_vendor" not in renamed.to_dict()


def test_cu2_needs_both_hostname_and_mac_owner(tg, monkeypatch):
    m = tg.models
    mac, ip = "00:00:5e:00:53:03", "192.0.2.3"
    sw = m.DriverResult("edge", hosts=[m.HostEntry(mac, "8")],
                        leases=[m.LeaseEntry(mac, ip, "CU2-Lab.local.")])

    def device(owner, placements=None):
        monkeypatch.setattr(tg.builder, "lookup_vendor", lambda addr: owner if addr == mac else None)
        advert = m.Observation(ip, "SSDP", vendor="Verisure")
        tree = tg.builder.build_topology([sw], observations=[advert], placements=placements)
        return tree.children[0].children[0]

    assert device("Demo").product is None
    unit = device("Securitas Direct AB")
    assert unit.to_dict()["product"] == "verisure-cu2"
    assert unit.name_from_vendor and unit.name == "CU2-Lab.local."
    assert (unit.ip, unit.port) == (ip, "8")
    renamed = device("Verisure", {unit.id: {"name": "Studio", "icon": "sensor"}})
    assert renamed.product == unit.product and not renamed.name_from_vendor
    assert (renamed.name, renamed.icon) == ("Studio", "sensor")
    for name in ("cu2-", "cu2x-lab", "other-cu2-lab", "camera", None):
        sw.leases[0].hostname = name
        assert device("Securitas Direct AB").product is None


def test_product_announcements_beat_generic_dhcp_in_either_order(tg):
    m = tg.models
    mac, ip = "a0:20:a6:00:00:01", "192.0.2.10"
    sw = m.DriverResult("sw", hosts=[m.HostEntry(mac, "1")],
                        leases=[m.LeaseEntry(mac, ip, "ESP_000001")])
    esp = tg.local._mdns_observation(
        ip, "_esphomelib._tcp.local.", "esp._esphomelib._tcp.local.",
        {b"friendly_name": b"Lab meter", b"project_name": b"Demo.Power"},
    )
    product = m.Observation(ip, "SSDP", vendor="Demo")
    for observations in ([esp, product], [product, esp]):
        item = tg.builder.build_topology([sw], observations=observations).children[0].children[0]
        assert item.name == "Lab meter" and item.model == "Demo.Power"
        assert item.vendor == "Demo" and item.port == "1" and not item.name_from_vendor
    model = m.Observation(ip, "SSDP", model="Smart meter")
    item = tg.builder.build_topology([sw], observations=[model]).children[0].children[0]
    assert item.name == "Smart meter"
    sw.leases[0].hostname = "Workshop"
    item = tg.builder.build_topology([sw], observations=[esp]).children[0].children[0]
    assert item.name == "Workshop"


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


def _request(mac, address, *, opcode=1, packet_type=1, source=None):
    from ipaddress import IPv4Address

    sender = bytes.fromhex(mac.replace(":", ""))
    data = struct.pack("!HHBBH6s4s6s4s", 1, 0x0800, 6, 4, opcode, sender,
                       IPv4Address(address).packed, bytes(6), IPv4Address("192.0.2.1").packed)
    return data, ("eth0", 0x0806, packet_type, 1, source or sender)


def test_arp_only_uses_the_broadcast_sender(tg):
    read = tg.local._arp_sender
    mac = "00:00:5e:00:53:08"
    ip = "192.0.2.8"
    data, addr = _request(mac, ip)
    assert read(data, addr) == (mac, ip)
    assert read(data[:-1], addr) is None
    assert read(data, ()) is None
    assert read(*_request(mac, "0.0.0.0")) is None
    assert read(*_request(mac, ip, packet_type=4)) is None
    assert read(*_request(mac, ip, opcode=2)) is None
    assert read(*_request(mac, ip, source=bytes(6))) is None
    assert read(*_request("01:00:5e:00:53:08", ip)) is None


def test_arp_shared_port_and_freshness(tg, monkeypatch):
    m = tg.models
    mac, other, unknown = [f"00:00:5e:00:53:0{i}" for i in (1, 2, 3)]
    ip, alt = "192.0.2.8", "192.0.2.9"
    loop, sock = Mock(), Mock()
    sock.fileno.return_value = 23
    factory = Mock(return_value=sock)
    monkeypatch.setattr(tg.local, "socket", SimpleNamespace(
        socket=factory, AF_PACKET=17, SOCK_DGRAM=2, htons=lambda n: n,
    ))
    now = 1000
    monkeypatch.setattr(tg.local, "monotonic", lambda: now)
    source = m.DriverResult("edge", hosts=[m.HostEntry(a, "7") for a in (mac, other)])
    hass = SimpleNamespace(loop=loop, data={tg.const.DOMAIN: {
        "sw": SimpleNamespace(local=None, map_node_id=None, results=[source]),
    }}, bus=Mock(), async_add_executor_job=AsyncMock(return_value=[]))
    coord = tg.coordinator.TopographCoordinator(hass, [], poll_interval=30, grace_period=30)
    coord.hass = hass
    listener = coord.local = tg.local.LocalDiscovery(hass, AsyncMock())

    def poll(*frames):
        if frames:
            sock.recvfrom.side_effect = [*frames, BlockingIOError()]
            loop.add_reader.call_args.args[1]()
        data = asyncio.run(coord._async_update_data())
        assert data["summary"]["arp_listener"] == listener.arp_status
        clients = data["tree"]["children"][0]["children"]
        assert len(clients) == 2 and all(c["port"] == "7" for c in clients)
        return {c["mac"]: c.get("ip") for c in clients}

    assert poll() == {mac: None, other: None}
    factory.assert_called_once_with(17, 2, 0x0806)
    assert listener.arp_status == "listening"
    assert poll(_request(unknown, alt), _request(mac, ip)) == {mac: ip, other: None}
    assert set(listener._senders) == {mac}
    loop.call_later.assert_called_once()
    assert poll(_request(other, ip)) == {mac: None, other: None}
    now += 301
    assert poll(_request(mac, ip), _request(mac, alt)) == {mac: None, other: None}
    now += 301
    assert poll(_request(mac, ip)) == {mac: ip, other: None}
    now += 301
    assert poll() == {mac: None, other: None}
    source.leases = [m.LeaseEntry(other, ip)]
    assert poll(_request(mac, ip)) == {mac: None, other: ip}
    source.leases.append(m.LeaseEntry(mac, alt))
    assert poll(_request(mac, ip)) == {mac: alt, other: ip}
    assert listener.arp_status == "idle"
    loop.remove_reader.assert_called_once_with(23)
    sock.close.assert_called_once()
    source.leases.clear()
    assert poll() == {mac: None, other: None}
    listener.close()
    assert sock.close.call_count == 2


def test_arp_unavailable_does_not_block_map(tg, monkeypatch):
    factory = Mock(side_effect=PermissionError())
    monkeypatch.setattr(tg.local, "socket", SimpleNamespace(
        socket=factory, AF_PACKET=17, SOCK_DGRAM=2, htons=lambda n: n,
    ))
    listener = tg.local.LocalDiscovery(SimpleNamespace(loop=Mock()), AsyncMock())
    host = tg.models.HostEntry("00:00:5e:00:53:04", "7")
    root = tg.builder.build_topology([tg.models.DriverResult("edge", hosts=[host])])
    for _ in range(2):
        listener.fill_missing_ips(root)
        assert listener.arp_status == "unavailable"
        assert root.children[0].children[0].ip is None
    factory.assert_called_once()
    listener.close()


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


def test_port_mac_identifies_the_peer_and_keeps_shared_access_clients(tg):
    m = tg.models
    port_mac = "00:00:5e:00:53:40"
    clients = ["00:00:5e:00:53:41", "00:00:5e:00:53:42"]
    core = m.DriverResult("core", device_mac="00:00:5e:00:53:43", port_count=48,
                          interface_macs={port_mac}, neighbors=[m.NeighborEntry("sfp1", "edge")])
    edge = m.DriverResult("edge", hosts=[m.HostEntry(port_mac, "25"),
                                         *(m.HostEntry(mac, "4") for mac in clients)])
    for sources in ([core, edge], [edge, core]):
        root = tg.builder.build_topology(sources, observations=[])
        [switch] = root.children
        [peer] = switch.children
        assert (peer.id, peer.port, peer.peer_port) == ("edge", "sfp1", "25")
        assert [(n.mac, n.port) for n in peer.children] == [(mac, "4") for mac in clients]


def test_ip_only_announcements_survive_source_without_mac(tg):
    m = tg.models
    source = m.DriverResult("edge", device_ip="192.0.2.1")
    hints = [m.Observation("192.0.2.1", "Route"), m.Observation("192.0.2.2", "mDNS", name="Test")]
    tree = tg.builder.build_topology([source], observations=hints)
    assert not tree.source_macs
    assert tree.children[1].name == "Test"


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
