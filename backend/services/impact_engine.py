"""Cascading impact analysis for any hub, mode (AIR/RAIL), and outage window."""

import math
from datetime import datetime, timedelta, timezone

from backend.core.database import get_conn
from backend.core.rules import load_rules


def _minutes(delta: timedelta) -> int:
    return max(0, math.ceil(delta.total_seconds() / 60))


def project_departures(
    direct_ids: set[str],
    services: list[dict],
    outage_end: datetime,
    turnaround_mins: dict[str, int],
) -> dict[str, datetime]:
    """Project departures after the outage, following each vehicle through its later legs.

    Direct services wait until the outage ends. A later leg slips only when its vehicle
    arrives too late to turn around, so spare time in the rotation absorbs the delay.
    """
    by_vehicle: dict[str, list[dict]] = {}
    for service in services:
        by_vehicle.setdefault(service["vehicle_id"], []).append(service)

    projected: dict[str, datetime] = {}
    for legs in by_vehicle.values():
        previous = None
        for leg in sorted(legs, key=lambda item: item["est_dep"]):
            if previous is None and leg["id"] not in direct_ids:
                continue  # Flown before the disruption reached this vehicle.
            departure = leg["est_dep"]
            if leg["id"] in direct_ids:
                departure = max(departure, outage_end)
            if previous is not None and previous["destination"] == leg["origin"]:
                ready = projected[previous["id"]] + timedelta(
                    minutes=previous["duration_mins"] + turnaround_mins[leg["mode"]]
                )
                departure = max(departure, ready)
            projected[leg["id"]] = departure
            previous = leg
    return projected


