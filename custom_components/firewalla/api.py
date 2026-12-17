"""Firewalla API Client."""
import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import logging
import math
import time
from typing import Any, Dict, List, Optional, Union

import aiohttp

from .const import (
    DEFAULT_TIMEOUT,
    DEFAULT_API_URL,
    CONF_API_TOKEN,
    CONF_SUBDOMAIN,
)

_LOGGER = logging.getLogger(__name__)

# Bounds for HTTP 429 backoff durations (in seconds)
MIN_RATE_LIMIT_BACKOFF = 5
MAX_RATE_LIMIT_BACKOFF = 86400  # 24 hours
DEFAULT_RATE_LIMIT_BACKOFF = 60
RATE_LIMIT_BUFFER_SECONDS = 3

# Shared in-memory rate-limit state keyed by (base_url, hashed_token_prefix)
# so ConfigEntryNotReady retries and reloads preserve active 429 cooldowns
# without storing raw API tokens or hammering the MSP endpoint.
_RATE_LIMIT_STATE: Dict[str, Dict[str, Any]] = {}


class FirewallaRateLimitError(Exception):
    """Raised when the Firewalla MSP API enforces HTTP 429 rate limiting."""

    def __init__(
        self,
        retry_after: int,
        reset_at: float,
        endpoint: str = "",
        from_cache: bool = False,
    ) -> None:
        self.retry_after = max(1, int(retry_after))
        self.reset_at = reset_at
        self.reset_iso = (
            datetime.fromtimestamp(reset_at, tz=timezone.utc)
            .astimezone()
            .isoformat(timespec="seconds")
        )
        self.endpoint = endpoint
        self.from_cache = from_cache
        super().__init__(
            f"Firewalla MSP API rate-limited; retry after {self.retry_after}s "
            f"(resets at {self.reset_iso})"
        )


def _parse_http_date_or_seconds(
    raw_value: Optional[str], reference_epoch: float
) -> Optional[float]:
    """Parse an RFC 9110 Retry-After value (delta-seconds or HTTP-date)."""
    if not raw_value:
        return None
    val = raw_value.strip()
    try:
        seconds = float(val)
        if math.isfinite(seconds):
            return max(0.0, seconds)
    except ValueError:
        pass

    try:
        dt = parsedate_to_datetime(val)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, dt.timestamp() - reference_epoch)
    except (TypeError, ValueError, OverflowError):
        return None


def _parse_ratelimit_reset_delta(
    raw_value: Optional[str], reference_epoch: float
) -> Optional[float]:
    """Parse x-ratelimit-reset (Unix epoch seconds or delta seconds) into wait seconds."""
    if not raw_value:
        return None
    try:
        val = float(raw_value.strip())
    except ValueError:
        return None
    if not math.isfinite(val) or val <= 0:
        return None
    # Values > 1e9 are Unix epoch timestamps (e.g. 1797528815); smaller values are delta seconds
    if val > 1_000_000_000:
        return max(0.0, val - reference_epoch)
    return val


