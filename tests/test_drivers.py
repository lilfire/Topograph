"""Pure-parser tests for the controller, SSH and hypervisor drivers."""

import asyncio
from unittest.mock import AsyncMock

import pytest


def test_unifi_parse(tg):
    devices = [
        {"mac": "aa:aa:aa:00:00:01", "name": "USW-Core", "model": "USW-24",
         "ip": "192.0.2.2"},
        {"mac": "aa:aa:aa:00:00:02", "name": "UAP-Office", "model": "U6",
         "ip": "192.0.2.3",
         "uplink": {"uplink_mac": "aa:aa:aa:00:00:01", "uplink_remote_port": 5}},
    ]
    clients = [
        {"mac": "bb:bb:bb:00:00:01", "ip": "192.0.2.50", "hostname": "nas",
         "is_wired": True, "sw_mac": "aa:aa:aa:00:00:01", "sw_port": 10},
        {"mac": "cc:cc:cc:00:00:01", "ip": "192.0.2.80", "hostname": "phone",
         "is_wired": False, "ap_mac": "aa:aa:aa:00:00:02", "radio": "ng"},
    ]
    results = tg.unifi.parse_unifi(devices, clients)
    assert len(results) == 2
    core = next(r for r in results if r.device_name == "USW-Core")
    ap = next(r for r in results if r.device_name == "UAP-Office")

    assert core.hosts[0].mac == "bb:bb:bb:00:00:01" and core.hosts[0].port == "Port 10"
    assert ap.neighbors[0].remote_id == "USW-Core" and ap.neighbors[0].local_port == "5"
    assert ap.wifi[0].mac == "cc:cc:cc:00:00:01" and ap.wifi[0].band == "2.4"
    # The AP's wired/wireless client lease is captured.
    assert any(l.ip == "192.0.2.80" for l in ap.leases)


def test_omada_parse(tg):
    devices = [
        {"mac": "aa:aa:aa:00:00:01", "name": "Sw1", "model": "TL-SG", "ip": "192.0.2.2"},
        {"mac": "aa:aa:aa:00:00:02", "name": "EAP1", "ip": "192.0.2.3",
         "uplinkDeviceMac": "aa:aa:aa:00:00:01", "uplinkPort": 3},
    ]
    clients = [
        {"mac": "bb:bb:bb:00:00:01", "ip": "192.0.2.50", "name": "pc",
         "wireless": False, "switchMac": "aa:aa:aa:00:00:01", "port": 7},
        {"mac": "cc:cc:cc:00:00:01", "ip": "192.0.2.81", "name": "tab",
         "wireless": True, "apMac": "aa:aa:aa:00:00:02", "radioId": 1, "ssid": "home"},
    ]
    results = tg.omada.parse_omada(devices, clients)
    sw = next(r for r in results if r.device_name == "Sw1")
    eap = next(r for r in results if r.device_name == "EAP1")
    assert sw.hosts[0].port == "Port 7"
    assert eap.neighbors[0].remote_id == "Sw1" and eap.neighbors[0].local_port == "3"
    assert eap.wifi[0].band == "5"


def test_cisco_parse(tg):
    mac_text = """\
          Mac Address Table
-------------------------------------------

Vlan    Mac Address       Type        Ports
----    -----------       --------    -----
  10    0011.2233.4455    DYNAMIC     Gi1/0/5
  20    aabb.ccdd.eeff    DYNAMIC     Gi1/0/6
"""
    lldp_text = """\
Device ID           Local Intf     Hold-time  Capability      Port ID
core-sw             Gi1/0/1        120        B               Gi1/0/24

Total entries displayed: 1
"""
    hosts = tg.cisco.parse_mac_table(mac_text)
    assert {h.mac: h.port for h in hosts} == {
        "00:11:22:33:44:55": "Gi1/0/5",
        "aa:bb:cc:dd:ee:ff": "Gi1/0/6",
    }
    nbrs = tg.cisco.parse_lldp(lldp_text)
    assert nbrs[0].local_port == "Gi1/0/1" and nbrs[0].remote_id == "core-sw"


def test_openwrt_parse(tg):
    fdb = """\
00:11:22:33:44:55 dev lan1 master br-lan
aa:bb:cc:dd:ee:ff dev lan2 master br-lan
33:33:00:00:00:01 dev lan1 self permanent
"""
    leases = "1699999999 00:11:22:33:44:55 192.0.2.50 nas 01:00:11:22:33:44:55\n"
    hosts = tg.openwrt.parse_fdb(fdb)
    ports = {h.mac: h.port for h in hosts}
    assert ports == {"00:11:22:33:44:55": "lan1", "aa:bb:cc:dd:ee:ff": "lan2"}
    leases_parsed = tg.openwrt.parse_leases(leases)
    assert leases_parsed[0].ip == "192.0.2.50" and leases_parsed[0].hostname == "nas"


def test_openwrt_wifi_and_lldp(tg):
    wifi_text = """\
IFACE wlan0
Station cc:cc:cc:00:00:01 (on wlan0)
	signal: -55 dBm
IFACE wlan1
Station cc:cc:cc:00:00:02 (on wlan1)
"""
    clients = tg.openwrt.parse_wifi(wifi_text)
    assert {c.mac: c.ap_id for c in clients} == {
        "cc:cc:cc:00:00:01": "wlan0",
        "cc:cc:cc:00:00:02": "wlan1",
    }

    lldp_text = """\
lldp.eth0.via=LLDP
lldp.eth0.chassis.name=core-sw
lldp.eth0.port.descr=Port 1
lldp.eth1.chassis.name=edge-sw
"""
    nbrs = tg.openwrt.parse_lldp(lldp_text)
    assert {n.local_port: n.remote_id for n in nbrs} == {
        "eth0": "core-sw",
        "eth1": "edge-sw",
    }


