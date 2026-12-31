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