class FirewallaApiClient:
    """Firewalla API client with HTTP 429 Retry-After backoff tracking."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_token: str,
        subdomain: Optional[str] = None,
    ) -> None:
        """Initialize the API client."""
        self._session = session
        self._api_token = api_token
        self._subdomain = subdomain

        # Use the correct URL format based on the API documentation
        if subdomain:
            self._base_url = f"https://{subdomain}.firewalla.net/v2"
            _LOGGER.debug("Using API URL: %s", self._base_url)
        else:
            self._base_url = DEFAULT_API_URL
            _LOGGER.debug("Using default API URL: %s", self._base_url)

        token_fingerprint = hashlib.sha256(
            (api_token or "").encode("utf-8")
        ).hexdigest()[:16]
        self._rate_limit_key = f"{self._base_url}|{token_fingerprint}"
        _RATE_LIMIT_STATE.setdefault(
            self._rate_limit_key,
            {
                "blocked_until_mono": 0.0,
                "blocked_until_epoch": 0.0,
                "consecutive_429": 0,
                "last_remaining": None,
                "last_limit": None,
                "last_reset_epoch": None,
                "last_retry_after": None,
                "last_429_at": None,
            },
        )

        _LOGGER.debug("Initialized Firewalla API client with token authentication")

    @property
    def _rl_state(self) -> Dict[str, Any]:
        """Return the shared rate-limit tracking dict for this base URL + token."""
        return _RATE_LIMIT_STATE[self._rate_limit_key]

    @property
    def is_rate_limited(self) -> bool:
        """Return True if an active 429 Retry-After cooldown window is in effect."""
        return time.monotonic() < self._rl_state["blocked_until_mono"]

    @property
    def rate_limit_remaining_seconds(self) -> int:
        """Return remaining backoff seconds (0 if not currently rate-limited)."""
        remaining = self._rl_state["blocked_until_mono"] - time.monotonic()
        return max(0, int(math.ceil(remaining))) if remaining > 0 else 0

    @property
    def rate_limit_diagnostics(self) -> Dict[str, Any]:
        """Return non-sensitive rate-limit telemetry for Home Assistant diagnostics."""
        state = self._rl_state
        active = self.is_rate_limited
        reset_epoch = state["blocked_until_epoch"] if active else state["last_reset_epoch"]
        reset_iso = (
            datetime.fromtimestamp(reset_epoch, tz=timezone.utc)
            .astimezone()
            .isoformat(timespec="seconds")
            if reset_epoch
            else None
        )
        return {
            "is_rate_limited": active,
            "retry_after_remaining_seconds": self.rate_limit_remaining_seconds,
            "reset_at": reset_iso,
            "consecutive_429_count": state["consecutive_429"],
            "last_ratelimit_remaining": state["last_remaining"],
            "last_ratelimit_limit": state["last_limit"],
            "last_retry_after_header": state["last_retry_after"],
            "last_429_at": state["last_429_at"],
        }

    @property
    def _headers(self) -> Dict[str, str]:
        """Get the headers for API requests."""
        headers = {"Content-Type": "application/json"}

        # Add authorization header with token
        if self._api_token:
            headers["Authorization"] = f"Token {self._api_token}"

        return headers

    def _record_rate_limit_headers(
        self, response: aiohttp.ClientResponse
    ) -> tuple[Optional[float], Optional[float], float]:
        """Inspect response headers for Retry-After and X-RateLimit-* metadata.

        Returns (retry_after_delta, reset_delta, server_reference_epoch).
        """
        state = self._rl_state
        now_epoch = time.time()

        # Prefer server Date header as reference clock to avoid host clock skew
        server_epoch = now_epoch
        date_hdr = response.headers.get("Date")
        if date_hdr:
            try:
                dt = parsedate_to_datetime(date_hdr)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                server_epoch = dt.timestamp()
            except (TypeError, ValueError, OverflowError):
                server_epoch = now_epoch

        rem_hdr = response.headers.get("X-RateLimit-Remaining")
        if rem_hdr is not None:
            try:
                state["last_remaining"] = int(rem_hdr.strip())
            except ValueError:
                pass

        lim_hdr = response.headers.get("X-RateLimit-Limit")
        if lim_hdr is not None:
            try:
                state["last_limit"] = int(lim_hdr.strip())
            except ValueError:
                pass

        retry_after_raw = response.headers.get("Retry-After")
        retry_after_delta = _parse_http_date_or_seconds(retry_after_raw, server_epoch)
        if retry_after_delta is not None:
            state["last_retry_after"] = int(math.ceil(retry_after_delta))

        reset_raw = response.headers.get("X-RateLimit-Reset")
        reset_delta = _parse_ratelimit_reset_delta(reset_raw, server_epoch)
        if reset_delta is not None:
            state["last_reset_epoch"] = now_epoch + reset_delta

        return retry_after_delta, reset_delta, server_epoch

    def _activate_backoff(
        self,
        wait_seconds: float,
        endpoint: str,
        reason: str,
    ) -> FirewallaRateLimitError:
        """Set active backoff window and build a FirewallaRateLimitError."""
        state = self._rl_state
        clamped_wait = max(
            MIN_RATE_LIMIT_BACKOFF,
            min(MAX_RATE_LIMIT_BACKOFF, int(math.ceil(wait_seconds))),
        )
        now_mono = time.monotonic()
        now_epoch = time.time()

        state["blocked_until_mono"] = now_mono + clamped_wait
        state["blocked_until_epoch"] = now_epoch + clamped_wait

        err = FirewallaRateLimitError(
            retry_after=clamped_wait,
            reset_at=state["blocked_until_epoch"],
            endpoint=endpoint,
            from_cache=False,
        )
        _LOGGER.warning(
            "Firewalla MSP API %s on '%s'; backing off for %ss until %s "
            "(x-ratelimit-remaining=%s)",
            reason,
            endpoint,
            err.retry_after,
            err.reset_iso,
            state["last_remaining"],
        )
        return err

    async def authenticate(self) -> bool:
        """Verify authentication with the Firewalla API."""
        # Simply check if we can access the boxes endpoint
        result = await self._api_request("GET", "boxes")
        if result is not None:
            _LOGGER.info("Authentication successful with boxes endpoint")
            return True

        _LOGGER.error("Failed to authenticate with Firewalla API")
        return False

    async def _api_request(
        self,
        method: str,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> Union[Dict[str, Any], List[Dict[str, Any]], None]:
        """Make an API request while honoring active HTTP 429 Retry-After windows."""
        state = self._rl_state
        if self.is_rate_limited:
            remaining = self.rate_limit_remaining_seconds
            err = FirewallaRateLimitError(
                retry_after=remaining,
                reset_at=state["blocked_until_epoch"],
                endpoint=endpoint,
                from_cache=True,
            )
            _LOGGER.debug(
                "Skipping %s %s/%s: Firewalla rate-limit backoff active for %ss (until %s)",
                method,
                self._base_url,
                endpoint,
                err.retry_after,
                err.reset_iso,
            )
            raise err

        url = f"{self._base_url}/{endpoint}"
        _LOGGER.debug("%s request to %s", method, url)

        try:
            async with asyncio.timeout(DEFAULT_TIMEOUT):
                response = await self._session.request(
                    method,
                    url,
                    headers=self._headers,
                    params=params,
                )

                retry_after_delta, reset_delta, _ = self._record_rate_limit_headers(
                    response
                )

                # Check if we got HTML instead of JSON
                content_type = response.headers.get("Content-Type", "")
                if "text/html" in content_type and response.status != 429:
                    response_text = await response.text()
                    if "<html" in response_text:
                        _LOGGER.error(
                            "Received HTML response instead of JSON. URL: %s", url
                        )
                        return None

                # Handle 429 Too Many Requests with Retry-After / X-RateLimit-Reset
                if response.status == 429:
                    await response.read()
                    state["consecutive_429"] += 1
                    state["last_429_at"] = (
                        datetime.now(timezone.utc)
                        .astimezone()
                        .isoformat(timespec="seconds")
                    )

                    candidates = [
                        d
                        for d in (retry_after_delta, reset_delta)
                        if d is not None and d > 0
                    ]
                    if candidates:
                        wait_seconds = max(candidates) + RATE_LIMIT_BUFFER_SECONDS
                    else:
                        # Exponential backoff fallback if headers are omitted
                        exp = min(state["consecutive_429"] - 1, 6)
                        wait_seconds = min(
                            3600, DEFAULT_RATE_LIMIT_BACKOFF * (2**exp)
                        )

                    raise self._activate_backoff(
                        wait_seconds=wait_seconds,
                        endpoint=endpoint,
                        reason="rate limit (HTTP 429)",
                    )

                # Handle 401 Unauthorized errors
                if response.status == 401:
                    response_text = await response.text()
                    _LOGGER.error(
                        "Unauthorized error from Firewalla API: %s", response_text
                    )
                    return None

                if response.status != 200:
                    response_text = await response.text()
                    _LOGGER.error(
                        "Error from Firewalla API: %s %s",
                        response.status,
                        response_text,
                    )
                    return None

                # Request succeeded — clear 429 streak
                state["consecutive_429"] = 0
                if state["blocked_until_mono"] > 0:
                    state["blocked_until_mono"] = 0.0
                    state["blocked_until_epoch"] = 0.0

                # Proactively honor quota exhaustion if this 200 OK consumed the final unit
                if (
                    state["last_remaining"] == 0
                    and reset_delta is not None
                    and reset_delta > MIN_RATE_LIMIT_BACKOFF
                ):
                    self._activate_backoff(
                        wait_seconds=reset_delta + RATE_LIMIT_BUFFER_SECONDS,
                        endpoint=endpoint,
                        reason="quota exhausted (x-ratelimit-remaining=0)",
                    )

                try:
                    result = await response.json()
                    _LOGGER.debug("API request successful")

                    # Handle different response formats
                    if isinstance(result, dict) and "data" in result:
                        return result["data"]

                    return result
                except aiohttp.ContentTypeError:
                    response_text = await response.text()
                    _LOGGER.error("Invalid JSON response: %s", response_text)
                    return None

        except FirewallaRateLimitError:
            raise
        except asyncio.TimeoutError:
            _LOGGER.error("Request to %s timed out", url)
            return None
        except aiohttp.ClientError as err:
            _LOGGER.error("Error making request to %s: %s", url, err)
            return None
        except Exception as exc:
            _LOGGER.error("Unexpected error making request to %s: %s", url, exc)
            return None

    async def async_check_credentials(self) -> bool:
        """Check if credentials are valid."""
        # Simply check if we can access the boxes endpoint
        result = await self._api_request("GET", "boxes")
        if result is not None:
            _LOGGER.info("Credential check successful with boxes endpoint")
            return True
    
        # If that fails, try the devices endpoint
        result = await self._api_request("GET", "devices")
        if result is not None:
            _LOGGER.info("Credential check successful with devices endpoint")
            return True
    
        # If all attempts fail, return failure
        _LOGGER.error("Failed to validate credentials")
        return False

    async def get_boxes(self) -> List[Dict[str, Any]]:
        """Get all Firewalla boxes."""
        try:
            # Get the boxes from the API
            boxes = await self._api_request("GET", "boxes")
        
            if not boxes:
                _LOGGER.error("No boxes found or invalid response")
                return []
            
            # Check if boxes is a list
            if not isinstance(boxes, list):
                _LOGGER.error("Boxes response is not a list: %s", boxes)
                # If it's a dict with a data field, try to use that
                if isinstance(boxes, dict) and "data" in boxes:
                    boxes = boxes["data"]
                    if not isinstance(boxes, list):
                        _LOGGER.error("Boxes data is not a list: %s", boxes)
                        return []
                else:
                    # Return empty list if we can't parse the response
                    return []
        
            # Process boxes to ensure they have an id
            processed_boxes = []
            for box in boxes:
                if isinstance(box, dict):
                    # If box doesn't have an id but has a uuid, use that as id
                    if "id" not in box and "uuid" in box:
                        box["id"] = box["uuid"]
                    # If box doesn't have an id but has a name, use that as id (maintains existing HA device identifier)
                    elif "id" not in box and "name" in box:
                        box["id"] = f"box_{box['name']}"
                    # If box doesn't have an id but has a gid, use that as id
                    elif "id" not in box and "gid" in box:
                        box["id"] = box["gid"]
                    # If box still doesn't have an id, generate one
                    elif "id" not in box:
                        box["id"] = f"box_{len(processed_boxes)}"
                
                    # Normalize public / external IP
                    if "publicIP" not in box and "public_ip" in box:
                        box["publicIP"] = box["public_ip"]
                    elif "publicIP" in box and "public_ip" not in box:
                        box["public_ip"] = box["publicIP"]

                    processed_boxes.append(box)
        
            _LOGGER.debug("Retrieved a total of %s boxes", len(processed_boxes))
            return processed_boxes
            
        except FirewallaRateLimitError:
            raise
        except Exception as exc:
            _LOGGER.error("Error getting boxes: %s", exc)
            return []

    async def get_external_ip(self) -> Optional[str]:
        """Get the external / public IP address of the primary Firewalla box."""
        boxes = await self.get_boxes()
        if boxes and isinstance(boxes, list):
            for box in boxes:
                if isinstance(box, dict):
                    ip = box.get("publicIP") or box.get("public_ip")
                    if ip:
                        return ip
        return None

    async def get_devices(self) -> List[Dict[str, Any]]:
        """Get all devices across all networks."""
        try:
            # Based on the API documentation, get the devices
            devices = await self._api_request("GET", "devices")
        
            if not devices:
                _LOGGER.error("No devices found or invalid response")
                return []
            
            # Check if devices is a list
            if not isinstance(devices, list):
                _LOGGER.error("Devices response is not a list: %s", devices)
                # If it's a dict with a data field, try to use that
                if isinstance(devices, dict) and "data" in devices:
                    devices = devices["data"]
                    if not isinstance(devices, list):
                        _LOGGER.error("Devices data is not a list: %s", devices)
                        return []
                else:
                    # Return empty list if we can't parse the response
                    return []
        
            # Process the devices
            processed_devices = []
            for device in devices:
                if isinstance(device, dict):
                    # If device doesn't have an id but has a mac, use that as id
                    if "id" not in device and "mac" in device:
                        device["id"] = device["mac"]
                    # If device doesn't have an id but has an ip, use that as id
                    elif "id" not in device and "ip" in device:
                        device["id"] = device["ip"]
                    # If device still doesn't have an id, generate one
                    elif "id" not in device:
                        device["id"] = f"device_{len(processed_devices)}"
                
                    # Ensure online status is properly set
                    if "online" not in device:
                        # If online status is not explicitly set, determine from lastActiveTimestamp
                        last_active = device.get("lastActiveTimestamp")
                        if last_active:
                            # Consider device offline if last active more than 15 minutes ago
                            now = datetime.now().timestamp() * 1000
                            device["online"] = (now - last_active) < (15 * 60 * 1000)
                        else:
                            device["online"] = False
                
                    # Ensure networkId is set
                    if "networkId" not in device:
                        device["networkId"] = "default"

                    # Ensure IP address is set
                    if "ip" not in device:
                        device["ip"] = None

                    # Ensure IP reserved status is set
                    device["ipReserved"] = bool(device.get("ipReserved", False))

                    # Ensure group identifier and details are properly captured
                    group = device.get("group")
                    if isinstance(group, dict):
                        device["groupId"] = group.get("id")
                        device["group_id"] = group.get("id")
                    elif isinstance(group, str):
                        device["groupId"] = group
                        device["group_id"] = group
                        device["group"] = {"id": group, "name": group}
                    else:
                        device["groupId"] = None
                        device["group_id"] = None
                
                    processed_devices.append(device)
        
            _LOGGER.debug("Retrieved a total of %s devices", len(processed_devices))
            return processed_devices
            
        except FirewallaRateLimitError:
            raise
        except Exception as exc:
            _LOGGER.error("Error getting devices: %s", exc)
            return []

    async def get_rules(self) -> List[Dict[str, Any]]:
        """Get all rules."""
        rules = []
        try:
            # Get the rules from the API
            rules_response = await self._api_request("GET", "rules")
            
            if not rules_response:
                _LOGGER.warning("No rules found or endpoint not available")
                return []
                
            # Check if the response is a dictionary with a 'results' key
            if isinstance(rules_response, dict) and "results" in rules_response:
                rules = rules_response["results"]
                _LOGGER.debug("Extracted rules from 'results' key")
            else:
                rules = rules_response
                
            # Check if rules is a list
            if not isinstance(rules, list):
                _LOGGER.warning("Rules data is not a list: %s", rules)
                return []
                
            # Process rules to ensure they have an id
            processed_rules = []
            for rule in rules:
                if isinstance(rule, dict):
                    # If rule doesn't have an id but has a uuid, use that as id
                    if "id" not in rule and "uuid" in rule:
                        rule["id"] = rule["uuid"]
                    # If rule doesn't have an id but has a name, use that as id
                    elif "id" not in rule and "name" in rule:
                        rule["id"] = f"rule_{rule['name']}"
                    # If rule still doesn't have an id, generate one
                    elif "id" not in rule:
                        rule["id"] = f"rule_{len(processed_rules)}"
                    
                    processed_rules.append(rule)
            
            _LOGGER.debug("Retrieved a total of %s rules", len(processed_rules))
            return processed_rules
            
        except FirewallaRateLimitError:
            raise
        except Exception as exc:
            _LOGGER.warning("Error getting rules (endpoint may not be available): %s", exc)
            return []

    async def get_alarms(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Get all alarms from the API with optional limit."""
        params = {}
        if limit:
            # Pass the limit to the API as a query parameter
            params["limit"] = limit
        try:
            # 1. Fetch the raw response
            alarms_response = await self._api_request("GET", "alarms", params=params)
        
            if not alarms_response:
                _LOGGER.warning("No alarms found or endpoint not available")
                return []
            
            # 2. Extract the list if it's wrapped in a 'results' key
            if isinstance(alarms_response, dict) and "results" in alarms_response:
                alarms = alarms_response["results"]
            else:
                alarms = alarms_response
            
            # 3. Final type check to prevent downstream crashes
            if not isinstance(alarms, list):
                _LOGGER.warning("Alarms data is not a list: %s", alarms)
                return []
            
            # 4. ID processing (Your existing logic)
            processed_alarms = []
            for alarm in alarms:
                if isinstance(alarm, dict):
                    if "id" not in alarm:
                        alarm["id"] = f"alarm_{alarm.get('aid', len(processed_alarms))}"
                    processed_alarms.append(alarm)
        
            return processed_alarms
            
        except FirewallaRateLimitError:
            raise
        except Exception as exc:
            _LOGGER.error("Error getting alarms: %s", exc)
            return []

    async def get_flows(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Get all flows."""
        flows = []
        params = {}
        if limit:
            # Pass the limit to the API as a query parameter
            params["limit"] = limit

        try:
            # Pass the params dictionary to your _api_request helper
            flows_response = await self._api_request("GET", "flows", params=params)
            
            if not flows_response:
                _LOGGER.warning("No flows found or endpoint not available")
                return []
            
            # Check if the response is a dictionary with a 'results' key
            if isinstance(flows_response, dict) and "results" in flows_response:
                flows = flows_response["results"]
                _LOGGER.debug("Extracted flows from 'results' key")
            else:
                flows = flows_response
                
            # Check if flows is a list
            if not isinstance(flows, list):
                _LOGGER.warning("Flows data is not a list: %s", flows)
                return []
                
            # Process flows to ensure they have an id
            processed_flows = []
            for flow in flows:
                if isinstance(flow, dict):
                    # Generate a unique ID for the flow if it doesn't have one
                    if "id" not in flow:
                        # Use source and destination if available
                        src_id = flow.get("source", {}).get("id", "unknown")
                        dst_id = flow.get("destination", {}).get("id", "unknown")
                        ts = flow.get("ts", "")
                        blocked = flow.get("block", "")
                        port = flow.get("device", {}).get("port", "unknown")
                        flow["id"] = f"flow_{src_id}_{dst_id}_{ts}"
                
                processed_flows.append(flow)
        
            _LOGGER.debug("Retrieved a total of %s flows", len(processed_flows))
            return processed_flows
            
        except FirewallaRateLimitError:
            raise
        except Exception as exc:
            _LOGGER.warning("Error getting flows (endpoint may not be available): %s", exc)
            return []
