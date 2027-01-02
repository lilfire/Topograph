# Data model

![Data model](images/data-model-tree.svg)

Everything resolves to a single **topology tree** of nodes. The root is the WAN/Internet; children nest by physical/logical connection.

## WAN and physical ports

Each source can publish a `ports` dictionary keyed by local interface name. It can include physical link state (`up`), `speed`, original jack (`slot`), `vlan`, cable medium, default route (`route`), routing exit (`egress`) and provider connection (`wan`). A missing state is unknown. Gateway MACs used to join forwarding tables are internal to the drivers. The root ID remains stable regardless of the number of WAN ports.

The administrator command `topograph/set_placement` accepts `wan_port` with `port`, `mode` (`auto`, `wan`, or `lan`), optional `name` and optional `medium`. It updates one port on `node_id`. The cable medium remains independent of the role. Use a null medium to restore detection.

## Node fields

| Field | Source | Description |
|-------|--------|-------------|
| `id` | auto (stable) | Stable identifier (derived from MAC, falls back to IP/name hash). |
| `name` | DHCP hostname / override | Display name. |
| `ip` | DHCP / ARP | IPv4 (or list). |
| `mac` | bridge/FDB | Canonical MAC. |
| `vendor` | mDNS, SSDP, OUI | Advertised manufacturer or the registered owner of the network interface prefix. |
| `product` | builder | Optional product identifier inferred from the MAC prefix owner and discovered hostname. The card translates the display name. |
| `name_from_vendor` | builder | True when the name is a fallback label. A linked entity can supply a friendlier display name. |
| `model` | driver / override | Hardware model where known. |
| `parent` | builder | Parent node `id`. |
| `port` | bridge/FDB | Port on the parent this node uses (e.g. `ether7`, `24`). |
| `peer_port` | LLDP | Far-end port for switch↔switch links. |
| `speed` | driver | Negotiated link speed (`1G`, `100M`…). |
| `link_type` | builder | `eth` \| `fiber` (legacy) \| `wifi` \| `virt` \| `unknown`. |
| `medium` | wired ports | Detected `copper`, `fiber`, `dac` or `unknown`. Omitted when neither end reports a medium. |
| `medium_override` | placement | Cable medium set for the upstream jack in `cable_media`, falling back to a legacy device override. Leaves port discovery intact. |
| `poe` | parent port | Whether the parent port delivers PoE. Omitted when unknown. |
| `ports.<name>.poe` | driver | Whether this port delivers PoE. Omitted when unknown, so a missing value never means off. |
| `ports.<name>.poe_watts` | driver | Power drawn in watts, when the source measures it. Sent to the card but left out of the sensor attribute. |
| `status` | driver | `up` \| `down` \| `warn`. |
| `discovery` | builder | `resolved` \| `inferred` \| `manual` \| `stale`. |
| `last_seen` | local history | Unix time in seconds of the last port or Wi-Fi measurement, shown on historical links. |
| `last_ip`, `last_ip_seen` | local history | Previous IPv4 address and Unix timestamp for this MAC when no current IP is available. Omitted if expired or reassigned. |
| `pending` | driver | Present and true while the first background poll is running. The configured source keeps its identity and has no availability status yet. |
| `is_vm` | placement | Optional boolean overriding VM detection on an endpoint. Omit for automatic detection. |
| `rack_unit` | **override** | Top U-row the device occupies (physical, manual). |
| `face_color` | placement | Optional rack faceplate colour in `#RRGGBB` format. Omit for the model default. |
| `device_type` | placement / override | Optional display category such as `tablet`. Omit for the card's suggested type. Independent of the network role and VM filter. |
| `location` | placement / override | Optional room or position for tablets and access points (up to 48 characters). |
| `drive_bays` | placement / override | Number of drive trays to draw on a server front (0–16, default 8). Zero draws only the grille. |
| `vm_host`, `docker_host` | placement / override | Independent server role flags. Neither changes `is_vm` or the measured connection. |
| `icon` | placement / override | Optional built-in icon key, such as `camera` or `printer`. Omit to follow the device type. |
| `size_u` | **override** | Chassis height in U (1 for a switch, 4 for a server). |
| `image` | override / bundled | Logo/faceplate key or URL. |
| `children` | builder | Nested nodes. |

> Grey fields in the diagram are auto-discovered and may be overridden. `rack_unit`, `size_u`, and `image` are physical facts with no wire signal — you set them.

## Link types and how they're decided

- **`eth`** — copper Ethernet; the default for a port with a negotiated copper link.
- **`fiber`** — SFP/SFP+ ports, or declared via override (e.g. a switch uplink).
- **`wifi`** — node came from a wireless registration table; carries `band`.
- **`virt`** — a VM/container child of a host (declared, or discovered from a hypervisor driver).

## Example lab network

This fictional tree shows wired, wireless and virtual connections.

```json
{
  "id": "wan", "name": "Internet",
  "children": [{
    "id": "router", "name": "Router", "ip": "192.0.2.1",
    "children": [{
      "id": "core", "name": "Core switch", "ip": "192.0.2.10",
      "port": "ether4", "rack_unit": 2, "size_u": 1,
      "children": [
        { "id": "ap", "name": "Lab AP", "ip": "192.0.2.20",
          "port": "ether6", "poe": true, "link_type": "eth",
          "children": [
            { "id": "client", "name": "Laptop", "ip": "198.51.100.31",
              "link_type": "wifi", "band": "5" }
          ]},
        { "id": "edge", "name": "Edge switch", "ip": "192.0.2.12",
          "port": "sfp1", "peer_port": "24", "link_type": "fiber",
          "children": [
            { "id": "server", "name": "Example server", "ip": "192.0.2.30",
              "port": "8", "rack_unit": 6, "size_u": 2,
              "children": [
                { "id": "vm", "name": "Lab VM", "ip": "192.0.2.40", "link_type": "virt" }
              ]}
          ]}
      ]}
    ]}
  ]
}
```

## Stability contract

- IDs persist across polls so the card animates changes instead of redrawing from scratch.
- A missing node is marked `stale` during `grace_period`. The local map can then restore a measured client under its last known parent with unknown availability until `history_days` expires.
- Overrides match on `mac` (preferred), then `ip`, then `name`.
