"""Rack moves use the same saved positions as the admin editor."""

from copy import deepcopy

import pytest


@pytest.fixture
def rack(tg):
    from topograph import placements

    node = tg.models.Node
    index = {
        "box": node(id="box", rack_unit=4, size_u=3),
        "container": node(id="container", rack_unit=7),
        "nas": node(id="nas", rack_unit=8),
    }
    saved = {
        "container": {"rack_unit": 7, "name": "Lab", "link": {"parent": "box", "port": "1", "type": "eth"}},
        "nas": {"rack_unit": 8, "name": "Storage"},
        "old": {"rack_unit": 9},
    }
    return placements, index, saved


def test_cable_choice_stays_with_one_port_and_validates_both_ends(rack, tg):
    api, index, saved = rack
    m = tg.models
    core = m.DriverResult("box", port_count=48, neighbors=[m.NeighborEntry("sfp1", "edge", "51")])
    edge = m.DriverResult("edge", port_media={"51":"fiber"})
    def build():
        return {n.id:n for n in tg.builder.build_topology([core,edge],placements=saved).walk()}
    saved["box"] = {"name":"Core", "rack_unit":1, "cable_media":{"sfp2":"copper"}}
    saved["edge"] = {"name":"Edge", "medium_override":"fiber"}
    msg = {"node_id":"box","cable":{"peer":"edge","port":"sfp1","peer_port":"51","medium":"dac"}}
    api.update_placements(saved, build(), msg)
    assert saved["box"]["cable_media"] == {"sfp1":"dac","sfp2":"copper"}
    assert saved["edge"] == {"name":"Edge"}
    node = build()["edge"]
    assert node.medium_override == "dac" and node.medium == "fiber" and not node.manual_link
    before = deepcopy(saved)
    for attr, new in [("remote_port","52"),("local_port","sfp2")]:
        previous = getattr(core.neighbors[0],attr)
        setattr(core.neighbors[0],attr,new)
        with pytest.raises(ValueError,match="Cable endpoints changed"):
            api.update_placements(saved, build(), msg)
        if attr == "local_port":
            assert build()["edge"].medium_override == "copper"
        setattr(core.neighbors[0],attr,previous)
        assert saved == before
    msg["cable"]["medium"] = None
    api.update_placements(saved, build(), msg)
    assert saved["box"] == {"name":"Core", "rack_unit":1, "cable_media":{"sfp2":"copper"}}
    assert build()["edge"].medium_override is None


def test_shared_port_choice_is_independent_of_clients(rack, tg):
    api, _, saved = rack
    m = tg.models
    core = m.DriverResult("box", hosts=[m.HostEntry(f"00:00:5e:00:53:0{i}", "7") for i in range(3)])
    index = {n.id:n for n in tg.builder.build_topology([core]).walk()}
    peer = index["box"].children[0].id
    msg = {"node_id":"box","cable":{"peer":peer,"port":"7","peer_port":None,"medium":"fiber"}}
    api.update_placements(saved, index, msg)
    core.hosts = core.hosts[1:]
    clients = tg.builder.build_topology([core], placements=saved).children[0].children
    assert len(clients) == 2
    assert all(n.medium_override == "fiber" and n.port == "7" for n in clients)
    assert peer not in saved


def test_medium_is_independent_of_port_and_placement(rack):
    api, index, saved = rack
    original = deepcopy(saved)
    for key in ("nas","container"):
        api.update_placements(saved,index,{"node_id":key,"medium_override":"dac"})
        assert saved[key] == {**original[key],"medium_override":"dac"}
        api.update_placements(saved,index,{"node_id":key,"medium_override":None})
        assert saved == original


@pytest.mark.parametrize("key", ["container", "old"])
def test_release_without_moving_a_device(rack, key):
    api, index, saved = rack
    expected = deepcopy(saved)
    del expected[key]["rack_unit"]
    if not expected[key]:
        del expected[key]
    slot = api.rack_reservations(saved, index)[key]
    msg = {"node_id": key, "clear_reservation": slot}
    assert api.update_placements(saved, index, msg) == expected
    assert key not in api.rack_reservations(saved, index)
    with pytest.raises(ValueError, match="Rack positions changed"):
        api.update_placements(saved, index, msg)
    assert saved == expected


