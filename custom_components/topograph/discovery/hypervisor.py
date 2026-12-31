"""Hypervisor driver (Proxmox VE) — virtual children.

Unlike the switch/controller drivers, this contributes no topology of its own:
it lists the VMs/containers on a Proxmox node and emits them as virtual
children of an already-discovered host node (matched by id or name via the
``host_node`` setting). ``provides_topology`` is therefore False.

The parser is pure and tested; the Proxmox API transport is isolated and
fail-soft.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from ..const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from ..models import DriverResult, VirtEntry
from ..oui import normalize_mac
from .base import DriverAuthError, DriverConnectionError, TopographDriver

_LOGGER = logging.getLogger(__name__)

CONF_NODE = "node"
CONF_HOST_NODE = "host_node"
CONF_VERIFY_SSL = "verify_ssl"


def parse_guests(guests: list[dict], host_node: str, device_id: str) -> DriverResult:
    """Turn Proxmox qemu/lxc guest dicts into virtual children of ``host_node``."""
    virtual: list[VirtEntry] = []
    for guest in guests:
        name = guest.get("name") or f"vmid-{guest.get('vmid')}"
        virtual.append(
            VirtEntry(
                name=name,
                host_id=host_node,
                mac=normalize_mac(guest.get("mac")),
                ip=guest.get("ip"),
            )
        )
    return DriverResult(
        device_id=device_id,
        provides_topology=False,  # attaches to an existing node, isn't one itself
        virtual=virtual,
        reachable=True,
    )


class HypervisorDriver(TopographDriver):
    """Discovery driver for Proxmox VE guests."""

    platform = "hypervisor"

    def __init__(self, hass: HomeAssistant, config: dict) -> None:
        super().__init__(hass, config)
        self._host: str = config[CONF_HOST].rstrip("/")
        self._user: str = config[CONF_USERNAME]  # e.g. "root@pam"
        self._password: str = config.get(CONF_PASSWORD, "")
        self._node: str = config.get(CONF_NODE, "pve")
        self._host_node: str = config[CONF_HOST_NODE]  # target node id/name in the tree
        self._verify: bool = bool(config.get(CONF_VERIFY_SSL, False))
        self._base = (
            self._host if "://" in self._host else f"https://{self._host}:8006"
        )

    @property
    def _device_id(self) -> str:
        return "pve_" + self._host.strip().lower().replace(".", "_").replace(":", "_")

    async def async_validate(self) -> bool:
        await self._fetch()
        return True

    async def async_fetch(self) -> DriverResult:
        try:
            return await self._fetch()
        except DriverAuthError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Proxmox %s unreachable: %s", self._host, err)
            return DriverResult(
                device_id=self._device_id, provides_topology=False, reachable=False
            )

    async def _fetch(self) -> DriverResult:
        session = async_get_clientsession(self.hass, verify_ssl=self._verify)
        try:
            async with session.post(
                f"{self._base}/api2/json/access/ticket",
                data={"username": self._user, "password": self._password},
            ) as resp:
                if resp.status == 401:
                    raise DriverAuthError("Proxmox rejected the credentials")
                ticket = ((await resp.json()).get("data") or {})
            headers = {"Cookie": f"PVEAuthCookie={ticket.get('ticket', '')}"}

            guests: list[dict] = []
            for kind in ("qemu", "lxc"):
                async with session.get(
                    f"{self._base}/api2/json/nodes/{self._node}/{kind}",
                    headers=headers,
                ) as resp:
                    resp.raise_for_status()
                    guests.extend((await resp.json()).get("data") or [])
            return parse_guests(guests, self._host_node, self._device_id)
        except DriverAuthError:
            raise
        except Exception as err:  # noqa: BLE001
            raise DriverConnectionError(str(err)) from err
