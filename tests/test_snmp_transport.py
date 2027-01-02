"""Exercise actual PySNMP requests against a temporary loopback agent."""

import asyncio
import socket
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pysnmp.carrier.asyncio.dgram import udp
from pysnmp.entity import config
from pysnmp.entity.rfc3413 import cmdrsp, context
from pysnmp.hlapi.v3arch import asyncio as snmp
from pysnmp.proto import errind
from pysnmp.proto.rfc1902 import Integer, IpAddress, ObjectName, OctetString


class _Switch:
    """Minimal read-only MIB with one MAC, one port and a neighbor."""

    def __init__(self, driver):
        self.rows = {
            ObjectName(oid): value
            for oid, value in {
                driver.OID_SYS_NAME: OctetString("lab-switch"),
                driver.OID_SYS_DESCR: OctetString("Lab Model\nFirmware"),
                driver.OID_FDB_PORT + ".0.0.94.0.83.171": Integer(4),
                driver.OID_BASEPORT_IFINDEX + ".4": Integer(10),
                driver.OID_IFHIGH_SPEED + ".10": Integer(1000),
                driver.OID_IFOPER + ".10": Integer(1),
                driver.OID_IFTYPE + ".10": Integer(6),
                driver.OID_POE_STATUS + ".1.4": Integer(3),
                driver.OID_DEFAULT_IF: Integer(10),
                driver.OID_DEFAULT_HOP: IpAddress("192.0.2.50"),
                driver.OID_IFNAME + ".10": OctetString("eth4"),
                driver.OID_IF_MAU_TYPE + ".10.1": ObjectName(driver.OID_MAU_TYPES + ".26"),
                driver.OID_IFDESCR + ".10": OctetString("backup-name"),
                driver.OID_ARP_PHYS + ".10.192.0.2.50": OctetString(
                    hexValue="00005e0053ab"
                ),
                driver.OID_LLDP_REM_SYSNAME + ".0.4.1": OctetString("lab-core"),
                driver.OID_LLDP_LOC_PORTID + ".4": OctetString("eth4"),
            }.items()
        }
        self.walks = 0

    def read_variables(self, *bindings, **kwargs):
        return [(oid, self.rows.get(oid, snmp.NoSuchInstance())) for oid, _ in bindings]

    def read_next_variables(self, *bindings, **kwargs):
        self.walks += 1
        [(oid, _)] = bindings
        for name in sorted(self.rows):
            if name > oid:
                return [(name, self.rows[name])]
        return [(oid, snmp.EndOfMibView())]


@contextmanager
def _agent(mib, port=0):
    engine = snmp.SnmpEngine()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", port))
        sock.setblocking(False)
        transport = udp.UdpTransport().open_server_mode(sock=sock)
        config.add_transport(engine, udp.DOMAIN_NAME, transport)
        try:
            config.add_v1_system(engine, "lab", "test-community")
            config.add_v3_user(
                engine,
                "test-user",
                snmp.USM_AUTH_HMAC96_SHA,
                "test-auth-key",
                snmp.USM_PRIV_CFB128_AES,
                "test-priv-key",
            )
            ctx = context.SnmpContext(engine)
            ctx.unregister_context_name(b"")
            ctx.register_context_name(b"", mib)
            cmdrsp.GetCommandResponder(engine, ctx)
            cmdrsp.NextCommandResponder(engine, ctx)
            yield sock.getsockname()[1]
        finally:
            engine.close_dispatcher()


@pytest.mark.parametrize("version", ["2c", "3"])
def test_snmp_loopback(tg, version):
    async def exercise():
        mib = _Switch(tg.snmp)
        with _agent(mib) as port:
            driver = tg.snmp.SnmpDriver(
                SimpleNamespace(async_add_executor_job=asyncio.to_thread),
                {
                    "host": "127.0.0.1",
                    "port": port,
                    "version": version,
                    "community": "test-community",
                    "v3_user": "test-user",
                    "v3_auth_key": "test-auth-key",
                    "v3_priv_key": "test-priv-key",
                },
            )
            assert await driver.async_validate()
            assert mib.walks == 0
            result = await driver.async_fetch()
            assert result.reachable
            assert result.device_name == "lab-switch"
            assert result.device_model == "Lab Model"
            assert result.hosts[0].speed == "1G"
            assert result.ports["eth4"] == {"speed": "1G", "up": True, "route": True, "poe": True}
            assert result.gateway_macs["eth4"] == "00:00:5e:00:53:ab"
            assert result.port_media == {"eth4": "fiber"}
            assert [(h.mac, h.port) for h in result.hosts] == [
                ("00:00:5e:00:53:ab", "eth4")
            ]
            assert [(lease.mac, lease.ip) for lease in result.leases] == [
                ("00:00:5e:00:53:ab", "192.0.2.50")
            ]
            assert [(n.local_port, n.remote_id) for n in result.neighbors] == [
                ("eth4", "lab-core")
            ]

            del mib.rows[ObjectName(tg.snmp.OID_IFNAME + ".10")]
            del mib.rows[ObjectName(tg.snmp.OID_IF_MAU_TYPE + ".10.1")]
            del mib.rows[ObjectName(tg.snmp.OID_SYS_NAME)]
            result = await driver.async_fetch()
            assert result.device_name == "127.0.0.1"
            assert result.hosts[0].port == "backup-name"
            assert result.port_media == {}
            del mib.rows[ObjectName(tg.snmp.OID_SYS_DESCR)]
            with pytest.raises(tg.snmp.DriverConnectionError):
                await driver.async_validate()
            assert not (await driver.async_fetch()).reachable

    asyncio.run(asyncio.wait_for(exercise(), timeout=20))


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"v3_user": "test-user", "v3_priv_key": "test-priv-key"},
        {"v3_user": "test-user", "v3_auth_key": "short"},
    ],
)
def test_snmp_invalid_v3_config(tg, options):
    driver = tg.snmp.SnmpDriver(None, {"host": "127.0.0.1", "version": "3", **options})
    with pytest.raises(tg.snmp.DriverAuthError):
        asyncio.run(driver.async_validate())


@pytest.mark.parametrize("error", [errind.requestTimedOut, errind.unknownUserName])
def test_snmp_request_failure(tg, error, monkeypatch):
    """Surface the correct setup error and close the engine even on failure."""
    engine = Mock()
    hass = SimpleNamespace(async_add_executor_job=AsyncMock(return_value=engine))
    driver = tg.snmp.SnmpDriver(hass, {"host": "127.0.0.1"})
    monkeypatch.setattr(snmp, "get_cmd", AsyncMock(return_value=(error, 0, 0, ())))
    expected = (
        tg.snmp.DriverAuthError
        if error is errind.unknownUserName
        else tg.snmp.DriverConnectionError
    )
    with pytest.raises(expected):
        asyncio.run(driver.async_validate())
    engine.close_dispatcher.assert_called_once_with()
    assert not asyncio.run(driver.async_fetch()).reachable
    assert engine.close_dispatcher.call_count == 2
