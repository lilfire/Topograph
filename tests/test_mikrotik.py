"""RouterOS session isolation, using librouteros and a small loopback fixture."""

import asyncio
import ssl
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.parametrize(("monitor","expected"), [
    ({"sfp-connector-type":"LC"}, "fiber"),
    ({"sfp-wavelength":"1310nm"}, "fiber"),
    ({"sfp-connector-type":"RJ45"}, "copper"),
    ({"sfp-connector-type":"copper-pigtail"}, "dac"),
    ({"sfp-module-present":False,"sfp-connector-type":"LC"}, "unknown"),
    ({"sfp-type":"SFP+", "rate":"10Gbps"}, "unknown"),
])
def test_module_evidence(tg, monitor, expected):
    assert tg.mikrotik._module_medium(monitor) == expected


def test_controller_radio_ownership_and_band(tg):
    mt = tg.mikrotik
    owners = mt._radio_owners(
        [{"remote-cap-name": "remote", "interface": "wifi1"}],
        [{"name": "remote", "identity": "Lab AP"}],
    )
    assert owners == {"wifi1": "Lab AP"}
    assert mt._wifi_band({"tx-rate-set": "5Mbps", "interface": "lab 2,4"}) == "2.4"
    assert mt._wifi_band({"tx-rate-set": "54Mbps", "interface": "wifi5"}) is None
    assert mt._wifi_band({"band": "5ghz-ac"}) == "5"


def test_only_bound_leases_use_live_address(tg):
    driver = tg.mikrotik.MikroTikDriver(None, {"host": "192.0.2.1", "username": "test"})
    sample = {"mac-address": "00:00:5e:00:53:01", "address": "192.0.2.3"}
    leases = driver._read_leases([
        dict(sample, status="waiting"),
        dict(sample, status="bound", disabled="true"),
        dict(sample, status="offered"),
        {**sample, "status": "bound", "active-address": "192.0.2.5",
         "active-mac-address": "00:00:5e:00:53:05"},
    ])
    assert [(l.mac, l.ip) for l in leases] == [("00:00:5e:00:53:05", "192.0.2.5")]


def _reply(*words):
    # The fixture only needs short (<128 byte) words.
    return b"".join(bytes([len(w)]) + w for w in words) + b"\x00"


async def _command(stream):
    words = []
    while size := (await stream.readexactly(1))[0]:
        words.append(await stream.readexactly(size))
    return words[0].decode()


def test_independent_routeros_commands(tg, monkeypatch):
    mt = tg.mikrotik
    monkeypatch.setattr(mt, "_SYSTEM_TIMEOUT", 0.15)
    monkeypatch.setattr(mt, "_COMMAND_TIMEOUT", 0.3)

    async def run():
        calls = []
        sessions = []

        async def serve(reader, writer):
            sequence = []
            sessions.append(sequence)
            try:
                while True:
                    command = await _command(reader)
                    calls.append(command)
                    sequence.append(command)
                    if command in (
                        "/system/identity/print",
                        "/ip/dhcp-server/lease/print",
                    ):
                        # No answer until the client discards this connection.
                        await reader.read()
                        return
                    if command == "/interface/bridge/host/print":
                        writer.write(
                            _reply(b"!re", b"=mac-address=00:00:5E:00:53:AA", b"=local=true", b"=on-interface=bridge")
                        )
                        writer.write(
                            _reply(
                                b"!re",
                                b"=mac-address=00:00:5E:00:53:01",
                                b"=on-interface=ether48",
                            )
                        )
                    elif command == "/interface/ethernet/print":
                        writer.write(_reply(
                            b"!re", b"=name=sfp1", b"=mac-address=00:00:5E:00:53:AB",
                            b"=orig-mac-address=00:00:5E:00:53:AC",
                        ))
                        writer.write(_reply(b"!re", b"=name=ether1", b"=default-name=ether1", b"=running=true", b"=mac-address=00:00:00:00:00:00"))
                        writer.write(_reply(b"!re", b"=name=uplink", b"=default-name=sfp2", b"=.id=*A"))
                    elif command == "/ip/route/print":
                        writer.write(_reply(b"!re", b"=active=true", b"=dst-address=0.0.0.0/0",
                                            b"=immediate-gw=192.0.2.254%ether1"))
                    elif command == "/interface/ethernet/monitor":
                        if "/system/resource/print" not in calls:
                            await reader.read()
                            return
                        writer.write(_reply(b"!re", b"=name=uplink", b"=sfp-connector-type=LC"))
                        writer.write(_reply(b"!re", b"=name=ether1", b"=status=link-ok", b"=rate=1Gbps"))
                        writer.write(_reply(b"!re", b"=name=sfp1", b"=sfp-connector-type=copper-pigtail"))
                    elif command == "/ip/arp/print":
                        writer.write(
                            _reply(
                                b"!re",
                                b"=mac-address=00:00:5E:00:53:01",
                                b"=address=192.0.2.40",
                            )
                        )
                    elif command == "/interface/wifi/registration-table/print":
                        writer.write(_reply(b"!trap", b"=message=unsupported path"))
                    elif command == "/interface/wireless/registration-table/print":
                        writer.write(
                            _reply(
                                b"!re",
                                b"=mac-address=00:00:5E:00:53:02",
                                b"=interface=wlan1",
                            )
                        )
                    elif command == "/system/resource/print":
                        writer.write(_reply(b"!re", b"=board-name=Lab switch"))
                    writer.write(_reply(b"!done"))
                    await writer.drain()
            except asyncio.IncompleteReadError:
                pass
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            config = {
                "host": "127.0.0.1",
                "port": server.sockets[0].getsockname()[1],
                "username": "test",
            }
            driver = mt.MikroTikDriver(None, config)
            assert await driver.async_validate()
            assert calls == ["/login"]
            result = await asyncio.wait_for(driver.async_fetch(), 4)
            assert sessions[1][1] == "/interface/bridge/host/print"
            assert sessions[2][1] == "/ip/arp/print"
            assert sessions[3][1] == "/system/resource/print"
            assert result.reachable and result.device_model == "Lab switch"
            assert [h.port for h in result.hosts] == ["ether48"]
            assert result.interface_macs == {"00:00:5e:00:53:aa", "00:00:5e:00:53:ab"}
            assert result.port_count == 1
            assert result.ports["ether1"]["route"]
            assert result.ports["ether1"]["speed"] == "1Gbps"
            assert result.port_media == {"sfp1":"dac", "uplink":"fiber", "ether1":"copper"}
            assert calls.count("/interface/ethernet/monitor") == 1
            assert result.leases[0].ip == "192.0.2.40"
            assert result.wifi[0].ap_id == "wlan1"
            calls.clear()
            second = await driver.async_fetch()
            assert second.device_model == "Lab switch"
            assert second.reachable and second.hosts == result.hosts
            assert second.port_media["uplink"] == "unknown"
            assert all(not c.startswith("/system") for c in calls)

    asyncio.run(run())


