"""ThingsBoard latest-telemetry adapter."""

import json
import os
from datetime import datetime, timezone
from urllib.parse import quote

from backend.integrations.http import request


def configured_devices() -> dict:
    raw = os.getenv("THINGSBOARD_DEVICE_ASSETS_JSON", "{}")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("THINGSBOARD_DEVICE_ASSETS_JSON must be a JSON object.") from exc
    if not isinstance(value, dict):
        raise ValueError("THINGSBOARD_DEVICE_ASSETS_JSON must be a JSON object.")
    return value


def fetch_latest() -> list[dict]:
    """Read configured device/key pairs from an operator-managed ThingsBoard instance."""
    base_url = os.getenv("THINGSBOARD_URL", "").strip().rstrip("/")
    api_key = os.getenv("THINGSBOARD_API_KEY", "").strip()
    devices = configured_devices()
    if not base_url and not api_key and not devices:
        raise ValueError("ThingsBoard is not configured.")
    if not base_url or not api_key or not devices:
        raise ValueError(
            "Set THINGSBOARD_URL, THINGSBOARD_API_KEY, and THINGSBOARD_DEVICE_ASSETS_JSON together."
        )
    records = []
    for asset_id, config in devices.items():
        if not isinstance(config, dict) or not config.get("device_id") or not config.get("key"):
            raise ValueError(f"ThingsBoard mapping for {asset_id} requires device_id and key.")
        device_id = quote(str(config["device_id"]), safe="")
        key = quote(str(config["key"]), safe="")
        url = f"{base_url}/api/plugins/telemetry/DEVICE/{device_id}/values/timeseries"
        response = request(
            "GET",
            url,
            params={"keys": key},
            headers={"X-Authorization": f"ApiKey {api_key}"},
        )
        body = response.json()
        if not isinstance(body, dict) or config["key"] not in body:
            raise ValueError(f"ThingsBoard response omitted telemetry key for {asset_id}.")
        values = body[config["key"]]
        if not isinstance(values, list):
            raise ValueError(f"ThingsBoard telemetry response for {asset_id} is invalid.")
        for item in values[:1]:
            try:
                value = float(item["value"])
                observed_at = datetime.fromtimestamp(
                    int(item["ts"]) / 1000, timezone.utc
                ).isoformat()
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"ThingsBoard telemetry for {asset_id} is malformed.") from exc
            records.append({
                "asset_id": asset_id,
                "metric_key": config["key"],
                "value": value,
                "observed_at": observed_at,
                "source": "ThingsBoard",
            })
    return records
