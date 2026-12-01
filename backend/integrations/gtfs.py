"""GTFS Schedule and GTFS-Realtime feed adapters."""

import csv
import io
import json
import os
import zipfile
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from google.transit import gtfs_realtime_pb2

from backend.integrations.http import request


def configured_feeds() -> list[dict]:
    raw = os.getenv("GTFS_FEEDS_JSON", "[]")
    try:
        feeds = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("GTFS_FEEDS_JSON must contain a JSON array.") from exc
    if not isinstance(feeds, list):
        raise ValueError("GTFS_FEEDS_JSON must contain a JSON array.")
    for feed in feeds:
        if not isinstance(feed, dict) or not isinstance(feed.get("operator"), str):
            raise ValueError("Each GTFS feed requires an operator name.")
        env_headers = feed.pop("headers_env", {})
        if not isinstance(env_headers, dict):
            raise ValueError(f"headers_env for {feed['operator']} must be an object.")
        feed["headers"] = {
            key: os.getenv(env_name, "")
            for key, env_name in env_headers.items()
            if isinstance(key, str) and isinstance(env_name, str) and os.getenv(env_name)
        }
    return feeds


def _csv_rows(archive: zipfile.ZipFile, name: str) -> list[dict[str, str]]:
    try:
        content = archive.read(name)
    except KeyError:
        return []
    return list(csv.DictReader(io.TextIOWrapper(io.BytesIO(content), encoding="utf-8-sig")))


def _service_runs_on(
    service_id: str,
    service_day: date,
    calendars: dict[str, dict[str, str]],
    exceptions: dict[str, dict[date, int]],
) -> bool:
    if service_day in exceptions.get(service_id, {}):
        return exceptions[service_id][service_day] == 1
    calendar = calendars.get(service_id)
    if not calendar:
        return False
    start = datetime.strptime(calendar["start_date"], "%Y%m%d").date()
    end = datetime.strptime(calendar["end_date"], "%Y%m%d").date()
    weekday = service_day.strftime("%A").lower()
    return start <= service_day <= end and calendar.get(weekday) == "1"


def fetch_schedule(feed: dict, now: datetime | None = None) -> list[dict]:
    """Read the active-day trips from an operator's public GTFS Schedule ZIP."""
    url = feed.get("schedule_url")
    if not url:
        return []
    response = request("GET", url, headers=feed.get("headers", {}), timeout=15.0)
    try:
        archive = zipfile.ZipFile(io.BytesIO(response.content))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"GTFS Schedule for {feed['operator']} is not a valid ZIP.") from exc
    agency = _csv_rows(archive, "agency.txt")
    timezone_name = (agency[0].get("agency_timezone") if agency else None) or "UTC"
    try:
        local_zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown GTFS agency timezone: {timezone_name}") from exc
    current = now or datetime.now(timezone.utc)
    local_now = current.astimezone(local_zone)
    service_day = local_now.date()
    calendars = {row["service_id"]: row for row in _csv_rows(archive, "calendar.txt")}
    exceptions: dict[str, dict[date, int]] = {}
    for item in _csv_rows(archive, "calendar_dates.txt"):
        exceptions.setdefault(item["service_id"], {})[
            datetime.strptime(item["date"], "%Y%m%d").date()
        ] = int(item["exception_type"])
    routes = {row["route_id"]: row for row in _csv_rows(archive, "routes.txt")}
    stops = {row["stop_id"]: row for row in _csv_rows(archive, "stops.txt")}
    trips_by_id: dict[str, list[tuple[date, dict[str, str]]]] = {}
    for row in _csv_rows(archive, "trips.txt"):
        for trip_day in (service_day - timedelta(days=1), service_day):
            if _service_runs_on(row["service_id"], trip_day, calendars, exceptions):
                trips_by_id.setdefault(row["trip_id"], []).append((trip_day, row))
    stop_times: dict[str, list[dict[str, str]]] = {}
    for item in _csv_rows(archive, "stop_times.txt"):
        if item["trip_id"] in trips_by_id:
            stop_times.setdefault(item["trip_id"], []).append(item)

    start = local_now - timedelta(hours=1)
    end = local_now + timedelta(hours=24)
    records = []
    for trip_id, rows in stop_times.items():
        rows.sort(key=lambda item: int(item.get("stop_sequence", 0)))
        if not rows:
            continue
        first, last = rows[0], rows[-1]
        departure = first.get("departure_time") or first.get("arrival_time")
        arrival = last.get("arrival_time") or last.get("departure_time")
        if not departure or not arrival:
            continue
        try:
            dep_parts = [int(value) for value in departure.split(":")]
            arr_parts = [int(value) for value in arrival.split(":")]
        except (ValueError, IndexError) as exc:
            raise ValueError(f"Invalid GTFS stop time for trip {trip_id}.") from exc
        for trip_day, trip in trips_by_id[trip_id]:
            midnight = datetime.combine(trip_day, datetime_time(), local_zone)
            scheduled_departure = midnight + timedelta(
                hours=dep_parts[0], minutes=dep_parts[1], seconds=dep_parts[2]
            )
            scheduled_arrival = midnight + timedelta(
                hours=arr_parts[0], minutes=arr_parts[1], seconds=arr_parts[2]
            )
            if scheduled_arrival < scheduled_departure:
                scheduled_arrival += timedelta(days=1)
            if not start <= scheduled_departure.astimezone(local_zone) <= end:
                continue
            route = routes.get(trip["route_id"], {})
            records.append({
                "record_id": f"{trip_day.isoformat()}:{trip_id}",
                "operator": feed["operator"],
                "trip_id": trip_id,
                "route_id": trip["route_id"],
                "route_name": route.get("route_short_name") or route.get("route_long_name"),
                "origin_stop_id": first["stop_id"],
                "origin": stops.get(first["stop_id"], {}).get("stop_name"),
                "destination_stop_id": last["stop_id"],
                "destination": stops.get(last["stop_id"], {}).get("stop_name"),
                "scheduled_departure": scheduled_departure.isoformat(),
                "scheduled_arrival": scheduled_arrival.isoformat(),
                "status": "SCHEDULED",
                "data_kind": "GTFS_SCHEDULE",
            })
    return records