def test_failed_reconnect_preserves_ports(tg, monkeypatch):
    mt = tg.mikrotik

    async def rows(*path):
        if path == ("interface", "bridge", "host"):
            yield {"mac-address": "00:00:5E:00:53:01", "on-interface": "ether5"}
        else:
            raise ConnectionResetError

    api = SimpleNamespace(path=rows, close=AsyncMock())
    connect = AsyncMock(side_effect=[api, OSError()])
    monkeypatch.setattr(mt, "async_connect", connect)
    driver = mt.MikroTikDriver(None, {"host": "192.0.2.1", "username": "test"})
    result = asyncio.run(driver.async_fetch())
    assert result.reachable and result.hosts[0].port == "ether5"
    assert connect.await_count == 2
    api.close.assert_awaited_once()


def test_login_failure_and_tls_are_distinct(tg, monkeypatch):
    mt = tg.mikrotik
    for error, expected in [
        (mt.TrapError("rejected"), mt.DriverAuthError),
        (ssl.SSLError(), mt.RouterOSTLSError),
    ]:
        connect = AsyncMock(side_effect=error)
        monkeypatch.setattr(mt, "async_connect", connect)
        driver = mt.MikroTikDriver(None, {"host": "192.0.2.1", "username": "test"})
        with pytest.raises(expected):
            asyncio.run(driver.async_validate())
        connect.assert_awaited_once()


def test_cancelled_read_closes_connection(tg, monkeypatch):
    async def run():
        started = asyncio.Event()

        async def rows(*path):
            started.set()
            await asyncio.Event().wait()
            yield {}

        api = SimpleNamespace(path=rows, close=AsyncMock())
        monkeypatch.setattr(tg.mikrotik, "async_connect", AsyncMock(return_value=api))
        driver = tg.mikrotik.MikroTikDriver(
            None, {"host": "192.0.2.1", "username": "test"}
        )
        task = asyncio.create_task(driver.async_fetch())
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        api.close.assert_awaited_once()

    asyncio.run(run())


def test_timeout_before_and_during_login(tg, monkeypatch):
    mt = tg.mikrotik
    driver = mt.MikroTikDriver(None, {"host": "192.0.2.1", "username": "test"})

    async def run():
        for error, reason in [
            (TimeoutError(), "routeros_connect_timeout"),
            (ConnectionRefusedError(), "routeros_refused"),
        ]:
            monkeypatch.setattr(mt, "async_connect", AsyncMock(side_effect=error))
            with pytest.raises(mt.RouterOSConnectionError) as exc:
                await driver.async_validate()
            assert exc.value.reason == reason

        async def connect(**kwargs):
            assert kwargs["ssl_wrapper"] is None
            await kwargs["login_method"](None, "test", "")

        async def stalled_login(*args):
            await asyncio.Event().wait()

        monkeypatch.setattr(mt, "_LOGIN_TIMEOUT", 0.05)
        monkeypatch.setattr(mt, "async_connect", connect)
        monkeypatch.setattr(mt, "async_plain", stalled_login)
        with pytest.raises(mt.RouterOSConnectionError) as exc:
            await asyncio.wait_for(driver.async_validate(), 1)
        assert exc.value.reason == "routeros_login_timeout"
        monkeypatch.setattr(
            mt, "async_plain", AsyncMock(side_effect=ConnectionResetError())
        )
        with pytest.raises(mt.RouterOSConnectionError) as exc:
            await driver.async_validate()
        assert exc.value.reason == "routeros_login_interrupted"

    asyncio.run(run())


