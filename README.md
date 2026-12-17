# Zyxel GS1200-8v3 for Home Assistant

Manage Ethernet ports and VLAN profiles on the eight-port, non-PoE Zyxel GS1200-8v3 over local HTTPS.

**Experimental.** A standalone diagnostic verified login, port and VLAN reads, and logout on a GS1200-8v3 running V1.00(ACPT.2)C0. Version 0.1.2 opens a fresh HTTPS connection for every request while preserving session cookies. Test changes on a spare port first. Back up your switch configuration and keep a separate management port available before enabling writes.

## Install with HACS

1. Open HACS → ⋮ → Custom repositories.
2. Add `https://github.com/tonyozr/ha-zyxel-gs1200-8v3` as an **Integration**.
3. Download **Zyxel GS1200-8v3** from the main branch and restart Home Assistant.
4. Sign out of the switch web interface using **Logout**. The switch may allow only one active session.
5. Open **Settings → Devices & services → Add integration → Zyxel GS1200-8v3**.
6. Enter the hostname or IP address without a URL scheme and the administrator password. Home Assistant stores the password in the config entry.

HTTPS certificate verification is enabled by default. For a self-signed certificate, use a trusted CA where possible. Disabling verification exposes the connection to impersonation, even on a local network.

## Connection policy

**Update periodically (every 90 seconds)** is off by default, including after an upgrade. Enable it under **Configure** to poll the switch. This replaces the previous connection setting.

The integration reads the switch once during setup, startup or reload. With periodic updates off, no recurring timer is scheduled. For a one-time update, open the device page and press **Refresh now**. This works even when no ports are writable. It reads all ports in one session and leaves the polling setting unchanged. Changes always use live settings and include verification and logout.

Writes read only the settings involved and publish verified changes before logout. Unrelated readings retain their previous timestamps. After enabling a port or changing its speed or VLAN profile, the link speed may show Unknown until the next refresh. Press **Refresh now** after the link has negotiated to get a new reading.

Requests taking at least three seconds produce a warning with the endpoint and duration. Debug logging includes shorter requests as well.

Readings can become stale between updates. Check the `last_observed` attribute for the snapshot time. If the initial read fails with polling off, the integration can restore previously saved readings. A failed write clears the snapshot because the switch may have applied part of the change.

## Operation indicators

The device's **Current operation** sensor shows the active task, for example **Port 3 · Applying VLAN 20 profile**, or **Idle** when the queue is empty. Its attributes include `busy`, the number of waiting jobs (`queued`), and the active operation's port and target where applicable. Idle means the operation ended, including after an error.

Where the dashboard displays entity icons, the active control shows an hourglass and waiting controls show a clock. The control keeps its confirmed state until verification. While a change is pending, the control exposes `operation_status` as `running` or `queued`. Progress notifications are local and do not request additional switch data.

## Enable port controls

Port and global writes are disabled until you grant permission. Open **Configure** and select only the client ports you want to manage. Exclude the uplink, the Home Assistant port and any port used to reach the switch. Global controls affect the entire switch, including protected ports.

## Choose a VLAN profile

Each writable port has a **Port N VLAN** selector. For example, to let a computer use VLAN 1 for untagged traffic and choose VLAN 20 or 30 through its network adapter, set **Native VLAN** to `1` and **Allowed tagged VLANs** to `20,30`. Create the VLANs first and configure the uplink, router and DHCP as needed. The settings define a shared profile. They take effect on a port when you select the profile.

| Option | Port behavior |
| --- | --- |
| Device selects VLAN | The client can send 802.1Q frames on the allowed tagged VLANs. Untagged traffic uses the native VLAN. This option appears when the list is populated and all requested VLANs exist. |
| VLAN 20 | The switch sets PVID 20, makes VLAN 20 the only untagged membership and removes all other memberships. Disable VLAN tagging on the client. Each existing VLAN has its own option. |
| Custom configuration | The current port settings do not match a predefined profile. Applying a profile replaces all current memberships. |

A fixed profile does not rewrite arbitrary incoming VLAN tags. Test how your firmware handles disallowed tags before relying on this setup for isolation.

**Changing a profile interrupts connectivity.** The integration disables an active port during the change and verifies membership and PVID before bringing it back up. A port that was already disabled stays disabled. A failed operation can leave partial changes and a disabled port. There is no automatic rollback. Check the switch through your backup management connection before retrying. Clients may need to renew their DHCP lease.

## Automations

To refresh on demand, use **Button: Press** and select the switch’s **Refresh now** entity. The following example uses a placeholder entity ID. Replace it with the one from your device page.

```yaml
action: button.press
target:
  entity_id: button.my_switch_refresh_now
```

The button stays available if a read fails. Check the sensor’s `last_observed` attribute when periodic updates are off. The button timestamp only records a press.

Use `select.select_option` with the exact option shown in Home Assistant. For a custom profile, open **Developer tools → Actions** and select the integration entry. This example replaces all memberships on port 4.

```yaml
action: zyxel_gs1200_8v3.set_profile
data:
  entry_id: REPLACE_WITH_CONFIG_ENTRY_ID
  port: 4
  vlan: 1
  tagged: [20, 30]
```

All three actions require administrator privileges.

| Action | Parameters | Effect |
| --- | --- | --- |
| `set_profile` | `entry_id`, `port`, `vlan`, optional `tagged` | Sets the native VLAN and tagged memberships. Omit `tagged` for a fixed VLAN. |
| `create_vlan` | `entry_id`, `vlan`, `port` | Creates a VLAN with the selected port as its first tagged member. |
| `delete_vlan` | `entry_id`, `vlan` | Requires global controls. Protects VLAN 1, the management VLAN, active PVIDs and VLANs with protected members. |

## Other controls and limitations

It reports PVIDs, VLAN membership and link speed. Writable ports support Ethernet enablement, speed and duplex settings, and flow control.

Depending on the firmware response, additional controls include ingress and egress limits (32 kbit/s steps, 0 for unlimited), IGMP snooping, multicast filtering, the IGMP router port, panel LEDs, Energy Efficient Ethernet, loop prevention and broadcast storm control.

VLAN profiles require enabled 802.1Q and a readable link aggregation map. Aggregated ports are excluded from profile changes. Avoid concurrent administrative sessions during writes.

The integration does not manage link aggregation, QoS, port mirroring, port isolation, IP settings, passwords or firmware.

## Development

Use Python 3.12 or later with `aiohttp`. Run the offline tests from the repository root.

```sh
python -m unittest discover -s tests -v
```

### Protocol references

- [Zyxel GS1200v3 User Guide](https://download.zyxel.com/GS1200-5v3/user_guide/GS1200-5v3-UG.pdf)
- [GS1200 Terraform provider](https://github.com/FernschreiberDev/terraform-provider-gs1200)
- [GS1200 v3 network layout](https://github.com/vanchaxy/homelab/tree/main/tofu/cluster/switches)
- [Home Assistant integration for the PoE model](https://github.com/marc0mz/zyxel-gs1200v3)

This independent project is not affiliated with Zyxel.
