"""MAC normalisation and id derivation."""

import pytest


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("00-00-5E-00-53-AB", "00:00:5e:00:53:ab"),
        ("0000.5e00.53ab", "00:00:5e:00:53:ab"),
        ("00:00:5E:00:53:AB", "00:00:5e:00:53:ab"),
        ("00005e0053ab", "00:00:5e:00:53:ab"),
        ("bogus", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_mac(tg, raw, expected):
    assert tg.oui.normalize_mac(raw) == expected


def test_mac_to_id(tg):
    assert tg.oui.mac_to_id("00:00:5E:00:53:AB") == "00005e0053ab"
    assert tg.oui.mac_to_id("nope") is None


def test_lookup_vendor_from_bundled_table(tg):
    # A curated oui.csv is bundled, so known prefixes resolve...
    assert tg.oui.lookup_vendor("4C:5E:0C:11:22:33") == "MikroTik"
    assert tg.oui.lookup_vendor("b8:27:eb:00:00:01") == "Raspberry Pi"
    assert tg.oui.lookup_vendor("52:54:00:ab:cd:ef") == "QEMU/KVM"
    # ...and an unknown / locally-administered prefix degrades to None.
    assert tg.oui.lookup_vendor("02:00:00:00:00:01") is None
    assert tg.oui.lookup_vendor("nope") is None


def test_offline_registry_and_private_prefixes(tg):
    assert "a020a6" not in tg.oui._oui_table()
    assert tg.oui.lookup_vendor("A0-20-A6-00-00-01") == "Espressif"
    assert tg.oui.lookup_vendor("00:00:00:00:00:00") is None
    assert tg.oui.lookup_vendor("01:00:5e:00:00:01") is None
    assert tg.oui.lookup_vendor("02:42:c0:00:02:02") is None
    assert tg.oui.lookup_vendor("00:00:5e:00:53:01") is None


def test_registry_unavailable_keeps_short_names(tg, monkeypatch):
    def unloaded(_mac):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(tg.oui.aiooui, "get_vendor", unloaded)
    assert tg.oui.lookup_vendor("a0:20:a6:00:00:01") is None
    assert tg.oui.lookup_vendor("b8:27:eb:00:00:01") == "Raspberry Pi"
