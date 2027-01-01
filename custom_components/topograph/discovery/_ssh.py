"""Shared SSH transport for CLI-based drivers (Cisco, OpenWrt, ArubaOS-CX).

``asyncssh`` is imported lazily so the package imports without it, and every
error is converted to :class:`DriverConnectionError` so callers can fail soft.
Each driver keeps its own output parsers; only the transport is shared.

Host-key verification uses asyncssh's default (the user's known_hosts). Devices
whose key isn't trusted yet will fail to connect until it's added; an explicit
trust-on-first-use option is planned rather than silently disabling the check.
"""

from __future__ import annotations

import asyncio
import re

from .base import DriverAuthError, DriverConnectionError

_MAC_RE = re.compile(
    r"(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}"  # colon/dash form
    r"|(?:[0-9a-fA-F]{4}\.){2}[0-9a-fA-F]{4}"  # Cisco dotted form
)


def find_mac(text: str) -> str | None:
    """Return the first MAC-looking token in ``text`` (any common format)."""
    match = _MAC_RE.search(text)
    return match.group(0) if match else None


async def run_commands(
    host: str,
    username: str,
    password: str,
    commands: list[str],
    *,
    port: int = 22,
    optional: tuple[str, ...] = (),
) -> dict[str, str]:
    """Run commands over SSH and return ``{command: stdout}``.

    Raises:
        DriverAuthError: on authentication failure.
        DriverConnectionError: on any other transport error.
    """
    try:
        import asyncssh  # noqa: PLC0415
    except ImportError as err:  # pragma: no cover - requirement missing
        raise DriverConnectionError(f"asyncssh not available: {err}") from err

    try:
        async with asyncssh.connect(
            host, port=port, username=username, password=password
        ) as conn:
            output: dict[str, str] = {}
            for command in commands:
                result = await conn.run(command, check=False)
                output[command] = result.stdout or ""
            for command in optional:
                try:
                    async with asyncio.timeout(2):
                        result = await conn.run(command, check=False)
                        if not result.exit_status:
                            output[command] = result.stdout or ""
                except (OSError, asyncssh.Error):
                    continue
            return output
    except asyncssh.PermissionDenied as err:
        raise DriverAuthError(str(err)) from err
    except (OSError, asyncssh.Error) as err:
        raise DriverConnectionError(str(err)) from err
