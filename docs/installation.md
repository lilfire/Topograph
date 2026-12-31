# Installation

> ⚠️ Topograph is at the **design/draft** stage. This documents the intended install flow; code is not yet published.

## Prerequisites

- Home Assistant (2024.x or newer target).
- HACS installed.
- Network credentials for at least one source (e.g. a MikroTik user with read access to bridge/DHCP/wireless tables, or an SNMP community on a managed switch).

## Via HACS (planned)

1. HACS → **⋮** → *Custom repositories*.
2. Add this repository URL, category **Integration**.
3. Search **Topograph**, install, then **restart Home Assistant**.
4. *Settings → Devices & Services → Add Integration → Topograph*.
5. Add your first **source** and test the connection (the config flow calls the driver's `async_validate`).
6. The frontend resource for `topograph-card` is registered automatically. Add a card:
   ```yaml
   type: custom:topograph-card
   layout: rack
   ```

## Manual install (dev)

```text
config/
  custom_components/
    topograph/            # copy this folder
www/
  community/
    topograph/
      topograph-card.js   # or let the integration register it
```

Then add the integration from the UI and the card resource under *Settings → Dashboards → Resources* if not auto-registered.

## Recommended source permissions

| Source | Minimum access |
|--------|----------------|
| MikroTik | user in a group with `read` + `api`/`rest-api`; `sensitive` not required |
| SNMP | read-only community / SNMPv3 auth user |
| UniFi | read-only controller account |

Create a **dedicated, least-privilege account** per device. Store secrets in `secrets.yaml`.

## First run

- Devices resolve within one or two poll cycles.
- Everything discovered appears in the **topology** layout immediately.
- In **rack** layout, devices without a `rack_unit` sit in the *unplaced* zone — assign them via the card editor or [overrides](configuration.md).

Next: [configuration.md](configuration.md).
