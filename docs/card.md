# The card

![Card layouts](images/card-layouts.svg)

`topograph-card` renders the topology the integration publishes. It subscribes over WebSocket (falling back to the sensor attribute) and re-renders whenever the topology changes.

## Layouts

### `layout: rack`
- Rack-mount gear drawn **to scale**: 1U switches, multi-U servers (`size_u`).
- Full-width 19" devices span the rails.
- Ports shown as a **live grid**, coloured by status. A yellow frame marks a port delivering PoE, even when no client is known. Hover to see the watts when the source reports them. A device alone on its port shows the same reading beside a lightning bolt, and the switch list adds the total.
- Non-rack devices sit as **cards flanking the rack**, cabled to their port.
- Below the rack, the status bar shows device and port counts, hidden Docker and VM totals, and a dashed outline when the map suggests a placement. Administrators can use **Edit rack** and **Done** here. Turning off the legend keeps these controls visible.
- The rack starts at the top of the map. Each side groups clients near their router or switch, with Wi-Fi clients in a separate column beside their access point. When space is tight, groups move down in port order with a gap between sources. Empty rack rows below the equipment do not shift these groups.
- A switch's left and right port banks lead to the corresponding side of the rack. The upper row exits above the panel and the lower row below it. Hover over an occupied jack to highlight its cable.
- Each occupied socket has one cable even when its devices are split between rack rows and side groups. Dashed branches outside the rack show which devices are reachable through that port. Groups of five to eight measured endpoints open by default. Use **+** or **-** to expand or collapse a group. A shared port alone cannot identify the individual ports of a downstream switch.
- Select a switch outside edit mode to see names, addresses, vendors, ports and status for its visible devices. Search by name, port, IP, MAC or vendor. The list reflects the map when you open it. On narrow screens, each row wraps into a compact list item with the status beside the name.
- When a single switch advertises itself on a shared connection, Topograph can show the other addresses behind it by default. Pale blue dashed lines indicate an inferred path with an unknown port. For example, the HP 1810-48G can announce itself as J9660A. To identify individual ports, grant SNMP read access under **Settings → Devices & services → Discovered**. Manual links still take priority.
- While a RouterOS login is pending, the card shows a loading message and groups the switch's interface addresses under its management address. For a discovered HP 1810-48G, the setup form uses SNMP v2c. Enter the Community Name configured under **Network Setup → Get Connected → SNMP** on the switch.

![Example rack with a switch and two file servers](images/server-fronts.png)

Server panels leave the cable lanes clear and show the upstream port beside the device information. The grille is illustrative. It does not report the number or health of installed disks.

### `layout: topology`
A free graph: router centred, nodes auto-laid-out, edges coloured by link type. Use when physical placement doesn't matter.

Both layouts read the **same dataset** — switching is one config key.

## Internet connections in the rack

Select a port or an internet badge below the rack. Administrators can also use **Edit rack → + WAN** to choose a device and enter a port name when the grid is unavailable. Use the interface name reported by the source. These settings only change the map.

- **Automatic** follows the available routing and port information. It removes a saved role on this port.
- **Internet (WAN)** marks the physical connection and lets you name it. Repeat on another port for a backup line.
- **Local network (LAN)** suppresses automatic WAN detection on this port.

The cable ends at a standalone cloud when a WAN port has no mapped peer. A connection shown as a cloud has no duplicate badge below the rack. The dot indicates status and the label shows the connection name, port and available speed. In the rack, select the cloud to edit the port or the line to edit the cable. When a device already occupies the port, its cable stays in place and the badge identifies the WAN port. **Egress** indicates where the router sends traffic when the provider cable may be elsewhere. A traced VLAN can have an egress on the router and a WAN port on a switch.

**Link up** and **Link down** describe the physical port. **Active route** is routing evidence when link state is unavailable. These indicators do not test internet access or guarantee failover. A live jack with no identified device can show **Unknown device**. These markers are excluded from device counts and history.

For an access point beside the rack, a live secondary port with no learned MAC appears on the access point itself. Select the port row to see its status and speed. If the wired uplink port is unknown, the card omits ambiguous port rows. Identified clients and WAN links still appear separately.

## Connection status

