# Installation

Topograph is experimental. Each configured source has its own topology. The SNMP driver has been tested against a simulated switch using v2c and v3. Physical device compatibility is still being tested.

1. In Home Assistant 2026.11 or later, open **Settings → Marketplace → Add from link** and enter `lilfire/Topograph`. Connect GitHub if prompted. On older installations with HACS, use **Custom repositories** and select **Integration**.
2. Install **Topograph**. Restart Home Assistant if prompted.
3. Open **Settings → Devices & services → Add integration → Topograph**. Choose a source and enter its connection details.
4. Add a manual dashboard card using the example below. The integration registers the card automatically.

```yaml
type: custom:topograph-card
layout: topology
```

See the [Marketplace instructions](https://www.home-assistant.io/integrations/marketplace/#custom-repositories) for more details.

## Recommended source permissions

| Source | Minimum access |
|--------|----------------|
| MikroTik | user in a group with `read` + `api`/`rest-api`; `sensitive` not required |
| SNMP | read-only community / SNMPv3 auth user |
| UniFi | read-only controller account |

Create a **dedicated, least-privilege account** per device.

## First run

- Devices resolve within one or two poll cycles.
- Everything discovered appears in the **topology** layout immediately.
- In **rack** layout, devices without a `rack_unit` sit in the *unplaced* zone — assign them via the card editor or [overrides](configuration.md).

Next: [configuration.md](configuration.md).
