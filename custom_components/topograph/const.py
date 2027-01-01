"""Constants for the Topograph integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "topograph"

# Config entry data / options keys.
CONF_PLATFORM: Final = "platform"
CONF_HOST: Final = "host"
CONF_USERNAME: Final = "username"
CONF_PASSWORD: Final = "password"
CONF_PORT: Final = "port"
CONF_USE_TLS: Final = "use_tls"
CONF_POLL_INTERVAL: Final = "poll_interval"
CONF_GRACE_PERIOD: Final = "grace_period"
CONF_HISTORY_DAYS: Final = "history_days"

# Supported driver platforms (M1 ships the MikroTik reference driver).
PLATFORM_LOCAL: Final = "local"
PLATFORM_MIKROTIK: Final = "mikrotik"

# Defaults (see docs/configuration.md).
DEFAULT_POLL_INTERVAL: Final = 60
DEFAULT_GRACE_PERIOD: Final = 300
DEFAULT_HISTORY_DAYS: Final = 30
DEFAULT_MIKROTIK_PORT: Final = 8728
DEFAULT_MIKROTIK_TLS_PORT: Final = 8729

# Stable id of the synthetic root node (the WAN / Internet).
WAN_ID: Final = "wan"

# Override / manual-node config keys (YAML layer + entry options).
CONF_OVERRIDES: Final = "overrides"
CONF_MANUAL_NODES: Final = "manual_nodes"
CONF_PLACEMENTS: Final = "placements"  # id-keyed, written by the editor

# Expose per-device entities (connectivity, …). Default on (docs/configuration.md).
CONF_REGISTER_ENTITIES: Final = "register_entities"
DEFAULT_REGISTER_ENTITIES: Final = True

# Event fired on the HA bus when the topology diff is non-empty.
EVENT_TOPOLOGY_CHANGED: Final = f"{DOMAIN}_changed"

# Services.
SERVICE_REFRESH: Final = "refresh"

# WebSocket command names used by the card.
WS_SUBSCRIBE: Final = f"{DOMAIN}/subscribe"
WS_SET_PLACEMENT: Final = f"{DOMAIN}/set_placement"
WS_FORGET_DEVICE: Final = f"{DOMAIN}/forget_device"