**Connection unknown** lists active announcements without a known attachment. Passive addresses without a remembered port are hidden by default. Enable **Show unconfirmed devices without a port** to inspect them or assign a manual cable in rack edit mode. Explicit rack positions and manual cables remain visible.

A yellow dashed cable marks a recently missing connection during the grace period (five minutes by default). A grey dashed cable indicates the last confirmed attachment from local history. Hover over the device or open the switch details for the timestamp. A cached address cannot refresh that timestamp. New port or radio data replaces the old connection immediately. Historical connections do not count as online. Home Assistant connectivity sensors report unknown when evidence is insufficient.

On the local map, administrators can open **Edit rack**, select a missing device and choose **Forget device**. Check the MAC address before confirming. This clears only that device's remembered connection and previous address. Saved names, icons, entity links and rack settings remain. The next port or Wi-Fi observation brings it back automatically. If the device reconnects while the dialog is open, the old confirmation expires. Unconfirmed addresses may still appear when that optional view is enabled.

## Options

| Option | Default | Description |
|--------|---------|-------------|
| `source` | auto | Topology sensor/WS feed. |
| `layout` | `topology` | `rack` \| `topology`. |
| `cable_style` | `alternating` | `alternating` (2 colours by lane), `per-device`, or `status`. |
| `cable_colors` | `["#38d6ff","#ff6ab0"]` | Colours for `alternating`. |
| `rack_units` | `8` | Exact rack height in U (1–60). |
| `auto_rack` | `true` | Preview suggested slots for network hardware and file servers. |
| `multiline_labels` | `true` | Wrap name/IP onto separate lines instead of shrinking. |
| `show_ports` | `true` | Draw the port grid on switches. |
| `show_docker` | `false` | Show likely Docker endpoints in both layouts. |
| `show_unconfirmed` | `false` | Include unconfirmed devices without a current or remembered port. |
| `show_virtual` | `false` | Show likely VM network interfaces and explicit virtual children. |
| `show_legend` | `true` | Link-type + status legend. |
| `tap_action` | more-info | Open a linked entity or the switch client list. Use `none` to disable. |

The **Show virtual machines (VMs)** option is independent of Docker. Starting in 0.8.10, the card hides virtual children and likely VM interfaces by default. It recognizes common QEMU/KVM, VMware, Hyper-V, VirtualBox and Xen MAC prefixes on leaf devices. The switch port alone never identifies a VM. Explicit cables, managed infrastructure and parent devices are protected from automatic MAC filtering.

To correct a classification, enable **Show virtual machines (VMs)** to reveal hidden guests, then use **Edit rack → select a device → Advanced → VM filter**. Choose **Physical device**, **Virtual machine (VM)** or **Automatic**. The override is saved with the device and preserves the detected port. Visibility is controlled separately on each card.

The Docker filter matches leaf devices whose MAC is `02:42` followed by the four bytes of their IPv4 address. For an unplaced address seen only in passive address tables, the first three matching IPv4 bytes also qualify. On a measured Ethernet port, a changed last byte also qualifies if the endpoint is unnamed, unplaced, only has passive address data and at least two distinct exact Docker matches share its port and prefix. Explicitly wired devices and management suggestions remain available. This is a heuristic. Containers with other MAC formats stay visible. Turn on **Show likely Docker containers** in the visual editor to restore hidden devices. The filter is local to each card. It leaves sensor data, placements, and discovery intact.

## Device types and icons

**Smartwatch** has its own icon and supports a Home Assistant device tracker. Topograph suggests it for SM-R940 and names such as Galaxy Watch, Pixel Watch and Apple Watch. Existing manual **Watch** selections are preserved.

Open **Edit rack → select a device → Device type**. **Automatic** shows the type suggested by the role, model, name, detected product and VM classification. You can select any suggested type by name, including **Tablet**, **Heat pump** and **Alarm**. The type appears in the device tooltip and the switch client list. It leaves the measured network role, VM filter and cabling unchanged.

Topograph suggests **Alarm** and displays a shield for a **Verisure alarm panel** when a `cu2-` hostname matches a Securitas Direct or Verisure MAC vendor in the local registry. The original hostname remains in the tooltip. Custom names, types and icons take priority. For other panels, select **Alarm** manually.

