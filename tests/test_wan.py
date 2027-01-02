"""Port evidence, routing, and independent placement rules."""

import pytest


def topology(tg, *results, placements=None):
    observed = [tg.models.Observation("192.0.2.1", "Route", role="Router")]
    root = tg.builder.build_topology(
        list(results), observations=observed, placements=placements
    )
    return {n.id: n for n in root.walk()}


def test_port_roles_survive_independent_updates(tg):
    from topograph.placements import update_placements

    sw = tg.models.DriverResult("edge", ports={"17": {"up": True}, "20": {"up": False}})
    saved = {"edge": {"rack_unit": 2}}

    def set_port(port, mode, **options):
        update_placements(
            saved,
            {},
            {"node_id": "edge", "wan_port": dict(port=port, mode=mode, **options)},
        )

    set_port("17", "wan", name="Primary", medium="fiber")
    set_port("20", "wan", name="Backup")
    ports = topology(tg, sw, placements=saved)["edge"].to_dict()["ports"]
    assert ports["17"]["wan"] == "manual" and ports["17"]["medium_override"] == "fiber"
    assert ports["20"]["name"] == "Backup" and ports["20"]["up"] is False
    set_port("17", "auto", medium=None)
    assert saved == {
        "edge": {"rack_unit": 2, "wan_ports": {"20": {"mode": "wan", "name": "Backup"}}}
    }
    sw.reachable = False
    assert "up" not in topology(tg, sw, placements=saved)["edge"].ports["20"]
    with pytest.raises(ValueError):
        set_port(" ", "wan")


def test_route_requires_router_and_lan_suppresses_detection(tg):
    gw = tg.models.DriverResult("gw", device_ip="192.0.2.1")
    sw = tg.models.DriverResult("sw", device_ip="192.0.2.2")
    for device in (gw, sw):
        device.port("outside", route=True, slot="ether8", up=True)
    nodes = topology(tg, gw, sw)
    assert nodes["gw"].ports["outside"]["wan"] == "route"
    assert "wan" not in nodes["sw"].ports["outside"]
    prefs = {"gw": {"wan_ports": {"outside": {"mode": "lan"}}}}
    assert "wan" not in topology(tg, gw, placements=prefs)["gw"].ports["outside"]
    assert "wan" not in gw.ports["outside"]


def test_transit_needs_unique_gateway_mac_in_matching_branch(tg):
    m = tg.models
    mac = "00:00:5e:00:53:01"
    gw = m.DriverResult(
        "gw", device_ip="192.0.2.1", neighbors=[m.NeighborEntry("eth5", "sw", "51")]
    )
    gw.port("eth5", route=True, vlan=55)
    gw.gateway_macs["eth5"] = mac
    sw = m.DriverResult("sw", hosts=[m.HostEntry(mac, "17"), m.HostEntry(mac, "51")])
    nodes = topology(tg, gw, sw)
    assert "wan" not in nodes["gw"].ports["eth5"]
    assert nodes["gw"].ports["eth5"]["egress"]
    assert nodes["sw"].ports["17"]["wan"] == "gateway"
    assert nodes["sw"].ports["17"]["vlan"] == 55
    prefs = {"gw": {"wan_ports": {"eth5": {"mode": "lan"}}}}
    assert not topology(tg, gw, sw, placements=prefs)["sw"].ports
    sw.hosts.append(m.HostEntry(mac, "19"))
    assert all("wan" not in p for p in topology(tg, gw, sw)["sw"].ports.values())


def test_no_internet_from_access_point_default_wan_list(tg):
    ap = tg.models.DriverResult("ap", device_model="cAP")
    ap.port("ether1", route=True, wan_list=True, up=True)
    assert "wan" not in topology(tg, ap)["ap"].ports["ether1"]


