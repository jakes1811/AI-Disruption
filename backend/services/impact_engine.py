"""Generic cascading impact analyzer: works for any hub, mode (AIR/RAIL), and time window."""

from datetime import datetime, timedelta, timezone
from backend.core.database import get_conn


def analyze_impact(
    hub: str,
    outage_mins: int,
    mode: str = "AIR",
    reference_time: datetime | None = None,
) -> dict:
    """Query Postgres to compute direct delays, turnarounds, missed connections, and crew timeouts."""
    ref = reference_time or datetime.now(timezone.utc)
    window_start = ref - timedelta(minutes=15)
    cutoff = ref + timedelta(minutes=outage_mins)

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM services
                WHERE origin = %s AND mode = %s
                  AND status != 'CANCELLED'
                  AND est_dep BETWEEN %s AND %s
                ORDER BY est_dep
                """,
                (hub, mode, window_start, cutoff),
            )
            direct_services = cur.fetchall()
            direct_ids = [s["id"] for s in direct_services]
            vehicle_ids = list({s["vehicle_id"] for s in direct_services})

            downstream_services = []
            if vehicle_ids:
                cur.execute(
                    """
                    SELECT * FROM services
                    WHERE vehicle_id = ANY(%s) AND NOT (id = ANY(%s))
                      AND status != 'CANCELLED'
                    ORDER BY est_dep
                    """,
                    (vehicle_ids, direct_ids),
                )
                downstream_services = cur.fetchall()

            affected_pax = []
            missed_connections = []
            if direct_ids:
                cur.execute(
                    """
                    SELECT b.*,
                           s1.est_dep AS leg1_dep, s1.duration_mins AS leg1_dur,
                           s2.est_dep AS leg2_dep
                    FROM bookings b
                    JOIN services s1 ON b.service_id = s1.id
                    LEFT JOIN services s2 ON b.connecting_service_id = s2.id
                    WHERE b.service_id = ANY(%s) AND b.status != 'REBOOKED'
                    """,
                    (direct_ids,),
                )
                affected_pax = cur.fetchall()
                for p in affected_pax:
                    if p["connecting_service_id"] and p["leg2_dep"]:
                        new_arrival = p["leg1_dep"] + timedelta(minutes=p["leg1_dur"] + outage_mins)
                        if new_arrival + timedelta(minutes=25) > p["leg2_dep"]:
                            missed_connections.append(p["pnr"])

            crew_ids = list({s["crew_id"] for s in direct_services})
            crew_timeouts = []
            if crew_ids:
                cur.execute("SELECT * FROM crew WHERE crew_id = ANY(%s)", (crew_ids,))
                crew_map = {c["crew_id"]: c for c in cur.fetchall()}
                for s in direct_services:
                    c = crew_map.get(s["crew_id"])
                    if c and (outage_mins + s["duration_mins"]) > c["duty_remaining_mins"]:
                        crew_timeouts.append({
                            "crew_id": c["crew_id"],
                            "name": c["name"],
                            "service_id": s["id"],
                            "duty_remaining_mins": c["duty_remaining_mins"],
                            "needed_mins": outage_mins + s["duration_mins"],
                        })

            cur.execute(
                "SELECT * FROM crew WHERE home_hub = %s AND mode = %s AND status = 'STANDBY'",
                (hub, mode),
            )
            standby_crew = cur.fetchall()

    vips = [p for p in affected_pax if p["tier"] == "VIP"]
    wheelchairs = [p for p in affected_pax if p["special_need"] == "WHEELCHAIR"]

    return {
        "hub": hub,
        "mode": mode,
        "outage_mins": outage_mins,
        "direct_services": [
            {
                "id": s["id"],
                "mode": s["mode"],
                "origin": s["origin"],
                "destination": s["destination"],
                "booked": s["booked"],
                "capacity": s["capacity"],
                "crew_id": s["crew_id"],
                "est_dep": s["est_dep"].isoformat(),
            }
            for s in direct_services
        ],
        "downstream_turnarounds": [s["id"] for s in downstream_services],
        "total_passengers": len(affected_pax),
        "vip_count": len(vips),
        "wheelchair_count": len(wheelchairs),
        "missed_connections_count": len(missed_connections),
        "missed_connection_pnrs": missed_connections,
        "crew_timeouts": crew_timeouts,
        "standby_crew_available": [c["crew_id"] for c in standby_crew],
    }