Topograph recognizes **TV** from Android TV Remote announcements, names such as **StudioTV** and Philips PUS or OLED model numbers. An otherwise unidentified TP Vision device with a MAC-derived name appears as **Likely TV** in the tooltip, switch list and type picker. You can select a different type or link a TV to a Home Assistant media player.

**Icon** defaults to **Match device type**. Pick a different symbol to preview it independently of the type. **Save** stores your choices across cards using the same map. **Cancel** discards the preview. To restore automatic selection for both fields, choose **Automatic** under **Device type** and **Match device type** under **Icon**. All icons are bundled with the card.

### Settings by device type

The editor updates as you change the type or rename a device in automatic mode. Hidden fields retain their saved values.

| Device type | Settings |
| --- | --- |
| Cameras | **Home Assistant entity** lists cameras. Previously saved room text stays hidden. |
| Tablets and access points | **Room or location** appears in the device tooltip, the switch client list and the full rack label when space permits. |
| Switches, routers and access points | **Faceplate color** and, for rack equipment, **Port count**. |
| Servers | **Server roles**, **Faceplate color** and **Front drive bays** for rack servers (0–16). Enter 0 for a plain grille or leave the field blank for 8 trays. A connected port grid takes priority over drive bays. |

### Assign guests to a server

In **Edit rack**, select a server and enable **VM host**, **Docker host** or both. Open the corresponding list and check the guests that run on this server. Save once for both lists. The picker includes discovered devices hidden by the card filters. Search by name, IP or MAC, or select **Include other devices** to find an unclassified endpoint.

Guests reported by a configured Proxmox source appear automatically under their host. An existing virtual cable also takes priority. A matching MAC pattern suggests a guest type, and **Same switch port** helps narrow down the candidates. Neither identifies the host by itself. Topograph only displays guests you assigned or that were already discovered as virtual machines.

**Read live container names directly from Docker** (optional, administrator only)

Save the server as a Docker host, assign its containers and reopen **Docker containers → Docker access** in the rack editor. Topograph uses its own SSH client. Each server has a dedicated key pair. The private key stays in Home Assistant private storage. The account needs access to the Docker CLI and xargs with the -r option. No additional integration, agent or exposed Docker API is needed.

**Set up with password**

1. Open Home Assistant over HTTPS. Choose **Set up with password**, enter the SSH username and port and select **Get fingerprint**. Use a Linux account which already has permission to list and inspect containers without sudo. This method needs SSH password authentication and the SFTP subsystem for setup.
2. Compare the SHA256 fingerprint with the one shown by the command in the editor, run on a trusted server console. Stop if it differs. Confirm a match to reveal the password field.
3. Enter the password and select **Install and test key**. Topograph uses the password for one SSH login. It appends a restricted public key to the account's `~/.ssh/authorized_keys` and tests a fresh connection with the key alone. The password is not saved. A failed test rolls back the added line if the file has not otherwise changed. If the connection breaks during installation, check the file on the server.
4. The approval expires after five minutes or one attempt. Existing connections keep their keys and do not require password setup.

**Manual setup**

1. Select **Manual setup**. Append the complete line shown in the editor to the server account's OpenSSH `authorized_keys` file. Keep the forced command and `restrict` prefix. Do not grant a new account unrestricted Docker access.
2. Enter the SSH username, port and server public host key from a trusted channel, e.g. the contents of `/etc/ssh/ssh_host_ed25519_key.pub` on the server. Click **Verify and connect**.

The SSH destination comes from the selected host. Topograph checks the pinned server key and queries running containers at most once per minute per host during normal polling. Only names, IPv4 addresses and MACs are requested. It matches assigned guests by unambiguous MAC on that host. Custom names win. Without access or a match, network information remains available. No container assignment is changed.

To pause polling, disable the Docker host role. To revoke access, remove that public key line on the Docker server and choose **Disconnect** on the saved host. This discards the local key and connection settings for that host.

To move a manual assignment, uncheck it on the old host and save before selecting the new host. Disabling a role suspends its assignments and keeps them for later. The measured port stays intact. Enable **Show virtual machines (VMs)** or **Show likely Docker containers** to see the corresponding virtual links. Assignments require the Topograph WebSocket subscription.

