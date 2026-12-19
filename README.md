# Firewalla for Home Assistant

This integration allows you to monitor your Firewalla box and network devices from Home Assistant via the Firewalla MSP API.

It has been tested on:
- **Firewalla Purple** (`v1.981`)
- **Firewalla Gold SE** (`v1.983`)

> **Note:** YMMV — it is still recommended that you test this integration on a dedicated VM or test instance first if you have a large or complex network setup.

## Features

- **Box & Device Monitoring:** Firewalla Box External/Public IP address sensor (`sensor.<box>_external_ip`), Box online connectivity binary sensor (`binary_sensor.<box>_online`), device trackers (`device_tracker.<device>`), dedicated device sensors for IP Address (`sensor.<device>_ip_address`), Group (`sensor.<device>_group`), and Reserved IP (`binary_sensor.<device>_ip_reserved`), plus rich state attributes and per-device upload/download statistics.
- **Router Presence & Device Tracking:** Optional `device_tracker` entities with a configurable **Consider Home** grace period to prevent false "Away/Offline" flaps for battery-saving devices (e.g., iPhones/Androids).
- **Smart Cross-Integration Device Merging:** Automatically links Firewalla entities onto existing Home Assistant devices (such as Sonos, Hue, Meross, Fire TV, etc.) via network MAC connections while preserving your Firewalla MSP friendly names for Firewalla-only devices.
- **Automatic Registry Cleanup:** Automatically removes orphaned devices and entities that have been deleted from Firewalla MSP, and cleans up duplicate device entries when devices merge with other integrations.
- **Selectable Box Branding Logo:** Choose your specific Firewalla hardware model logo directly from the integration setup or **Configure** menu.
- **Aggregated Alarms, Rules & Network Flows:** Optional summary sensors with configurable API fetch limits for recent security alarms, active firewall rules, and per-device traffic flows.

---

## Installation

### Markeplace (Recommended)

1. Make sure you have Home Assistant Marketplace installed.
2. Go to **Marketplace > Integrations**.
3. Click the three dots in the top right corner and select **Custom repositories**.
4. Add this repository URL: `https://github.com/DaneManes/hass-firewalla`
5. Select **Integration** as the category and click **ADD**.
6. Search for **Firewalla** and install it.
7. Restart Home Assistant.

### Manual Installation