def _translation(value: Any) -> str | None:
    translations = getattr(value, "translation", [])
    for item in translations:
        text = getattr(item, "text", "")
        if text:
            return text
    return None


def fetch_realtime(url: str, operator: str, headers: dict | None = None) -> dict[str, list[dict]]:
    """Normalize trip updates, service alerts, and vehicle positions in a GTFS-RT feed."""
    response = request("GET", url, headers=headers or {}, timeout=10.0)
    feed = gtfs_realtime_pb2.FeedMessage()
    try:
        feed.ParseFromString(response.content)
    except Exception as exc:
        raise ValueError(f"Invalid GTFS-Realtime protobuf from {operator}.") from exc
    if not feed.HasField("header"):
        raise ValueError(f"GTFS-Realtime feed from {operator} omitted its header.")

    trips, alerts, vehicles = [], [], []
    for entity in feed.entity:
        if entity.HasField("trip_update"):
            update = entity.trip_update
            trip = update.trip
            relationship = trip.schedule_relationship
            delay = update.delay
            if not delay and update.stop_time_update:
                stop_update = update.stop_time_update[0]
                if stop_update.HasField("departure") and stop_update.departure.HasField("delay"):
                    delay = stop_update.departure.delay
                elif stop_update.HasField("arrival") and stop_update.arrival.HasField("delay"):
                    delay = stop_update.arrival.delay
            status = (
                "CANCELLED" if relationship == 3
                else "ADDED" if relationship == 1
                else "DELAYED" if delay > 0
                else "EARLY" if delay < 0
                else "ON_TIME"
            )
            trips.append({
                "record_id": trip.trip_id or entity.id,
                "operator": operator,
                "trip_id": trip.trip_id or None,
                "route_id": trip.route_id or None,
                "start_date": trip.start_date or None,
                "status": status,
                "delay_seconds": delay,
                "data_kind": "GTFS_REALTIME_TRIP_UPDATE",
            })
        if entity.HasField("alert"):
            alert = entity.alert
            selectors = [
                {"route_id": selector.route_id, "stop_id": selector.stop_id}
                for selector in alert.informed_entity
            ]
            alerts.append({
                "record_id": entity.id,
                "operator": operator,
                "header": _translation(alert.header_text),
                "description": _translation(alert.description_text),
                "cause": int(alert.cause),
                "effect": int(alert.effect),
                "informed_entities": selectors,
                "data_kind": "GTFS_REALTIME_ALERT",
            })
        if entity.HasField("vehicle"):
            vehicle = entity.vehicle
            vehicles.append({
                "record_id": vehicle.vehicle.id or entity.id,
                "operator": operator,
                "vehicle_id": vehicle.vehicle.id or None,
                "trip_id": vehicle.trip.trip_id or None,
                "route_id": vehicle.trip.route_id or None,
                "latitude": vehicle.position.latitude if vehicle.HasField("position") else None,
                "longitude": vehicle.position.longitude if vehicle.HasField("position") else None,
                "timestamp": int(vehicle.timestamp) if vehicle.HasField("timestamp") else None,
                "data_kind": "GTFS_REALTIME_VEHICLE_POSITION",
            })
    return {"trips": trips, "alerts": alerts, "vehicles": vehicles}
