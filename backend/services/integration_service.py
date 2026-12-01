"""Central mode handling, provider refresh, normalized record persistence, and status reporting."""

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Callable

from backend.core.database import get_conn
from backend.integrations import gtfs, opensky, thingsboard
from backend.integrations.mqtt import MQTTTelemetryAdapter

SIMULATED = "SIMULATED"
LIVE = "LIVE"
STALE = "STALE"
UNAVAILABLE = "UNAVAILABLE"

_CATEGORY_TTLS = {
    "flight_tracking": timedelta(seconds=90),
    "rail_schedule": timedelta(hours=26),
    "rail_realtime": timedelta(minutes=3),
    "asset_telemetry": timedelta(minutes=5),
}
_REFRESH_TTLS = {
    "flight_tracking": timedelta(seconds=60),
    "rail_schedule": timedelta(hours=24),
    "rail_realtime": timedelta(seconds=45),
    "rail_alerts": timedelta(seconds=45),
    "rail_vehicles": timedelta(seconds=45),
    "asset_telemetry": timedelta(seconds=60),
}
MQTT_TELEMETRY = MQTTTelemetryAdapter()


def get_operating_mode() -> str:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT setting_value FROM operational_settings WHERE setting_key = 'operating_mode'"
            )
            row = cur.fetchone()
    if not row or row["setting_value"] not in {SIMULATED, LIVE}:
        raise RuntimeError("The operating mode setting is missing or invalid.")
    return row["setting_value"]


def set_operating_mode(mode: str) -> str:
    normalized = mode.strip().upper()
    if normalized not in {SIMULATED, LIVE}:
        raise ValueError("Operating mode must be SIMULATED or LIVE.")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO operational_settings (setting_key, setting_value, updated_at)
                VALUES ('operating_mode', %s, NOW())
                ON CONFLICT (setting_key) DO UPDATE
                SET setting_value = EXCLUDED.setting_value, updated_at = NOW()
                """,
                (normalized,),
            )
    return normalized


def _persist_result(
    provider: str,
    category: str,
    records: list[dict],
    record_key: Callable[[dict], str],
    fetched_at: datetime,
) -> None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            for record in records:
                key = record_key(record)
                observed_at = record.get("observed_at") or record.get("timestamp")
                if isinstance(observed_at, (int, float)):
                    observed_at = datetime.fromtimestamp(
                        observed_at / 1000 if observed_at > 10_000_000_000 else observed_at,
                        timezone.utc,
                    )
                elif isinstance(observed_at, str):
                    try:
                        observed_at = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
                    except ValueError:
                        observed_at = None
                cur.execute(
                    """
                    INSERT INTO external_data_records
                        (provider, category, record_key, data_json, observed_at, fetched_at)
                    VALUES (%s, %s, %s, %s::jsonb, %s, %s)
                    ON CONFLICT (provider, category, record_key) DO UPDATE
                    SET data_json = EXCLUDED.data_json,
                        observed_at = EXCLUDED.observed_at,
                        fetched_at = EXCLUDED.fetched_at
                    """,
                    (
                        provider, category, key, json.dumps(record),
                        observed_at, fetched_at,
                    ),
                )


def _record_source(
    provider: str,
    category: str,
    status: str,
    fetched_at: datetime | None = None,
    error: str | None = None,
    record_count: int = 0,
) -> None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO integration_sources
                    (provider, category, status, last_attempt_at, last_success_at, error, record_count)
                VALUES (%s, %s, %s, NOW(), %s, %s, %s)
                ON CONFLICT (provider, category) DO UPDATE
                SET status = EXCLUDED.status,
                    last_attempt_at = NOW(),
                    last_success_at = COALESCE(EXCLUDED.last_success_at, integration_sources.last_success_at),
                    error = EXCLUDED.error,
                    record_count = CASE WHEN EXCLUDED.last_success_at IS NOT NULL
                                        THEN EXCLUDED.record_count ELSE integration_sources.record_count END
                """,
                (
                    provider, category, status,
                    fetched_at if status == LIVE else None,
                    error, record_count,
                ),
            )


