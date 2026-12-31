"""Config and options flow for Topograph.

Each config entry is one discovery source. The user picks a platform, the
credentials are validated against the device, and poll/grace/entity options
live in the options flow. Overrides/placements are written to options by the
card editor, not entered here.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_GRACE_PERIOD,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PLATFORM,
    CONF_POLL_INTERVAL,
    CONF_REGISTER_ENTITIES,
    CONF_USE_TLS,
    CONF_USERNAME,
    DEFAULT_GRACE_PERIOD,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_REGISTER_ENTITIES,
    DOMAIN,
    PLATFORM_LOCAL,
)
from .discovery import DriverAuthError, DriverError, create_driver
from .discovery.hypervisor import CONF_HOST_NODE, CONF_NODE
from .discovery.snmp import (
    CONF_COMMUNITY,
    CONF_V3_AUTH_KEY,
    CONF_V3_PRIV_KEY,
    CONF_V3_USER,
    CONF_VERSION,
)
from .discovery.unifi import CONF_SITE, CONF_VERIFY_SSL

# platform -> (form schema, human label). The menu routes each selection to
# async_step_<platform>, which delegates to the shared validate/create logic.
_HOST = vol.Required(CONF_HOST)
_USER = vol.Required(CONF_USERNAME)
_PASS = vol.Optional(CONF_PASSWORD, default="")

SOURCES: dict[str, tuple[vol.Schema, str]] = {
    "mikrotik": (
        vol.Schema({_HOST: str, _USER: str, _PASS: str,
                    vol.Optional(CONF_USE_TLS, default=False): bool}),
        "MikroTik",
    ),
    "snmp": (
        vol.Schema({_HOST: str, vol.Optional(CONF_COMMUNITY, default="public"): str,
                    vol.Optional(CONF_VERSION, default="2c"): vol.In(["2c", "3"]),
                    vol.Optional(CONF_V3_USER, default=""): str,
                    vol.Optional(CONF_V3_AUTH_KEY, default=""): str,
                    vol.Optional(CONF_V3_PRIV_KEY, default=""): str}),
        "SNMP",
    ),
    "unifi": (
        vol.Schema({_HOST: str, _USER: str, _PASS: str,
                    vol.Optional(CONF_SITE, default="default"): str,
                    vol.Optional(CONF_VERIFY_SSL, default=False): bool}),
        "UniFi",
    ),
    "omada": (
        vol.Schema({_HOST: str, _USER: str, _PASS: str,
                    vol.Optional(CONF_SITE, default="Default"): str,
                    vol.Optional(CONF_VERIFY_SSL, default=False): bool}),
        "Omada",
    ),
    "cisco": (vol.Schema({_HOST: str, _USER: str, _PASS: str}), "Cisco"),
    "openwrt": (
        vol.Schema({_HOST: str, vol.Optional(CONF_USERNAME, default="root"): str,
                    _PASS: str}),
        "OpenWrt",
    ),
    "arubaoscx": (vol.Schema({_HOST: str, _USER: str, _PASS: str}), "ArubaOS-CX"),
    "edgeos": (
        vol.Schema({_HOST: str, vol.Optional(CONF_USERNAME, default="ubnt"): str,
                    _PASS: str}),
        "Ubiquiti EdgeOS",
    ),
    "hypervisor": (
        vol.Schema({_HOST: str, _USER: str, _PASS: str,
                    vol.Optional(CONF_NODE, default="pve"): str,
                    vol.Required(CONF_HOST_NODE): str,
                    vol.Optional(CONF_VERIFY_SSL, default=False): bool}),
        "Proxmox",
    ),
}


class TopographConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the UI setup for a Topograph source."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose which kind of source to add."""
        options = list(SOURCES)
        if not any(e.data.get(CONF_PLATFORM) == PLATFORM_LOCAL for e in self._async_current_entries()):
            options.insert(0, PLATFORM_LOCAL)
        return self.async_show_menu(step_id="user", menu_options=options)

    async def async_step_local(self, user_input=None) -> ConfigFlowResult:
        """Start the local map without management credentials."""
        await self.async_set_unique_id(PLATFORM_LOCAL)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title="Topograph", data={CONF_PLATFORM: PLATFORM_LOCAL},
            options={CONF_REGISTER_ENTITIES: False, CONF_POLL_INTERVAL: 30},
        )

    # One thin step per platform so the menu can route to it.
    async def async_step_mikrotik(self, user_input=None):  # noqa: ANN001, D102
        return await self._source("mikrotik", user_input)

    async def async_step_snmp(self, user_input=None):  # noqa: ANN001, D102
        return await self._source("snmp", user_input)

    async def async_step_unifi(self, user_input=None):  # noqa: ANN001, D102
        return await self._source("unifi", user_input)

    async def async_step_omada(self, user_input=None):  # noqa: ANN001, D102
        return await self._source("omada", user_input)

    async def async_step_cisco(self, user_input=None):  # noqa: ANN001, D102
        return await self._source("cisco", user_input)

    async def async_step_openwrt(self, user_input=None):  # noqa: ANN001, D102
        return await self._source("openwrt", user_input)

    async def async_step_arubaoscx(self, user_input=None):  # noqa: ANN001, D102
        return await self._source("arubaoscx", user_input)

    async def async_step_edgeos(self, user_input=None):  # noqa: ANN001, D102
        return await self._source("edgeos", user_input)

    async def async_step_hypervisor(self, user_input=None):  # noqa: ANN001, D102
        return await self._source("hypervisor", user_input)

    async def _source(
        self, platform: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Shared validate-and-create logic for every source platform."""
        schema, label = SOURCES[platform]
        errors: dict[str, str] = {}
        if user_input is not None:
            config = {CONF_PLATFORM: platform, **user_input}
            await self.async_set_unique_id(f"{platform}:{user_input[CONF_HOST]}")
            self._abort_if_unique_id_configured()

            driver = create_driver(self.hass, platform, config)
            try:
                await driver.async_validate()
            except DriverAuthError:
                errors["base"] = "invalid_auth"
            except DriverError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=f"{label} ({user_input[CONF_HOST]})", data=config
                )

        # Advertisements are hints, never authentication targets until selected.
        choices = {}
        for coordinator in self.hass.data.get(DOMAIN, {}).values():
            if not coordinator.local or not coordinator.data:
                continue
            for node in coordinator.data["index"].values():
                if node.ip and node.observed_via and node.discovery != "stale":
                    choices[node.ip] = f"{node.ip} · {node.name or node.role or 'Device'}"
        if choices:
            host = selector.SelectSelector(selector.SelectSelectorConfig(
                options=[{"value": ip, "label": label} for ip, label in sorted(choices.items())],
                custom_value=True,
                mode=selector.SelectSelectorMode.DROPDOWN,
            ))
            schema = schema.extend({_HOST: host})
        return self.async_show_form(step_id=platform, data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        return TopographOptionsFlow()


class TopographOptionsFlow(OptionsFlow):
    """Poll interval, stale grace period, and entity registration."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and store options (preserving overrides/placements)."""
        if user_input is not None:
            return self.async_create_entry(
                title="", data={**self.config_entry.options, **user_input}
            )

        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_POLL_INTERVAL,
                    default=options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
                ): vol.All(vol.Coerce(int), vol.Range(min=10, max=3600)),
                vol.Optional(
                    CONF_GRACE_PERIOD,
                    default=options.get(CONF_GRACE_PERIOD, DEFAULT_GRACE_PERIOD),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=86400)),
                vol.Optional(
                    CONF_REGISTER_ENTITIES,
                    default=options.get(
                        CONF_REGISTER_ENTITIES, DEFAULT_REGISTER_ENTITIES
                    ),
                ): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
