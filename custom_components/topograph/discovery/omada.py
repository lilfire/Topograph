"""TP-Link Omada controller driver.

Like UniFi, an Omada controller fronts many devices; this emits one
:class:`DriverResult` per Omada switch/EAP/gateway. The join lives in
:func:`parse_omada` (pure, tested); the token/CSRF HTTP dance is isolated and
fail-soft.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from ..const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from ..models import (
    DriverResult,
    HostEntry,
    LeaseEntry,
    NeighborEntry,
    WifiEntry,
)
from ..oui import mac_to_id, normalize_mac
from .base import DriverAuthError, DriverConnectionError, TopographDriver

_LOGGER = logging.getLogger(__name__)

CONF_SITE = "site"
CONF_VERIFY_SSL = "verify_ssl"


def _band(radio: Any) -> str | None:
    # Omada radioId: 0 = 2.4GHz, 1 = 5GHz, 2 = 6GHz.
    return {0: "2.4", 1: "5", 2: "6"}.get(radio)


def parse_omada(
    devices: list[dict], clients: list[dict]
) -> list[DriverResult]:
    """Join Omada device + client lists into per-device results.

    ``devices`` carry ``mac``/``name``/``model``/``ip`` and an optional
    ``uplinkDeviceMac``; ``clients`` carry ``mac``/``ip``/``name``/``wireless``
    plus ``switchMac``+``port`` (wired) or ``apMac``+``radioId`` (wireless).
    """
    name_by_mac: dict[str, str] = {}
    results: dict[str, DriverResult] = {}
    for dev in devices:
        mac = normalize_mac(dev.get("mac"))
        if not mac:
            continue
        name = dev.get("name") or dev.get("model") or mac
        name_by_mac[dev.get("mac")] = name
        results[dev.get("mac")] = DriverResult(
            device_id="omada_" + (mac_to_id(mac) or mac.replace(":", "")),
            device_name=name,
            device_model=dev.get("model"),
            device_ip=dev.get("ip"),
            device_mac=mac,
            reachable=True,
        )
        result = results[dev["mac"]]
        for row in dev.get("portTable") or dev.get("portList") or []:
            if not isinstance(row,dict):
                continue
            number = row.get("port", row.get("portId"))
            if not str(number).isdigit():
                continue
            is_wan = row.get("isWan") is True or str(row.get("portType","")).lower() == "wan"
            result.port(f"Port {number}", up=row.get("linkStatus") if isinstance(row.get("linkStatus"),bool) else None,
                        wan_role=True if is_wan else None)

    for dev in devices:
        result = results.get(dev.get("mac"))
        up_mac = dev.get("uplinkDeviceMac") or dev.get("uplinkMac")
        if result and up_mac and up_mac in name_by_mac:
            result.neighbors.append(
                NeighborEntry(
                    local_port=str(dev.get("uplinkPort") or "uplink"),
                    remote_id=name_by_mac[up_mac],
                )
            )

    for client in clients:
        mac = normalize_mac(client.get("mac"))
        if not mac:
            continue
        ip = client.get("ip")
        hostname = client.get("name") or client.get("hostName")
        if not client.get("wireless") and client.get("switchMac") in results:
            result = results[client["switchMac"]]
            result.hosts.append(HostEntry(mac=mac, port=f"Port {client.get('port')}"))
        elif client.get("wireless") and client.get("apMac") in results:
            result = results[client["apMac"]]
            result.wifi.append(
                WifiEntry(mac=mac, ap_id=str(client.get("ssid") or "wlan"),
                          band=_band(client.get("radioId")))
            )
        else:
            continue
        if ip:
            result.leases.append(LeaseEntry(mac=mac, ip=ip, hostname=hostname))

    return list(results.values())


class OmadaDriver(TopographDriver):
    """Discovery driver for a TP-Link Omada controller."""

    platform = "omada"

    def __init__(self, hass: HomeAssistant, config: dict) -> None:
        super().__init__(hass, config)
        self._host: str = config[CONF_HOST].rstrip("/")
        self._user: str = config[CONF_USERNAME]
        self._password: str = config.get(CONF_PASSWORD, "")
        self._site: str = config.get(CONF_SITE, "Default")
        self._verify: bool = bool(config.get(CONF_VERIFY_SSL, False))
        self._base = self._host if "://" in self._host else f"https://{self._host}"

    async def async_validate(self) -> bool:
        results = await self._fetch_all()
        if not results:
            raise DriverConnectionError("No devices returned by the Omada controller")
        return True

    async def async_fetch(self) -> list[DriverResult]:
        try:
            return await self._fetch_all()
        except DriverAuthError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Omada %s unreachable: %s", self._host, err)
            return []

    async def _fetch_all(self) -> list[DriverResult]:
        session = async_get_clientsession(self.hass, verify_ssl=self._verify)
        try:
            # Controller id (v4+), then login for a token.
            async with session.get(f"{self._base}/api/info") as resp:
                info = await resp.json()
            cid = (info.get("result") or {}).get("omadacId", "")
            prefix = f"{self._base}/{cid}" if cid else self._base
            async with session.post(
                f"{prefix}/api/v2/login",
                json={"username": self._user, "password": self._password},
            ) as resp:
                body = await resp.json()
            if body.get("errorCode") not in (0, None):
                raise DriverAuthError(f"Omada login failed: {body.get('msg')}")
            token = (body.get("result") or {}).get("token")
            headers = {"Csrf-Token": token} if token else {}

            devices = await self._get(session, prefix, headers, "devices")
            clients = await self._get(session, prefix, headers, "clients")
            return parse_omada(devices, clients)
        except DriverAuthError:
            raise
        except Exception as err:  # noqa: BLE001
            raise DriverConnectionError(str(err)) from err

    async def _get(
        self, session: Any, prefix: str, headers: dict, path: str
    ) -> list[dict]:
        url = f"{prefix}/api/v2/sites/{self._site}/{path}"
        async with session.get(url, headers=headers) as resp:
            resp.raise_for_status()
            body = await resp.json()
        result = body.get("result", {}) if isinstance(body, dict) else {}
        return result.get("data", []) if isinstance(result, dict) else []