def _failure_status(provider: str, category: str) -> str:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT last_success_at FROM integration_sources "
                "WHERE provider = %s AND category = %s",
                (provider, category),
            )
            row = cur.fetchone()
    return STALE if row and row["last_success_at"] else UNAVAILABLE


def _cached_result(provider: str, category: str, now: datetime) -> dict | None:
    ttl = _REFRESH_TTLS.get(category)
    if ttl is None:
        return None
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT last_success_at, record_count FROM integration_sources "
                "WHERE provider = %s AND category = %s",
                (provider, category),
            )
            row = cur.fetchone()
    if row and row["last_success_at"] and now - row["last_success_at"] < ttl:
        return {
            "provider": provider,
            "category": category,
            "status": LIVE,
            "records": row["record_count"],
            "cached": True,
        }
    return None


def _refresh_category(
    provider: str,
    category: str,
    fetch: Callable[[], list[dict]],
    record_key: Callable[[dict], str],
    fetched_at: datetime,
) -> dict:
    try:
        records = fetch()
        _persist_result(provider, category, records, record_key, fetched_at)
        _record_source(provider, category, LIVE, fetched_at, record_count=len(records))
        return {"provider": provider, "category": category, "status": LIVE, "records": len(records)}
    except Exception as exc:
        status = _failure_status(provider, category)
        _record_source(provider, category, status, error=str(exc))
        return {"provider": provider, "category": category, "status": status, "error": str(exc)}


def _refresh_gtfs_feed(feed: dict, fetched_at: datetime) -> list[dict]:
    return gtfs.fetch_schedule(feed, now=fetched_at)


def _store_sensor_record(record: dict, callback: Callable[[dict], bool]) -> bool:
    event = callback(record)
    return bool(event)