In **Edit rack**, select a mounted server and choose **VMs on front** and **Docker on front** independently under **Rack position**. Choose **Automatic**, **Large icons**, **Count only**, **More names**, **Names and IP addresses**, or **Hide on front**. These settings leave guest assignments and the card's visibility filters unchanged.

A 1U front shows counts for visible roles. On taller servers, **VM and container placement** lets you put services beside, above or below the drives. Automatic placement favours a side panel for narrow drive banks. If there is too little height for stacked panels, the card uses a side panel. Set the drive count to **0** to use the entire front for services.

Service tiles use local illustrations for common names and a coloured initial for other names. An assigned device icon takes priority. The status dot reflects the latest network observation. It does not measure application health. Purple marks VMs and blue marks Docker containers. A plus sign shows how many more entries are available. Outside edit mode, select a group or its counter to search by name, IP or MAC. Choose **All** for a combined search. Switching between **VM** and **Docker** retains the search text.

### Link entities to drive bays

The port and drive counts control the drawing only. Rack position and height appear once a device is placed in the rack.

Choose **Drive layout** in columns × rows. For example, four bays on a 4U server support 1 × 4, 2 × 2 and 4 × 1. Automatic layout uses up to four rows according to server height. Trays are numbered from left to right, starting at the top. Changing the layout keeps each entity linked to its numbered slot. The numbers identify positions in the drawing. They do not indicate installed disks, health or the controller's slot numbering.

In **Edit rack**, tap a tray or select its number in the server editor. Choose any readable Home Assistant entity for that slot, such as a temperature sensor, and save. Underlined numbers have links. Choose **No link** to remove one. The association follows the server and slot number through moves and height changes. Reducing the tray count hides higher slots and preserves their links. Recheck the assignments after physically moving drives.

In normal view, a linked tray shows its entity value where space allows or a small indicator on narrow trays. Tap the tray to open the entity details. Each user sees only links they can read.

Storage readings are scaled automatically using decimal units (1000 MB = 1 GB) or binary units (1024 MiB = 1 GiB). The card rounds sizes, temperatures and percentages to one decimal place. Where space permits, it labels free space, used space or capacity based on the sensor name or entity ID. Hover for the original reading and update time. An unavailable sensor shows **No data**. Formatting happens in the card, so the linked sensor and its history stay intact.

To show two readings, link a text template sensor whose state follows the pattern `123.4 GB free · 32 °C` or `123,4 GB ledig · 32 °C`. Leave its unit unset. Use an en dash (–) for a missing number. The card separates the readings where space permits and includes both in the tooltip. Use the original numeric sensors for graphs and threshold automations.

### Link a Home Assistant entity

In **Edit rack**, select a device, choose **Home Assistant entity** and save. The picker shows compatible entities and offers search by name or ID for lists longer than ten. Choose **No link** to remove the association. After editing, tap the device in either layout to open the entity's details. The card uses the entity's friendly name when the device has only an address or ID for a name.

| Device type | Compatible entity domains |
| --- | --- |
| Camera, light or robot vacuum | `camera`, `light` or `vacuum` respectively |
| TV or speaker | `media_player` |
| Phone, watch, smartwatch, laptop or desktop | `device_tracker` |
| Tablet | `device_tracker`, `media_player` |
| Sensor or printer | `sensor`, `binary_sensor` |
| EV charger | `sensor`, `switch`, `number` |
| Heat pump | `climate` |
| Alarm | `alarm_control_panel` |
| Sprinkler | `valve`, `switch` |

The link is optional and stored locally on the map. It does not change discovery, port assignment or online status. A missing or incompatible entity cannot open. The picker and links require the Topograph WebSocket subscription. The topology sensor fallback contains no entity links.

## Device colours

In **Edit rack**, select a device and choose **Faceplate color**. Select a preset or use the colour picker to preview a custom colour. **Save** applies the choice to this device across cards using the same map. **Cancel** discards the preview. **Automatic** restores the default finish, including graphite for the HP 1810-48G. Text and port numbers adjust for contrast. Status borders and cables keep their original colours.

## Readability features