def test_cisco_poe(tg):
    text = """\
Interface Admin  Oper       Power   Device              Class Max
--------- ------ ---------- ------- ------------------- ----- ----
Gi1/0/5   auto   on         15.4    IP Phone            3     30.0
Gi1/0/6   auto   off        0.0     n/a                 n/a   30.0
"""
    poe = tg.cisco.parse_poe(text)
    assert poe == {"Gi1/0/5": True, "Gi1/0/6": False}


def test_aruba_poe(tg):
    text = """\
Port   Power  Class  Status
-----------------------------
1/1/5  15.4   3      delivering
1/1/6  0.0    0      searching
"""
    poe = tg.arubaoscx.parse_poe(text)
    assert poe == {"1/1/5": True, "1/1/6": False}


def test_arubaoscx_parse(tg):
    mac_text = """\
MAC age-time : 300 seconds
Number of MAC addresses : 2

MAC Address          VLAN     Type        Port
--------------------------------------------------
00:11:22:33:44:55    10       dynamic     1/1/5
aa:bb:cc:dd:ee:ff    20       dynamic     1/1/6
"""
    lldp_text = """\
Port      Neighbor Port ID   Neighbor Chassis ID    Neighbor Name
1/1/1     1/1/24             00:aa:bb:cc:dd:ee      core-sw
"""
    hosts = tg.arubaoscx.parse_mac_table(mac_text)
    assert {h.mac: h.port for h in hosts} == {
        "00:11:22:33:44:55": "1/1/5",
        "aa:bb:cc:dd:ee:ff": "1/1/6",
    }
    nbrs = tg.arubaoscx.parse_lldp(lldp_text)
    assert nbrs[0].local_port == "1/1/1" and nbrs[0].remote_id == "core-sw"


def test_edgeos_reuses_openwrt_parsers(tg):
    # EdgeOS shares OpenWrt's iproute2/dnsmasq/lldpd formats.
    assert tg.edgeos.parse_fdb is tg.openwrt.parse_fdb
    hosts = tg.edgeos.parse_fdb(
        "00:11:22:33:44:55 dev eth1 master br0\n"
        "aa:bb:cc:dd:ee:ff dev eth2 master br0\n"
    )
    assert {h.mac: h.port for h in hosts} == {
        "00:11:22:33:44:55": "eth1",
        "aa:bb:cc:dd:ee:ff": "eth2",
    }
    nbrs = tg.edgeos.parse_lldp("lldp.eth0.chassis.name=core-sw\n")
    assert nbrs[0].local_port == "eth0" and nbrs[0].remote_id == "core-sw"


def test_hypervisor_parse_marks_virtual_only(tg):
    guests = [
        {"vmid": 100, "name": "home-assistant", "mac": "de:ad:be:ef:00:01"},
        {"vmid": 101, "name": "nas-vm"},
    ]
    result = tg.hypervisor.parse_guests(guests, host_node="server", device_id="pve_x")
    assert result.provides_topology is False
    assert len(result.virtual) == 2
    assert result.virtual[0].host_id == "server"
    assert result.virtual[0].mac == "de:ad:be:ef:00:01"


def test_unifi_poe_uses_measured_power(tg):
    (switch,) = tg.unifi.parse_unifi([{
        "mac": "aa:aa:aa:00:00:01",
        "port_table": [
            {"port_idx": 1, "port_poe": True, "poe_power": "5.96"},
            {"port_idx": 2, "port_poe": True, "poe_power": "0.00"},
            {"port_idx": 3, "port_poe": False, "poe_power": "0.00"},
            {"port_idx": 4, "up": True},
            {"port_idx": 5, "port_poe": True, "poe_power": "nan"},
        ],
    }], [])
    assert switch.ports["Port 1"] == {"poe": True, "poe_watts": 6.0}
    assert switch.ports["Port 2"] == {"poe": False}
    assert all("poe" not in switch.ports[f"Port {n}"] for n in (3, 4, 5) if f"Port {n}" in switch.ports)


@pytest.mark.parametrize(("name", "cls", "table"), [
    ("cisco", "CiscoDriver", "Gi1/0/5  auto  on  15.4\nGi1/0/6  auto  off  0.0"),
    ("arubaoscx", "ArubaOsCxDriver", "1/1/5  15.4  3  delivering\n1/1/6  0.0  0  searching"),
])
def test_ssh_poe_is_stored_on_ports_without_clients(tg, monkeypatch, name, cls, table):
    module = getattr(tg, name)
    monkeypatch.setattr(module, "run_commands", AsyncMock(return_value={module.CMD_POE: table}))
    driver = getattr(module, cls)(None, {"host": "192.0.2.2", "username": "test"})
    result = asyncio.run(driver.async_fetch())
    assert not result.hosts
    assert [f["poe"] for f in result.ports.values()] == [True, False]
    # The table does not say whether its watts are measured.
    assert all("poe_watts" not in f for f in result.ports.values())