def test_entity_links_are_filtered_and_stay_out_of_sensor_data(rack, tg):
    api, index, saved = rack
    original = deepcopy(saved)
    for key in saved:
        api.update_placements(saved, index, {"node_id": key, "linked_entity": "camera." + key})
    assert api.entity_links(saved, index, lambda eid: eid != "camera.nas") == {
        "container": "camera.container"
    }
    assert api.entity_links(saved, index, lambda eid: False) == {}
    assert api.entity_links(saved, index, lambda eid: True) == {
        "container": "camera.container", "nas": "camera.nas"
    }
    node = tg.models.Node(id="nas", port="5")
    tg.builder.apply_overrides(tg.models.Node(id="wan", children=[node]), None, None, saved)
    assert node.port == "5" and "camera.nas" not in str(node.to_dict())
    for key in original:
        api.update_placements(saved, index, {"node_id": key, "linked_entity": None})
    assert saved == original


def test_disk_links_merge_per_slot_and_filter_read_access(rack, tg):
    api, index, saved = rack
    original = deepcopy(saved)
    api.update_placements(saved, index, {
        "node_id": "nas", "bay_links": {"1": "sensor.temp", "16": "binary_sensor.alert"},
    })
    old = saved.copy()
    api.update_placements(saved, index, {
        "node_id": "nas", "drive_bays": 0, "bay_links": {"1": "sensor.space"},
    })
    assert old["nas"]["bay_links"]["1"] == "sensor.temp"
    assert api.bay_links(saved, index, lambda eid: eid.startswith("sensor.")) == {
        "nas": {"1": "sensor.space"}
    }
    assert not api.bay_links(saved, {}, lambda _: True)
    assert not api.bay_links(saved, index, lambda _: False)
    api.update_placements(saved, index, {
        "node_id": "nas", "drive_bays": 16, "bay_links": {"1": None},
    })
    assert saved["nas"]["bay_links"] == {"16": "binary_sensor.alert"}
    assert saved["nas"]["rack_unit"] == 8
    root = tg.models.Node(id="wan", children=[index["nas"]])
    tg.builder.apply_overrides(root, None, None, saved)
    assert "binary_sensor.alert" not in str(root.to_dict())
    api.update_placements(saved, index, {
        "node_id": "nas", "drive_bays": None, "bay_links": {"16": None},
    })
    assert saved == original


def test_guest_assignments_keep_ports_unique_and_can_release_absent_guest(rack, tg):
    api, index, saved = rack
    index["vm"] = tg.models.Node(id="vm", port="4", parent="switch")
    index["auto"] = tg.models.Node(id="auto", link_type="virt", parent="box")
    api.update_placements(saved, index, {
        "node_id": "nas", "vm_host": True, "docker_host": True,
        "guest_links": {"vm": "vm", "container": "docker"},
    })
    assert saved["nas"]["rack_unit"] == 8
    assert index["vm"].port == "4" and index["vm"].parent == "switch"
    before = deepcopy(saved)
    for host, guest in [("box", "vm"), ("nas", "nas"), ("nas", "auto"), ("nas", "missing")]:
        with pytest.raises(ValueError):
            api.update_placements(saved, index, {
                "node_id": host, "vm_host": True, "guest_links": {guest: "vm"},
            })
        assert saved == before
    with pytest.raises(ValueError):
        api.update_placements(saved, index, {"node_id": "box", "guest_links": {"nas": "vm"}})
    del index["vm"]
    api.update_placements(saved, index, {"node_id": "nas", "guest_links": {"vm": None}})
    assert saved["nas"]["guest_links"] == {"container": "docker"}
    assert saved["nas"]["rack_unit"] == 8


def test_server_roles_roundtrip_independently_of_placement_and_guest_flag(rack, tg):
    api, index, saved = rack
    original = deepcopy(saved)
    api.update_placements(saved, index, {"node_id": "nas", "vm_host": True, "docker_host": True})
    m = tg.models
    mac = "00:00:5e:00:53:05"
    source = m.DriverResult("edge", hosts=[m.HostEntry(mac, "5")])

    def snapshot():
        placements = {"00005e005305": saved["nas"]}
        tree = tg.builder.build_topology([source], placements=placements)
        [node] = tree.children[0].children
        assert node.port == "5" and node.rack_unit == 8 and node.is_vm is None
        return node.to_dict()

    both = snapshot()
    assert both["vm_host"] and both["docker_host"]
    api.update_placements(saved, index, {
        "node_id": "nas", "vm_display": "details", "docker_display": "count",
    })
    assert snapshot() == {**both, "vm_display": "details", "docker_display": "count"}
    api.update_placements(saved, index, {
        "node_id": "nas", "drive_columns": 2, "guest_position": "left", "docker_display": "icons",
    })
    assert snapshot() == {
        **both, "vm_display": "details", "docker_display": "icons",
        "drive_columns": 2, "guest_position": "left",
    }
    api.update_placements(saved, index, {
        "node_id": "nas", "drive_columns": None, "guest_position": None, "docker_display": "count",
    })
    api.update_placements(saved, index, {"node_id": "nas", "vm_display": None})
    assert snapshot() == {**both, "docker_display": "count"}
    api.update_placements(saved, index, {"node_id": "nas", "docker_display": None})
    assert snapshot() == both
    api.update_placements(saved, index, {"node_id": "nas", "vm_host": None})
    one = snapshot()
    assert "vm_host" not in one and one["docker_host"]
    api.update_placements(saved, index, {"node_id": "nas", "docker_host": None})
    assert "docker_host" not in snapshot() and saved == original