- **Big, legible text decoupled from rack scale** — scaling the rack down no longer shrinks labels into unreadability.
- **Multi-line labels** — name and IP stack (`display:block`) instead of overflowing or being shrunk to fit.
- **Per-link-type colours** — Ethernet alternating cyan/pink, **Fiber** orange, **DAC** dashed teal, **Wi-Fi** dashed green, **Virtual** purple.
- **Status on borders** — green indicates online, red offline, amber last seen and grey unknown.
- **4U-aware chassis** — servers render at their true height so disk bays fill the box.

## Colour semantics

| Element | Encodes |
|---------|---------|
| Cable colour | Alternating Ethernet colours, a colour per device or the device status, depending on **Cable style** |
| Device border | Online, offline, last seen or unknown |
| Link style | **type** (solid eth, thick fiber, dashed wifi, dotted virt) |

The legend directly below the rack groups border and connection samples and follows the selected cable style. With alternating colours, both Ethernet colours mean the same thing. Alternating them makes adjacent cables easier to follow. A grey dashed line marks the last known port. A pale blue dashed line indicates an inferred path with an unknown port. A ring marks manual wiring.

## Editor

The rack opens in view mode on every page load. **Edit rack** enables editing until you choose **Done** or reload the dashboard. Older cards with `edit: true` also open in view mode. Saved device settings and rack positions persist.

In **Edit rack**, select a device to open its settings over the map. On phones the editor fills the screen. Mounted devices have a live preview under **Rack position**. The action buttons stay visible as you scroll. **Save** returns you to the map. If saving fails, the editor keeps your changes so you can correct them and retry. **Cancel**, the close button or **Escape** discards unsaved changes.

**Rack height (U)** sets the exact number of rows on this card. A device must fit completely inside the rack. Reducing the height leaves saved positions intact and shows out-of-range devices at the sides. Increasing it restores those positions. Side columns can extend below the rack.

In edit mode, amber rows mark saved positions for filtered or missing devices. Select an amber row and confirm **Release position** to free it without moving another device. To reuse the space immediately, drop a device on the row or enter its number in the editor. Review the listed positions and select **Release and move**. Cancelling preserves every assignment. The devices keep their names, heights and wiring.

In **Rack**, select **Edit rack** as an administrator. Drag a device to a free slot or select **Place in rack** to enter a position and height. Devices outside the rack and virtual machines have no rack dimensions in the editor. **Remove from rack** returns a device to the side when you save. Conflicting or out-of-range positions also appear at the sides.

Dashed borders mark suggested positions. Select **Pin suggested position** to keep the displayed row. Editing a name or colour leaves a suggestion unpinned. The port count appears for rack equipment with network ports.

**Automatic** shows the discovered connection. Select **Manual**, choose the upstream device and select a connection type. Wired links require an upstream port and can include a local port. Wi-Fi and VM links omit both port fields. A white ring marks a manual connection. Select **Automatic** and save to restore port discovery.

As an administrator, select a cable directly in the rack to open **Edit cable**. You can do this in view mode or while editing the rack. If several lines are close together, check the highlighted cable and choose the connection by its endpoints. The dialog shows both port names when known. Choose **Automatic**, **Copper**, **Fiber**, **DAC** (direct attach copper) or **Unknown medium**, then save. With `tap_action: none`, enter **Edit rack** first.

The choice is saved on the first device and port shown. It applies to the shared cable when several addresses are learned on one port, even if the clients change. Each port keeps its own choice. **Automatic** clears the choice and restores the detected medium. Port discovery continues independently. Wi-Fi, virtual links, inferred paths without ports and historical connections cannot be edited as physical cables.

Topograph checks both ends of a wired connection. RouterOS supplies connector and wavelength data through [Ethernet monitoring](https://help.mikrotik.com/docs/spaces/ROS/pages/8323191/Ethernet). SNMP switches can report the active medium through [ifMauType](https://www.rfc-editor.org/rfc/rfc4836.html) and the [IANA MAU types](https://www.iana.org/assignments/ianamau-mib/ianamau-mib). An SFP slot or link speed alone cannot establish a fibre connection. Conflicting readings and unidentified MikroTik modules show as unknown. Ordinary Ethernet lines can also represent connections without media telemetry.
