"""Binary sensor platform for Firewalla integration."""
import logging
from datetime import datetime, timezone
from typing import Any, Dict

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorDeviceClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers import device_registry as dr

from .const import (
    DOMAIN,
    ATTR_IP_ADDRESS,
    ATTR_EXTERNAL_IP,
    ATTR_IP_RESERVED,
    ATTR_DHCP,
    ATTR_MAC_ADDRESS,
    ATTR_NETWORK_ID,
    ATTR_GROUP_ID,
    ATTR_GROUP_NAME,
    ATTR_LAST_SEEN,
    CONF_TRACK_DEVICES,
    CONF_CONSIDER_HOME,
    DEFAULT_CONSIDER_HOME,
    CONF_USER_GROUP_ALIASES,
    get_device_group_info,
)

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Set up Firewalla binary sensors based on runtime data."""
    coordinator = entry.runtime_data.coordinator
    
    if not coordinator or not coordinator.data:
        return
    
    entities = []
    
    # 1. Device Connectivity Sensors (Only if Device Tracking is Enabled)
    opts = entry.options
    track_devices = opts.get(CONF_TRACK_DEVICES, entry.data.get(CONF_TRACK_DEVICES, False))
    
    if track_devices and "devices" in coordinator.data:
        for device in coordinator.data["devices"]:
            if isinstance(device, dict) and "id" in device:
                entities.append(FirewallaOnlineSensor(coordinator, device))
                entities.append(FirewallaIPReservedSensor(coordinator, device))
    
    # 2. Box Status Sensors (Always Enabled)
    if "boxes" in coordinator.data:
        for box in coordinator.data["boxes"]:
            if isinstance(box, dict) and "id" in box:
                entities.append(FirewallaBoxOnlineSensor(coordinator, box))
   
    async_add_entities(entities)


class FirewallaBaseBinarySensor(CoordinatorEntity, BinarySensorEntity):
    """Common base for all Firewalla binary sensors."""
    
    @property
    def entity_registry_enabled_default(self) -> bool:
        """Force entities to be enabled by default."""
        return True


class FirewallaOnlineSensor(FirewallaBaseBinarySensor):
    """Binary sensor for Firewalla device online status."""

    def __init__(self, coordinator, device):
        super().__init__(coordinator)
        self.device_id = device["id"]
        self._attr_name = f"{device.get('name', 'Unknown')} Online"
        self._attr_unique_id = f"{DOMAIN}_online_{self.device_id}"
        self._attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
          
        
        # Group with the specific device
        connections = set()
        mac = device.get("mac")
        if mac:
            clean_mac = mac[4:] if mac.startswith("mac:") else mac
            connections.add((dr.CONNECTION_NETWORK_MAC, dr.format_mac(clean_mac)))

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self.device_id)},
            connections=connections,
            name=device.get("name", f"Firewalla Device {self.device_id}"),
            manufacturer="Firewalla",
        )
        self._update_attributes(device)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Update state from coordinator data."""
        device = next((d for d in self.coordinator.data.get("devices", []) 
                      if d.get("id") == self.device_id), None)
        if device:
            self._update_attributes(device)
            self.async_write_ha_state()

    def _update_attributes(self, device):
        if device.get("name"):
            self._attr_name = f"{device['name']} Online"
        online = device.get("online", False)
        
        # If Firewalla says it's offline, check if it was seen recently (consider_home)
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
                    
        self._attr_is_on = online
        
        aliases = self.coordinator.config_entry.options.get(CONF_USER_GROUP_ALIASES, {})
        group_id, msp_group = get_device_group_info(device, aliases)
        
        # Pulling the network name logic safely
        network = device.get("network")
        network_name = network.get("name", "No name") if isinstance(network, dict) else (network or "No name")

        # Get DHCP reservation status
        ip_reserved = bool(device.get("ipReserved", False))
        dhcp_attr = "Reserved" if ip_reserved else "DHCP"
        
        # Return a timezone-aware UTC datetime
        lastseen_attr = None
        last_active = device.get("lastSeen")
        if last_active:
            try:
                lastseen_attr = datetime.fromtimestamp(float(last_active), tz=timezone.utc)
            except (ValueError, TypeError):
                lastseen_attr = None
      
        boxes = self.coordinator.data.get("boxes", [])
        box = boxes[0] if boxes and isinstance(boxes, list) and isinstance(boxes[0], dict) else {}
        external_ip = box.get("publicIP") or box.get("public_ip")

        self._attr_extra_state_attributes = {
            ATTR_IP_ADDRESS: device.get("ip"),
            ATTR_EXTERNAL_IP: external_ip,
            ATTR_IP_RESERVED: ip_reserved,
            ATTR_DHCP: dhcp_attr,
            ATTR_MAC_ADDRESS: device.get("mac"),
            ATTR_NETWORK_ID: network_name,
            ATTR_GROUP_ID: group_id,
            ATTR_GROUP_NAME: msp_group,
            ATTR_LAST_SEEN: lastseen_attr,
        }


