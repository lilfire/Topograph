"""Exercise saved port measurements using serialized snapshots, without HA."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

MAC = "00:00:5e:00:53:08"
IP = "192.0.2.8"
KEY = MAC.replace(":", "")


@pytest.fixture
def history(tg):
    store = SimpleNamespace(async_delay_save=Mock(), async_save=AsyncMock(), async_load=AsyncMock())
    return tg.coordinator.PortHistory(store, 30)


def _sample(tg, history, stamp, port=None, link="eth", observations=(), placements=None):
    m = tg.models
    source = m.DriverResult("edge", sampled_at=stamp)
    if port:
        source.leases = [m.LeaseEntry(MAC, IP, "Tablet")]
        if link == "wifi":
            source.wifi = [m.WifiEntry(MAC, port, band="5")]
        else:
            source.hosts = [m.HostEntry(MAC, port)]
    root = tg.builder.build_topology([source], observations=list(observations), placements=placements)
    history.apply(root, [source], placements or {})
    return root


@pytest.mark.parametrize(("link", "port"), [("eth", "7"), ("wifi", "radio-1")])
def test_history_survives_restart_and_passive_data_cannot_refresh_it(tg, history, link, port):
    stamp = int(time.time()) - 86400
    _sample(tg, history, stamp, port, link)
    history.store.async_delay_save.assert_called_once()
    asyncio.run(history.async_flush())
    snapshot = json.loads(json.dumps(history.store.async_save.await_args.args[0]))
    store = history.store
    store.async_load.return_value = snapshot
    restored = tg.coordinator.PortHistory(store, 30)
    asyncio.run(restored.async_load())
    for observations in ([], [tg.models.Observation(IP, "Router ARP", mac=MAC)], []):
        root = _sample(tg, restored, stamp+5000, observations=observations)
        [node] = root.children[0].children
        assert (node.id, node.link_type, node.port, node.last_seen) == (KEY, link, port, stamp)
        assert node.discovery == "stale" and node.status is None
        assert node.to_dict()["last_seen"] == stamp
        assert restored.records[MAC]["last_seen"] == stamp
        assert tg.coordinator.TopographCoordinator._summarise(root, [])["online"] == 1
    assert not restored.scheduled


def test_history_preserves_alarm_detection_and_manual_names(tg, history):
    stamp = int(time.time()) - 120
    _sample(tg, history, stamp, "8")
    history.records[MAC].update(name="cu2-lab", product="verisure-cu2", name_from_vendor=True)
    restored = _sample(tg, history, stamp+30).children[0].children[0]
    assert restored.product == "verisure-cu2" and restored.name_from_vendor
    root = _sample(tg, history, stamp+60, placements={KEY: {"name": "Studio"}})
    renamed = root.children[0].children[0]
    assert renamed.product == "verisure-cu2" and renamed.name == "Studio" and not renamed.name_from_vendor


def test_port_refresh_does_not_renew_a_previous_address(tg, history, monkeypatch):
    stamp = int(time.time()) - 1000
    _sample(tg, history, stamp, "1")
    history.records[MAC].pop("ip_seen")  # Previous storage format.
    m = tg.models
    switch = m.DriverResult("edge", sampled_at=stamp + 900, hosts=[m.HostEntry(MAC, "2")])

    def poll():
        root = tg.builder.build_topology([switch], observations=[])
        history.apply(root, [switch], {})
        return root.children[0].children[0].to_dict()

    node = poll()
    assert node["port"] == "2" and node["status"] == "up" and "ip" not in node
    assert node["last_ip"] == IP and node["last_ip_seen"] == stamp
    assert history.records[MAC]["last_seen"] == stamp + 900
    monkeypatch.setattr(time, "time", lambda: stamp + history.retention + 1)
    assert "last_ip" not in poll() and history.records[MAC]["ip"] is None


def test_movement_manual_override_and_expiry(tg, history, monkeypatch):
    stamp = int(time.time()) - 4000
    _sample(tg, history, stamp, "1")
    _sample(tg, history, stamp+1000, "2")
    assert history.records[MAC]["port"] == "2"
    history.store.async_delay_save.assert_called_once()
    placement = {KEY: {"link": {"type": "eth", "port": "3", "parent": "edge"}}}
    root = _sample(tg, history, stamp+2000, "2", placements=placement)
    [node] = root.children[0].children
    assert node.port == "3" and node.manual_link
    assert history.records[MAC]["last_seen"] == stamp+1000
    saved = {KEY: {"rack_unit": 4, "is_vm": True, "face_color": "#454545",
                   "icon": "server", "device_type": "tablet", "location": "Lab", "drive_bays": 6,
                   "vm_host": True, "docker_host": True, "vm_display": "names", "docker_display": "hidden",
                   "drive_columns": 3, "guest_position": "above"}}
    root = _sample(tg, history, stamp+3000, placements=saved)
    [prior] = root.children[0].children
    assert prior.port == "2" and prior.rack_unit == 4 and prior.is_vm
    assert prior.face_color == "#454545"
    assert prior.to_dict()["icon"] == "server"
    assert prior.to_dict()["device_type"] == "tablet"
    assert prior.to_dict()["location"] == "Lab"
    assert prior.to_dict()["drive_bays"] == 6
    assert prior.to_dict()["drive_columns"] == 3 and prior.to_dict()["guest_position"] == "above"
    assert prior.to_dict()["vm_display"] == "names" and prior.to_dict()["docker_display"] == "hidden"
    assert prior.to_dict()["vm_host"] and prior.to_dict()["docker_host"]
    monkeypatch.setattr(time, "time", lambda: stamp + 31*86400)
    root = _sample(tg, history, stamp+4000)
    assert not history.records and not root.children[0].children


def test_no_false_attachment_on_reused_ip_or_active_announcement(tg, history):
    stamp = int(time.time()) - 400
    _sample(tg, history, stamp, "5")
    other = tg.models.Observation(IP, "mDNS", mac="00:00:5e:00:53:09")
    root = _sample(tg, history, stamp+100, observations=[other])
    [old] = root.children[0].children
    assert old.mac == MAC and old.ip is None and old.last_ip is None
    assert root.children[1].mac == other.mac and root.children[1].port is None
    current = tg.models.Observation(IP, "SSDP", mac=MAC)
    root = _sample(tg, history, stamp+200, observations=[current])
    assert not root.children[0].children and root.children[1].status == "up"
    assert history.records[MAC]["last_seen"] == stamp


@pytest.mark.parametrize("arp", [True, False])
def test_known_uplink_blocks_grace_and_port_history_on_both_ends(tg, history, arp):
    m = tg.models
    coord = tg.coordinator.TopographCoordinator(None, [], poll_interval=30, grace_period=300)
    now = int(time.time())
    other = "00:00:5e:00:53:09"
    # The transit ports initially look like client ports during partial setup.
    core = m.DriverResult("core", port_count=48, hosts=[m.HostEntry(other, "sfp2")], sampled_at=now)
    edge = m.DriverResult("edge", hosts=[m.HostEntry(MAC, "25")], sampled_at=now)
    rows = [core, edge]
    root = tg.builder.build_topology(rows, observations=[])
    coord._apply_stale(root)
    history.apply(root, rows, {})
    assert set(history.records) == {MAC, other}
    core.neighbors = [m.NeighborEntry("sfp2", "edge", "25")]
    observations = [m.Observation(IP, "Router ARP", mac=MAC)] if arp else []
    for _ in range(2):
        root = tg.builder.build_topology(rows, observations=observations)
        assert not coord._apply_stale(root)["stale"]
        history.apply(root, rows, {})
        [child] = root.children[0].children
        assert (child.id, child.port, child.peer_port) == ("edge", "sfp2", "25")
        assert not child.children
        assert not any(n.mac in (MAC, other) and n.port for n in root.walk())
    # A fresh access-port measurement must take priority over the old row.
    edge.hosts = [m.HostEntry(MAC, "9")]
    root = tg.builder.build_topology(rows, observations=[])
    history.apply(root, rows, {})
    assert history.records[MAC]["port"] == "9"
    assert next(n for n in root.walk() if n.mac == MAC).status == "up"


def test_interface_macs_do_not_return_as_clients_on_unrelated_ports(tg, history):
    m = tg.models
    now = int(time.time())
    old = _sample(tg, history, now-100, "3")
    coord = tg.coordinator.TopographCoordinator(None, [], poll_interval=30, grace_period=300)
    coord._apply_stale(old)
    other = "00:00:5e:00:53:09"
    edge = m.DriverResult("edge", hosts=[m.HostEntry(other, "3")], sampled_at=now)
    core = m.DriverResult("core", interface_macs={MAC})
    for observations in ([], [m.Observation(IP, "ARP", mac=MAC)]):
        root = tg.builder.build_topology([edge, core], observations=observations)
        coord._apply_stale(root)
        history.apply(root, [edge, core], {})
        assert [n.mac for n in root.walk() if n.mac] == [other]
        assert "source_macs" not in root.to_dict() and "uplinks" not in root.to_dict()
        assert not root.excludes_client(other, "edge", "3", "eth")


def test_address_alone_never_creates_port_history(tg, history):
    hint = tg.models.Observation(IP, "ARP", mac=MAC)
    root = _sample(tg, history, int(time.time()), observations=[hint])
    assert not history.records and not history.scheduled
    assert root.children[1].port is None and root.children[1].status is None


def test_combined_map_grace_then_history_then_fresh_link(tg, history):
    coord = tg.coordinator.TopographCoordinator
    hass = SimpleNamespace(data={}, bus=SimpleNamespace(async_fire=Mock()))
    local = coord(hass, [], poll_interval=30, grace_period=300)
    local.hass, local.history = hass, history
    hint = tg.models.Observation(IP, "Router ARP", mac=MAC)
    local.local = tg.local.LocalDiscovery(hass, AsyncMock())
    local.local.async_collect = AsyncMock(return_value=[hint])
    driver = SimpleNamespace(startup_result=None, async_fetch=AsyncMock())
    source = coord(hass, [driver], poll_interval=60, grace_period=300)
    source.map_node_id = "saved-switch"
    hass.data[tg.const.DOMAIN] = {"local": local, "managed": source}

    def poll(port):
        hosts = [tg.models.HostEntry(MAC, port)] if port else []
        driver.async_fetch.return_value = tg.models.DriverResult("edge", hosts=hosts)
        source.results = asyncio.run(source._safe_fetch(driver))

    def refresh():
        data = asyncio.run(local._async_update_data())
        [node] = data["index"]["saved-switch"].children
        return node

    poll("5")
    assert refresh().status == "up"
    stamp = source.results[0].sampled_at
    poll(None)
    assert refresh().status == "warn"
    local._last_seen[KEY] -= 301
    for _ in range(2):
        cached = refresh()
        assert cached.status is None and cached.discovery == "stale"
        assert cached.last_seen == stamp and cached.port == "5"
    poll("9")
    fresh = refresh()
    assert fresh.status == "up" and fresh.port == "9" and fresh.last_seen is None


@pytest.mark.parametrize("in_grace", [True, False])
def test_forget_one_missing_device_and_rediscover_it(tg, history, in_grace):
    """A retained lease and a second device of the same name are independent."""
    m = tg.models
    stamp = int(time.time()) - 600
    other = "00:00:5e:00:53:09"
    placements = {KEY: {"name": "Watch", "device_type": "watch"}}
    hass = SimpleNamespace(data={}, bus=SimpleNamespace(async_fire=Mock()))
    local = tg.coordinator.TopographCoordinator(
        hass, [], poll_interval=30, grace_period=300, placements=placements
    )
    local.hass, local.history = hass, history
    local.local = tg.local.LocalDiscovery(hass, AsyncMock())
    local.local.async_collect = AsyncMock(return_value=[])
    source = m.DriverResult("ap", sampled_at=stamp, wifi=[m.WifiEntry(MAC, "radio1"), m.WifiEntry(other, "radio2")],
                            leases=[m.LeaseEntry(MAC, IP, "Watch"), m.LeaseEntry(other, "192.0.2.9", "Watch")])
    hass.data[tg.const.DOMAIN] = {"ap": SimpleNamespace(results=[source], local=None, map_node_id=None)}

    async def refresh():
        local.data = await local._async_update_data()

    local.async_refresh = refresh

    async def run():
        await refresh()
        assert not await local.async_forget_device(KEY, stamp)  # active
        source.wifi.pop(0)
        if not in_grace:
            local._last_seen[KEY] -= 301
        await refresh()
        missing = local.data["index"][KEY]
        assert missing.discovery == "stale" and history.can_forget(missing)
        assert missing.status == ("warn" if in_grace else None)
        assert not await local.async_forget_device(KEY, stamp-1)
        assert await local.async_forget_device(KEY, stamp)
        assert not await local.async_forget_device(KEY, stamp)
        assert set(history.store.async_save.await_args.args[0]) == {other}
        assert set(history.records) == {other}
        assert placements[KEY]["device_type"] == "watch"
        for _ in range(2):
            await refresh()
            [online] = local.data["index"]["ap"].children
            assert online.mac == other and online.status == "up"
            assert local.data["index"][KEY].port is None
            assert not local.data["index"][KEY].last_seen
        source.wifi.append(m.WifiEntry(MAC, "radio3"))
        source.sampled_at = stamp + 500
        await refresh()
        fresh = local.data["index"][KEY]
        assert fresh.status == "up" and fresh.port == "radio3" and fresh.device_type == "watch"
        assert history.records[MAC]["last_seen"] == stamp + 500
        assert not await local.async_forget_device(KEY, stamp)

    asyncio.run(run())


def test_forget_preserves_history_on_storage_error(tg, history):
    stamp = int(time.time()) - 500
    _sample(tg, history, stamp, "4")
    history.store.async_save.side_effect = OSError
    with pytest.raises(OSError):
        asyncio.run(history.async_forget(MAC))
    assert history.records[MAC]["last_seen"] == stamp and history.scheduled
