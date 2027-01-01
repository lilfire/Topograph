"""Base class every Topograph discovery driver implements.

The builder consumes only this contract (``async_fetch`` -> ``DriverResult``),
so drivers stay fully independent of tree logic and of each other. See
``docs/supported-devices.md`` for the guidelines (fail soft, normalise MACs,
report tables not topology, no secrets in logs).
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from homeassistant.core import HomeAssistant

from ..models import DriverResult


class TopographDriver(ABC):
    """Abstract discovery driver."""

    platform: str = "example"
    startup_result: DriverResult | None = None

    def __init__(self, hass: HomeAssistant, config: dict) -> None:
        """Store the HA instance and this source's transport config."""
        self.hass = hass
        self.config = config

    @abstractmethod
    async def async_validate(self) -> bool:
        """Test connectivity/credentials during the config flow.

        Return ``True`` on success. Raise :class:`DriverAuthError` for bad
        credentials or :class:`DriverConnectionError` for anything else, so the
        config flow can show the right message.
        """

    @abstractmethod
    async def async_fetch(self) -> DriverResult:
        """Fetch the normalised tables for one poll.

        Must not raise on transient errors: set ``reachable=False`` and return
        whatever is available so a dead source greys its subtree instead of
        blanking the diagram.
        """


class DriverError(Exception):
    """Base class for driver errors surfaced to the config flow."""


class DriverConnectionError(DriverError):
    """The source could not be reached."""


class DriverAuthError(DriverError):
    """The source rejected the supplied credentials."""
