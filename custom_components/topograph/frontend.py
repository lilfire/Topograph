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
from homeassistant.components.http import KEY_HASS, KEY_HASS_USER, StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import HomeAssistantView

from .const import DOMAIN
from .discovery.docker import PairingError
from .websocket_api import _resolve_coordinator

_LOGGER = logging.getLogger(__name__)

_CARD_FILENAME = "topograph-card.js"
_CARD_VERSION = "0.8.53"  # cache-buster; bump when the card changes.
_URL_BASE = f"/{DOMAIN}_static"
_REGISTERED_KEY = f"{DOMAIN}_frontend_registered"


class DockerSetupView(HomeAssistantView):
    """Keep one-time passwords out of the WebSocket command and event logs."""

    url = "/api/topograph/docker_setup"
    name = "api:topograph:docker_setup"
    requires_auth = True
    max_body_size = 16384

    async def post(self, request):
        user = request.get(KEY_HASS_USER)
        if not user or not user.is_admin:
            return self.json({"error": "admin"}, status_code=403)
        if request.content_type != "application/json":
            return self.json({"error": "invalid"}, status_code=400)
        try:
            data = await request.json()
        except ValueError:
            return self.json({"error": "invalid"}, status_code=400)
        if not isinstance(data, dict) or not isinstance(data.get("node_id"), str):
            return self.json({"error": "invalid"}, status_code=400)
        hass = request.app[KEY_HASS]
        entry_id = data.get("entry_id")
        if entry_id is not None and not isinstance(entry_id, str):
            return self.json({"error": "invalid"}, status_code=400)
        coordinator = _resolve_coordinator(hass, entry_id)
        host = (coordinator.data["index"].get(data["node_id"])
                if coordinator and coordinator.local and coordinator.data else None)
        if not host or not host.docker_host or not host.ip:
            return self.json({"error": "host_changed"})
        try:
            if data.get("action") == "probe":
                username, port = data.get("username"), data.get("port", 22)
                if not isinstance(username, str) or type(port) is not int or not 1 <= port <= 65535:
                    return self.json({"error": "invalid"})
                result = await coordinator.docker.async_probe(host, user.id, username, port)
            elif data.get("action") == "install" and data.get("confirmed") is True:
                password = data.pop("password", None)
                if not isinstance(password, str) or not 1 <= len(password) <= 4096:
                    return self.json({"error": "invalid"})
                result = await coordinator.docker.async_install(
                    hass, host, user.id, data.get("challenge"), password
                )
                hass.async_create_task(coordinator.async_request_refresh())
            else:
                return self.json({"error": "invalid"}, status_code=400)
        except PairingError as err:
            result = {"error": str(err)}
        except Exception:  # noqa: BLE001 - Keep private connection details out of HTTP responses.
            result = {"error": "connection"}
        return self.json(result, headers={"Cache-Control": "no-store"})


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
    hass.http.register_view(DockerSetupView)
    add_extra_js_url(hass, f"{_URL_BASE}/{_CARD_FILENAME}?v={_CARD_VERSION}")

    hass.data[_REGISTERED_KEY] = True
    _LOGGER.debug("Registered topograph-card at %s", _URL_BASE)