class FirewallaBoxOnlineSensor(FirewallaBaseBinarySensor):
    """Binary sensor for Firewalla box online status."""

    def __init__(self, coordinator, box):
        super().__init__(coordinator)
        self.box_id = box["id"]
        box_name = box.get('name', 'Box').title()
        self._attr_name = f"{box_name} Online"
        
        self._attr_unique_id = f"{DOMAIN}_box_online_{self.box_id}"
        self._attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
        
        subdomain = getattr(coordinator, 'subdomain', 'my')
        
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"box_{self.box_id}")},
            name=f"Firewalla {box.get('model', 'Box')}", # Branding lives here
            manufacturer="Firewalla",
            model=box.get("model", "Firewalla Box"),
            configuration_url=f"https://{subdomain}.firewalla.net",
        )
        self._update_attributes(box)

    @callback
    def _handle_coordinator_update(self) -> None:
        box = next((b for b in self.coordinator.data.get("boxes", []) 
                   if b.get("id") == self.box_id), None)
        if box:
            self._update_attributes(box)
            self.async_write_ha_state()

    def _update_attributes(self, box):
        self._attr_is_on = box.get("online", False)
        self._attr_extra_state_attributes = {
            "version": box.get("version"),
            "public_ip": box.get("publicIP") or box.get("public_ip"),
        }


class FirewallaIPReservedSensor(FirewallaBaseBinarySensor):
    """Binary sensor for Firewalla device IP reservation status."""

    def __init__(self, coordinator, device):
        super().__init__(coordinator)
        self.device_id = device["id"]
        device_name = device.get("name") or f"Firewalla Device {self.device_id}"
        self._attr_name = f"{device_name} Reserved IP"
        self._attr_unique_id = f"{DOMAIN}_ip_reserved_{self.device_id}"

        connections = set()
        mac = device.get("mac")
        if mac:
            clean_mac = mac[4:] if mac.startswith("mac:") else mac
            connections.add((dr.CONNECTION_NETWORK_MAC, dr.format_mac(clean_mac)))

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self.device_id)},
            connections=connections,
            name=device_name,
            manufacturer="Firewalla",
        )
        self._update_attributes(device)

    def _get_device_data(self) -> dict:
        """Helper to find this device in the latest coordinator data."""
        devices = self.coordinator.data.get("devices", [])
        return next((d for d in devices if d.get("id") == self.device_id), {})

    @callback
    def _handle_coordinator_update(self) -> None:
        """Update state from coordinator data."""
        device = self._get_device_data()
        if device:
            self._update_attributes(device)
            self.async_write_ha_state()

    def _update_attributes(self, device):
        if device.get("name"):
            self._attr_name = f"{device['name']} Reserved IP"

        ip_reserved = bool(device.get("ipReserved", False))
        self._attr_is_on = ip_reserved
        self._attr_icon = "mdi:pin" if ip_reserved else "mdi:pin-off-outline"

        self._attr_extra_state_attributes = {
            ATTR_IP_ADDRESS: device.get("ip"),
            ATTR_IP_RESERVED: ip_reserved,
            ATTR_DHCP: "Reserved" if ip_reserved else "DHCP",
        }
