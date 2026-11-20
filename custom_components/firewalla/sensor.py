"""Sensor platform for Firewalla integration."""
import logging
from typing import Any, Dict, Optional
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfInformation
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers import entity_registry as EntityRegistry, device_registry as dr

from .const import (
    DOMAIN,
    CONF_ENABLE_FLOWS,
    CONF_ENABLE_TRAFFIC,
    CONF_ENABLE_ALARMS,
    CONF_ENABLE_RULES,
    CONF_TRACK_DEVICES,
    CONF_USER_GROUP_ALIASES,
    ATTR_IP_ADDRESS,
    ATTR_EXTERNAL_IP,
    ATTR_IP_RESERVED,
    ATTR_DHCP,
    ATTR_GROUP_ID,
    ATTR_GROUP_NAME,
    get_device_group_info,
)

_LOGGER = logging.getLogger(__name__)


def _is_box_device(device: dict, boxes: list[dict]) -> bool:
    """Check if this device represents a Firewalla box."""
    if not isinstance(device, dict):
        return False
    dev_name = (device.get("name") or "").strip().lower()
    for b in boxes:
        if not isinstance(b, dict):
            continue
        box_name = (b.get("name") or "").strip().lower()
        if box_name and dev_name == box_name:
            return True
        box_model = (b.get("model") or "").strip().lower()
        if box_model and (box_model in dev_name or dev_name in box_model):
            return True
        if "firewalla" in dev_name:
            return True
    return False


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Set up sensors for Firewalla devices using runtime_data."""
    coordinator = entry.runtime_data.coordinator

    # 1. Retrieve flags (Consistent with options/data priority)
    opts = entry.options
    data_src = entry.data
    enable_flows = opts.get(CONF_ENABLE_FLOWS, data_src.get(CONF_ENABLE_FLOWS, False))
    enable_traffic = opts.get(CONF_ENABLE_TRAFFIC, data_src.get(CONF_ENABLE_TRAFFIC, False))
    enable_alarms = opts.get(CONF_ENABLE_ALARMS, data_src.get(CONF_ENABLE_ALARMS, False))
    enable_rules = opts.get(CONF_ENABLE_RULES, data_src.get(CONF_ENABLE_RULES, False))
    track_devices = opts.get(CONF_TRACK_DEVICES, data_src.get(CONF_TRACK_DEVICES, False))
    
    if not coordinator or not coordinator.data:
        return
    
    entities = []
    # Cache devices list to avoid repeated dict lookups in loops
    devices_list = coordinator.data.get("devices", [])
    
    # 2. Process devices
    for device in devices_list:
        if not isinstance(device, dict) or "id" not in device:
            continue
        
        # Bandwidth Sensors
        if enable_traffic:
            if "totalDownload" in device:
                entities.append(FirewallaTotalDownloadSensor(coordinator, device))
            if "totalUpload" in device:
                entities.append(FirewallaTotalUploadSensor(coordinator, device))

        # Device Tracking Sensors
        if track_devices:
            entities.append(FirewallaIPAddressSensor(coordinator, device))
            entities.append(FirewallaGroupSensor(coordinator, device))
            if _is_box_device(device, coordinator.data.get("boxes", [])):
                entities.append(FirewallaDeviceExternalIPSensor(coordinator, device))

    # --- Section 3: Flows ---
    if enable_flows and "flows" in coordinator.data:
        from .const import CONF_FLOW_COUNT, DEFAULT_FLOW_COUNT
        # Use a unique variable name for flows
        user_flow_limit = opts.get(CONF_FLOW_COUNT, data_src.get(CONF_FLOW_COUNT, DEFAULT_FLOW_COUNT))
        
        flow_device_ids = {
            f.get("device", {}).get("id") or f.get("source", {}).get("id") 
            for f in coordinator.data["flows"]
            if isinstance(f, dict)
        }
    
        for dev_id in flow_device_ids:
            if not dev_id: continue
            device = next((d for d in devices_list if d.get("id") == dev_id), None)
            # FIX: Pass the limit here
            entities.append(FirewallaDeviceFlowsSensor(coordinator, dev_id, user_flow_limit, device))

    # --- Section 4: Alarms ---
    if enable_alarms and "alarms" in coordinator.data:
        from .const import CONF_ALARM_COUNT, DEFAULT_ALARM_COUNT
        user_alarm_limit = opts.get(CONF_ALARM_COUNT, data_src.get(CONF_ALARM_COUNT, DEFAULT_ALARM_COUNT))
        entities.append(FirewallaRecentAlarmsSensor(coordinator, user_alarm_limit))
    
    # 5. Process Rules (Summary Sensor)
    if enable_rules and "rules" in coordinator.data:
        entities.append(FirewallaRulesSummarySensor(coordinator))

    # 6. Process Box Sensors (External IP, etc. - Always Enabled)
    if "boxes" in coordinator.data:
        for box in coordinator.data["boxes"]:
            if isinstance(box, dict) and "id" in box:
                entities.append(FirewallaBoxExternalIPSensor(coordinator, box))

    # 7. Finally add entities to the database
    if entities:
        async_add_entities(entities)
        
    # 7. Cleanup orphaned entities
    ent_reg = EntityRegistry.async_get(hass)
    
    # Get all entities currently registered under this config entry
    registered_entities = EntityRegistry.async_entries_for_config_entry(ent_reg, entry.entry_id)
    
    for entity_entry in registered_entities:
        # Check unique_id to identify which feature the entity belongs to
        unique_id = entity_entry.unique_id
        
        # Cleanup Flows
        if "recent_flows" in unique_id and not enable_flows:
            ent_reg.async_remove(entity_entry.entity_id)
            _LOGGER.info("Removed orphaned flow entity: %s", entity_entry.entity_id)
            
        # Cleanup Alarms
        elif "recent_alarms" in unique_id and not enable_alarms:
            ent_reg.async_remove(entity_entry.entity_id)
            _LOGGER.info("Removed orphaned alarm entity: %s", entity_entry.entity_id)

        # Cleanup Rules
        elif "rules_summary" in unique_id and not enable_rules:
            ent_reg.async_remove(entity_entry.entity_id)
            _LOGGER.info("Removed orphaned rules entity: %s", entity_entry.entity_id)
            
        # Cleanup Upload Traffic
        elif "total_upload" in unique_id and not enable_traffic:
            ent_reg.async_remove(entity_entry.entity_id)
            _LOGGER.info("Removed orphaned rules entity: %s", entity_entry.entity_id)

        # Cleanup Download Traffic
        elif "total_download" in unique_id and not enable_traffic:
            ent_reg.async_remove(entity_entry.entity_id)
            _LOGGER.info("Removed orphaned rules entity: %s", entity_entry.entity_id)

        # Cleanup Device Tracking Sensors (IP address, Group, External IP)
        elif ("ip_address" in unique_id or "_group_" in unique_id or "_external_ip_" in unique_id) and not track_devices:
            if "box_external_ip" in unique_id:
                continue
            ent_reg.async_remove(entity_entry.entity_id)
            _LOGGER.info("Removed orphaned device sensor entity: %s", entity_entry.entity_id)

class FirewallaBaseSensor(CoordinatorEntity, SensorEntity):
    """Base sensor to ensure entities are enabled by default."""
    
    @property
    def entity_registry_enabled_default(self) -> bool:
        """Force sensors to be enabled on discovery."""
        return True

    def __init__(self, coordinator, device, suffix: str):
        super().__init__(coordinator)
        self.device_id = device["id"]
        self._suffix = suffix
        self._attr_name = f"{device.get('name', 'Unknown')} {suffix}"
        self._attr_unique_id = f"{DOMAIN}_{suffix.lower().replace(' ', '_')}_{self.device_id}"
        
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

    def _get_device_data(self) -> dict:
        """Helper to find this device in the latest coordinator data."""
        devices = self.coordinator.data.get("devices", [])
        return next((d for d in devices if d.get("id") == self.device_id), {})

    @callback
    def _handle_coordinator_update(self) -> None:
        """Update name and refresh state."""
        device = self._get_device_data()
        if device.get("name"):
            self._attr_name = f"{device['name']} {self._suffix}"
        super()._handle_coordinator_update()


class FirewallaIPAddressSensor(FirewallaBaseSensor):
    """Sensor for Device IP Address."""
    _attr_icon = "mdi:ip-network"

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "IP Address")

    @property
    def native_value(self) -> str | None:
        """Return the device IP address."""
        device = self._get_device_data()
        return device.get("ip")

    @property
    def extra_state_attributes(self) -> dict:
        """Return IP address state attributes."""
        device = self._get_device_data()
        aliases = self.coordinator.config_entry.options.get(CONF_USER_GROUP_ALIASES, {})
        group_id, group_name = get_device_group_info(device, aliases)

        boxes = self.coordinator.data.get("boxes", [])
        box = boxes[0] if boxes and isinstance(boxes, list) and isinstance(boxes[0], dict) else {}
        external_ip = box.get("publicIP") or box.get("public_ip")

        ip_reserved = bool(device.get("ipReserved", False))
        return {
            ATTR_IP_ADDRESS: device.get("ip"),
            ATTR_EXTERNAL_IP: external_ip,
            ATTR_IP_RESERVED: ip_reserved,
            ATTR_DHCP: "Reserved" if ip_reserved else "DHCP",
            ATTR_GROUP_ID: group_id,
            ATTR_GROUP_NAME: group_name,
        }


class FirewallaDeviceExternalIPSensor(FirewallaBaseSensor):
    """Sensor for external / public IP address on the Firewalla box client device."""

    _attr_icon = "mdi:earth"

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "External IP")

    @property
    def native_value(self) -> str | None:
        """Return the external / public IP address."""
        boxes = self.coordinator.data.get("boxes", [])
        if boxes and isinstance(boxes, list) and isinstance(boxes[0], dict):
            return boxes[0].get("publicIP") or boxes[0].get("public_ip")
        return None

    @property
    def extra_state_attributes(self) -> dict:
        """Return extra state attributes."""
        boxes = self.coordinator.data.get("boxes", [])
        box = boxes[0] if boxes and isinstance(boxes, list) and isinstance(boxes[0], dict) else {}
        return {
            ATTR_EXTERNAL_IP: box.get("publicIP") or box.get("public_ip"),
            "model": box.get("model"),
            "mode": box.get("mode"),
            "version": box.get("version"),
            "location": box.get("location"),
        }


class FirewallaGroupSensor(FirewallaBaseSensor):
    """Sensor for Device Group."""
    _attr_icon = "mdi:account-group"

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "Group")

    @property
    def native_value(self) -> str:
        """Return the device group name."""
        device = self._get_device_data()
        aliases = self.coordinator.config_entry.options.get(CONF_USER_GROUP_ALIASES, {})
        _, group_name = get_device_group_info(device, aliases)
        return group_name

    @property
    def extra_state_attributes(self) -> dict:
        """Return group state attributes."""
        device = self._get_device_data()
        aliases = self.coordinator.config_entry.options.get(CONF_USER_GROUP_ALIASES, {})
        group_id, group_name = get_device_group_info(device, aliases)

        return {
            ATTR_GROUP_ID: group_id,
            ATTR_GROUP_NAME: group_name,
        }
        
class FirewallaTotalDownloadSensor(FirewallaBaseSensor):
    """Sensor for Total Download."""
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfInformation.KILOBYTES

    def __init__(self, coordinator, device):
        """Initialize the download sensor."""
        super().__init__(coordinator, device, "Total Download")

    @property
    def native_value(self):
        """Return the native value of the sensor."""
        devices = self.coordinator.data.get("devices", [])
        device = next((d for d in devices if d.get("id") == self.device_id), None)
        
        if not device:
            return None
            
        # Convert bytes to kilobytes
        download_bytes = device.get("totalDownload", 0)
        return round(download_bytes / 1024, 2)

class FirewallaTotalUploadSensor(FirewallaBaseSensor):
    """Sensor for Total Upload."""
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfInformation.KILOBYTES

    def __init__(self, coordinator, device):
        """Initialize the upload sensor."""
        super().__init__(coordinator, device, "Total Upload")

    @property
    def native_value(self):
        """Return the native value of the sensor."""
        devices = self.coordinator.data.get("devices", [])
        device = next((d for d in devices if d.get("id") == self.device_id), None)
        
        if not device:
            return None
            
        # Convert bytes to kilobytes
        upload_bytes = device.get("totalUpload", 0)
        return round(upload_bytes / 1024, 2)

class FirewallaRecentAlarmsSensor(CoordinatorEntity, SensorEntity):
    """Summary sensor for security events."""
    _attr_icon = "mdi:shield-alert"
    
    def __init__(self, coordinator, alarm_limit):
        """Initialize the summary sensor."""
        super().__init__(coordinator)

        self.alarm_limit = alarm_limit
        self._attr_name = "Firewalla Recent Alarms"
        self._attr_unique_id = f"{DOMAIN}_recent_alarms_summary"
        self._attr_icon = "mdi:shield-alert"
        self._attr_native_unit_of_measurement = "alarms"
        
        subdomain = getattr(coordinator, 'subdomain', 'my')
        
        # Inside FirewallaRecentAlarmsSensor and FirewallaRulesSummarySensor __init__
        if coordinator.data.get("boxes") and coordinator.data["boxes"]:
            box = coordinator.data["boxes"][0]
            box_model = box.get("model", "Box").title() # Capitalize here too
            box_id = box.get("id")
            
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"box_{box_id}")},
                name=f"Firewalla {box_model}", # Match binary_sensor.py
                manufacturer="Firewalla",
                configuration_url=f"https://{subdomain}.firewalla.net",
            )

    @property
    def native_value(self):
        """Return the NUMBER of alarms so the unit 'alarms' is valid."""
        return len(self.coordinator.data.get("alarms", []))

    @property
    def extra_state_attributes(self):
        alarms = self.coordinator.data.get("alarms", [])
        
        processed_alarms = []
        for a in alarms[-self.alarm_limit:]:  # Keep the 20 most recent
            raw_ts = a.get("ts") or a.get("activeTs") or a.get("updatedAt")
            processed_alarms.append({
                "message": a.get("message"),
                "type": a.get("_type", "Unknown"),
                "device": a.get("device", {}).get("name", "Unknown Device"),
                "dest": a.get("remote", {}).get("domain") or a.get("remote", {}).get("ip", "N/A"),
                "time": raw_ts if raw_ts else 0
            })
            
        return {
            "total_alarms": len(alarms),
            "recent_events": processed_alarms
        }

class FirewallaDeviceFlowsSensor(FirewallaBaseSensor):
    """A sensor that summarizes the most recent flows for a specific device."""
    
    def __init__(self, coordinator, device_id, flow_limit, device=None):
        self.device_id = device_id
        self.flow_limit = flow_limit
        # We reuse the base init but give it a generic suffix
        super().__init__(coordinator, device or {"id": device_id, "name": "Unknown"}, "Recent Flows")
        self._attr_icon = "mdi:transfer"
        self._attr_native_unit_of_measurement = "flows"

    @property
    def native_value(self):
        """State is the count of active flows for this device."""
        flows = self.coordinator.data.get("flows", [])
        return len([
            f for f in flows 
            if isinstance(f, dict) and (
                f.get("device", {}).get("id") == self.device_id or 
                f.get("source", {}).get("id") == self.device_id
            )
        ])

    @property
    def extra_state_attributes(self):
        """Limit to the most recent flows."""
        all_flows = self.coordinator.data.get("flows", [])
        # Filter flows belonging to this device
        device_flows = [f for f in all_flows if (f.get("device", {}).get("id") == self.device_id or 
                                                f.get("source", {}).get("id") == self.device_id)]
        
        # Sort by timestamp (if available) and take the last 20 if not otherwise configured
        # Assuming higher index or timestamp means newer
        recent_flows = device_flows[-self.flow_limit:] 
        
        processed_entries = []
        for f in recent_flows:
            dst = f.get("destination", {}).get("name") or f.get("destination", {}).get("ip", "unknown")
            processed_entries.append({
                "blocked": f.get("block"),
                "destination": dst,
                "download_kb": round(f.get("download", 0) / 1024, 2),
                "upload_kb": round(f.get("upload", 0) / 1024, 2),
                "protocol": f.get("protocol"),
                "port": f.get("device", {}).get("port", "unknown")
            })

        return {
            "recent_flows": processed_entries,
            "total_device_flows": len(device_flows)
        }


class FirewallaRulesSummarySensor(CoordinatorEntity, SensorEntity):
    """A single sensor that collects and summarizes all Firewalla rules."""

    def __init__(self, coordinator):
        """Initialize the summary sensor."""
        super().__init__(coordinator)
        self._attr_name = "Firewalla Rules"
        self._attr_unique_id = f"{DOMAIN}_rules_summary"
        self._attr_icon = "mdi:shield-edit"
        self._attr_native_unit_of_measurement = "rules"
        
        subdomain = getattr(coordinator, 'subdomain', 'my')
        
        # This links the sensor to the Firewalla Box device in the UI
        if coordinator.data.get("boxes"):
            box_id = coordinator.data["boxes"][0].get("id")
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"box_{box_id}")},
                configuration_url=f"https://{subdomain}.firewalla.net",
            )

    @property
    def native_value(self):
        """The state is the total count of rules."""
        return len(self.coordinator.data.get("rules", []))

    @property
    def extra_state_attributes(self):
        """Build a meaningful dictionary of rules using Device and Group names."""
        raw_rules = self.coordinator.data.get("rules", [])
        devices_data = self.coordinator.data.get("devices", [])
        
        # 1. Build Lookup Maps from the devices list
        aliases = self.coordinator.config_entry.options.get(CONF_USER_GROUP_ALIASES, {})
        name_map = {}
        for d in devices_data:
            d_id = d.get("id")
            d_name = d.get("name") or d.get("ip")
            
            # Map the Device ID to its Name
            if d_id:
                name_map[str(d_id)] = d_name
            
            # Map the Group ID to its Name (with user aliases)
            group_id, group_name = get_device_group_info(d, aliases)
            if group_id:
                name_map[str(group_id)] = group_name

        processed_rules = []
        for rule in raw_rules:
            scope_obj = rule.get("scope", {})
            scope_id = str(scope_obj.get("value", ""))
            
            # Resolve Scope Name
            resolved_scope = name_map.get(scope_id) or scope_id or "All Devices"
            
            target_obj = rule.get("target", {})
            target_val = target_obj.get("value") or "System"
            # RE-ADDED: Get the target type (e.g., domain, ip, region)
            target_type = target_obj.get("type", "unknown").upper() 

            processed_rules.append({
                "name": rule.get("notes") or f"{rule.get('action').capitalize()} {target_val}",
                "action": rule.get("action"),
                "scope": resolved_scope,
                "target": target_val,
                "target_type": target_type, # <--- Back in the mix!
                "active": rule.get("status") == "active",
                "time": rule.get("ts")
            })

        return {
            "rules_list": processed_rules,
            "total_rules": len(processed_rules),
            "active_rules": sum(1 for r in processed_rules if r.get("active"))
        }


class FirewallaBoxExternalIPSensor(CoordinatorEntity, SensorEntity):
    """Sensor for Firewalla box external / public IP address."""

    _attr_icon = "mdi:earth"
    _attr_has_entity_name = True

    @property
    def entity_registry_enabled_default(self) -> bool:
        """Force entity to be enabled by default."""
        return True

    def __init__(self, coordinator, box):
        super().__init__(coordinator)
        self.box_id = box["id"]
        self._attr_name = "External IP"
        self._attr_unique_id = f"{DOMAIN}_box_external_ip_{self.box_id}"

        subdomain = getattr(coordinator, "subdomain", "my")

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"box_{self.box_id}")},
            name=f"Firewalla {box.get('model', 'Box')}",
            manufacturer="Firewalla",
            model=box.get("model", "Firewalla Box"),
            configuration_url=f"https://{subdomain}.firewalla.net",
        )

    def _get_box_data(self) -> dict:
        """Helper to find this box in coordinator data."""
        boxes = self.coordinator.data.get("boxes", [])
        return next((b for b in boxes if isinstance(b, dict) and b.get("id") == self.box_id), {})

    @property
    def native_value(self) -> Optional[str]:
        """Return the external / public IP address."""
        box = self._get_box_data()
        return box.get("publicIP") or box.get("public_ip")

    @property
    def extra_state_attributes(self) -> dict:
        """Return box network attributes."""
        box = self._get_box_data()
        return {
            "model": box.get("model"),
            "mode": box.get("mode"),
            "version": box.get("version"),
            "location": box.get("location"),
        }
