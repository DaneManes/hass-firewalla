# hass-firewalla: Agent Instructions & Architecture Guardrails

## 1. Architectural Decisions
- **Integration Topology:** Home Assistant custom component (`custom_components/firewalla/`) managing Firewalla Gold SE gateway state, alarms, rules, and network telemetry.
- **Entity Model:**
  - **Sensors:** Live throughput (upload/download bytes per second), WAN IP addresses, packet drop counts, active client counts.
  - **Binary Sensors:** Dual-WAN failover state, security alert triggers, new device discovery.
  - **Switches:** Toggle specific network access rules, ad-blocking, family shields, or VPN client profiles.
- **Authentication:** Token-based API communication against the Firewalla Gateway / MSP interface.

## 2. Hardware Endpoints & Network Topology
- **Gateway Target:** Firewalla Gold SE (`192.168.178.1`, hostname `firewalla.lan`).
- **Cloud Management Endpoint:** `https://my.firewalla.com`.
- **Secret Isolation:** API tokens and client secrets must never be committed to Git. All tokens reside in Home Assistant's `.storage` config entries.

## 3. Environment Quirks & Lessons Learned
- **Rate Limiting & Polling Intervals:** Firewalla embedded controllers throttle aggressive polling. Set default coordinator interval to 30s for bandwidth metrics and 60s for alarm lists to avoid HTTP 429 errors.
- **Dual-WAN Flapping:** When secondary WAN fails over, IP reporting can flap momentarily. Use state debouncing before updating Home Assistant state machines.
- **Version Branching Discipline:** Never create duplicate folders (`hass-firewalla-1.0.x`). All historical iterations (1.0.2 through 1.0.7) are archived in Git branches (`archive/1.0.x`) and tagged accordingly.
