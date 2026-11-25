"""Constants for the Firewalla integration."""
from typing import Final

DOMAIN: Final = "firewalla"
BRAND: Final = "Firewalla"
PLATFORMS: Final = ["sensor", "binary_sensor", "device_tracker"]

# Configuration constants
CONF_API_TOKEN: Final = "api_token"
CONF_SUBDOMAIN: Final = "subdomain"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_ENABLE_ALARMS: Final = "enable_alarms"
CONF_ALARM_COUNT: Final = "alarm_count"
CONF_ENABLE_RULES: Final = "enable_rules"
CONF_ENABLE_FLOWS: Final = "enable_flows"
CONF_FLOW_COUNT: Final = "flow_count"
CONF_TOTAL_FLOW_COUNT: Final = "total_flow_count"
CONF_ENABLE_TRAFFIC: Final = "enable_traffic"
CONF_TRACK_DEVICES: Final = "track_devices"
CONF_CONSIDER_HOME: Final = "consider_home"
CONF_BOX_ICON: Final = "box_icon"
CONF_USER_GROUP_ALIASES: Final = "user_group_aliases"
CONF_ENABLE_DEBUG_LOGGING: Final = "enable_debug_logging"

# Default values
DEFAULT_SUBDOMAIN: Final = "api"
DEFAULT_API_URL: Final = "https://api.firewalla.net/v2"
DEFAULT_SCAN_INTERVAL: Final = 300  # 5 minutes
DEFAULT_FLOW_COUNT: Final = 20 # default to 20
DEFAULT_TOTAL_FLOW_COUNT: Final = 200 # default to 200 for all devices
DEFAULT_ALARM_COUNT: Final = 20 # default to 20
DEFAULT_CONSIDER_HOME: Final = 180  # 3 minutes
DEFAULT_BOX_ICON: Final = "purple"

BOX_ICON_OPTIONS: Final = {
    "purple": "Firewalla Purple",
    "goldse": "Firewalla Gold SE",
    "gold": "Firewalla Gold",
    "goldpro": "Firewalla Gold Pro",
    "blue": "Firewalla Blue",
    "blueplus": "Firewalla Blue Plus",
    "red": "Firewalla Red",
}

# Data storage keys
COORDINATOR: Final = "coordinator"
API_CLIENT: Final = "client"

# API constants
DEFAULT_TIMEOUT: Final = 30

# Entity attributes
ATTR_DEVICE_ID: Final = "device_id"
ATTR_DEVICE_NAME: Final = "device_name"
ATTR_NETWORK_ID: Final = "network_id"
ATTR_LAST_SEEN: Final = "last_seen"
ATTR_IP_ADDRESS: Final = "ip_address"
ATTR_MAC_ADDRESS: Final = "mac_address"
ATTR_GROUP_ID: Final = "group_id"
ATTR_GROUP_NAME: Final = "group_name"
ATTR_IP_RESERVED: Final = "ip_reserved"
ATTR_DHCP: Final = "dhcp_type"
ATTR_ONLINE: Final = "online"
ATTR_BLOCKED: Final = "blocked"
ATTR_UPLOAD: Final = "upload"
ATTR_DOWNLOAD: Final = "download"
ATTR_BLOCKED_COUNT: Final = "blocked_count"
ATTR_ALARM_ID: Final = "alarm_id"
ATTR_RULE_ID: Final = "rule_id"
ATTR_PUBLIC_IP: Final = "public_ip"
ATTR_EXTERNAL_IP: Final = "external_ip"

import re

UUID_PATTERN: Final = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def get_device_group_info(
    device: dict,
    aliases: dict[str, str] | None = None,
) -> tuple[str | None, str]:
    """Extract (group_id, friendly_group_name) for a device with alias resolution."""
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

    aliases = aliases or {}

    # Check alias by group_id or group_name
    resolved_name = None
    if group_id and str(group_id) in aliases and str(aliases[str(group_id)]).strip():
        resolved_name = str(aliases[str(group_id)]).strip()
    elif group_name and str(group_name) in aliases and str(aliases[str(group_name)]).strip():
        resolved_name = str(aliases[str(group_name)]).strip()

    if not resolved_name:
        resolved_name = group_name or (f"Group {group_id}" if group_id else "Ungrouped")

    return group_id, resolved_name

