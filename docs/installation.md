# Installation

Topograph 0.7.0 is experimental. Automatic discovery works without device logins. Add a managed source for switch ports and Wi-Fi associations.

1. In Home Assistant 2026.11 or later, open **Settings → Marketplace → Add from link** and enter `lilfire/Topograph`. Connect GitHub if prompted. On older installations with HACS, use **Custom repositories** and select **Integration**.
2. Install **Topograph**. Restart Home Assistant if prompted.
3. Open **Settings → Devices & services → Add integration → Topograph**. Choose **Discover local network automatically (no login)** once.
4. Add the dashboard card below. Devices with unknown ports appear separately in the topology view.
5. Optionally add Topograph again, choose a management driver and verify the suggested IP address before entering credentials. The automatic map includes the results.

```yaml
type: custom:topograph-card
layout: topology
```

See the [Marketplace instructions](https://www.home-assistant.io/integrations/marketplace/#custom-repositories) for more details.

## Recommended source permissions

| Source | Minimum access |
|--------|----------------|
| MikroTik | user in a group with `read` + `api`; `sensitive` not required |
| SNMP | read-only community / SNMPv3 auth user |
| UniFi | read-only controller account |

Create a **dedicated, least-privilege account** per device.

## First run

- Allow time for devices to announce themselves. The automatic map also refreshes every 30 seconds. Quiet devices and devices across VLAN boundaries may require a managed source.
- In **rack** layout, devices without a `rack_unit` sit in the *unplaced* zone — assign them via the card editor or [overrides](configuration.md).

Next: [configuration.md](configuration.md).