def analyze_impact(
    hub: str,
    outage_mins: int,
    mode: str = "AIR",
    reference_time: datetime | None = None,
) -> dict:
    """Calculate direct delays, vehicle knock-ons, missed connections, and crew timeouts."""
    rules = load_rules()
    connection_time = timedelta(minutes=rules["connection_mins"])
    start = reference_time or datetime.now(timezone.utc)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    outage_end = start + timedelta(minutes=outage_mins)

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM services
                WHERE origin = %s AND mode = %s AND status != 'CANCELLED'
                  AND est_dep >= %s AND est_dep < %s
                ORDER BY est_dep, id
                """,
                (hub, mode, start - timedelta(minutes=15), outage_end),
            )
            direct = cur.fetchall()
            direct_ids = [service["id"] for service in direct]

            cur.execute(
                "SELECT * FROM services WHERE vehicle_id = ANY(%s) AND status != 'CANCELLED'",
                ([service["vehicle_id"] for service in direct],),
            )
            rotations = cur.fetchall()
            projected = project_departures(
                set(direct_ids), rotations, outage_end, rules["turnaround_mins"]
            )

            cur.execute(
                """
                SELECT b.*, c.est_dep AS connection_dep, c.status AS connection_status
                FROM bookings b
                LEFT JOIN services c ON c.id = b.connecting_service_id
                WHERE b.service_id = ANY(%s)
                ORDER BY b.pnr
                """,
                (direct_ids,),
            )
            passengers = cur.fetchall()

            cur.execute(
                "SELECT * FROM crew WHERE crew_id = ANY(%s)",
                ([service["crew_id"] for service in direct],),
            )
            crew_by_id = {crew["crew_id"]: crew for crew in cur.fetchall()}

            cur.execute(
                """
                SELECT crew_id, name, duty_remaining_mins FROM crew
                WHERE home_hub = %s AND mode = %s AND status = 'STANDBY'
                ORDER BY crew_id
                """,
                (hub, mode),
            )
            standby = cur.fetchall()

            cur.execute(
                """
                SELECT COUNT(*) AS cnt FROM services
                WHERE origin = %s AND mode = %s AND status != 'CANCELLED' AND est_dep >= %s
                """,
                (hub, mode, start),
            )
            upcoming = cur.fetchone()["cnt"]

    direct_by_id = {service["id"]: service for service in direct}

    missed = []
    for passenger in passengers:
        if not passenger["connecting_service_id"]:
            continue
        service = direct_by_id[passenger["service_id"]]
        arrival = projected[service["id"]] + timedelta(minutes=service["duration_mins"])
        if (
            passenger["connection_status"] == "CANCELLED"
            or arrival + connection_time > passenger["connection_dep"]
        ):
            missed.append(passenger["pnr"])

    crew_timeouts = []
    for service in direct:
        crew = crew_by_id.get(service["crew_id"])
        # Waiting counts as duty, measured from the scheduled departure.
        needed = service["duration_mins"] + _minutes(
            projected[service["id"]] - service["sched_dep"]
        )
        if crew and needed > crew["duty_remaining_mins"]:
            crew_timeouts.append({
                "crew_id": crew["crew_id"],
                "name": crew["name"],
                "service_id": service["id"],
                "duty_remaining_mins": crew["duty_remaining_mins"],
                "needed_mins": needed,
            })

    next_leg = {}
    for service in direct:
        later = [
            leg for leg in rotations
            if leg["vehicle_id"] == service["vehicle_id"] and leg["est_dep"] > service["est_dep"]
        ]
        next_leg[service["id"]] = min(later, key=lambda leg: leg["est_dep"])["id"] if later else None

    downstream = [
        {
            "id": leg["id"],
            "origin": leg["origin"],
            "destination": leg["destination"],
            "delay_mins": _minutes(projected[leg["id"]] - leg["est_dep"]),
            "est_dep": leg["est_dep"].isoformat(),
            "new_dep": projected[leg["id"]].isoformat(),
        }
        for leg in sorted(rotations, key=lambda item: item["est_dep"])
        if leg["id"] not in direct_by_id
        and projected.get(leg["id"], leg["est_dep"]) > leg["est_dep"]
    ]

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM bookings WHERE service_id = ANY(%s)",
                ([leg["id"] for leg in downstream],),
            )
            knock_on_passengers = cur.fetchone()["cnt"]

    impact = {
        "hub": hub,
        "mode": mode,
        "outage_mins": outage_mins,
        "outage_start": start.isoformat(),
        "outage_end": outage_end.isoformat(),
        "direct_services": [
            {
                "id": service["id"],
                "mode": service["mode"],
                "origin": service["origin"],
                "destination": service["destination"],
                "booked": service["booked"],
                "capacity": service["capacity"],
                "crew_id": service["crew_id"],
                "duration_mins": service["duration_mins"],
                "sched_dep": service["sched_dep"].isoformat(),
                "est_dep": service["est_dep"].isoformat(),
                "new_dep": projected[service["id"]].isoformat(),
                "delay_mins": _minutes(projected[service["id"]] - service["est_dep"]),
                "total_delay_mins": _minutes(projected[service["id"]] - service["sched_dep"]),
                "next_leg": next_leg[service["id"]],
            }
            for service in direct
        ],
        "downstream_turnarounds": [leg["id"] for leg in downstream],
        "downstream_delays": downstream,
        "knock_on_passengers": knock_on_passengers,
        "total_passengers": len(passengers),
        "vip_count": sum(p["tier"] == "VIP" for p in passengers),
        "wheelchair_count": sum(p["special_need"] == "WHEELCHAIR" for p in passengers),
        "missed_connections_count": len(missed),
        "missed_connection_pnrs": missed,
        "passengers": [
            {
                "pnr": p["pnr"],
                "passenger_name": p["passenger_name"],
                "tier": p["tier"],
                "special_need": p["special_need"],
                "service_id": p["service_id"],
                "connecting_service_id": p["connecting_service_id"],
                "misses_connection": p["pnr"] in missed,
            }
            for p in passengers
        ],
        "crew_timeouts": crew_timeouts,
        "standby_crew_available": [crew["crew_id"] for crew in standby],
        "standby_crew": [dict(crew) for crew in standby],
    }
    if not direct:
        impact["note"] = (
            f"No {mode} departures from {hub} fall inside this outage window, "
            "so no recovery decision is needed."
            if upcoming
            else f"The timetable has no upcoming {mode} departures from {hub}. "
            "Reset the demo workspace to refresh the schedule."
        )
    return impact