def refresh_live_data(sensor_callback: Callable[[dict], dict] | None = None) -> dict:
    """Fetch configured live providers and persist normalized records and source statuses."""
    if get_operating_mode() != LIVE:
        raise ValueError("External provider refresh is only available in LIVE mode.")
    fetched_at = datetime.now(timezone.utc)
    results = []

    if os.getenv("OPENSKY_BOUNDS", "").strip():
        cached = _cached_result("OpenSky Network", "flight_tracking", fetched_at)
        results.append(cached or _refresh_category(
            "OpenSky Network", "flight_tracking", opensky.fetch_aircraft,
            lambda record: record["icao24"], fetched_at,
        ))
    else:
        _record_source(
            "OpenSky Network", "flight_tracking", UNAVAILABLE,
            error="OPENSKY_BOUNDS is not configured.",
        )
        results.append({
            "provider": "OpenSky Network", "category": "flight_tracking",
            "status": UNAVAILABLE, "error": "OPENSKY_BOUNDS is not configured.",
        })

    try:
        feeds = gtfs.configured_feeds()
    except Exception as exc:
        feeds = []
        results.append({
            "provider": "GTFS configuration", "category": "rail_schedule",
            "status": UNAVAILABLE, "error": str(exc),
        })
    for feed in feeds:
        operator = feed["operator"]
        schedule_provider = f"GTFS Schedule · {operator}"
        if feed.get("schedule_url"):
            cached = _cached_result(schedule_provider, "rail_schedule", fetched_at)
            results.append(cached or _refresh_category(
                schedule_provider, "rail_schedule",
                lambda feed=feed: _refresh_gtfs_feed(feed, fetched_at),
                lambda record: record["record_id"], fetched_at,
            ))
        else:
            _record_source(
                schedule_provider, "rail_schedule", UNAVAILABLE,
                error="No schedule_url configured for this operator.",
            )
            results.append({
                "provider": schedule_provider, "category": "rail_schedule",
                "status": UNAVAILABLE, "error": "No schedule_url configured.",
            })

        realtime_urls = {
            "trip_updates_url": ("rail_realtime", "trips"),
            "alerts_url": ("rail_alerts", "alerts"),
            "vehicle_positions_url": ("rail_vehicles", "vehicles"),
        }
        for config_key, (category, payload_key) in realtime_urls.items():
            provider = f"GTFS-Realtime · {operator}"
            realtime_url = feed.get(config_key)
            if not realtime_url:
                _record_source(
                    provider, category, UNAVAILABLE,
                    error=f"No {config_key} configured for this operator.",
                )
                continue
            cached = _cached_result(provider, category, fetched_at)
            if cached:
                results.append(cached)
                continue
            try:
                payloads = gtfs.fetch_realtime(
                    realtime_url, operator, headers=feed.get("headers", {})
                )
                records = payloads[payload_key]
                _persist_result(
                    provider,
                    category,
                    records,
                    lambda record: record["record_id"],
                    fetched_at,
                )
                _record_source(
                    provider, category, LIVE, fetched_at,
                    record_count=len(records),
                )
                results.append({
                    "provider": provider, "category": category,
                    "status": LIVE, "records": len(records),
                })
            except Exception as exc:
                status = _failure_status(provider, category)
                _record_source(provider, category, status, error=str(exc))
                results.append({
                    "provider": provider, "category": category,
                    "status": status, "error": str(exc),
                })

    thingsboard_configured = any(os.getenv(key, "").strip() for key in (
        "THINGSBOARD_URL", "THINGSBOARD_API_KEY", "THINGSBOARD_DEVICE_ASSETS_JSON"
    ))
    if thingsboard_configured:
        if sensor_callback is None:
            sensor_result = _cached_result("ThingsBoard", "asset_telemetry", fetched_at)
            if not sensor_result:
                sensor_result = _refresh_category(
                    "ThingsBoard", "asset_telemetry",
                    thingsboard.fetch_latest,
                    lambda record: record["asset_id"],
                    fetched_at,
                )
            results.append(sensor_result)
        else:
            cached = _cached_result("ThingsBoard", "asset_telemetry", fetched_at)
            try:
                if cached:
                    results.append(cached)
                    records = []
                else:
                    records = thingsboard.fetch_latest()
                accepted = sum(_store_sensor_record(record, sensor_callback) for record in records)
                if not cached:
                    _record_source(
                        "ThingsBoard", "asset_telemetry", LIVE, fetched_at,
                        record_count=accepted,
                    )
                    results.append({
                        "provider": "ThingsBoard", "category": "asset_telemetry",
                        "status": LIVE, "records": accepted,
                    })
            except Exception as exc:
                status = _failure_status("ThingsBoard", "asset_telemetry")
                _record_source("ThingsBoard", "asset_telemetry", status, error=str(exc))
                results.append({
                    "provider": "ThingsBoard", "category": "asset_telemetry",
                    "status": status, "error": str(exc),
                })
    else:
        _record_source(
            "ThingsBoard", "asset_telemetry", UNAVAILABLE,
            error="ThingsBoard device mapping is not configured.",
        )

    if sensor_callback is not None:
        mqtt_messages = MQTT_TELEMETRY.drain()
        accepted = 0
        failures = []
        for message in mqtt_messages:
            try:
                if sensor_callback({
                    **message,
                    "source": "MQTT",
                    "topic": message.get("_topic"),
                }):
                    accepted += 1
            except (KeyError, TypeError, ValueError) as exc:
                failures.append(str(exc))
        if mqtt_messages:
            status = LIVE if accepted else STALE if not failures else _failure_status(
                "MQTT", "asset_telemetry"
            )
            _record_source(
                "MQTT", "asset_telemetry", status,
                fetched_at if accepted else None,
                error="; ".join(failures) or (None if accepted else "No valid MQTT telemetry messages."),
                record_count=accepted,
            )
            results.append({
                "provider": "MQTT", "category": "asset_telemetry",
                "status": status, "records": accepted,
            })
        elif not os.getenv("ASSET_MQTT_URL", "").strip():
            _record_source(
                "MQTT", "asset_telemetry", UNAVAILABLE,
                error="ASSET_MQTT_URL is not configured.",
            )
        else:
            status = _failure_status("MQTT", "asset_telemetry")
            _record_source(
                "MQTT", "asset_telemetry", status,
                error="No new MQTT telemetry has been received.",
            )
    return {"refreshed_at": fetched_at.isoformat(), "providers": results}


