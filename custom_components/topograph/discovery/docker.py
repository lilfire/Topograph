"""Resolve assigned Docker guests directly over SSH with per-host, forced-command keys."""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from ipaddress import IPv4Address
from time import monotonic

from ..oui import normalize_mac

_LOGGER = logging.getLogger(__name__)
# No host, container name, or other discovery data is interpolated into the command.
_COMMAND = (
    "docker ps -q | xargs -r docker inspect --format "
    "'{{range .NetworkSettings.Networks}}{{$.Name}} {{.IPAddress}} "
    "{{.MacAddress}}{{println}}{{end}}'"
)


def parse_inventory(lines: list[str]) -> dict[str, tuple[str, str]]:
    """One endpoint per network. Reject ambiguous MACs across Docker networks."""
    rows = {}
    ambiguous = set()
    for line in lines:
        fields = line.split()
        if len(fields) != 3:
            continue
        name, ip, mac = fields
        if not re.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9_.-]*", name):
            continue
        if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", mac):
            continue
        mac = mac.lower()
        if int(mac[:2], 16) & 1 or mac == "00:00:00:00:00:00":
            continue
        try:
            address = IPv4Address(ip)
        except ValueError:
            continue
        if address.is_unspecified or address.is_multicast or address.is_loopback:
            continue
        record = (name[1:], ip)
        if mac in rows and rows[mac] != record:
            ambiguous.add(mac)
        rows[mac] = record
    return {mac: row for mac, row in rows.items() if mac not in ambiguous}


def _new_identity():
    import asyncssh

    key = asyncssh.generate_private_key("ssh-ed25519")
    return {
        "private": key.export_private_key().decode(),
        "public": key.export_public_key().decode().strip(),
    }


async def _fetch(ip, settings):
    """Only the dedicated key and pinned server identity are accepted."""
    import asyncssh

    host_key = asyncssh.import_public_key(settings["server_key"])
    key = asyncssh.import_private_key(settings["private"])
    async with asyncio.timeout(12):
        async with asyncssh.connect(
            str(IPv4Address(ip)), port=settings["port"], username=settings["username"],
            known_hosts=([host_key], [], []), client_keys=[key], config=None,
            agent_path=None, preferred_auth="publickey", client_host_keys=None,
        ) as conn:
            # The public key's forced command, not client input, supplies the command.
            result = await conn.run("topograph-docker-inventory", check=True, timeout=10)
    return parse_inventory(result.stdout.splitlines())


class PairingError(Exception):
    """Only the short error identifier is safe to send to the browser."""


def _authorized_key(identity):
    return f'restrict,command="{_COMMAND}" {identity["public"]} topograph-docker'


_AUTH = ".ssh/authorized_keys"


async def _read_keys(sftp):
    import asyncssh

    try:
        info = await sftp.lstat(_AUTH)
    except asyncssh.SFTPNoSuchFile:
        return None
    if info.type != asyncssh.FILEXFER_TYPE_REGULAR or (info.size or 0) > 1024 * 1024:
        raise PairingError("unsafe_file")
    async with sftp.open(_AUTH, "rb") as stream:
        return await stream.read()


async def _append_key(sftp, identity):
    """Add exactly one restricted line. Never weaken options on an existing key."""
    import asyncssh

    try:
        folder = await sftp.lstat(".ssh")
    except asyncssh.SFTPNoSuchFile:
        await sftp.mkdir(".ssh", asyncssh.SFTPAttrs(permissions=0o700))
    else:
        if folder.type != asyncssh.FILEXFER_TYPE_DIRECTORY:
            raise PairingError("unsafe_file")

    before = await _read_keys(sftp)
    contents = before or b""
    line = _authorized_key(identity).encode("ascii")
    key_data = identity["public"].split()[1].encode("ascii")
    existing = [row for row in contents.splitlines() if key_data in row.split()]
    if existing:
        if existing == [line]:
            return None
        raise PairingError("key_conflict")
    addition = (b"\n" if contents and not contents.endswith(b"\n") else b"") + line + b"\n"
    mode = "xb" if before is None else "ab"
    async with sftp.open(_AUTH, mode, asyncssh.SFTPAttrs(permissions=0o600)) as stream:
        await stream.write(addition)
    return before, contents + addition


async def _undo_append(sftp, change):
    """Only undo our own append and never overwrite a concurrent edit."""
    before, expected = change
    if await _read_keys(sftp) != expected:
        raise PairingError("check_keys")
    if before is None:
        await sftp.remove(_AUTH)
    else:
        await sftp.truncate(_AUTH, len(before))


async def _install(ip, candidate, password, commit):
    """Use one password session and a separate, key-only verification session."""
    import asyncssh

    server = asyncssh.import_public_key(candidate["server_key"])
    change = None
    stage = "connection"
    try:
        async with asyncio.timeout(35):
            async with asyncssh.connect(
                ip, port=candidate["port"], username=candidate["username"],
                known_hosts=([server], [], []), config=None, agent_path=None,
                client_keys=None, client_host_keys=None, preferred_auth="password",
                password=password, login_timeout=12,
            ) as conn:
                stage = "docker_access"
                await conn.run("command -v xargs >/dev/null && docker ps -q >/dev/null",
                               check=True, timeout=6)
                stage = "sftp"
                async with conn.start_sftp_client() as sftp:
                    change = await _append_key(sftp, candidate)
                    try:
                        stage = "verify"
                        if change and await _read_keys(sftp) != change[1]:
                            raise PairingError("check_keys")
                        rows = await _fetch(ip, candidate)
                        stage = "save"
                        await commit(rows)
                    except (Exception, asyncio.CancelledError):
                        if change:
                            stage_on_error = stage
                            stage = "check_keys"
                            async with asyncio.timeout(5):
                                await _undo_append(sftp, change)
                            stage = stage_on_error
                        raise
                    return rows
    except PairingError:
        raise
    except asyncssh.HostKeyNotVerifiable:
        raise PairingError("host_changed") from None
    except asyncssh.PermissionDenied:
        raise PairingError("auth" if stage == "connection" else stage) from None
    except Exception:  # noqa: BLE001 - Never return raw login or key errors to the client.
        raise PairingError(stage) from None


