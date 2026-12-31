# Architecture

![Architecture](images/architecture.svg)

Topograph is deliberately split into a **backend integration** and a **frontend card**, because the data the card needs does not exist in Home Assistant until something fetches it.

## Why not a card alone?

A Lovelace card executes in the browser. Through `hass` it can read every entity state and attribute, call services, and use the HA WebSocket API — but that is the whole of its reach. It **cannot**:

- open a RouterOS API / SNMP / SSH session to a switch,
- walk a bridge forwarding table or a wireless registration table,
- run a scan,
- or know which device is on which port — because **HA holds no port-level topology natively**.

Therefore the topology must be produced in the backend and handed to the card.

## Components

### 1. Discovery drivers (`custom_components/topograph/discovery/`)
One driver per vendor/transport, all implementing a common interface (see [supported-devices.md](supported-devices.md)). A driver returns normalised tables: port map, DHCP leases, Wi-Fi registrations, LLDP neighbours.

### 2. Topology builder
Joins the tables into a single tree:
`WAN → router → switch(es) → device → wifi/virtual children`. Resolves inter-switch uplinks from LLDP, attaches Wi-Fi clients to their AP, and enriches each node with vendor (OUI) and model.

### 3. DataUpdateCoordinator
Standard HA coordinator. Polls on an interval, caches results, diffs against the previous snapshot (new / removed / changed devices), and assigns **stable node IDs** so the card doesn't thrash on every refresh.

### 4. Exposure layer
Publishes the topology two ways:

- a **sensor** (`sensor.topograph_topology`) whose state is a summary (device count / changes) and whose attributes carry the tree — so automations and templates can react;
- a **WebSocket command/subscription** (`topograph/subscribe`) the card uses for efficient push updates without bloating recorder history.

### 5. Device & entity registry
Each discovered node is optionally registered as an HA device, so ports/links/status can surface as entities (connectivity `binary_sensor`, link-speed `sensor`, PoE `switch` where the source allows control).

### 6. The card (`topograph-card`)
Subscribes to the WebSocket feed (falling back to the sensor attribute), renders the tree as **rack** or **topology**, overlays live status, and offers a visual editor for the one thing discovery can't know: **physical rack placement** (which U-row, chassis height, image).

## Data flow summary

```
network gear ──(API/SNMP/SSH)──▶ drivers ──▶ builder ──▶ coordinator
                                                              │
                              sensor attribute  ◀─────────────┤
                              WebSocket push    ◀─────────────┘
                                      │
                                      ▼
                                 topograph-card ──▶ rack / topology render
```

## Update lifecycle

1. Coordinator fires (interval, or on-demand service `topograph.refresh`).
2. Drivers fetch in parallel; failures degrade gracefully (a dead source greys out its subtree instead of blanking the diagram).
3. Builder produces a new tree; diff computes changes.
4. Exposure pushes to subscribers.
5. Card re-renders. New devices animate in; unplaced devices sit in a holding zone until given a rack unit.

See [discovery.md](discovery.md) for the per-poll pipeline in detail.