1. Download the latest release from the [releases page](https://github.com/DaneManes/hass-firewalla/releases).
2. Extract the `firewalla` folder from the zip file.
3. Copy the `firewalla` folder to your Home Assistant `custom_components` directory (`/config/custom_components/firewalla`).
4. Restart Home Assistant.

---

## Configuration & Setup Flow

1. Go to **Settings > Devices & Services**.
2. Click **Add Integration**, search for **Firewalla**, and select it.
3. Fill in the initial setup form:

| Field | Default | Description |
| :--- | :--- | :--- |
| **MSP Subdomain** | `my` | Your unique Firewalla MSP subdomain (the part before `.firewalla.net`, e.g., `yourdomain` for `https://yourdomain.firewalla.net`). |
| **API Token** | *(Required)* | Personal Access Token generated in **Firewalla MSP > Account Settings > Create New Token**. |
| **Firewalla Box Model (Logo)** | `Firewalla Purple` | Select your Firewalla hardware model (`Purple`, `Gold SE`, `Gold`, `Gold Pro`, `Blue`, `Blue Plus`, or `Red`) to set the integration brand icon. |
| **Scan Interval (seconds)** | `300` | Polling interval in seconds (recommended `120`–`300`+ to stay within Firewalla MSP daily token quotas). |
| **Consider Home (seconds)** | `180` | Grace period (`0`–`1800`s) after `lastSeen` before marking a device offline/away when Firewalla reports it inactive. |
| **Create Tracker Entities for Devices** | `Disabled` | Creates `device_tracker`, online `binary_sensor`, and traffic `sensor` entities for every device in Firewalla MSP. |
| **Import Network Flow Data** | `Disabled` | Enables fetching recent network flows and creating per-device recent flow sensors. |
| **Max Total Flows to Retrieve** | `100` | Maximum number of flows pulled per API poll (`50`–`1000`). |
| **Flows Shown per Device** | `10` | Number of recent flows stored in each device's flow sensor attributes (`5`–`50`). |
| **Import Security Alarms** | `Disabled` | Enables the `sensor.firewalla_recent_alarms` summary sensor. |
| **Max Alarms to Retrieve** | `20` | Number of recent alarms pulled per API poll (`10`–`100`). |
| **Import Firewall Rules** | `Disabled` | Enables the `sensor.firewalla_rules` summary sensor. |

### Reconfiguring Options Later

All polling, feature toggles, fetch limits, **Consider Home** window, and **Firewalla Box Model (Logo)** settings can be adjusted at any time without removing the integration:
1. Go to **Settings > Devices & Services > Firewalla**.
2. Click **Configure** (the gear icon).
3. Update your preferences and click **Submit** — the integration will automatically reload with the new settings.

---

## Branding

Starting with Home Assistant 2026.3, custom integrations support local brand icons in the `brand/` directory.

Instead of manually renaming files, you can now choose your **Firewalla Box Model (Logo)** directly from the dropdown during initial setup or under **Settings > Devices & Services > Firewalla > Configure**:
- Firewalla Purple (`icon-purple.png`)
- Firewalla Gold SE (`icon-goldse.png`)
- Firewalla Gold (`icon-gold.png`)
- Firewalla Gold Pro (`icon-goldpro.png`)
- Firewalla Blue (`icon-blue.png`)
- Firewalla Blue Plus (`icon-blueplus.png`)
- Firewalla Red (`icon-red.png`)

> **Tip:** Browsers aggressively cache integration icons. After changing your box model logo in **Configure**, perform a hard refresh (`Ctrl+F5` / `Cmd+Shift+R`) in your browser to see the updated icon immediately.

---

## Dashboard Templates (Alarms & Rules)

To avoid cluttering Home Assistant with hundreds of individual entities, **Alarms** and **Rules** are aggregated into summary sensors (`sensor.firewalla_recent_alarms` and `sensor.firewalla_rules`). You can display them on your dashboard using Markdown cards:

### Alarm Display Markdown Card Example
```yaml
type: markdown
content: >-
  ### 🔔 Firewalla Alarm Feed

  {% set events = state_attr('sensor.firewalla_recent_alarms', 'recent_events') %}

  {% if events %}
    {# Change the slice [:10] below to display as many alarms as you want #}
    {% for alarm in events[:10] %}
    **{{ (alarm.time | as_datetime).strftime('%x %X') }} | {{ alarm.device }}**
    {{ alarm.message }}
    
    ***
    {% endfor %}
  {% else %}
    No recent alarms.
  {% endif %}
```

### Rule Display Markdown Card Example
```yaml
type: markdown
content: >-
  ### 🛡️ Firewalla Rules

  **Total:** {{ state_attr('sensor.firewalla_rules', 'total_rules') }} |
  **Active:** {{ state_attr('sensor.firewalla_rules', 'active_rules') }}

  {% set rules = state_attr('sensor.firewalla_rules', 'rules_list') %}

  {% if rules %}
    {% for rule in rules %}
    **{{ '🚫' if rule.action == 'block' else '✅' }} {{ rule.name }}**
    Target: `{{ rule.target }}` ({{ rule.target_type }}) | Scope: {{ rule.scope }}
    
    ***
    {% endfor %}
  {% else %}
    No rules found in attributes.
  {% endif %}
```

---

## Firewalla MSP API Notes & Troubleshooting

### MSP Group Names & User Group Aliasing
Firewalla does not return human-readable group names for devices assigned to a "User" group in Firewalla MSP (the API returns internal UUID group identifiers for user groups). 

Starting with **v1.0.5**, you can easily assign friendly names to these GUID groups:
1. Go to **Settings > Devices & Services > Firewalla > Configure**.
2. Select **User Group Aliases**.
3. The integration will automatically list all detected User Group GUIDs alongside sample devices currently assigned to them.
4. Enter your desired friendly name (e.g. `Dad`, `Kids`, `Guest`) and click **Submit**.
5. All device sensors, group attributes, and firewall rule summaries will instantly reflect your friendly names! These aliases are persisted in Home Assistant's configuration storage and survive all integration updates.

### MSP Rate Limits & Automatic HTTP 429 Backoff

Firewalla MSP enforces per-token API rate limits (typically ~100 requests per 5-minute burst and ~3,000 requests per 24-hour window). Each poll cycle fetches `devices` and `boxes` (2 calls), plus 1 additional call for each enabled optional endpoint (`alarms`, `rules`, `flows`):
- **3 endpoints @ 60s:** `4,320 req/day` (exceeds daily quota)
- **3 endpoints @ 120s:** `2,160 req/day` (within daily quota)
- **3 endpoints @ 300s (default):** `864 req/day`

Starting with **v1.0.9**, the integration automatically respects Firewalla MSP rate-limit headers:
- Parses `Retry-After`, `X-RateLimit-Reset`, and `X-RateLimit-Remaining` (using the MSP `Date` header to avoid clock-skew issues, with exponential backoff fallback if headers are absent).
- Immediately halts remaining calls in the active cycle and enforces a shared in-memory pre-flight gate so neither coordinator polls, manual refreshes, nor Home Assistant `ConfigEntryNotReady` setup retries send network traffic to Firewalla during an active cooldown.
- Dynamically defers the `DataUpdateCoordinator` schedule until the reset timestamp while preserving last-known entity states, then automatically restores your configured `scan_interval` once the quota resets.
- Proactively arms the cooldown if a `200 OK` response reports `X-RateLimit-Remaining: 0`, and exposes live rate-limit telemetry under **Settings > Devices & Services > Firewalla > Download diagnostics**.

### Troubleshooting API Connectivity

1. **Verify Your Subdomain & Token:**
   - Ensure your subdomain is only the prefix before `.firewalla.net` (not the full URL).
   - Ensure your Personal Access Token has not expired in **Firewalla MSP > Account Settings**.
2. **Check API Documentation:**
   - [Firewalla MSP API Docs](https://docs.firewalla.net)
3. **Enable Debug Logging:**
   Add the following to your `configuration.yaml` to get detailed logs:
   ```yaml
   logger:
     default: info
     logs:
       custom_components.firewalla: debug
   ```

---

## Acknowledgments

This integration was partially developed and refined with the assistance of **Google Antigravity** (AI coding assistant by Google DeepMind).

