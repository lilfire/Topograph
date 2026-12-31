# Topograph

> Self-discovering network topology for Home Assistant — rendered as a readable 19" rack elevation (or a free topology graph), kept live as your network changes.

[![hacs](https://img.shields.io/badge/HACS-custom-41bdf5.svg)](https://hacs.xyz)
![type](https://img.shields.io/badge/type-integration%20%2B%20card-2ea043.svg)
![status](https://img.shields.io/badge/status-design%20draft-f0883e.svg)

Topograph scans your network, figures out **which device is connected to which switch port** (and which Wi-Fi client is on which AP), builds a topology tree, and draws it. When a device appears, moves port, or goes down, the card re-renders on its own — no hand-maintained diagram.

---

## Why this exists

Home Assistant has no built-in idea of *physical/logical network topology*. The existing HACS options are either vendor-locked (UniFi-only topology cards) or Zigbee/Z-Wave mesh maps. Drawing a real rack with followable cables today means hand-writing a huge `custom:button-card` template and editing it every time the network changes.

Topograph turns that hand-built artifact into a **data-driven, auto-updating** integration + card.

### What makes it hard — and why it's an integration, not just a card

A Lovelace **card runs in the browser**. It can only see what HA already holds in its state machine; it cannot query a router, walk an SNMP table, or know which device sits on which port. That port/neighbour knowledge simply isn't in HA until something fetches it.

So Topograph is split in two:

| Part | Runs where | Job |
|------|-----------|-----|
| **Integration** (`custom_components/topograph`) | Backend (Python) | Poll the network, build the topology, publish it |
| **Card** (`topograph-card`) | Frontend | Subscribe to that topology and render it |

See **[docs/architecture.md](docs/architecture.md)** for the full picture.

![Architecture](docs/images/architecture.svg)

---

## How discovery works

Every poll cycle the integration asks each configured source for its tables, normalises them, and rebuilds the tree. New devices show up automatically; devices it can't place physically land in an "unplaced" bucket until you give them a rack unit.

![Discovery pipeline](docs/images/discovery-flow.svg)

The core trick is joining tables that each hold one piece of the puzzle:

- **MAC → port** from the switch bridge host / forwarding table
- **MAC → IP + hostname** from DHCP leases
- **Wi-Fi client → AP** from the wireless registration table
- **switch → switch** uplinks from LLDP/CDP neighbours
- **MAC → vendor** from the OUI database

> On Wi-Fi networks, ARP/ping is unreliable for discovery (clients roam, replies are proxied). Topograph deliberately relies on the **bridge-host and wireless-registration tables**, not scanning. See [docs/discovery.md](docs/discovery.md).

---

## Data model

Everything resolves to a single topology tree of nodes. Auto-discovered fields can be overridden in YAML; physical facts (rack unit, chassis height, custom image) are set by you.

![Data model](docs/images/data-model-tree.svg)

Details and the full field list: **[docs/data-model.md](docs/data-model.md)**.

---

## The card: two layouts, one dataset

![Card layouts](docs/images/card-layouts.svg)

- **`layout: rack`** — 19" elevation. Rack-mount gear drawn to scale (1U switches, 4U servers), ports as a live grid, cables as alternating high-contrast colours so a single run is followable in a dense bundle.
- **`layout: topology`** — free graph, router in the middle, auto-laid-out. Good when you don't care about physical placement.

Readability features carried over from the hand-built version: multi-line device labels, big legible text independent of rack scale, per-link-type colours (Ethernet alternating, Fiber, Wi-Fi dashed, Virtual), and status on the card/port borders. See **[docs/card.md](docs/card.md)**.

---

## Supported devices

Topograph aims to support **more than one vendor**. Each source is a small driver behind a common interface, so adding a brand is self-contained.

| Vendor / OS | Transport | Port map | Wi-Fi clients | Uplinks (LLDP) | Status |
|-------------|-----------|:--------:|:-------------:|:--------------:|--------|
| MikroTik RouterOS | API / REST | ✅ | ✅ | ✅ | Planned (reference driver) |
| HP/Aruba 1810/1820 | SNMP | ✅ | — | ✅ | Planned |
| Generic SNMP (BRIDGE-MIB) | SNMP | ✅ | — | ✅ | Planned |
| UniFi | Controller API | ✅ | ✅ | ✅ | Backlog |
| Cisco IOS/NX | SSH/SNMP | ✅ | — | ✅ | Backlog |
| OpenWrt | ubus/SSH | ✅ | ✅ | ✅ | Backlog |
| Manual YAML | — | ✅ | ✅ | ✅ | Always available |

Full capability matrix and **how to add a new driver**: **[docs/supported-devices.md](docs/supported-devices.md)**.

---

## Installation (planned)

> ⚠️ Topograph is at the **design/draft** stage. This section documents the intended flow.

1. HACS → ⋮ → *Custom repositories* → add this repo, category **Integration**.
2. Install **Topograph**, restart Home Assistant.
3. *Settings → Devices & Services → Add Integration → Topograph*, then add your first source (e.g. MikroTik host + credentials).
4. The card (`topograph-card`) is registered as a dashboard resource automatically; add a card with `type: custom:topograph-card`.

More: **[docs/installation.md](docs/installation.md)** · **[docs/configuration.md](docs/configuration.md)**

---

## Example configuration

Add a source in the Home Assistant UI. Topograph discovers devices from that source. The following optional override assigns a rack position to a fictional device. Replace the example MAC address with one reported by your source.

```yaml
# configuration.yaml
topograph:
  overrides:
    - match: { mac: "00:00:5E:00:53:AB" }
      name: Example server
      rack_unit: 6
      size_u: 2
```

```yaml
# Lovelace card
type: custom:topograph-card
source: sensor.topograph_topology
layout: rack            # or: topology
cable_style: alternating
```

---

## Documentation

- [Architecture](docs/architecture.md)
- [Discovery & scanning](docs/discovery.md)
- [Data model](docs/data-model.md)
- [Supported devices & writing drivers](docs/supported-devices.md)
- [Configuration reference](docs/configuration.md)
- [The card](docs/card.md)
- [Installation](docs/installation.md)
- [Roadmap](docs/roadmap.md)
- [Development & contributing](docs/development.md)

## Prior art & credit

Topograph generalises a hand-built `custom:button-card` rack view. It takes inspiration from `unifi-network-maps-ha` (integration + card split) and `ha-floorplan` (binding live state to drawings), but is vendor-neutral and rack-aware.

## License

MIT (see [LICENSE](LICENSE)).
