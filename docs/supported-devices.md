# Supported devices & writing drivers

Topograph is **vendor-neutral**. Each source is a small driver behind one interface, so supporting a new brand never touches the builder or the card.

## Capability matrix

| Vendor / OS | Transport | Port map | Wi-Fi clients | Uplinks (LLDP) | PoE status | Status |
|-------------|-----------|:--------:|:-------------:|:--------------:|:--------:|--------|
| MikroTik RouterOS | API (8728/8729) | ✅ | ✅ | ✅ | — | Implemented 🧪 |
| HP/Aruba 1810/1820 | SNMP v2c/v3 | ✅ | — | ✅ | — | Implemented 🧪 |
| Generic SNMP (BRIDGE-MIB) | SNMP v2c/v3 | ✅ | — | ✅ | — | Implemented 🧪 |
| UniFi (UDM/controller) | Controller API | ✅ | ✅ | ✅ | — | Implemented 🧪 |
| Ubiquiti EdgeOS (ER/ES) | SSH | ✅ | — | ✅ | — | Implemented 🧪 |
| TP-Link Omada | Controller API | ✅ | ✅ | ✅ | — | Implemented 🧪 |
| Cisco IOS / NX-OS | SSH CLI | ✅ | — | ✅ | ✅ | Implemented 🧪 |
| Aruba/HPE ArubaOS-CX | SSH CLI | ✅ | — | ✅ | ✅ | Implemented 🧪 |
| OpenWrt | SSH | ✅ | ✅ | ✅ | — | Implemented 🧪 |
| Hypervisor (Proxmox) | API | virt | — | — | — | Implemented 🧪 |
| **Manual YAML** | — | ✅ | ✅ | ✅ | — | Always available |

✅ supported · — not applicable · 🧪 code-complete, not yet hardware-tested

> The 🧪 drivers still need physical device verification. SNMP v2c and v3 passed loopback tests with a simulated switch. Encrypted SNMP v3 uses SHA authentication and AES privacy.

> Can't scan a device fully? You never have to. Mix auto-discovered sources with [manual overrides](configuration.md) so partial data still produces a complete diagram.

## Driver interface

A driver is a Python class returning normalised tables. The builder consumes only this contract, so drivers stay independent.

```python
from dataclasses import dataclass, field

@dataclass
class HostEntry:        # one MAC seen on one port
    mac: str
    port: str
    speed: str | None = None
    poe: bool | None = None

@dataclass
class LeaseEntry:       # DHCP lease
    mac: str
    ip: str
    hostname: str | None = None

@dataclass
class WifiEntry:        # wireless client
    mac: str
    ap_id: str
    band: str | None = None
    signal: int | None = None

@dataclass
class NeighborEntry:    # LLDP/CDP neighbour
    local_port: str
    remote_id: str
    remote_port: str | None = None

@dataclass
class DriverResult:
    device_id: str                       # this switch/router's stable id
    hosts: list[HostEntry] = field(default_factory=list)
    leases: list[LeaseEntry] = field(default_factory=list)
    wifi: list[WifiEntry] = field(default_factory=list)
    neighbors: list[NeighborEntry] = field(default_factory=list)
    reachable: bool = True
    interface_macs: set[str] = field(default_factory=set)  # locally owned MACs only


class TopographDriver:
    platform: str = "example"

    def __init__(self, config: dict): ...

    async def async_validate(self) -> bool:
        """Test connectivity/credentials during config flow."""

    async def async_fetch(self) -> DriverResult:
        """Called every poll. Must not raise on transient errors —
        set reachable=False and return what you have."""
```

## Adding a driver — checklist

1. Create `custom_components/topograph/discovery/<platform>.py` implementing `TopographDriver`.
2. Map the device's native tables onto the dataclasses above. Leave unknowns `None`; don't invent data.
3. Register the platform in `discovery/__init__.py`.
4. Add a config-flow step (host, auth, transport options) and call `async_validate`.
5. Add a row to the matrix above and a short note in this file.
6. Ship fixtures (sample API/SNMP dumps) + a unit test asserting the `DriverResult`.

### Driver guidelines

- **Fail soft.** A dead source greys its subtree; it never blanks the diagram.
- **Normalise MACs** to one canonical form (lowercase, colon-separated) — the builder joins on MAC.
- **Don't guess topology** in the driver; just report tables. The builder owns tree logic.
- **Respect rate limits.** Cache expensive calls; honour `poll_interval`.
- **No secrets in logs.**
