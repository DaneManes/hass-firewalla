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
- **MSP Rate Limiting & Backoff (`v1.0.9+`):** Firewalla MSP enforces per-token quotas (~100 req/5m burst and ~3,000 req/day). Polling 3 endpoints (`devices`, `boxes`, `alarms`) at `60s` consumes `4,320 req/day` and triggers HTTP `429` blocks; keep `scan_interval >= 120s` (default `300s`). `FirewallaApiClient` parses `Retry-After`, `X-RateLimit-Reset`, and `X-RateLimit-Remaining`, enforces a shared in-memory pre-flight cooldown gate across coordinator refreshes and `ConfigEntryNotReady` retries, and dynamically defers `DataUpdateCoordinator.update_interval` until the reset window expires.
- **Dual-WAN Flapping:** When secondary WAN fails over, IP reporting can flap momentarily. Use state debouncing before updating Home Assistant state machines.
- **Version Branching Discipline:** Never create duplicate folders (`hass-firewalla-1.0.x`). All historical iterations (1.0.2 through 1.0.7) are archived in Git branches (`archive/1.0.x`) and tagged accordingly.