@pytest.mark.parametrize(("field", "value"), [
    ("face_color", "#0178b2"), ("icon", "camera"), ("device_type", "tablet"),
    ("drive_bays", 0), ("drive_bays", 12), ("location", "Studio"),
])
def test_appearance_is_independent_of_position_and_link(rack, field, value):
    api, index, saved = rack
    before = deepcopy(saved)
    msg = {"node_id": "container", field: value}
    api.update_placements(saved, index, msg)
    assert saved["container"] == {**before["container"], field: value}
    api.update_placements(saved, index, {**msg, field: None})
    assert saved == before


@pytest.mark.parametrize("change", ["reappeared", "moved", "resized", "other_edit"])
def test_release_only_rejects_stale_or_mixed_requests(rack, change):
    api, index, saved = rack
    msg = {"node_id": "old", "clear_reservation": api.rack_reservations(saved, index)["old"]}
    if change == "reappeared":
        index["old"] = type(index["nas"])(id="old", rack_unit=9)
    elif change == "moved":
        saved["old"]["rack_unit"] = 10
    elif change == "resized":
        saved["old"]["size_u"] = 2
    else:
        msg["name"] = "Changed"
    before = deepcopy(saved)
    with pytest.raises(ValueError):
        api.update_placements(saved, index, msg)
    assert saved == before


@pytest.mark.parametrize(("unit", "key"), [(7, "container"), (9, "old")])
def test_move_to_hidden_or_missing_device(rack, unit, key):
    api, index, saved = rack
    before = deepcopy(saved)
    msg = {"node_id": "nas", "rack_unit": unit}
    with pytest.raises(ValueError, match=f"U{unit} is occupied"):
        api.update_placements(saved, index, msg)
    assert saved == before
    slots = api.rack_reservations(saved, index)
    assert slots[key] == {"unit": unit, "height": 1, "present": unit == 7}
    result = api.update_placements(saved, index, {**msg, "release": {key: slots[key]}})
    before["nas"]["rack_unit"] = unit
    del before[key]["rack_unit"]
    if not before[key]:
        del before[key]
    assert result == before
    assert api.rack_reservations(result, index)["nas"]["unit"] == unit


def test_release_checks_all_overlaps_and_preserves_visible_devices(rack):
    api, index, saved = rack
    before = deepcopy(saved)
    slots = api.rack_reservations(saved, index)
    msg = {"node_id": "nas", "rack_unit": 7, "size_u": 3}
    with pytest.raises(ValueError, match="U9 is occupied"):
        api.update_placements(saved, index, {**msg, "release": {"container": slots["container"]}})
    with pytest.raises(ValueError, match="U6 is occupied"):
        api.update_placements(saved, index, {"node_id": "nas", "rack_unit": 6})
    assert saved == before
    release = {key: slots[key] for key in ("container", "old")}
    api.update_placements(saved, index, {**msg, "release": release})
    assert saved["nas"]["size_u"] == 3 and "old" not in saved
    assert saved["container"]["name"] == "Lab" and "rack_unit" not in saved["container"]


@pytest.mark.parametrize("change", ["reappeared", "moved", "resized", "another"])
def test_stale_confirmation_cannot_clear_another_placement(rack, change):
    api, index, saved = rack
    release = {"old": api.rack_reservations(saved, index)["old"]}
    if change == "reappeared":
        index["old"] = type(index["nas"])(id="old", rack_unit=9)
    elif change == "moved":
        saved["old"]["rack_unit"] = 10
    elif change == "resized":
        saved["old"]["size_u"] = 2
    else:
        saved["other"] = {"rack_unit": 9}
    before = deepcopy(saved)
    with pytest.raises(ValueError):
        api.update_placements(saved, index, {"node_id": "nas", "rack_unit": 9, "release": release})
    assert saved == before
