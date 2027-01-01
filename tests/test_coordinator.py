"""Coordinator stale/grace revival (the stability contract)."""

import pytest


@pytest.fixture
def make(tg):
    """Factory for a coordinator with __init__ bypassed (no real HA needed)."""
    Coord = tg.coordinator.TopographCoordinator
    Node = tg.models.Node

    def _factory(grace):
        c = object.__new__(Coord)
        c._drivers = []
        c._grace_period = grace
        c._last_seen = {}
        c._cache = {}
        return c

    def _tree(*device_ids):
        root = Node(id="wan", name="Internett")
        src = Node(id="src", name="Switch", parent="wan")
        root.children.append(src)
        for dev in device_ids:
            src.children.append(Node(id=dev, name=dev, parent="src", status="up"))
        return root

    return _factory, _tree, Node


def test_revive_within_grace_then_expire(make):
    factory, tree, _ = make
    c = factory(grace=300)

    c._apply_stale(tree("X", "Y"))

    # Y missing but within grace -> revived as stale under its parent.
    root = tree("X")
    changes = c._apply_stale(root)
    ids = {n.id: n for n in root.walk()}
    assert ids["Y"].discovery == "stale" and ids["Y"].status == "warn"
    assert changes["stale"] == ["Y"] and changes["removed"] == []

    # Past grace -> expired and dropped.
    c._last_seen["Y"] -= 10_000
    root = tree("X")
    changes = c._apply_stale(root)
    assert "Y" not in {n.id for n in root.walk()}
    assert changes["removed"] == ["Y"]
    assert "Y" not in c._last_seen and "Y" not in c._cache


def test_whole_subtree_greyed_then_orphan_dropped(make):
    factory, tree, Node = make
    c = factory(grace=300)
    c._apply_stale(tree("X"))  # establishes src + X

    # Source vanishes entirely: whole subtree greyed (within grace).
    root = Node(id="wan", name="Internett")
    changes = c._apply_stale(root)
    ids = {n.id: n for n in root.walk()}
    assert set(changes["stale"]) == {"src", "X"} and changes["removed"] == []
    assert ids["X"].parent == "src"

    # Parent past grace: it expires and the orphaned child drops too.
    c._last_seen["src"] -= 10_000
    root = Node(id="wan", name="Internett")
    changes = c._apply_stale(root)
    present = {n.id for n in root.walk()}
    assert "src" not in present and "X" not in present
    assert "src" in changes["removed"] and "X" in changes["removed"]


@pytest.mark.parametrize("link,port", [("eth", "ether8"), ("wifi", "radio1")])
def test_cached_address_does_not_renew_last_port(make, tg, link, port):
    factory, tree, Node = make
    c = factory(300)
    root = tree("X")
    client = root.children[0].children[0]
    client.mac = "00:00:5e:00:53:11"
    client.port, client.link_type, client.discovery = port, link, "resolved"
    c._apply_stale(root)
    last_link = c._last_seen["X"]

    def snapshot():
        root = tree()
        root.children.append(Node(id="X", parent="wan", mac=client.mac, link_type="unknown",
                                  discovery="inferred", observed_via=["Lease"]))
        return root

    for _ in range(2):
        new = snapshot()
        assert c._apply_stale(new)["stale"] == ["X"]
        [x] = [n for n in new.walk() if n.id == "X"]
        assert (x.parent, x.link_type, x.port, x.status) == ("src", link, port, "warn")
        assert c._last_seen["X"] == last_link
        assert c._summarise(new, [])["online"] == 0

    c._last_seen["X"] -= 301
    new = snapshot()
    assert not c._apply_stale(new)["stale"]
    [x] = [n for n in new.walk() if n.id == "X"]
    assert x.parent == "wan" and x.port is None and x.status is None


def test_new_link_and_manual_cable_win_over_last_port(make):
    factory, tree, _ = make
    c = factory(300)
    for port, manual in [("ether1", False), ("ether2", False), ("ether3", True)]:
        root = tree("X")
        n = root.children[0].children[0]
        n.mac, n.port, n.link_type = "00:00:5e:00:53:10", port, "eth"
        n.manual_link = manual
        assert not c._apply_stale(root)["stale"]
        assert c._cache["X"].port == port
    root = tree()
    root.children.append(type(n)(id="X", mac=n.mac, parent="wan", link_type="unknown"))
    assert not c._apply_stale(root)["stale"]
    assert root.children[-1].port is None
