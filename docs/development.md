# Development & contributing

## Repository layout

```
Topograph/
├── README.md
├── hacs.json
├── LICENSE
├── custom_components/
│   └── topograph/
│       ├── __init__.py          # setup, coordinator wiring
│       ├── manifest.json
│       ├── config_flow.py       # UI setup: sources, credentials
│       ├── coordinator.py       # DataUpdateCoordinator
│       ├── builder.py           # tables -> topology tree
│       ├── models.py            # dataclasses (nodes, driver results)
│       ├── sensor.py            # sensor.topograph_topology
│       ├── websocket.py         # topograph/subscribe
│       └── discovery/
│           ├── __init__.py      # driver registry
│           ├── base.py          # TopographDriver interface
│           ├── mikrotik.py      # reference driver
│           └── snmp.py
├── www/ (or frontend/)          # topograph-card source + build
└── docs/
    ├── *.md
    └── images/*.svg | *.jpg
```

## Backend

- Target HA dev container / `python -m venv`.
- Follow HA integration patterns: `DataUpdateCoordinator`, config entries, `async_setup_entry`.
- Drivers live under `discovery/` and implement `base.TopographDriver` (see [supported-devices.md](supported-devices.md)).
- **Fail soft**: a source error greys a subtree, never crashes setup.

### Tests
Run the Python suite with `python -m pip install pytest "aiooui>=0.1.5,<0.2" "librouteros>=4.2.2,<5" "pysnmp>=7.1.27,<8" cryptography` followed by `python -m pytest tests/ -q`. The SNMP tests start a temporary agent on loopback and exercise v2c and v3 without connecting to network equipment.

- Ship fixtures (recorded API/SNMP dumps) per driver.
- Unit-test `builder.py` against fixture tables → expected tree.
- Unit-test each driver: raw dump → normalised `DriverResult`.

## Frontend (card)

- LitElement + TypeScript, bundled to a single `topograph-card.js`.
- Dev against a running HA via a dashboard resource pointing at your build.
- Keep the renderer pure: input is the topology tree + options, output is DOM/SVG.
- Reuse the readability rules proven in the hand-built view (see [card.md](card.md)).

## Contributing

1. Open an issue describing the device/driver or feature.
2. For a new driver, follow the checklist in [supported-devices.md](supported-devices.md) and include fixtures.
3. Keep PRs scoped to one driver/feature.
4. No secrets in fixtures, logs, or tests.

## Example data

Use fictional device names and documentation addresses for examples and tests. Keep raw network exports, private dashboards and screenshots out of Git. The [data model](data-model.md) provides a sample topology for the renderer.
