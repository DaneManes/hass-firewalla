# hass-firewalla: Project History & Roadmap

## 1. Version Evolution & Branch Archival
The project historically evolved through nested version subfolders, which have been cleanly migrated to dedicated Git branches and release tags:
- **v1.0.2 - v1.0.4 (`archive/1.0.2` - `archive/1.0.4`):** Initial REST endpoint polling, basic throughput sensors, early manifest definitions.
- **v1.0.5 (`archive/1.0.5`):** Restructured data coordinator, brand asset overhaul, improved rule toggle switches.
- **v1.0.6 (`archive/1.0.6`):** Added dual-WAN status sensors and fine-grained rule entity switches.
- **v1.0.7 (`main`, tag `v1.0.7`):** Current stable release. Asynchronous session pooling, improved error handling on gateway reboots.

## 2. Deferred Roadmap Items
- **Per-Device Bandwidth Sensors:** Expose top 5 consuming client devices as dynamic entity attributes.
- **Targeted Target List Management:** Allow Home Assistant automations to add or remove specific IP/MAC addresses from Firewalla target lists on schedule.
- **HACS Directory Compliance:** Standardize documentation and GitHub release action for HACS default repository inclusion.
