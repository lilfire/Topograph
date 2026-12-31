# Roadmap

> **Status** — Version 0.8.0 adds access suggestions, a rack editor and optional manual connections. Setup and SNMP were tested in an isolated Home Assistant. Physical device verification and default catalog submission remain open.

Milestones below are ordered, not dated.

## M1 — Skeleton + MikroTik reference driver
- Integration scaffold, config flow, `DataUpdateCoordinator`.
- MikroTik RouterOS driver (bridge-host, DHCP, wireless-reg, neighbours).
- Topology builder + stable IDs + diffing.
- `sensor.topograph_topology` with tree attribute.

## M2 — The card (topology layout)
- `topograph-card` subscribing over WebSocket.
- `layout: topology` auto-laid-out graph.
- Link-type colours, status on borders, legend.

## M3 — Rack layout + readability
- `layout: rack` 19" elevation with `size_u`/`rack_unit`.
- Multi-line labels, scale-independent text, port grid.
- Alternating followable cables.
- Draws the rack from the discovered topology and user placements.

## M4 — Overrides + visual editor
- YAML overrides (placement, manual nodes, forced links, hubs).
- Drag-to-place editor writing overrides back.
- Unplaced-device holding zone.

## M5 — More drivers
- Generic SNMP / HP 1810.
- UniFi, Omada controllers.
- Cisco, OpenWrt, ArubaOS-CX.
- Hypervisor (Proxmox/libvirt) for virtual children.

## M6 — Polish & HACS release
- Per-device HA entities (connectivity, speed, PoE).
- `topograph.refresh` service, events on topology change.
- Fixtures + tests per driver, CI.
- HACS default-repo submission.

## Non-goals
- Being a monitoring/alerting platform (HA automations already do that on the exposed entities).
- Replacing vendor controllers.
- Pixel-perfect faceplate art for every model (generic + override image is enough).

## Open questions
- Best transport for large trees to the card: WS subscription vs. chunked attribute.
- How much auto-layout intelligence belongs in the builder vs. the card.
- Standard image/logo pack vs. per-user asset folder.
