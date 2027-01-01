"""Local IPv4 discovery from link announcements and OS neighbor information."""

from __future__ import annotations

import asyncio
import logging
import socket
import struct
from collections import Counter
from contextlib import suppress
from ipaddress import IPv4Address
from pathlib import Path
from time import monotonic, time
from urllib.parse import urlsplit

from homeassistant.core import HomeAssistant, callback

from ..models import Node, Observation
from ..oui import normalize_mac

_LOGGER = logging.getLogger(__name__)
_LIMIT = 1024
_ARP_REQUEST = struct.Struct("!HHBBH6s4s6s4s")
_ARP_TTL = 300
_SERVICES = {
    "_http": None,
    "_https": None,
    "_workstation": "Computer",
    "_smb": "File server",
    "_ipp": "Printer",
    "_ipps": "Printer",
    "_airplay": "Media player",
    "_googlecast": "Media player",
    "_androidtvremote2": "Android TV",
    "_hap": "HomeKit",
    "_esphomelib": "ESPHome",
    "_mqtt": "MQTT",
    "_home-assistant": "Home Assistant",
    "_router": "Router",
    "_snmp": "SNMP",
}


def _address(value: str | None) -> str | None:
    try:
        ip = IPv4Address(value)
    except ValueError:
        return None
    if ip.is_loopback or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return None
    return str(ip)


def _ssdp_sender(headers) -> str | None:
    """Read transport metadata added by async-upnp-client, never the HOST header."""
    remote = headers.get("_remote_addr")
    if remote is None:
        host = headers.get("_host")
    elif isinstance(remote, (tuple, list)) and remote:
        host = remote[0]
    else:
        return None
    return _address(host) if isinstance(host, str) else None


def _label(value) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str):
        return None
    return "".join(c for c in value[:80] if c.isprintable()).strip() or None


def _mac(value: str) -> str | None:
    mac = normalize_mac(value)
    if not mac or mac == "00:00:00:00:00:00" or int(mac[:2], 16) & 1:
        return None
    return mac


def _mdns_observation(ip: str, service: str, instance: str, properties: dict) -> Observation:
    """Read advertised product details instead of a generic service instance."""
    kind = service.split(".")[0]
    name = _label(instance.removesuffix("." + service))
    model = _label(properties.get(b"model"))
    if kind == "_esphomelib":
        name = _label(properties.get(b"friendly_name")) or name
        model = _label(properties.get(b"project_name")) or model
    elif kind == "_googlecast":
        name = _label(properties.get(b"fn")) or name
    if kind in ("_hap", "_googlecast"):
        model = model or _label(properties.get(b"md"))
    return Observation(
        ip,
        "mDNS-SNMP" if kind == "_snmp" else "mDNS",
        name=name,
        model=model,
        vendor=_label(properties.get(b"manufacturer")),
        role=_SERVICES.get(kind),
    )


def _arp_sender(data: bytes, addr: tuple) -> tuple[str, str] | None:
    """Accept only an inbound Ethernet broadcast request from its stated sender."""
    if len(addr) < 5 or addr[2] != 1 or len(data) != _ARP_REQUEST.size:  # PACKET_BROADCAST
        return None
    hw, proto, hlen, plen, op, sender, address, _, _ = _ARP_REQUEST.unpack(data)
    if (hw, proto, hlen, plen, op) != (1, 0x0800, 6, 4, 1) or sender != addr[4]:
        return None
    mac = _mac(sender.hex())
    ip = _address(str(IPv4Address(address)))
    return (mac, ip) if mac and ip and address[0] else None


def _read_neighbors(directory: Path = Path("/proc/net")) -> list[Observation]:
    """Read complete ARP entries and default gateways when available on Linux."""
    result = []
    with suppress(OSError):
        for line in (directory / "arp").read_text(errors="replace").splitlines()[1:]:
            parts = line.split()
            if len(parts) < 6:
                continue
            with suppress(ValueError):
                ip, mac = _address(parts[0]), _mac(parts[3])
                if ip and mac and int(parts[2], 0) & 2:
                    result.append(Observation(ip, "ARP", mac=mac))
    with suppress(OSError):
        for line in (directory / "route").read_text(errors="replace").splitlines()[1:]:
            parts = line.split()
            if len(parts) < 4 or parts[1] != "00000000":
                continue
            with suppress(ValueError):
                ip = _address(str(IPv4Address(bytes.fromhex(parts[2])[::-1])))
                if ip and int(parts[3], 16) & 3 == 3:
                    result.append(Observation(ip, "Route", role="Router"))
    return result


