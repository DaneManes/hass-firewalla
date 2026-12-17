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

from .api import FirewallaApiClient, FirewallaRateLimitError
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
    CONF_ENABLE_DEBUG_LOGGING,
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
    
    try:
        if not await client.authenticate():
            raise ConfigEntryNotReady("Failed to authenticate with Firewalla API")
    except FirewallaRateLimitError as err:
        raise ConfigEntryNotReady(str(err)) from err

    # Use Options if set, otherwise fallback to Data
    scan_interval = entry.options.get(
        CONF_SCAN_INTERVAL,
        entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
    )
    base_interval = timedelta(seconds=scan_interval)
    coordinator: DataUpdateCoordinator | None = None

    async def async_update_data():
        """Fetch data from API based on user preferences with 429 Retry-After backoff."""
        opts = entry.options
        # Helper to check if a feature is enabled in options or data
        def is_enabled(key):
            return opts.get(key, entry.data.get(key, False))

        devices = []
        boxes = []
        results = {"rules": [], "alarms": [], "flows": []}

        try:
            # Core data is always fetched
            devices = await client.get_devices()

            # --- DEBUGGING DUMP LOGIC ---
            if is_enabled(CONF_ENABLE_DEBUG_LOGGING):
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
                    except FirewallaRateLimitError:
                        raise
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

            if coordinator is not None:
                if client.is_rate_limited:
                    backoff_seconds = max(scan_interval, client.rate_limit_remaining_seconds)
                    backoff_interval = timedelta(seconds=backoff_seconds)
                    if coordinator.update_interval != backoff_interval:
                        coordinator.update_interval = backoff_interval
                        _LOGGER.warning(
                            "Firewalla MSP quota exhausted; deferring next poll for %ss",
                            backoff_seconds,
                        )
                elif coordinator.update_interval != base_interval:
                    coordinator.update_interval = base_interval
                    _LOGGER.info(
                        "Firewalla MSP rate-limit backoff cleared; restored %ss polling interval",
                        scan_interval,
                    )

            return data

        except FirewallaRateLimitError as err:
            backoff_seconds = max(scan_interval, err.retry_after)
            backoff_interval = timedelta(seconds=backoff_seconds)
            if coordinator is not None and coordinator.update_interval != backoff_interval:
                coordinator.update_interval = backoff_interval
                _LOGGER.warning(
                    "Deferring Firewalla coordinator polling for %ss until %s due to HTTP 429 rate limit",
                    backoff_seconds,
                    err.reset_iso,
                )

            last = getattr(async_update_data, "last_data", None)
            if last is not None or devices or boxes:
                base_last = last or {}
                merged = {
                    "boxes": boxes or base_last.get("boxes", []),
                    "devices": devices or base_last.get("devices", []),
                    "rules": results["rules"] or base_last.get("rules", []),
                    "alarms": results["alarms"] or base_last.get("alarms", []),
                    "flows": results["flows"] or base_last.get("flows", []),
                }
                async_update_data.last_data = merged
                return merged

            raise UpdateFailed(str(err)) from err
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
        update_interval=base_interval,
    )

    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = FirewallaData(client, coordinator, subdomain)
    
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    
    @callback
    def async_sync_firewalla_devices():
        """Ensure Firewalla devices use Firewalla MSP as the single source of truth."""
        if not coordinator.data or "devices" not in coordinator.data:
            return

        device_name_map = {
            device["id"]: device.get("name")
            for device in coordinator.data.get("devices", [])
            if isinstance(device, dict) and "id" in device and device.get("name")
        }

        dev_reg = dr.async_get(hass)
        registered_devices = dr.async_entries_for_config_entry(dev_reg, entry.entry_id)

        for device_entry in list(registered_devices):
            for identifier in device_entry.identifiers:
                if identifier[0] == DOMAIN:
                    firewalla_device_id = identifier[1]
                    if firewalla_device_id.startswith("box_") or firewalla_device_id == "firewalla_hub":
                        continue

                    is_firewalla_only = all(ident[0] == DOMAIN for ident in device_entry.identifiers)
                    if is_firewalla_only:
                        # Remove legacy MAC connections so other integrations cannot hijack/merge Firewalla devices
                        if device_entry.connections:
                            try:
                                dev_reg.async_update_device(device_entry.id, new_connections=set())
                            except Exception as err:
                                _LOGGER.debug("Could not clear connections on %s: %s", device_entry.id, err)

                        # Sync the friendly name from Firewalla MSP if it differs
                        friendly_name = device_name_map.get(firewalla_device_id)
                        if friendly_name and device_entry.name != friendly_name:
                            _LOGGER.info(
                                "Syncing Firewalla friendly name for device %s: '%s' -> '%s'",
                                firewalla_device_id,
                                device_entry.name,
                                friendly_name,
                            )
                            dev_reg.async_update_device(device_entry.id, name=friendly_name)

    # Sync once on startup
    async_sync_firewalla_devices()

    # Sync on future coordinator updates
    entry.async_on_unload(coordinator.async_add_listener(async_sync_firewalla_devices))

    entry.async_on_unload(entry.add_update_listener(async_update_options))
    
    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Update options."""
    # This triggers a reload of the integration, which calls async_setup_entry again
    await hass.config_entries.async_reload(entry.entry_id)
