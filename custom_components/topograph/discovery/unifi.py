"""UniFi controller driver.

A UniFi site manages many devices, so this driver emits one
:class:`DriverResult` per UniFi device (switch/AP/gateway) — the builder nests
them via their uplinks. Wired clients become host entries on their switch port;
wireless clients become Wi-Fi entries on their AP.

The controller join lives in :func:`parse_unifi` (pure, tested). The HTTP
transport (classic controller + UDM login) is isolated and fail-soft.
"""

from __future__ import annotations

import logging
import math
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


def _band(radio: str | None) -> str | None:
    if not radio:
        return None
    r = str(radio).lower()
    if "na" in r or "5" in r:
        return "5"
    if "ng" in r or "2" in r:
        return "2.4"
    return None


def _poe(row: dict) -> dict[str, bool | float]:
    """Use measured watts. ``poe_enable`` and ``poe_good`` are undocumented."""
    if row.get("port_poe") is False:
        return {}
    try:
        watts = float(row["poe_power"])
    except (KeyError, TypeError, ValueError):
        return {}
    if not math.isfinite(watts) or watts < 0:
        return {}
    return {"poe": True, "poe_watts": round(watts, 1)} if watts else {"poe": False}


def parse_unifi(
    devices: list[dict], clients: list[dict]
) -> list[DriverResult]:
    """Join UniFi ``stat/device`` + ``stat/sta`` into per-device results."""
    name_by_mac: dict[str, str] = {}
    results: dict[str, DriverResult] = {}
    for dev in devices:
        mac = normalize_mac(dev.get("mac"))
        if not mac:
            continue
        name = dev.get("name") or dev.get("model") or mac
        name_by_mac[dev.get("mac")] = name
        results[dev.get("mac")] = DriverResult(
            device_id="unifi_" + (mac_to_id(mac) or mac.replace(":", "")),
            device_name=name,
            device_model=dev.get("model"),
            device_ip=dev.get("ip"),
            device_mac=mac,
            reachable=True,
        )
        result = results[dev["mac"]]
        wan_names = {str(info["ifname"]) for key in ("wan1","wan2","wan3")
                     if isinstance(info := dev.get(key), dict) and info.get("ifname")}
        for row in dev.get("port_table") or []:
            if not isinstance(row, dict) or not str(row.get("port_idx","")).isdigit():
                continue
            port = "Port " + str(row["port_idx"])
            is_wan = row.get("ifname") in wan_names or row.get("is_wan") is True
            result.port(port, up=row.get("up") if isinstance(row.get("up"), bool) else None,
                        wan_role=True if is_wan else None, **_poe(row))
        for name in wan_names:
            if not any(isinstance(r,dict) and r.get("ifname")==name for r in dev.get("port_table") or []):
                result.port(name, wan_role=True)

    # Uplinks -> neighbours (downstream device points at its upstream by name).
    for dev in devices:
        result = results.get(dev.get("mac"))
        uplink = dev.get("uplink") or {}
        up_mac = uplink.get("uplink_mac") or uplink.get("uplink_device_mac")
        if result and up_mac and up_mac in name_by_mac:
            local = str(
                uplink.get("uplink_remote_port") or uplink.get("port_idx") or "uplink"
            )
            result.neighbors.append(
                NeighborEntry(local_port=local, remote_id=name_by_mac[up_mac])
            )

    for client in clients:
        mac = normalize_mac(client.get("mac"))
        if not mac:
            continue
        ip = client.get("ip")
        hostname = client.get("hostname") or client.get("name")
        if client.get("is_wired") and client.get("sw_mac") in results:
            result = results[client["sw_mac"]]
            result.hosts.append(
                HostEntry(mac=mac, port=f"Port {client.get('sw_port')}")
            )
        elif not client.get("is_wired") and client.get("ap_mac") in results:
            result = results[client["ap_mac"]]
            result.wifi.append(
                WifiEntry(mac=mac, ap_id=str(client.get("radio") or "wlan"),
                          band=_band(client.get("radio")))
            )
        else:
            continue
        if ip:
            result.leases.append(LeaseEntry(mac=mac, ip=ip, hostname=hostname))

    return list(results.values())


class UniFiDriver(TopographDriver):
    """Discovery driver for a UniFi controller."""

    platform = "unifi"

    def __init__(self, hass: HomeAssistant, config: dict) -> None:
        super().__init__(hass, config)
        self._host: str = config[CONF_HOST].rstrip("/")
        self._user: str = config[CONF_USERNAME]
        self._password: str = config.get(CONF_PASSWORD, "")
        self._site: str = config.get(CONF_SITE, "default")
        self._verify: bool = bool(config.get(CONF_VERIFY_SSL, False))
        self._base = self._host if "://" in self._host else f"https://{self._host}"

    async def async_validate(self) -> bool:
        results = await self._fetch_all()
        if not results:
            raise DriverConnectionError("No devices returned by the UniFi controller")
        return True

    async def async_fetch(self) -> list[DriverResult]:
        try:
            return await self._fetch_all()
        except DriverAuthError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("UniFi %s unreachable: %s", self._host, err)
            return []

    async def _fetch_all(self) -> list[DriverResult]:
        session = async_get_clientsession(self.hass, verify_ssl=self._verify)
        # Classic controllers login at /api/login; UDM at /api/auth/login with a
        # /proxy/network prefix. Try classic first, then UDM.
        for login, prefix in (
            ("/api/login", ""),
            ("/api/auth/login", "/proxy/network"),
        ):
            try:
                async with session.post(
                    f"{self._base}{login}",
                    json={"username": self._user, "password": self._password},
                ) as resp:
                    if resp.status == 401:
                        raise DriverAuthError("UniFi rejected the credentials")
                    if resp.status >= 400:
                        continue
                devices = await self._get(session, prefix, "stat/device")
                clients = await self._get(session, prefix, "stat/sta")
                return parse_unifi(devices, clients)
            except DriverAuthError:
                raise
            except Exception:  # noqa: BLE001 - try the next login shape
                continue
        raise DriverConnectionError("Could not log in to the UniFi controller")

    async def _get(self, session: Any, prefix: str, path: str) -> list[dict]:
        url = f"{self._base}{prefix}/api/s/{self._site}/{path}"
        async with session.get(url) as resp:
            resp.raise_for_status()
            body = await resp.json()
        return body.get("data", []) if isinstance(body, dict) else []