def _source_rows() -> list[dict]:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT provider, category, status, last_attempt_at, last_success_at,
                       error, record_count
                FROM integration_sources ORDER BY category, provider
                """
            )
            rows = cur.fetchall()
    now = datetime.now(timezone.utc)
    sources = []
    for row in rows:
        success = row["last_success_at"]
        status = row["status"]
        if status == LIVE and success:
            ttl = _CATEGORY_TTLS.get(row["category"], timedelta(minutes=5))
            if now - success > ttl:
                status = STALE
        elif status == UNAVAILABLE and success:
            status = STALE
        sources.append({
            "provider": row["provider"],
            "category": row["category"],
            "status": status,
            "last_attempt_at": row["last_attempt_at"].isoformat() if row["last_attempt_at"] else None,
            "last_success_at": success.isoformat() if success else None,
            "error": row["error"],
            "record_count": row["record_count"],
        })
    return sources


def _records(category: str) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=2)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT data_json, provider, fetched_at, observed_at
                FROM external_data_records
                WHERE category = %s AND fetched_at >= %s
                ORDER BY observed_at DESC NULLS LAST, fetched_at DESC
                LIMIT 500
                """,
                (category, cutoff),
            )
            rows = cur.fetchall()
    return [
        {
            **row["data_json"],
            "provider": row["provider"],
            "fetched_at": row["fetched_at"].isoformat(),
            "observed_at": row["observed_at"].isoformat() if row["observed_at"] else None,
        }
        for row in rows
    ]


def get_integration_snapshot(mode: str) -> dict:
    """Return records and explicit source states without mixing live data into demo records."""
    sources = _source_rows()
    if mode == SIMULATED:
        return {
            "sources": [
                {"provider": "OpenSky Network", "category": "flight_tracking",
                 "status": UNAVAILABLE, "error": "Live tracking is hidden in SIMULATED mode."},
                {"provider": "Configured GTFS feeds", "category": "rail_realtime",
                 "status": SIMULATED, "error": "The displayed timetable is seeded demo data."},
                {"provider": "Seeded sensor readings", "category": "asset_telemetry",
                 "status": SIMULATED},
            ],
            "aircraft": [],
            "rail_services": [],
            "rail_alerts": [],
            "rail_vehicles": [],
            "category_status": {
                "flight_tracking": UNAVAILABLE,
                "rail_schedule": SIMULATED,
                "rail_realtime": SIMULATED,
                "asset_telemetry": SIMULATED,
            },
        }

    categories = {}
    rank = {LIVE: 3, STALE: 2, SIMULATED: 1, UNAVAILABLE: 0}
    for item in sources:
        category = item["category"]
        if category not in categories or rank[item["status"]] > rank[categories[category]]:
            categories[category] = item["status"]
    return {
        "sources": sources,
        "aircraft": _records("flight_tracking"),
        "rail_services": _merge_rail_records(
            _records("rail_schedule"), _records("rail_realtime")
        ),
        "rail_alerts": _records("rail_alerts"),
        "rail_vehicles": _records("rail_vehicles"),
        "category_status": {
            "flight_tracking": categories.get("flight_tracking", UNAVAILABLE),
            "rail_schedule": categories.get("rail_schedule", UNAVAILABLE),
            "rail_realtime": categories.get("rail_realtime", UNAVAILABLE),
            "asset_telemetry": categories.get("asset_telemetry", UNAVAILABLE),
        },
    }


def _merge_rail_records(schedules: list[dict], updates: list[dict]) -> list[dict]:
    by_trip = {item.get("trip_id"): item for item in updates if item.get("trip_id")}
    combined = []
    for service in schedules:
        update = by_trip.get(service["trip_id"])
        if update:
            service = {
                **service,
                "status": update["status"],
                "delay_seconds": update.get("delay_seconds"),
                "estimated_departure": _shift_time(
                    service.get("scheduled_departure"), update.get("delay_seconds")
                ),
            }
        combined.append(service)
    known = {service["trip_id"] for service in schedules}
    combined.extend(item for item in updates if item.get("trip_id") not in known)
    return combined


def _shift_time(value: str | None, seconds: int | None) -> str | None:
    if not value or seconds is None:
        return value
    try:
        return (datetime.fromisoformat(value) + timedelta(seconds=seconds)).isoformat()
    except ValueError:
        return value
