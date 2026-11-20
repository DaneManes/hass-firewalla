"""The Firewalla integration."""
from datetime import timedelta
from functools import partial
import logging
import json
from pathlib import Path
import shutil

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import FirewallaApiClient
from .const import (
    CONF_API_TOKEN,
    CONF_SUBDOMAIN,
    COORDINATOR,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SUBDOMAIN,
    DOMAIN,
    PLATFORMS,
    CONF_ENABLE_FLOWS, 
    CONF_ENABLE_RULES, 
    CONF_ENABLE_ALARMS, 
    CONF_TRACK_DEVICES,
    CONF_ALARM_COUNT, 
    DEFAULT_ALARM_COUNT,
    CONF_TOTAL_FLOW_COUNT, 
    DEFAULT_TOTAL_FLOW_COUNT,
    CONF_BOX_ICON,
    DEFAULT_BOX_ICON,
)

_LOGGER = logging.getLogger(__name__)


def _apply_box_icon(box_icon: str) -> None:
    """Copy the selected Firewalla box model icon to brand/icon.png."""
    brand_dir = Path(__file__).parent / "brand"
    source_icon = brand_dir / f"icon-{box_icon}.png"
    target_icon = brand_dir / "icon.png"
    if not source_icon.is_file():
        _LOGGER.warning("Selected Firewalla box icon not found: %s", source_icon)
        return
    try:
        if not target_icon.is_file() or source_icon.read_bytes() != target_icon.read_bytes():
            shutil.copyfile(source_icon, target_icon)
            _LOGGER.info("Updated Firewalla integration brand icon to '%s'", box_icon)
    except OSError as err:
        _LOGGER.warning("Could not update Firewalla brand icon to '%s': %s", box_icon, err)


