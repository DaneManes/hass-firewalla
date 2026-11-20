"""Device tracker platform for Firewalla."""
import logging
from datetime import datetime, timezone

from homeassistant.components.device_tracker import SourceType, ScannerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers import device_registry as dr

from .const import (
    DOMAIN,
    ATTR_LAST_SEEN,
    ATTR_IP_ADDRESS,
    ATTR_IP_RESERVED,
    ATTR_DHCP,
    ATTR_GROUP_ID,
    ATTR_GROUP_NAME,
    ATTR_NETWORK_ID,
    ATTR_MAC_ADDRESS,
    CONF_TRACK_DEVICES,
    CONF_CONSIDER_HOME,
    DEFAULT_CONSIDER_HOME,
)

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    """Set up Firewalla device trackers."""
    # Modern runtime_data access
    coordinator = entry.runtime_data.coordinator
    
    if not coordinator or "devices" not in coordinator.data:
        return

    opts = entry.options
    track_devices = opts.get(CONF_TRACK_DEVICES, entry.data.get(CONF_TRACK_DEVICES, False))
    if not track_devices:
        _LOGGER.debug("Device tracking is disabled in options; skipping device tracker entities")
        return

    entities = [
        FirewallaDeviceTracker(coordinator, device)
        for device in coordinator.data["devices"]
        if isinstance(device, dict) and "id" in device
    ]
    
    async_add_entities(entities)

class FirewallaDeviceTracker(CoordinatorEntity, ScannerEntity):
    """Firewalla Device Tracker entity."""

    _attr_has_entity_name = False

    def __init__(self, coordinator, device):
        """Initialize the tracker."""
        super().__init__(coordinator)
        self.device_id = device["id"]
        
        # --- FIX: HARD-CODE THE MAC AT BIRTH ---
        # Get the MAC immediately from the 'device' dict passed in during setup.
        # Only set self._mac if the device actually has a MAC address (e.g. skip wg_peer:*).
        raw_mac = device.get("mac")
        self._mac = (raw_mac[4:] if raw_mac.startswith("mac:") else raw_mac) if raw_mac else None
        # ----------------------------------------

        device_name = device.get("name") or f"Firewalla Device {self.device_id}"
        self._attr_name = device_name
        
        connections = set()
        if self._mac:
            connections.add((dr.CONNECTION_NETWORK_MAC, dr.format_mac(self._mac)))

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self.device_id)},
            connections=connections,
            name=device_name,
            manufacturer="Firewalla",
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info so ScannerEntity does not return None and overwrite device registry names."""
        return self._attr_device_info

    @property
    def hostname(self) -> str | None:
        """Return the Firewalla friendly name so ScannerEntity never falls back to MAC address."""
        return self._get_device_data().get("name") or self._attr_name

    @property
    def entity_registry_enabled_default(self) -> bool:
        """Force trackers to be enabled by default on fresh install."""
        return True
    
    @property
    def unique_id(self) -> str:
        """Return a unique ID for the tracker."""
        return f"{DOMAIN}_tracker_{self.device_id}"

    @property
    def source_type(self) -> SourceType:
        """Identify as a router-based tracker."""
        return SourceType.ROUTER

    @property
    def is_connected(self) -> bool:
        """Return true if Firewalla reports the device online."""
        device = self._get_device_data()
        online = device.get("online", False)
        
        if not online:
            last_seen_raw = device.get("lastSeen")
            if last_seen_raw:
                try:
                    last_seen = float(last_seen_raw)
                    now = datetime.now(timezone.utc).timestamp()
                    opts = self.coordinator.config_entry.options
                    consider_home = opts.get(CONF_CONSIDER_HOME, self.coordinator.config_entry.data.get(CONF_CONSIDER_HOME, DEFAULT_CONSIDER_HOME))
                    if now - last_seen < consider_home:
                        online = True
                except (ValueError, TypeError):
                    pass
                    
        return online

    @property
    def ip_address(self) -> str:
        """Return the current IP."""
        return self._get_device_data().get("ip")

    @property
    def mac_address(self) -> str | None:
        """Return the pre-stored MAC address."""
        return self._mac

    @property
    def extra_state_attributes(self) -> dict:
        """Return device specific state attributes."""
        device = self._get_device_data()
        
        # Safe conversion of lastSeen to avoid UnboundLocalError
        lastseen_attr = None
        last_active = device.get("lastSeen")
        if last_active:
            try:
                lastseen_attr = datetime.fromtimestamp(float(last_active), tz=timezone.utc)
            except (ValueError, TypeError):
                lastseen_attr = None

        # Extract group details safely
        group = device.get("group")
        group_id = None
        group_name = None
        if isinstance(group, dict):
            group_id = group.get("id")
            group_name = group.get("name")
        elif isinstance(group, str):
            group_id = group
            group_name = group

        if not group_id and device.get("groupId"):
            group_id = device.get("groupId")

        msp_group = group_name or ("Ungrouped" if not group_id else f"Group {group_id}")

        network = device.get("network")
        network_name = network.get("name", "No name") if isinstance(network, dict) else (network or "No name")

        ip_reserved = bool(device.get("ipReserved", False))
        dhcp_attr = "Reserved" if ip_reserved else "DHCP"

        return {
            ATTR_LAST_SEEN: lastseen_attr,
            ATTR_IP_ADDRESS: device.get("ip"),
            ATTR_IP_RESERVED: ip_reserved,
            ATTR_DHCP: dhcp_attr,
            ATTR_GROUP_ID: group_id,
            ATTR_GROUP_NAME: msp_group,
            ATTR_NETWORK_ID: network_name,
            ATTR_MAC_ADDRESS: self._mac or device.get("mac"),
        }

    def _get_device_data(self) -> dict:
        """Helper to find this device in the latest coordinator data."""
        devices = self.coordinator.data.get("devices", [])
        return next((d for d in devices if d.get("id") == self.device_id), {})

    @callback
    def _handle_coordinator_update(self) -> None:
        """Signal HA to refresh the tracker state."""
        device = self._get_device_data()
        if device.get("name"):
            self._attr_name = device["name"]
        self.async_write_ha_state()