def test_login_can_outlast_connection_deadline(tg, monkeypatch):
    mt = tg.mikrotik
    assert mt._LOGIN_TIMEOUT > 60
    monkeypatch.setattr(mt, "_CONNECT_TIMEOUT", 0.05)
    api = SimpleNamespace(close=AsyncMock())

    async def connect(**kwargs):
        assert kwargs["timeout"] >= mt._LOGIN_TIMEOUT
        await kwargs["login_method"](api, "test", "")
        return api

    async def delayed_login(*args):
        await asyncio.sleep(0.15)

    monkeypatch.setattr(mt, "async_connect", connect)
    monkeypatch.setattr(mt, "async_plain", delayed_login)
    driver = mt.MikroTikDriver(None, {"host": "192.0.2.1", "username": "test"})
    assert asyncio.run(driver.async_validate())
    api.close.assert_awaited_once()


def test_cancelled_login_closes_socket(tg):
    async def run():
        started = asyncio.Event()
        closed = asyncio.Event()

        async def serve(reader, writer):
            try:
                assert await _command(reader) == "/login"
                started.set()
                if await reader.read() == b"":
                    closed.set()
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            config = {
                "host": "127.0.0.1",
                "port": server.sockets[0].getsockname()[1],
                "username": "test",
            }
            driver = tg.mikrotik.MikroTikDriver(None, config)
            task = asyncio.create_task(driver.async_validate())
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(closed.wait(), 2)

    asyncio.run(run())


@pytest.mark.parametrize(("row", "watts"), [
    ({"poe-out-power": "5.1W", "poe-out-voltage": "23.2V"}, 5.1),
    ({"poe-out-power": "6W", "poe-out-voltage": "53V"}, 6),
    ({"poe-out-power": "5.1", "poe-out-voltage": "23.2"}, 5.1),
    ({"poe-out-power": "60", "poe-out-voltage": "265"}, 6),  # raw tenths
    ({"poe-out-power": "6", "poe-out-voltage": "53"}, 6),
    ({"poe-out-power": "60"}, None),  # the scale cannot be known
    ({}, None),
])
def test_poe_watts_scale(tg, row, watts):
    assert tg.mikrotik._poe_watts(row) == watts


@pytest.mark.parametrize("failure", [None, "trap", "timeout", "monitor"])
def test_poe_is_optional_and_last(tg, monkeypatch, failure):
    mt = tg.mikrotik
    monkeypatch.setattr(mt, "_SYSTEM_TIMEOUT", 0.1)
    statuses = {
        "ether1": {"poe-out-status": "powered-on", "poe-out-power": "6.2W", "poe-out-voltage": "53.1V"},
        "ether2": {"poe-out-status": "waiting-for-load"},
        "ether3": {"poe-out-status": "short-circuit"},
        "ether4": {"poe-out-status": "controller-error"},
        "ether5": {"poe-out-status": "powered-on"},  # no measurement on this board
    }
    calls = []

    async def rows(path, params):
        calls.append(path)
        if path == ("interface", "ethernet"):
            for name in (*statuses, "ether6"):
                yield {"name": name, "default-name": name, "running": "true"}
        elif path == ("interface", "ethernet", "poe"):
            if failure == "trap":
                raise mt.TrapError("no such command")
            if failure == "timeout":
                await asyncio.sleep(5)
            for index, name in enumerate(statuses):
                yield {".id": f"*{index}", "name": name, "poe-out": "auto-on"}
        elif path == ("interface", "ethernet", "poe", "monitor"):
            assert params == {"numbers": "*0,*1,*2,*3,*4", "once": ""}
            if failure == "monitor":
                raise mt.TrapError("not enough permissions")
            for name, status in statuses.items():
                yield {"name": name, **status}

    class Api:
        close = AsyncMock()

        def path(self, *path):
            return rows(path, {})

        def __call__(self, command, **params):
            return rows(tuple(command.strip("/").split("/")), params)

        def rawCmd(self, command, *words):
            return rows(("raw", command), {})

    monkeypatch.setattr(mt, "async_connect", AsyncMock(return_value=Api()))
    driver = mt.MikroTikDriver(None, {"host": "192.0.2.1", "username": "test"})
    result = asyncio.run(driver.async_fetch())
    assert result.reachable and len(result.ports) == 6
    poe = {n: (f.get("poe"), f.get("poe_watts")) for n, f in result.ports.items() if "poe" in f}
    if failure:
        assert poe == {}
        assert calls[-1][:3] == ("interface", "ethernet", "poe")
    else:
        assert poe == {
            "ether1": (True, 6.2), "ether2": (False, None),
            "ether3": (False, None), "ether5": (True, None),
        }