# Define a dataclass for cleaner data access (Optional but recommended)
class FirewallaData:
    """Class to hold Firewalla runtime data."""
    def __init__(self, client, coordinator, subdomain):
        self.client = client
        self.coordinator = coordinator
        self.subdomain = subdomain

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Firewalla from a config entry."""
    box_icon = entry.options.get(
        CONF_BOX_ICON,
        entry.data.get(CONF_BOX_ICON, DEFAULT_BOX_ICON),
    )
    await hass.async_add_executor_job(_apply_box_icon, box_icon)

    session = async_get_clientsession(hass)
    
    subdomain = entry.data.get(CONF_SUBDOMAIN, DEFAULT_SUBDOMAIN)
    
    client = FirewallaApiClient(
        session=session,
        api_token=entry.data.get(CONF_API_TOKEN),
        subdomain=subdomain,
    )
    
    if not await client.authenticate():
        raise ConfigEntryNotReady("Failed to authenticate with Firewalla API")
    
    # Use Options if set, otherwise fallback to Data
    scan_interval = entry.options.get(
        CONF_SCAN_INTERVAL, 
        entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    )

    async def async_update_data():
        """Fetch data from API based on user preferences."""
        opts = entry.options
        # Helper to check if a feature is enabled in options or data
        def is_enabled(key): return opts.get(key, entry.data.get(key, False))

        try:
            # Core data is always fetched
            devices = await client.get_devices()
            
            # --- DEBUGGING DUMP LOGIC ---
            try:
                # Find 3000AX-DANE
                dane_device = next((d for d in devices if isinstance(d, dict) and d.get("name") == "3000AX-DANE"), None)
                if dane_device:
                    from datetime import datetime
                    now_str = datetime.now().isoformat()
                    dane_online = dane_device.get("online")
                    dane_last_seen = dane_device.get("lastSeen")
                    dane_ip = dane_device.get("ip")
                    
                    # Log details to a persistent file in the HA config directory
                    log_path = hass.config.path("firewalla_presence_debug.log")
                    
                    def write_log_file():
                        with open(log_path, "a", encoding="utf-8") as lf:
                            lf.write(
                                f"[{now_str}] 3000AX-DANE check: online={dane_online}, "
                                f"lastSeen={dane_last_seen}, ip={dane_ip}, raw={json.dumps(dane_device)}\n"
                            )
                    await hass.async_add_executor_job(write_log_file)
                    
                    # If the state changed, dump the full payload
                    last_dane_online = getattr(async_update_data, "last_dane_online", None)
                    if last_dane_online is not None and dane_online != last_dane_online:
                        dump_path = hass.config.path(f"firewalla_devices_dump_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
                        def write_dump_file():
                            with open(dump_path, "w", encoding="utf-8") as df:
                                json.dump(devices, df, indent=2)
                        await hass.async_add_executor_job(write_dump_file)
                        _LOGGER.info("Dumped raw Firewalla API devices payload to %s due to state change", dump_path)
                    
                    async_update_data.last_dane_online = dane_online
            except Exception as debug_err:
                _LOGGER.error("Error in Firewalla presence debugging logic: %s", debug_err)
            # -----------------------------

            boxes = await client.get_boxes()
            
            # Conditional fetching with error protection per-call
            results = {"rules": [], "alarms": [], "flows": []}
            
            # set return limits
            total_flow_limit = opts.get(CONF_TOTAL_FLOW_COUNT, entry.data.get(CONF_TOTAL_FLOW_COUNT, DEFAULT_TOTAL_FLOW_COUNT))
            alarm_limit = opts.get(CONF_ALARM_COUNT, entry.data.get(CONF_ALARM_COUNT, DEFAULT_ALARM_COUNT))
            
            # Map calls to their config keys
            calls = [
                ("rules", is_enabled(CONF_ENABLE_RULES), client.get_rules),
                ("alarms", is_enabled(CONF_ENABLE_ALARMS), partial(client.get_alarms, limit=alarm_limit)),
                ("flows", is_enabled(CONF_ENABLE_FLOWS), partial(client.get_flows, limit=total_flow_limit)),
            ]

            for key, enabled, func in calls:
                if enabled:
                    try:
                        results[key] = await func()
                    except Exception as e:
                        _LOGGER.warning("Could not fetch %s: %s", key, e)

            # Merge with previous data if current fetch failed for specific lists
            last = getattr(async_update_data, "last_data", {}) or {}
            
            data = {
                "boxes": boxes or last.get("boxes", []),
                "devices": devices or last.get("devices", []),
                "rules": results["rules"] or last.get("rules", []),
                "alarms": results["alarms"] or last.get("alarms", []),
                "flows": results["flows"] or last.get("flows", []),
            }
            
            async_update_data.last_data = data
            return data

        except Exception as err:
            if getattr(async_update_data, "last_data", None):
                _LOGGER.error("API Error, using cached data: %s", err)
                return async_update_data.last_data
            raise UpdateFailed(f"Error communicating with API: {err}")

    async_update_data.last_data = None
    
    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=f"{DOMAIN}_{entry.entry_id}",
        update_method=async_update_data,
        update_interval=timedelta(seconds=scan_interval),
    )

    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = FirewallaData(client, coordinator, subdomain)
    
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    
    @callback
    def async_cleanup_orphaned_devices():
        """Remove devices and entities from registry that are no longer in coordinator data."""
        if not coordinator.data or "devices" not in coordinator.data:
            return

        # Get active device IDs and friendly names from current coordinator data
        active_device_ids = {
            device["id"]
            for device in coordinator.data.get("devices", [])
            if isinstance(device, dict) and "id" in device
        }
        device_name_map = {
            device["id"]: device.get("name")
            for device in coordinator.data.get("devices", [])
            if isinstance(device, dict) and "id" in device and device.get("name")
        }

        dev_reg = dr.async_get(hass)
        ent_reg = er.async_get(hass)

        # 1. First, scan and prune orphaned entities from the entity registry.
        # This handles entities that might not be associated with a device (device_id is None).
        registered_entities = er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        for entity_entry in registered_entities:
            unique_id = entity_entry.unique_id
            
            # Skip global/summary sensors and box-level sensors
            if unique_id in (f"{DOMAIN}_recent_alarms_summary", f"{DOMAIN}_rules_summary"):
                continue
            if unique_id.startswith(f"{DOMAIN}_box_online_") or unique_id.startswith(f"{DOMAIN}_box_external_ip_"):
                continue

            # Extract the device ID suffix
            device_id = None
            for prefix in (
                f"{DOMAIN}_tracker_",
                f"{DOMAIN}_total_download_",
                f"{DOMAIN}_total_upload_",
                f"{DOMAIN}_recent_flows_",
                f"{DOMAIN}_online_",
                f"{DOMAIN}_ip_address_",
                f"{DOMAIN}_group_",
                f"{DOMAIN}_ip_reserved_",
                f"{DOMAIN}_external_ip_",
            ):
                if unique_id.startswith(prefix):
                    device_id = unique_id[len(prefix):]
                    break

            if device_id and device_id not in active_device_ids:
                _LOGGER.info(
                    "Removing orphaned Firewalla entity: %s (Device ID: %s)",
                    entity_entry.entity_id,
                    device_id,
                )
                ent_reg.async_remove(entity_entry.entity_id)

        # 2. Next, scan and prune orphaned devices from the device registry.
        registered_devices = dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
        for device_entry in registered_devices:
            for identifier in device_entry.identifiers:
                if identifier[0] == DOMAIN:
                    firewalla_device_id = identifier[1]
                    # Skip Box/Hub devices
                    if firewalla_device_id.startswith("box_") or firewalla_device_id == "firewalla_hub":
                        continue

                    if firewalla_device_id not in active_device_ids:
                        _LOGGER.info(
                            "Cleaning up orphaned Firewalla device: %s (%s)",
                            device_entry.name,
                            firewalla_device_id,
                        )
                        dev_reg.async_remove_device(device_entry.id)

        # 3. Clean up legacy duplicate device entries that are now merged via connections,
        # and restore Firewalla friendly names for Firewalla-only devices whose names were
        # previously overwritten with MAC addresses by ScannerEntity.
        all_devices = [
            d if not isinstance(d, str) else dev_reg.async_get(d)
            for d in dev_reg.devices
        ]
        mac_to_device = {}
        for d in all_devices:
            if d is None:
                continue
            for conn in d.connections:
                if conn[0] == dr.CONNECTION_NETWORK_MAC:
                    mac = conn[1]
                    if mac not in mac_to_device:
                        mac_to_device[mac] = d
                    else:
                        # Prefer mapping to the device that has identifiers from other integrations (non-Firewalla)
                        existing_d = mac_to_device[mac]
                        existing_is_firewalla_only = all(ident[0] == DOMAIN for ident in existing_d.identifiers)
                        current_is_firewalla_only = all(ident[0] == DOMAIN for ident in d.identifiers)
                        if existing_is_firewalla_only and not current_is_firewalla_only:
                            mac_to_device[mac] = d

        for device_entry in list(registered_devices):
            for identifier in device_entry.identifiers:
                if identifier[0] == DOMAIN:
                    firewalla_device_id = identifier[1]
                    if firewalla_device_id.startswith("box_") or firewalla_device_id == "firewalla_hub":
                        continue

                    # If this device registry entry only belongs to Firewalla, check if we should merge it
                    is_firewalla_only = all(ident[0] == DOMAIN for ident in device_entry.identifiers)
                    if is_firewalla_only:
                        formatted_mac = dr.format_mac(firewalla_device_id)
                        if formatted_mac in mac_to_device:
                            target_device = mac_to_device[formatted_mac]
                            if target_device.id != device_entry.id:
                                _LOGGER.info(
                                    "Removing duplicate Firewalla device entry %s (%s) in favor of merged device %s",
                                    device_entry.name,
                                    device_entry.id,
                                    target_device.name,
                                )
                                dev_reg.async_remove_device(device_entry.id)
                                continue

                        # Sync the friendly name from Firewalla MSP if it differs (e.g. stuck on MAC address)
                        friendly_name = device_name_map.get(firewalla_device_id)
                        if friendly_name and device_entry.name != friendly_name:
                            _LOGGER.info(
                                "Restoring Firewalla friendly name for device %s: '%s' -> '%s'",
                                firewalla_device_id,
                                device_entry.name,
                                friendly_name,
                            )
                            dev_reg.async_update_device(device_entry.id, name=friendly_name)

    # Clean up once on startup
    async_cleanup_orphaned_devices()

    # Clean up on future coordinator updates
    entry.async_on_unload(coordinator.async_add_listener(async_cleanup_orphaned_devices))

    entry.async_on_unload(entry.add_update_listener(async_update_options))
    
    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Update options."""
    # This triggers a reload of the integration, which calls async_setup_entry again
    await hass.config_entries.async_reload(entry.entry_id)
