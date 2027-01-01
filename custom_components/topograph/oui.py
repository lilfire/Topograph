"""MAC normalisation and OUI (vendor) lookup.

The builder joins tables on MAC, so every driver and the builder must agree on
one canonical form: lowercase, colon-separated, e.g. ``00:00:5e:00:53:ab``.

Use short display names for familiar hardware and aiooui's local IEEE table
for other globally assigned prefixes. No address leaves Home Assistant.
"""

from __future__ import annotations

import csv
import logging
import re
from functools import lru_cache
from pathlib import Path

import aiooui

_LOGGER = logging.getLogger(__name__)

_OUI_PATH = Path(__file__).parent / "oui.csv"
_HEX_ONLY = re.compile(r"[^0-9a-fA-F]")
_ALIASES = {
    "routerboard.com": "MikroTik",
    "espressif inc.": "Espressif",
    "espressif systems (shanghai) co., ltd.": "Espressif",
    "apple, inc.": "Apple",
    "ubiquiti inc": "Ubiquiti",
    "intel corporate": "Intel",
    "raspberry pi trading ltd": "Raspberry Pi",
    "raspberry pi (trading) ltd": "Raspberry Pi",
}


async def async_load_vendors() -> None:
    """Load the packaged registry off the event loop before building a map."""
    try:
        await aiooui.async_load()
    except (OSError, ValueError, RuntimeError):
        _LOGGER.warning("Cannot load MAC registry, using bundled short names only")


def normalize_mac(mac: str | None) -> str | None:
    """Return a canonical ``aa:bb:cc:dd:ee:ff`` MAC, or ``None`` if invalid.

    Accepts the common separators (``:`` ``-`` ``.`` or none) and any case.
    """
    if not mac:
        return None
    hexdigits = _HEX_ONLY.sub("", mac).lower()
    if len(hexdigits) != 12:
        return None
    return ":".join(hexdigits[i : i + 2] for i in range(0, 12, 2))


def mac_to_id(mac: str | None) -> str | None:
    """Stable node-id fragment from a MAC (canonical form, colons stripped)."""
    canonical = normalize_mac(mac)
    return canonical.replace(":", "") if canonical else None


@lru_cache(maxsize=1)
def _oui_table() -> dict[str, str]:
    """Load ``prefix -> vendor`` once. Empty dict if the file is missing."""
    if not _OUI_PATH.is_file():
        return {}
    table: dict[str, str] = {}
    try:
        with _OUI_PATH.open(encoding="utf-8", newline="") as handle:
            for row in csv.reader(handle):
                if len(row) >= 2 and row[0]:
                    prefix = _HEX_ONLY.sub("", row[0]).lower()[:6]
                    if len(prefix) == 6:
                        table[prefix] = row[1].strip()
    except OSError as err:  # pragma: no cover - defensive
        _LOGGER.warning("Could not read OUI table %s: %s", _OUI_PATH, err)
        return {}
    return table


def lookup_vendor(mac: str | None) -> str | None:
    """Return the MAC prefix owner, which can be the network module maker."""
    canonical = normalize_mac(mac)
    if not canonical or canonical == "00:00:00:00:00:00":
        return None
    prefix = canonical.replace(":", "")[:6]
    if prefix == "525400":  # Known virtual NIC convention, not an IEEE assignment.
        return "QEMU/KVM"
    if int(prefix[:2], 16) & 3:
        return None
    if short := _oui_table().get(prefix):
        return short
    try:
        owner = aiooui.get_vendor(canonical)
    except RuntimeError:  # Registry unavailable during setup.
        return None
    if not owner or owner.casefold() in {"private", "ieee registration authority", "icann, iana department"}:
        return None
    return _ALIASES.get(owner.casefold(), owner)
