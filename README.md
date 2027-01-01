# Topograph

> Self-discovering network topology for Home Assistant — rendered as a readable 19" rack elevation (or a free topology graph), kept live as your network changes.

[![hacs](https://img.shields.io/badge/HACS-custom-41bdf5.svg)](https://hacs.xyz)
![type](https://img.shields.io/badge/type-integration%20%2B%20card-2ea043.svg)
![status](https://img.shields.io/badge/status-experimental-f0883e.svg)

Topograph discovers local devices through network announcements and neighbor information. A connected router, switch or controller can supply port mappings and wireless associations.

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

Automatic discovery browses common mDNS services, listens for SSDP and MikroTik neighbor announcements, and reads the local IPv4 neighbor and routing tables on Linux. Cached addresses do not prove that a device is online. Devices on other VLANs and silent devices may be missed.

The local map keeps the last measured port or Wi-Fi association for each client MAC in Home Assistant for 30 days by default. It includes the last measurement time, parent, address and device labels. Set **Remember last known port** to 0 in the local map options to erase and disable this history. Removing the local map deletes its saved history. Unconfirmed addresses without a known port are hidden by default.

Optional managed sources supply additional information.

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

Drivers are available for MikroTik RouterOS, SNMP switches, UniFi, EdgeOS, Omada, Cisco, OpenWrt, ArubaOS-CX and Proxmox. See [driver capabilities and testing status](docs/supported-devices.md).

---

| Source | Status | Verification |
|---|---|---|
| Local discovery | Implemented | Isolated Home Assistant test |
| MikroTik RouterOS API | Implemented | Simulated entry, physical device test pending |
| Generic SNMP v2c/v3 | Implemented | Simulated switch, including encrypted v3 |
| HP/Aruba 1810/1820 | Generic SNMP driver | Physical device test pending |

## Installation

Topograph 0.8.50 is experimental. Automatic discovery works without device logins. Add a managed source for switch ports and Wi-Fi associations.

1. In Home Assistant 2026.11 or later, open **Settings → Marketplace → Add from link** and enter `lilfire/Topograph`. Connect GitHub if prompted. On older installations with HACS, use **Custom repositories** and select **Integration**.
2. Install **Topograph**. Restart Home Assistant if prompted.
3. Open **Settings → Devices & services → Add integration → Topograph** and confirm local discovery once. All supported vendors can share one map.
4. Check **Discovered** for devices offering port or Wi-Fi data. Verify the address before entering read-only credentials. You can also open **Topograph → Add entry** to see the current count, refresh, or connect equipment. If announcements are missing, Topograph can also suggest MikroTik devices seen in both local ARP and router address data. For other missing sources, choose **Add entry → Add another connection manually**.
5. Refresh the browser and use **Edit dashboard → Add card → Topograph**. Select **Rack** in the visual editor. For a large rack a full-width dashboard section works best.
6. Choose **Edit rack**. Drag a device to a free row, or select it to set the height and optional manual cable. Choose **Automatic** to restore the detected connection. The YAML below is optional.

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
layout: topology        # or: rack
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
