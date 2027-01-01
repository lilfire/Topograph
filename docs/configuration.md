# Configuration reference

Topograph is configured primarily through the **UI config flow** (sources + credentials), with an optional YAML layer for **overrides** that discovery can't infer.

## Integration options

| Key | Default | Description |
|-----|---------|-------------|
| `poll_interval` | `60` | Seconds between discovery cycles. |
| `grace_period` | `300` | Seconds to mark a missing device as recently seen. |
| `history_days` | `30` | Local map only. Days to retain the last measured port or Wi-Fi association per MAC (0–365). Set to 0 to erase and disable saved history. |
| `overrides` | `[]` | Manual adjustments merged over discovery. |
| `register_entities` | `true` | Expose per-device connectivity/speed/PoE entities. |

## Sources

Confirm local discovery in **Settings → Devices & services → Add integration → Topograph**. The combined map refreshes every 30 seconds. HA offers supported management connections under **Discovered**. Use **Add entry** to review candidates, refresh the map or connect another source. Each connection supplies its own tables. Credentials are never sent automatically to a discovered device. Verify the address and use read-only permissions.

The examples below use fictional device names and addresses. Substitute values from your own discovery results when using an override.

## Overrides

Overrides match an existing (or declared) node and set fields discovery can't know. Match precedence: `mac` → `ip` → `name`.

```yaml
topograph:
  overrides:
    - match: { name: "Core switch" }
      rack_unit: 2
      size_u: 1
    - match: { mac: "00:00:5E:00:53:AB" }
      name: Example server
      rack_unit: 6
      size_u: 2
    - match: { ip: "192.0.2.12" }
      name: Edge switch
      link_type: fiber
      parent: core
      port: "sfp1"
      peer_port: "24"
    - match: { port: "ether7" }
      is_hub: true
      label: "Lab hub"
```

## Manual nodes (things scanning can't reach)

Declare a device outright; it merges into the auto-tree as if discovered.

```yaml
topograph:
  manual_nodes:
    - id: lab-printer
      name: Lab printer
      ip: 198.51.100.45
      parent: ap
      link_type: wifi
      band: "5"
      icon: mdi:printer
```

## Card configuration

```yaml
type: custom:topograph-card
source: sensor.topograph_topology   # or auto-detect
layout: rack                        # rack | topology
cable_style: alternating            # alternating | per-device | status
cable_colors: ["#38d6ff", "#ff6ab0"]
show_legend: true
scale: 0.7                          # rack render scale
options:
  multiline_labels: true
  show_ports: true
  show_virtual: true
```

See [card.md](card.md) for every card option and the readability features.
