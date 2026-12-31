# The card

![Card layouts](images/card-layouts.svg)

`topograph-card` renders the topology the integration publishes. It subscribes over WebSocket (falling back to the sensor attribute) and re-renders whenever the topology changes.

## Layouts

### `layout: rack`
- Rack-mount gear drawn **to scale**: 1U switches, multi-U servers (`size_u`).
- Full-width 19" devices span the rails.
- Ports shown as a **live grid**, coloured by status/PoE.
- Non-rack devices sit as **cards flanking the rack**, cabled to their port.
- **Cables you can follow**: alternating high-contrast colours so one run stands out in a dense bundle.

### `layout: topology`
A free graph: router centred, nodes auto-laid-out, edges coloured by link type. Use when physical placement doesn't matter.

Both layouts read the **same dataset** — switching is one config key.

## Options

| Option | Default | Description |
|--------|---------|-------------|
| `source` | auto | Topology sensor/WS feed. |
| `layout` | `rack` | `rack` \| `topology`. |
| `cable_style` | `alternating` | `alternating` (2 colours by lane), `per-device`, or `status`. |
| `cable_colors` | `["#38d6ff","#ff6ab0"]` | Colours for `alternating`. |
| `scale` | `0.7` | Rack render scale; **text size is independent of this**. |
| `multiline_labels` | `true` | Wrap name/IP onto separate lines instead of shrinking. |
| `show_ports` | `true` | Draw the port grid on switches. |
| `show_virtual` | `true` | Draw VM/container children. |
| `show_legend` | `true` | Link-type + status legend. |
| `tap_action` | more-info | Per-node action. |

## Readability features

- **Big, legible text decoupled from rack scale** — scaling the rack down no longer shrinks labels into unreadability.
- **Multi-line labels** — name and IP stack (`display:block`) instead of overflowing or being shrunk to fit.
- **Per-link-type colours** — Ethernet alternating cyan/pink, **Fiber** orange, **Wi-Fi** green dashed, **Virtual** purple.
- **Status on borders** — card/port borders show home/away/warn/offline; cable colour stays reserved for *following the run*, not status.
- **4U-aware chassis** — servers render at their true height so disk bays fill the box.

## Colour semantics

| Element | Encodes |
|---------|---------|
| Cable colour | *which run it is* (alternating), so you can trace one line |
| Card/port border | device/port **status** (up / down / warn / no-tracker) |
| Link style | **type** (solid eth, thick fiber, dashed wifi, dotted virt) |

Keeping *status* and *identity* on different visual channels is what makes a dense rack followable.

## Editor

The card ships a visual editor for the one thing discovery can't supply: **physical placement**. Drag a device to a U-row, set chassis height, pick an image. These write back as [overrides](configuration.md) so they survive restarts and re-discovery.
