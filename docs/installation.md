# Installation

Topograph 0.8.46 is experimental. Automatic discovery works without device logins. Add a managed source for switch ports and Wi-Fi associations.

1. In Home Assistant 2026.11 or later, open **Settings → Marketplace → Add from link** and enter `lilfire/Topograph`. Connect GitHub if prompted. On older installations with HACS, use **Custom repositories** and select **Integration**.
2. Install **Topograph**. Restart Home Assistant if prompted.
3. Open **Settings → Devices & services → Add integration → Topograph** and confirm local discovery once. All supported vendors can share one map.
4. Check **Discovered** for devices offering port or Wi-Fi data. Verify the address before entering read-only credentials. You can also open **Topograph → Add entry** to see the current count, refresh, or connect equipment. If announcements are missing, Topograph can also suggest MikroTik devices seen in both local ARP and router address data. For other missing sources, choose **Add entry → Add another connection manually**.
5. Refresh the browser and use **Edit dashboard → Add card → Topograph**. Select **Rack** in the visual editor. For a large rack a full-width dashboard section works best.
6. Choose **Edit rack**. Drag a device to a free row, or select it to set the height and optional manual cable. Choose **Automatic** to restore the detected connection. The YAML below is optional.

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

### RouterOS

Setup checks authentication without reading system information. On a failed attempt the form retains the host, username and TLS choice, and clears the password. Setup shows progress while waiting for RouterOS. The connection has an 8-second deadline and login has a separate 120-second deadline. The first poll runs in the background so Home Assistant can finish starting while a switch is responding. Each poll reads the bridge host table first. Reads have separate timeouts and failed sessions are discarded. The driver checks optional system identity and model information last, at most once every 30 minutes. Devices with restricted read permissions may return partial data.

RouterOS neighbors can be visible across an entire bridge. Topograph compares management addresses and forwarding tables before placing managed devices. CAPsMAN clients are matched to their access point by radio ownership where available. A unique access point name inferred from the radio label is a fallback. Ambiguous matches stay unassigned.

## First run

- Allow time for devices to announce themselves. The automatic map also refreshes every 30 seconds. Quiet devices and devices across VLAN boundaries may require a managed source.
- In **rack** layout, devices without a `rack_unit` sit in the *unplaced* zone — assign them via the card editor or [overrides](configuration.md).

Next: [configuration.md](configuration.md).