class DockerInventory:
    """Per-map credentials live in private storage, never in the topology or options."""

    def __init__(self):
        self._store = None
        self._hosts = {}
        self._cache = {}
        self._lock = asyncio.Lock()
        self._pending = {}

    async def async_load(self, store):
        self._store = store
        self._hosts = await store.async_load() or {}

    async def async_probe(self, host, admin, username, port):
        """Get a server fingerprint without logging in or accepting a password."""
        import asyncssh

        if "server_key" in self._hosts.get(host.id, {}):
            raise PairingError("connected")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", username):
            raise PairingError("username")
        ip = str(IPv4Address(host.ip))
        async with asyncio.timeout(10):
            server = await asyncssh.get_server_host_key(ip, port=port, config=None)
        if not server:
            raise PairingError("connection")
        challenge = secrets.token_urlsafe(24)
        self._pending[(admin, host.id)] = (
            challenge, monotonic() + 300, ip, username, port, server.export_public_key().decode().strip()
        )
        return {"fingerprint": server.get_fingerprint("sha256"), "algorithm": server.get_algorithm(),
                "challenge": challenge, "ip": ip}

    async def async_install(self, hass, host, admin, challenge, password):
        """One user, selected host, port and verified key per one-use approval."""
        async with self._lock:
            pending = self._pending.pop((admin, host.id), None)
            if not pending or pending[0] != challenge or monotonic() >= pending[1]:
                raise PairingError("expired")
            _, _, ip, username, port, server_key = pending
            if host.ip != ip or not host.docker_host:
                raise PairingError("host_changed")
            identity = self._hosts.get(host.id)
            if identity and "server_key" in identity:
                raise PairingError("connected")
            if not identity:
                identity = await hass.async_add_executor_job(_new_identity)
            candidate = {**identity, "username": username, "port": port, "server_key": server_key}

            async def commit(rows):
                updated = {**self._hosts, host.id: candidate}
                await self._store.async_save(updated)
                self._hosts = updated
                self._cache[host.id] = (monotonic(), rows)

            rows = await _install(ip, candidate, password, commit)
            return {"enabled": True, "endpoints": len(rows)}

    async def async_configure(self, hass, host, action, msg):
        """An administrator explicitly pairs each Docker host from the rack editor."""
        async with self._lock:
            key = host.id
            saved = self._hosts.get(key)
            if action == "forget":
                self._pending = {k: v for k, v in self._pending.items() if k[1] != key}
                updated = {k: v for k, v in self._hosts.items() if k != key}
                await self._store.async_save(updated)
                self._hosts = updated
                self._cache.pop(key, None)
                return {"enabled": False}
            if action == "prepare" and not saved:
                saved = await hass.async_add_executor_job(_new_identity)
                updated = {**self._hosts, key: saved}
                await self._store.async_save(updated)
                self._hosts = updated
            if not saved:
                raise ValueError("Pair the host first")
            if action == "enable":
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", msg.get("username", "")):
                    raise ValueError("Invalid user")
                candidate = {
                    **saved, "username": msg["username"], "port": msg.get("port", 22),
                    "server_key": msg["server_key"].strip(),
                }
                rows = await _fetch(host.ip, candidate)
                updated = {**self._hosts, key: candidate}
                await self._store.async_save(updated)
                self._hosts = updated
                self._cache[key] = (monotonic(), rows)
                return {"enabled": True, "endpoints": len(rows)}
            return {
                "enabled": "server_key" in saved,
                "username": saved.get("username", ""),
                "port": saved.get("port", 22),
                "authorized_key": _authorized_key(saved),
            }

    async def _read(self, host):
        now = monotonic()
        settings = self._hosts.get(host.id, {})
        if not host.ip or "server_key" not in settings:
            return {}
        cached = self._cache.get(host.id)
        if cached and now - cached[0] < 60:
            return cached[1]
        try:
            rows = await _fetch(host.ip, settings)
        except Exception as err:  # noqa: BLE001 - One unavailable host must not stop discovery.
            _LOGGER.debug("Docker inventory unavailable (%s)", type(err).__name__)
            rows = {}
        if self._hosts.get(host.id) is not settings:
            return {}
        self._cache[host.id] = (now, rows)
        return rows

    async def async_apply(self, index, placements):
        targets = {}
        for key, settings in placements.items():
            host = index.get(key)
            links = settings.get("guest_links", {})
            if host and host.docker_host and key in self._hosts and "docker" in links.values():
                targets[key] = [g for g, kind in links.items() if kind == "docker"]
        self._cache = {k: v for k, v in self._cache.items() if k in targets}
        inventories = await asyncio.gather(*(self._read(index[k]) for k in targets))
        for guests, rows in zip(targets.values(), inventories, strict=True):
            for guest in guests:
                node = index.get(guest)
                if not node or not (match := rows.get(normalize_mac(node.mac))):
                    continue
                name, ip = match
                if not placements.get(guest, {}).get("name") and (
                    not node.name or node.name in (node.ip, node.mac, node.id, node.vendor, node.last_ip)
                    or node.name_from_vendor
                ):
                    node.name, node.name_from_vendor = name, False
                node.ip = ip
                node.last_ip = node.last_ip_seen = None
                if "Docker" not in node.observed_via:
                    node.observed_via = [*node.observed_via, "Docker"]
