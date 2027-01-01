"""Serve and auto-register the Lovelace card.

The bundled ``www/topograph-card.js`` is exposed under a static URL and added
as an extra frontend module, so users get ``type: custom:topograph-card``
without manually adding a dashboard resource (README step 4). Registration
happens once per HA run.
"""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

_CARD_FILENAME = "topograph-card.js"
_CARD_VERSION = "0.8.22"  # cache-buster; bump when the card changes.
_URL_BASE = f"/{DOMAIN}_static"
_REGISTERED_KEY = f"{DOMAIN}_frontend_registered"


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the card file and register it as a frontend resource, once."""
    if hass.data.get(_REGISTERED_KEY):
        return

    www_dir = Path(__file__).parent / "www"
    card_path = www_dir / _CARD_FILENAME
    if not card_path.is_file():
        _LOGGER.warning("Card asset %s missing; not registering frontend", card_path)
        return

    await hass.http.async_register_static_paths(
        [StaticPathConfig(_URL_BASE, str(www_dir), cache_headers=False)]
    )
    add_extra_js_url(hass, f"{_URL_BASE}/{_CARD_FILENAME}?v={_CARD_VERSION}")

    hass.data[_REGISTERED_KEY] = True
    _LOGGER.debug("Registered topograph-card at %s", _URL_BASE)