def _mndp(data: bytes, host: str) -> Observation | None:
    """Decode identity fields from a MikroTik neighbor advertisement."""
    if not _address(host) or not 8 <= len(data) <= 4096:
        return None
    offset = 4
    fields = {}
    while offset + 4 <= len(data):
        kind, size = struct.unpack_from("!HH", data, offset)
        offset += 4
        if offset + size > len(data):
            return None
        fields[kind] = data[offset : offset + size]
        offset += size
    mac = _mac(fields.get(1, b"").hex())
    if not mac or offset != len(data) or not (5 in fields or 12 in fields):
        return None
    model = _label(fields.get(12))
    board = (model or "").lower().removeprefix("routerboard ").removeprefix("rb")
    role = None
    if board.startswith(("crs", "css")):
        role = "Switch"
    elif board.startswith(("cap", "wap", "map", "audience")):
        role = "Access point"
    elif board.startswith(("ccr", "hex", "hap")) or (model or "").lower().startswith("rb"):
        role = "Router"
    return Observation(
        host,
        "MNDP",
        mac,
        _label(fields.get(5)),
        _label(fields.get(8)) or "MikroTik",
        model,
        role,
    )


class LocalDiscovery(asyncio.DatagramProtocol):
    """One listener set per automatic map. Never read the HA device registry."""

    def __init__(self, hass: HomeAssistant, refresh):
        self.hass = hass
        self.refresh = refresh
        self._records = {}
        self._pending = {}
        self._timer = None
        self._closed = False
        self._transport = self._browser = self._unsubscribe = None
        self._arp_socket: socket.socket | None = None
        self._wanted: set[str] = set()
        self._senders: dict[str, tuple[str | None, float]] = {}
        self.arp_status = "idle"

    def fill_missing_ips(self, root: Node) -> None:
        """Enrich only measured clients. A sender cannot create a node or port."""
        if self._closed:
            return
        clients = {}
        occupied = set()
        for node in root.walk():
            if node.ip:
                occupied.add(node.ip)
            elif (
                node.mac and node.port and not node.manual_link and not node.children
                and node.status == "up" and node.discovery == "resolved"
                and node.link_type in ("eth", "wifi", "fiber")
                and node.role not in ("Router", "Switch", "Access point")
                and len(clients) < _LIMIT
            ):
                clients[node.mac] = node
        self._wanted = set(clients)
        if not clients:
            self._stop_arp()
            return
        if self.arp_status == "idle":
            self._start_arp()
        now = monotonic()
        self._senders = {
            mac: pair for mac, pair in self._senders.items()
            if mac in clients and pair[1] > now and pair[0] not in occupied
        }
        counts = Counter(ip for ip, _ in self._senders.values())
        for mac, (ip, expires) in self._senders.items():
            if ip and counts[ip] == 1:
                clients[mac].ip = ip
                clients[mac].ip_observed_at = int(time() - (now + _ARP_TTL - expires))
                clients[mac].observed_via.append("ARP broadcast")

    def _start_arp(self) -> None:
        """Receive ARP only, using existing Linux permissions and no promiscuous mode."""
        try:
            sock = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0806))
            self._arp_socket = sock
            sock.setblocking(False)
            self.hass.loop.add_reader(sock.fileno(), self._read_arp)
            self.arp_status = "listening"
        except (AttributeError, OSError, NotImplementedError) as err:
            _LOGGER.debug("Passive ARP unavailable: %s", err)
            self._stop_arp(unavailable=True)

    def _stop_arp(self, *, unavailable: bool = False) -> None:
        if self._arp_socket is not None:
            if self.arp_status == "listening":
                self.hass.loop.remove_reader(self._arp_socket.fileno())
            self._arp_socket.close()
            self._arp_socket = None
        self._senders.clear()
        self.arp_status = "unavailable" if unavailable or self.arp_status == "unavailable" else "idle"

    def _read_arp(self) -> None:
        if self._arp_socket is None:
            return
        for _ in range(16):
            try:
                sender = _arp_sender(*self._arp_socket.recvfrom(_ARP_REQUEST.size))
            except BlockingIOError:
                return
            except OSError:
                self._stop_arp(unavailable=True)
                return
            if not sender or sender[0] not in self._wanted:
                continue
            mac, ip = sender
            now = monotonic()
            old, expires = self._senders.get(mac, (None, 0))
            if expires > now and old != ip:
                # Multiple addresses for this MAC. Wait for the sample to expire.
                self._senders[mac] = (None, expires)
            else:
                self._senders[mac] = (ip, now + _ARP_TTL)
            if old != self._senders[mac][0] and not self._timer:
                self._timer = self.hass.loop.call_later(3, self._refresh)

    async def async_start(self) -> None:
        from homeassistant.components import ssdp, zeroconf
        from zeroconf.asyncio import AsyncServiceBrowser

        try:
            self._transport, _ = await self.hass.loop.create_datagram_endpoint(
                lambda: self, local_addr=("0.0.0.0", 5678)
            )
        except OSError as err:
            _LOGGER.warning("MNDP listener unavailable: %s", err)
        zc = await zeroconf.async_get_instance(self.hass)
        self._browser = AsyncServiceBrowser(
            zc,
            [f"{name}._tcp.local." for name in _SERVICES] + ["_snmp._udp.local."],
            handlers=[self._service_change],
        )
        self._unsubscribe = await ssdp.async_register_callback(self.hass, self._ssdp)

    @callback
    def close(self) -> None:
        self._closed = True
        self._stop_arp()
        if self._timer:
            self._timer.cancel()
        if self._transport:
            self._transport.close()
        if self._browser:
            self.hass.async_create_task(self._browser.async_cancel())
        if self._unsubscribe:
            self._unsubscribe()
        for task in list(self._pending.values()):
            task.cancel()
        self._records.clear()

    def _store(self, key, item: Observation | None, ttl: float = float("inf")):
        if self._closed:
            return
        old = self._records.get(key)
        if item is None:
            self._records.pop(key, None)
        elif old or len(self._records) < _LIMIT:
            self._records[key] = (item, monotonic() + ttl)
        else:
            return
        if (old[0] if old else None) != item and not self._timer:
            self._timer = self.hass.loop.call_later(3, self._refresh)

    def _refresh(self):
        self._timer = None
        self.hass.async_create_task(self.refresh())

    def datagram_received(self, data, addr):
        if item := _mndp(data, addr[0]):
            self._store(("MNDP", item.mac), item, 180)

    @callback
    def _ssdp(self, info, change):
        from homeassistant.components.ssdp import SsdpChange

        key = ("SSDP", info.ssdp_usn)
        if change is SsdpChange.BYEBYE:
            self._store(key, None)
            return
        ip = _ssdp_sender(getattr(info, "ssdp_headers", None) or {})
        if not ip:
            return
        # A multi-homed device can advertise another interface. A description
        # retrieved via that URL might even belong to a different machine.
        meta = {}
        with suppress(ValueError):
            if urlsplit(info.ssdp_location or "").hostname == ip:
                meta = info.upnp or {}
        kind = str(meta.get("deviceType") or info.ssdp_st)
        role = next(
            (
                role
                for code, role in (
                    ("InternetGatewayDevice", "Router"),
                    ("WLANAccessPoint", "Access point"),
                    ("MediaRenderer", "Media player"),
                    ("MediaServer", "Media server"),
                    ("Printer", "Printer"),
                )
                if code in kind
            ),
            None,
        )
        self._store(
            key,
            Observation(
                ip,
                "SSDP",
                name=_label(meta.get("friendlyName")),
                vendor=_label(meta.get("manufacturer")),
                model=_label(meta.get("modelName")) or _label(meta.get("modelNumber")),
                role=role,
            ),
            3600,
        )

    def _service_change(self, zeroconf, service_type, name, state_change):
        from zeroconf import ServiceStateChange

        key = (service_type, name)
        if self._closed:
            return
        if state_change is ServiceStateChange.Removed:
            if task := self._pending.pop(key, None):
                task.cancel()
            self._store(key, None)
        elif key not in self._pending and len(self._pending) < _LIMIT:
            task = self.hass.async_create_task(self._resolve(zeroconf, key))
            self._pending[key] = task

            def done(finished):
                if self._pending.get(key) is finished:
                    self._pending.pop(key)

            task.add_done_callback(done)

    async def _resolve(self, zc, key):
        from zeroconf import IPVersion
        from zeroconf.asyncio import AsyncServiceInfo

        service, name = key
        info = AsyncServiceInfo(service, name)
        if not await info.async_request(zc, 2500):
            return
        for address in info.parsed_addresses(IPVersion.V4Only):
            if ip := _address(address):
                self._store(key, _mdns_observation(ip, service, name, info.properties))
                break

    async def async_collect(self) -> list[Observation]:
        items = await self.hass.async_add_executor_job(_read_neighbors)
        now = monotonic()
        for key, (record, expires) in list(self._records.items()):
            if now >= expires:
                self._records.pop(key)
            else:
                items.append(record)
        return items