def test_vlan_pppoe_and_main_table_only(tg):
    gw = tg.models.DriverResult("gw", ports={"isp": {}, "lan": {}})
    default = {"dst-address": "0.0.0.0/0", "active": True}
    tg.mikrotik._resolve_routes(
        gw,
        [
            dict(default, gateway="dial"),
            dict(default, gateway="lan", active=False),
            {**default, "gateway": "lan", "routing-table": "lab"},
            {**default, "gateway": "lan", "dst-address": "192.0.2.0/24"},
        ],
        [],
        [
            {"name": "dial", "interface": "tagged"},
            {"name": "tagged", "interface": "isp", "vlan-id": 7},
        ],
    )
    assert gw.ports == {"isp": {"route": True, "vlan": 7}, "lan": {}}
    tg.mikrotik._resolve_routes(
        gw,
        [dict(default, gateway="192.0.2.254")],
        [
            {
                "address": "192.0.2.254",
                "interface": "isp",
                "mac-address": "00:00:5E:00:53:01",
            }
        ],
        [],
    )
    assert gw.gateway_macs["isp"] == "00:00:5e:00:53:01"
    assert "192.0.2.254" not in str(gw.ports)


def test_ssh_port_sources(tg):
    from topograph.discovery import port_status as ps

    gw = tg.models.DriverResult("gw")
    ps.linux_ports(
        gw,
        {
            ps.LINKS: "2: eth3: <UP,LOWER_UP>\n3: eth3.42@eth3: <UP>\n4: lo: <UP>",
            ps.DEFAULT4: "default via 192.0.2.254 dev eth3.42",
            ps.NEIGHBORS: "192.0.2.254 dev eth3.42 lladdr 00:00:5e:00:53:02 REACHABLE",
        },
    )
    assert gw.ports == {"eth3": {"up": True, "vlan": 42, "route": True}}
    assert gw.gateway_macs == {"eth3": "00:00:5e:00:53:02"}
    sw = tg.models.DriverResult("sw")
    ps.switch_ports(
        sw,
        {
            "status": "Gi1/0/4 connected\nGi1/0/6 notconnect",
            "route": "0.0.0.0/0 via 192.0.2.254, GigabitEthernet1/0/4",
        },
        "status",
        "route",
    )
    assert sw.ports["Gi1/0/4"]["route"] and not sw.ports["Gi1/0/6"]["up"]


def test_controller_wan_flags_do_not_promote_every_uplink(tg):
    device = {"mac": "00:00:5e:00:53:04", "name": "edge"}
    (unifi,) = tg.unifi.parse_unifi(
        [
            {
                **device,
                "wan1": {"ifname": "eth4"},
                "port_table": [
                    {"port_idx": 5, "ifname": "eth4"},
                    {"port_idx": 2, "up": True},
                ],
            }
        ],
        [],
    )
    (omada,) = tg.omada.parse_omada(
        [
            {
                **device,
                "portList": [
                    {"portId": 5, "isWan": True},
                    {"portId": 2, "linkStatus": True},
                ],
            }
        ],
        [],
    )
    for source in (unifi, omada):
        ports = topology(tg, source)[source.device_id].ports
        assert ports["Port 5"]["wan"] == "explicit"
        assert ports["Port 2"] == {"up": True}


def test_poe_belongs_to_the_port_and_reaches_its_client(tg):
    m = tg.models
    mac = "00:00:5e:00:53:10"
    sw = m.DriverResult("edge", hosts=[m.HostEntry(mac, "1")], ports={
        "1": {"up": True, "poe": True, "poe_watts": 6.2},
        "2": {"up": False, "poe": True},
        "3": {"up": True},
    })
    nodes = topology(tg, sw)
    client = next(n for n in nodes.values() if n.mac == mac)
    assert client.poe is True
    assert nodes["edge"].ports["2"]["poe"] is True  # no client needed
    assert "poe" not in nodes["edge"].ports["3"]
    sw.ports["1"] = {"up": True, "poe": False}
    assert next(n for n in topology(tg, sw).values() if n.mac == mac).poe is False
    sw.ports["1"] = {"up": True, "poe": True, "poe_watts": 6.2}
    sw.reachable = False
    nodes = topology(tg, sw)
    assert not {"poe", "poe_watts"} & set(nodes["edge"].ports["1"])
    assert all(n.poe is None for n in nodes.values())
