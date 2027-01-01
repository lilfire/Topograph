"""Docker lookup must be scoped to an assigned host and a unique endpoint."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest


@pytest.fixture
def docker(tg):
    from topograph.discovery import docker
    return docker


def test_network_endpoints(docker):
    assert docker.parse_inventory([
        "/library 192.0.2.1 02:AA:00:00:00:11",
        "/library 198.51.100.2 02:aa:00:00:00:12",
        "/other 198.51.100.3 02:aa:00:00:00:12",
        "", "/no-network", "/bad-ip invalid 02:aa:00:00:00:01",
        "/zero 192.0.2.7 00:00:00:00:00:00", "/html<> 192.0.2.8 02:ab:cd:ef:11:22",
    ]) == {"02:aa:00:00:00:11": ("library", "192.0.2.1")}


def test_native_pairing_and_pinned_host(docker):
    """A real loopback SSH exchange, without Home Assistant or a Docker daemon."""
    import asyncssh

    async def scenario():
        store = NS(async_load=AsyncMock(return_value=None), async_save=AsyncMock())
        inv = docker.DockerInventory()
        await inv.async_load(store)
        host = NS(id="sample", ip="127.0.0.1", docker_host=True)
        hass = NS(async_add_executor_job=asyncio.to_thread)
        pub = await inv.async_configure(hass, host, "prepare", {})
        assert pub["authorized_key"].startswith('restrict,command="docker ps')
        assert "PRIVATE" not in str(pub)
        assert not pub["enabled"]
        key = asyncssh.import_public_key(inv._hosts[host.id]["public"])
        server_key = asyncssh.generate_private_key("ssh-ed25519")

        class Server(asyncssh.SSHServer):
            def public_key_auth_supported(self):
                return True

            def validate_public_key(self, username, candidate):
                return username == "viewer" and candidate == key

        def process(proc):
            assert proc.command == "topograph-docker-inventory"
            proc.stdout.write("/photos 192.0.2.44 02:00:00:00:00:44\n")
            proc.exit(0)

        async with await asyncssh.create_server(
            Server, host.ip, 0, server_host_keys=[server_key], process_factory=process
        ) as server:
            args = {"username": "viewer", "port": server.get_port(), "server_key": inv._hosts[host.id]["public"]}
            with pytest.raises(asyncssh.HostKeyNotVerifiable):
                await inv.async_configure(hass, host, "enable", args)
            assert not (await inv.async_configure(hass, host, "prepare", {}))["enabled"]
            args["server_key"] = server_key.export_public_key().decode()
            result = await inv.async_configure(hass, host, "enable", args)
            assert result == {"enabled":True, "endpoints":1}
            assert store.async_save.await_count == 2
            assert (await inv._read(host))["02:00:00:00:00:44"][0] == "photos"
            await inv.async_configure(hass, host, "forget", {})
            assert not inv._hosts and not inv._cache

    asyncio.run(scenario())


def test_refresh_scoping_cache_and_failure(tg, docker, monkeypatch):
    now = [100]
    monkeypatch.setattr(docker, "monotonic", lambda: now[0])
    call = AsyncMock(return_value={"02:00:00:00:00:10":("reader","192.0.2.10"),
                                  "02:00:00:00:00:20":("other","192.0.2.20")})
    monkeypatch.setattr(docker, "_fetch", call)
    inventory = docker.DockerInventory()
    host = tg.models.Node("host",ip="192.0.2.1",docker_host=True)
    cfg = {"host":{"guest_links":{"app":"docker","vm":"vm"}}}

    def poll():
        nodes = {"host":host, "app":tg.models.Node("app",mac="02:00:00:00:00:10",ip="192.0.2.9",
                                 name=cfg.get("app",{}).get("name")),
                 "vm":tg.models.Node("vm",mac="02:00:00:00:00:20")}
        asyncio.run(inventory.async_apply(nodes, cfg))
        assert nodes["vm"].name is None
        return nodes["app"]

    assert poll().name is None and call.await_count==0
    inventory._hosts["host"] = {"server_key":"pinned"}
    app=poll()
    assert (app.name,app.ip)==("reader","192.0.2.10")
    call.assert_awaited_once_with(host.ip, inventory._hosts["host"])
    call.return_value={"02:00:00:00:00:10":("renamed","192.0.2.10")}
    assert poll().name=="reader" and call.await_count==1
    now[0]+=61
    assert poll().name=="renamed"
    cfg["app"]={"name":"Custom"}
    assert poll().name=="Custom"
    del cfg["app"]
    now[0]+=61
    call.side_effect=TimeoutError
    assert poll().name is None
    host.docker_host=False
    now[0]+=61
    assert poll().name is None and call.await_count==3


def test_password_bootstrap_loopback(docker, tmp_path):
    """Use an isolated password account and SFTP home on a real SSH listener."""
    import secrets

    import asyncssh

    async def scenario():
        inv = docker.DockerInventory()
        store = NS(async_load=AsyncMock(return_value=None), async_save=AsyncMock())
        await inv.async_load(store)
        hass = NS(async_add_executor_job=asyncio.to_thread)
        host = NS(id="host", ip="127.0.0.1", docker_host=True)
        secret = secrets.token_urlsafe(25)
        events = []
        auth = tmp_path / ".ssh" / "authorized_keys"
        reject_key = True

        class Server(asyncssh.SSHServer):
            def password_auth_supported(self):
                return True

            def validate_password(self, username, password):
                events.append("password")
                return username == "viewer" and password == secret

            def public_key_auth_supported(self):
                return True

            def validate_public_key(self, username, key):
                events.append("key")
                return (not reject_key and username == "viewer" and auth.is_file()
                        and key.export_public_key().strip() in auth.read_bytes())

        def process(proc):
            if proc.command == "topograph-docker-inventory":
                proc.stdout.write("/books 192.0.2.44 02:00:00:00:00:44\n")
            else:
                assert proc.command.endswith("docker ps -q >/dev/null")
            proc.exit(0)

        server_key = asyncssh.generate_private_key("ssh-ed25519")
        async with await asyncssh.create_server(
            Server, host.ip, 0, server_host_keys=[server_key], process_factory=process,
            sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=str(tmp_path))
        ) as server:
            async def probe():
                reply = await inv.async_probe(host, "admin", "viewer", server.get_port())
                assert reply["fingerprint"] == server_key.get_fingerprint("sha256")
                return reply["challenge"]

            async def install(approval, value=secret):
                return await inv.async_install(hass, host, "admin", approval, value)

            token = await probe()
            assert not events and not inv._hosts
            with pytest.raises(docker.PairingError, match="expired"):
                await inv.async_install(hass, host, "another-admin", token, secret)
            with pytest.raises(docker.PairingError, match="auth"):
                await install(token, "incorrect-fixture")
            assert not auth.exists() and not inv._hosts
            with pytest.raises(docker.PairingError, match="expired"):
                await install(token)
            token = await probe()
            previous = inv._pending["admin", host.id]
            inv._pending["admin", host.id] = (*previous[:-1], docker._new_identity()["public"])
            events.clear()
            with pytest.raises(docker.PairingError, match="host_changed"):
                await install(token)
            assert "password" not in events
            with pytest.raises(docker.PairingError, match="verify"):
                await install(await probe())
            assert not auth.exists() and not inv._hosts
            before = b"# preserve existing entries without final newline"
            auth.write_bytes(before)
            with pytest.raises(docker.PairingError, match="verify"):
                await install(await probe())
            assert auth.read_bytes() == before
            reject_key = False
            store.async_save.side_effect = OSError("test")
            with pytest.raises(docker.PairingError, match="save"):
                await install(await probe())
            assert auth.read_bytes() == before and not inv._hosts
            store.async_save.side_effect = None
            result = await install(await probe())
            assert result == {"enabled": True, "endpoints": 1}
            assert auth.read_bytes().startswith(before + b'\nrestrict,command="docker ps')
            assert auth.read_bytes().count(b"topograph-docker") == 1
            assert secret not in repr(store.async_save.await_args_list)
            assert secret not in repr(inv.__dict__) and secret not in repr(result)
            with pytest.raises(docker.PairingError, match="connected"):
                await probe()
            events.clear()
            store.async_load.return_value = store.async_save.await_args.args[0]
            reloaded = docker.DockerInventory()
            await reloaded.async_load(store)
            rows = await reloaded._read(host)
            assert rows["02:00:00:00:00:44"][0] == "books"
            assert "password" not in events and "key" in events

    asyncio.run(scenario())


def test_docker_password_api_is_admin_only_and_uses_selected_host(tg, monkeypatch):
    """Exercise the HTTP boundary without a running Home Assistant instance."""
    import importlib.util
    import sys
    from pathlib import Path

    class View:
        @staticmethod
        def json(payload, status_code=200, **kwargs):
            return status_code, payload

    class Request(dict):
        content_type = "application/json"

        async def json(self):
            return dict(self.payload)

    host = NS(id="server", ip="192.0.2.10", docker_host=True)
    docker = NS(async_probe=AsyncMock(return_value={"fingerprint":"test"}),
                async_install=AsyncMock(return_value={"enabled":True}))
    coordinator = NS(local=True, data={"index":{"server":host}}, docker=docker,
                     async_request_refresh=AsyncMock())
    for name, mod in {
        "homeassistant.components": NS(),
        "homeassistant.components.frontend": NS(add_extra_js_url=None),
        "homeassistant.components.http": NS(KEY_HASS="hass", KEY_HASS_USER="user", StaticPathConfig=None),
        "homeassistant.helpers.http": NS(HomeAssistantView=View),
        "topograph.websocket_api": NS(_resolve_coordinator=lambda *_: coordinator),
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)
    path = Path(tg.coordinator.__file__).with_name("frontend.py")
    spec = importlib.util.spec_from_file_location("topograph.frontend", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    view = module.DockerSetupView()
    request = Request(user=NS(id="test",is_admin=False))
    request.app = {"hass": NS(async_create_task=lambda task: task.close())}
    request.payload = {"action":"probe", "node_id":"server", "username":"viewer", "ip":"198.51.100.3"}
    assert asyncio.run(view.post(request))[0] == 403
    assert not docker.async_probe.called
    request["user"].is_admin = True
    assert asyncio.run(view.post(request)) == (200,{"fingerprint":"test"})
    docker.async_probe.assert_awaited_once_with(host,"test","viewer",22)
    request.payload = {"node_id":"server", "action":"install", "password":"test", "challenge":"one"}
    assert asyncio.run(view.post(request))[0] == 400
    assert not docker.async_install.called
    request.payload["confirmed"] = True
    assert asyncio.run(view.post(request)) == (200,{"enabled":True})
    docker.async_install.side_effect = ValueError("sensitive detail")
    assert asyncio.run(view.post(request)) == (200,{"error":"connection"})
    host.docker_host = False
    assert asyncio.run(view.post(request)) == (200,{"error":"host_changed"})
