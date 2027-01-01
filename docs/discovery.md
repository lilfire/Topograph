# Discovery & scanning

![Discovery pipeline](images/discovery-flow.svg)

Topograph builds topology by **joining tables that each hold one piece of the puzzle** — it does not rely on ping/ARP sweeps, which are unreliable (especially on Wi-Fi, where clients roam and replies are proxied).

## Local discovery

The automatic map listens for MikroTik MNDP advertisements on UDP 5678, browses common DNS-SD services with mDNS, and receives SSDP announcements. On Linux it also reads complete IPv4 neighbors and the default gateway from the kernel. It does not use Home Assistant's device registry as its inventory. Device roles are hints from advertisements and routing information. The map never tries credentials.

When a measured port or Wi-Fi client lacks an IP, the automatic map can also listen for incoming ARP broadcast requests on the Home Assistant host. It uses only the sender's IPv4 address when the Ethernet and ARP sender MACs agree and match that client. It ignores the requested address, conflicting claims and IPs already on the map. The listener sends no probes, creates no devices and closes when there are no missing addresses to resolve.

The topology sensor reports `summary.arp_listener` as `idle`, `listening` or `unavailable`. This fallback requires Linux packet sockets and existing permission to open them. The other sources continue to work without it. The map marks a match with `ARP broadcast` in `observed_via` for up to five minutes. With port history enabled, the card labels a previous address separately. A new port sample alone cannot refresh the address timestamp.

Topograph associates SSDP announcements with the IPv4 sender reported by Home Assistant. The `LOCATION` URL can point to a different network interface. Topograph only uses the UPnP description when the URL host matches the sender. It skips announcements without a usable IPv4 sender.

The topology view groups devices with unknown physical links separately. A managed source can later place a device by MAC or IP. The local map reuses the source's latest results. Cached neighbors can remain visible after a device disconnects. Silent devices, IPv6-only hosts and other broadcast domains may be absent.

## Managed sources (per poll)

1. **Query the sources** — every configured driver fetches in parallel (RouterOS API, SNMP, SSH, controller APIs).
2. **Collect tables** — bridge host / forwarding DB (MAC→port), DHCP leases (MAC→IP+hostname), Wi-Fi/CAPsMAN registration (client→AP), LLDP/CDP neighbours (switch→switch).
3. **Normalise** — canonical MAC format, merge IP + hostname + vendor (OUI lookup) per MAC.
4. **Build edge list** — device↔switch-port and AP↔Wi-Fi-client relationships.
5. **Resolve uplinks** — identify trunk/uplink ports between switches from LLDP so the tree nests correctly.
6. **Build the tree** — `WAN → router → switch → device → wifi/virtual children`.
7. **Merge overrides** — apply manual YAML (name, rack unit, image, grouping, manual links).
8. **Diff against previous** — new / removed / changed; keep stable IDs.
9. **Publish** — update sensor attribute + push over WebSocket.
10. **Card re-renders** automatically.

RouterOS reports the current MAC addresses of its Ethernet interfaces and local bridge entries. Topograph matches those exact addresses to the managed source. It does not infer ownership from adjacent MAC numbers. Both the short grace period and saved port history skip those addresses and wired clients on known inter-switch links. A fresh measurement on an access port can still place a client there, including on a port shared by several devices.

## What each data source gives you

| Table | Source example | Provides |
|-------|----------------|----------|
| Bridge host / FDB | RouterOS `/interface/bridge/host`, SNMP `dot1qTpFdbPort` | MAC → switch port |
| DHCP leases | RouterOS `/ip/dhcp-server/lease` | MAC → IP, hostname |
| Wireless registration | RouterOS `/interface/wifi/registration-table`, CAPsMAN | Wi-Fi client → AP, band |
| Neighbours | LLDP-MIB, RouterOS `/ip/neighbor` | switch ↔ switch uplinks |
| ARP (fallback only) | SNMP `ipNetToMedia`, RouterOS `/ip/arp` | MAC → IP when no DHCP |
| OUI | local `aiooui` registry and bundled short names | MAC prefix → network hardware vendor |

Topograph looks up vendor prefixes locally. The prefix owner can be the manufacturer of a network module. The device's own product announcements can provide a more specific name, model or manufacturer. A generic DHCP name such as `espressif` yields to those details. When only a manufacturer is known, the map uses its name and the final four MAC digits. Names saved in the editor take priority. Randomized addresses do not identify a manufacturer.

## Discovery confidence

Each node carries a `discovery` quality flag so the card can show how sure Topograph is:

- **`resolved`** — found on a real switch port with MAC+IP (drawn normally).
- **`inferred`** — placed via ARP/neighbour heuristics only (subtle marker).
- **`manual`** — came from YAML overrides.
- **`stale`** — missing this cycle or restored from last known port history. A restored link includes `last_seen`.

## What discovery can NOT know

Physical facts have no wire-level signal and must be supplied as [overrides](configuration.md):

- which **rack unit (U-row)** a device occupies,
- **chassis height** (1U switch vs 4U server),
- a preferred **image/logo**,
- purely cosmetic grouping.

Port details, link speed and PoE status depend on the tables the source provides.

## Handling things scanning misses

Not every device is reachable or announces itself. Topograph lets you fill gaps without losing automation elsewhere:

- **Manual nodes** — declare a device and its parent/port in YAML; it merges into the auto-tree.
- **Manual links** — force an edge when LLDP is absent (dumb switches, media converters).
- **Hints** — e.g. "group the devices on ether7 under a shared hub".

See [configuration.md](configuration.md) for the override schema.
