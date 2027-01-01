"""Config and options flow for Topograph.

Each config entry is one discovery source. The user picks a platform, the
credentials are validated against the device, and poll/grace/entity options
live in the options flow. Overrides/placements are written to options by the
card editor, not entered here.
"""

from __future__ import annotations

import asyncio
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
    CONF_HISTORY_DAYS,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PLATFORM,
    CONF_POLL_INTERVAL,
    CONF_REGISTER_ENTITIES,
    CONF_USE_TLS,
    CONF_USERNAME,
    DEFAULT_GRACE_PERIOD,
    DEFAULT_HISTORY_DAYS,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_REGISTER_ENTITIES,
    DOMAIN,
    PLATFORM_LOCAL,
)
from .discovery import DriverAuthError, DriverError, TopographDriver, create_driver
from .discovery.mikrotik import RouterOSConnectionError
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

_SECRET = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)

SOURCES: dict[str, tuple[vol.Schema, str]] = {
    "mikrotik": (
        vol.Schema(
            {
                _HOST: str,
                _USER: str,
                _PASS: str,
                vol.Optional(CONF_USE_TLS, default=True): bool,
            }
        ),
        "MikroTik",
    ),
    "snmp": (
        vol.Schema(
            {
                _HOST: str,
                vol.Optional(CONF_COMMUNITY, default=""): _SECRET,
                vol.Optional(CONF_VERSION, default="2c"): vol.In(["2c", "3"]),
                vol.Optional(CONF_V3_USER, default=""): str,
                vol.Optional(CONF_V3_AUTH_KEY, default=""): _SECRET,
                vol.Optional(CONF_V3_PRIV_KEY, default=""): _SECRET,
            }
        ),
        "SNMP",
    ),
    "unifi": (
        vol.Schema(
            {
                _HOST: str,
                _USER: str,
                _PASS: str,
                vol.Optional(CONF_SITE, default="default"): str,
                vol.Optional(CONF_VERIFY_SSL, default=False): bool,
            }
        ),
        "UniFi",
    ),
    "omada": (
        vol.Schema(
            {
                _HOST: str,
                _USER: str,
                _PASS: str,
                vol.Optional(CONF_SITE, default="Default"): str,
                vol.Optional(CONF_VERIFY_SSL, default=False): bool,
            }
        ),
        "Omada",
    ),
    "cisco": (vol.Schema({_HOST: str, _USER: str, _PASS: str}), "Cisco"),
    "openwrt": (
        vol.Schema(
            {_HOST: str, vol.Optional(CONF_USERNAME, default="root"): str, _PASS: str}
        ),
        "OpenWrt",
    ),
    "arubaoscx": (vol.Schema({_HOST: str, _USER: str, _PASS: str}), "ArubaOS-CX"),
    "edgeos": (
        vol.Schema(
            {_HOST: str, vol.Optional(CONF_USERNAME, default="ubnt"): str, _PASS: str}
        ),
        "Ubiquiti EdgeOS",
    ),
    "hypervisor": (
        vol.Schema(
            {
                _HOST: str,
                _USER: str,
                _PASS: str,
                vol.Optional(CONF_NODE, default="pve"): str,
                vol.Required(CONF_HOST_NODE): str,
                vol.Optional(CONF_VERIFY_SSL, default=False): bool,
            }
        ),
        "Proxmox",
    ),
}


async def _validate(driver: TopographDriver) -> str | None:
    """Return a safe form error for a failed login."""
    try:
        await driver.async_validate()
    except DriverAuthError:
        return "invalid_auth"
    except RouterOSConnectionError as err:
        return err.reason
    except DriverError:
        return "cannot_connect"
    return None


class TopographConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the UI setup for a Topograph source."""

    VERSION = 1

    _target = None
    _identity = None
    _hp1810 = False
    _login: asyncio.Task[str | None] | None = None
    _pending_config: dict[str, Any] | None = None

    def _candidates(self):
        known = {e.data.get(CONF_HOST) for e in self._async_current_entries()}
        return {
            node.ip: node
            for c in self.hass.data.get(DOMAIN, {}).values()
            if c.local and c.data
            for node in c.data["index"].values()
            if node.access_driver and node.ip not in known
        }

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        """Start with discovery. Never require a vendor selection."""
        local = next(
            (
                e
                for e in self._async_current_entries()
                if e.data.get(CONF_PLATFORM) == PLATFORM_LOCAL
            ),
            None,
        )
        if not local:
            if user_input is None:
                return self.async_show_form(step_id="user", data_schema=vol.Schema({}))
            await self.async_set_unique_id(PLATFORM_LOCAL)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title="Topograph",
                data={CONF_PLATFORM: PLATFORM_LOCAL},
                options={CONF_REGISTER_ENTITIES: False, CONF_POLL_INTERVAL: 30},
            )
        coordinator = self.hass.data.get(DOMAIN, {}).get(local.entry_id)
        if not coordinator or not coordinator.data:
            return self.async_abort(reason="local_unavailable")
        candidates = self._candidates()
        return self.async_show_menu(
            step_id="active",
            menu_options=(["access"] if candidates else []) + ["refresh", "managed"],
            description_placeholders={
                "count": str(coordinator.data["summary"]["device_count"]),
                "pending": str(len(candidates)),
            },
        )

    async def async_step_active(self, user_input=None):
        return await self.async_step_user()

    async def async_step_refresh(self, user_input=None):
        for coordinator in self.hass.data.get(DOMAIN, {}).values():
            if coordinator.local:
                await coordinator.async_refresh()
        return await self.async_step_user()

    async def async_step_managed(self, user_input=None):
        return self.async_show_menu(step_id="managed", menu_options=list(SOURCES))

    async def async_step_access(self, user_input=None):
        if user_input:
            return await self._choose_target(user_input[CONF_HOST])
        choices = [
            {
                "label": f"{n.name or n.model or n.role} · {ip} · {SOURCES[n.access_driver][1]}",
                "value": ip,
            }
            for ip, n in self._candidates().items()
        ]
        if not choices:
            return self.async_abort(reason="device_unavailable")
        return self.async_show_form(
            step_id="access",
            data_schema=vol.Schema(
                {
                    _HOST: selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=choices, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    async def async_step_discovery(self, discovery_info):
        host = discovery_info[CONF_HOST]
        await self.async_set_unique_id(f"access:{host}")
        self._abort_if_unique_id_configured()
        return await self._choose_target(host)

    async def _choose_target(self, host):
        node = self._candidates().get(host)
        if not node:
            return self.async_abort(reason="device_unavailable")
        self._target, self._identity = host, node.id
        self._hp1810 = node.access_driver == "snmp" and node.model == "HP 1810-48G"
        self.context["title_placeholders"] = {
            "device": f"{node.name or node.model or node.role} ({host})",
        }
        return await self._source(node.access_driver, None)

    # One thin step per platform so the menu can route to it.
    async def async_step_mikrotik(self, user_input=None):  # noqa: ANN001, D102
        return await self._source("mikrotik", user_input)

    async def async_step_routeros_login(self, user_input=None):
        """Let HA report progress and cancel the task if the dialog is closed."""
        assert self._login is not None
        if self._login.done():
            return self.async_show_progress_done(next_step_id="mikrotik")
        return self.async_show_progress(
            step_id="routeros_login",
            progress_action="routeros_login",
            progress_task=self._login,
        )

    async def async_step_snmp(self, user_input=None):  # noqa: ANN001, D102
        return await self._source("snmp", user_input)

    async def async_step_hp1810(self, user_input=None):
        """The detected HP 1810 has read-only v2c and no SNMPv3 fields."""
        if user_input is not None:
            user_input = {**user_input, CONF_VERSION: "2c"}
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
        step = platform
        if platform == "snmp" and self._hp1810:
            step, label = "hp1810", "HP 1810-48G"
            schema = vol.Schema({_HOST: str, vol.Required(CONF_COMMUNITY): _SECRET})
        errors: dict[str, str] = {}
        if self._target:
            target = self._candidates().get(self._target)
            if (
                not target
                or target.id != self._identity
                or target.access_driver != platform
            ):
                return self.async_abort(reason="device_unavailable")
            if user_input is not None and user_input.get(CONF_HOST) != self._target:
                return self.async_abort(reason="device_unavailable")
        if platform == "mikrotik" and self._login is not None:
            # Resume exactly once with the validated target and credentials.
            login, self._login = self._login, None
            config, self._pending_config = self._pending_config, None
            assert config is not None
            if error := login.result():
                errors["base"] = error
                user_input = config
            else:
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"{label} ({config[CONF_HOST]})", data=config
                )
        elif (
            user_input
            and platform == "snmp"
            and user_input[CONF_VERSION] == "2c"
            and not user_input.get(CONF_COMMUNITY)
        ):
            errors[CONF_COMMUNITY] = "community_required"
        elif user_input is not None:
            config = {**user_input, CONF_PLATFORM: platform}
            await self.async_set_unique_id(f"{platform}:{user_input[CONF_HOST]}")
            self._abort_if_unique_id_configured()

            if self._identity:
                config["map_node_id"] = self._identity
            driver = create_driver(self.hass, platform, config)
            if platform == "mikrotik":
                self._pending_config = config
                self._login = self.hass.async_create_background_task(
                    _validate(driver), "Topograph RouterOS login", eager_start=False
                )
                return await self.async_step_routeros_login()
            if error := await _validate(driver):
                errors["base"] = "snmp_read_failed" if step == "hp1810" else error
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
                    choices[node.ip] = (
                        f"{node.ip} · {node.name or node.role or 'Device'}"
                    )
        if self._target:
            # Show the actual endpoint, never an editable or hidden destination.
            schema = schema.extend(
                {vol.Required(CONF_HOST, default=self._target): vol.In([self._target])}
            )
        elif choices:
            host = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        {"value": ip, "label": label}
                        for ip, label in sorted(choices.items())
                    ],
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
            schema = schema.extend({_HOST: host})
        if platform == "mikrotik" and errors and user_input:
            # Build a fresh schema for this flow only. Do not echo passwords.
            schema = schema.extend(
                {
                    vol.Required(
                        CONF_HOST, default=user_input[CONF_HOST]
                    ): schema.schema[_HOST],
                    vol.Required(CONF_USERNAME, default=user_input[CONF_USERNAME]): str,
                    vol.Optional(CONF_USE_TLS, default=user_input[CONF_USE_TLS]): bool,
                }
            )
        return self.async_show_form(step_id=step, data_schema=schema, errors=errors)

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
        if self.config_entry.data[CONF_PLATFORM] == PLATFORM_LOCAL:
            schema = schema.extend({
                vol.Optional(
                    CONF_HISTORY_DAYS,
                    default=options.get(CONF_HISTORY_DAYS, DEFAULT_HISTORY_DAYS),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=365)),
            })
        return self.async_show_form(step_id="init", data_schema=schema)
