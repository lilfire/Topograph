"""Test fixtures that load Topograph's pure-logic modules without Home Assistant.

The integration's HA-facing modules (coordinator, sensors, config flow) need a
running Home Assistant to import. The *logic* under test here — the topology
builder, MAC/OUI handling, and the SNMP MIB parser — does not. This loader
builds a stub ``topograph`` package and a minimal ``homeassistant.core`` stub so
those modules import and run in plain CI without the HA test harness.
"""

from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys
import types
from types import SimpleNamespace

import pytest

PKG_DIR = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "topograph"


def _install_ha_stub() -> None:
    if "homeassistant.core" in sys.modules:
        return
    ha = types.ModuleType("homeassistant")
    ha.__path__ = []  # mark as package
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = type("HomeAssistant", (), {})
    core.callback = lambda fn: fn
    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []
    uc = types.ModuleType("homeassistant.helpers.update_coordinator")

    class _DUC:
        def __init__(self, *a, **k):
            pass

        def __class_getitem__(cls, item):
            return cls

    uc.DataUpdateCoordinator = _DUC
    aiohttp = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp.async_get_clientsession = lambda *a, **k: None
    sys.modules.update(
        {
            "homeassistant": ha,
            "homeassistant.core": core,
            "homeassistant.helpers": helpers,
            "homeassistant.helpers.update_coordinator": uc,
            "homeassistant.helpers.aiohttp_client": aiohttp,
        }
    )


def _load(dotted: str, rel: str):
    spec = importlib.util.spec_from_file_location(f"topograph.{dotted}", PKG_DIR / rel)
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"topograph.{dotted}"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def tg() -> SimpleNamespace:
    """Loaded pure-logic modules: const, models, oui, builder, snmp."""
    _install_ha_stub()

    pkg = types.ModuleType("topograph")
    pkg.__path__ = [str(PKG_DIR)]
    sys.modules["topograph"] = pkg
    disc = types.ModuleType("topograph.discovery")
    disc.__path__ = [str(PKG_DIR / "discovery")]
    sys.modules["topograph.discovery"] = disc

    const = _load("const", "const.py")
    models = _load("models", "models.py")
    oui = _load("oui", "oui.py")
    asyncio.run(oui.async_load_vendors())
    builder = _load("builder", "builder.py")
    _load("discovery.base", "discovery/base.py")
    local = _load("discovery.local", "discovery/local.py")
    _load("discovery._ssh", "discovery/_ssh.py")
    mikrotik = _load("discovery.mikrotik", "discovery/mikrotik.py")
    snmp = _load("discovery.snmp", "discovery/snmp.py")
    unifi = _load("discovery.unifi", "discovery/unifi.py")
    omada = _load("discovery.omada", "discovery/omada.py")
    cisco = _load("discovery.cisco", "discovery/cisco.py")
    openwrt = _load("discovery.openwrt", "discovery/openwrt.py")
    arubaoscx = _load("discovery.arubaoscx", "discovery/arubaoscx.py")
    edgeos = _load("discovery.edgeos", "discovery/edgeos.py")
    hypervisor = _load("discovery.hypervisor", "discovery/hypervisor.py")
    coordinator = _load("coordinator", "coordinator.py")

    return SimpleNamespace(
        const=const,
        models=models,
        oui=oui,
        builder=builder,
        local=local,
        mikrotik=mikrotik,
        snmp=snmp,
        unifi=unifi,
        omada=omada,
        cisco=cisco,
        openwrt=openwrt,
        arubaoscx=arubaoscx,
        edgeos=edgeos,
        hypervisor=hypervisor,
        coordinator=coordinator,
    )
