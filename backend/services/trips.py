"""Traveler self-service: one traveler's live journey, reached through a private link."""

import json
from datetime import datetime, timedelta, timezone

from backend.core.database import get_conn
from backend.core.rules import load_rules


class TripNotFound(LookupError):
    """The link does not match a booking."""


class TripConflict(ValueError):
    """The request cannot be carried out right now."""


def _arrival(service: dict) -> datetime:
    return service["est_dep"] + timedelta(minutes=service["duration_mins"])


def _service(cur, service_id: str | None) -> dict | None:
    if not service_id:
        return None
    cur.execute(
        """
        SELECT s.*, o.name AS origin_name, d.name AS destination_name
        FROM services s JOIN hubs o ON o.code = s.origin JOIN hubs d ON d.code = s.destination
        WHERE s.id = %s
        """,
        (service_id,),
    )
    return cur.fetchone()


def _describe(service: dict | None) -> dict | None:
    if not service:
        return None
    return {
        "id": service["id"],
        "mode": service["mode"],
        "origin": service["origin"],
        "origin_name": service["origin_name"],
        "destination": service["destination"],
        "destination_name": service["destination_name"],
        "scheduled_departure": service["sched_dep"].isoformat(),
        "departure": service["est_dep"].isoformat(),
        "arrival": _arrival(service).isoformat(),
        "status": service["status"],
    }


def _load(cur, token: str, lock: bool = False) -> tuple[dict, dict | None, bool]:
    """Return the booking, the latest incident that messaged this traveler, and whether a
    newer decision about them is still pending."""
    cur.execute("SELECT * FROM bookings WHERE trip_token = %s", (token,))
    booking = cur.fetchone()
    if not booking:
        raise TripNotFound("This trip link is not valid.")
    who = json.dumps([{"pnr": booking["pnr"]}])
    cur.execute(
        "SELECT * FROM incidents WHERE notifications_json @> %s::jsonb ORDER BY id DESC LIMIT 1"
        + (" FOR UPDATE" if lock else ""),
        (who,),
    )
    incident = cur.fetchone()
    if lock:
        # Approval locks an incident before its bookings, so use the same order here.
        cur.execute("SELECT * FROM bookings WHERE trip_token = %s FOR UPDATE", (token,))
        booking = cur.fetchone()
    cur.execute(
        """
        SELECT 1 FROM incidents
        WHERE status = 'PENDING_APPROVAL' AND impact_json->'passengers' @> %s::jsonb LIMIT 1
        """,
        (who,),
    )
    return booking, incident, cur.fetchone() is not None


def _notification(incident: dict | None, pnr: str) -> dict | None:
    if not incident:
        return None
    return next(note for note in incident["notifications_json"] if note["pnr"] == pnr)


def _unreliable_services(cur) -> set[str]:
    """Services whose shown departure may be wrong because their incident is undecided."""
    cur.execute("SELECT impact_json FROM incidents WHERE status = 'PENDING_APPROVAL'")
    unreliable: set[str] = set()
    for row in cur.fetchall():
        impact = row["impact_json"]
        unreliable.update(impact.get("downstream_turnarounds", []))
        unreliable.update(service["id"] for service in impact["direct_services"])
    return unreliable


def _makes_connection(service: dict, connection: dict | None) -> bool:
    if connection is None:
        return True
    ready = _arrival(service) + timedelta(minutes=load_rules()["connection_mins"])
    return connection["status"] != "CANCELLED" and ready <= connection["est_dep"]


def _search(cur, origin: str, destination: str, exclude: list[str], earliest: datetime) -> list[dict]:
    cur.execute(
        """
        SELECT s.*, o.name AS origin_name, d.name AS destination_name
        FROM services s JOIN hubs o ON o.code = s.origin JOIN hubs d ON d.code = s.destination
        WHERE s.origin = %s AND s.destination = %s AND NOT (s.id = ANY(%s))
          AND s.status != 'CANCELLED' AND s.booked < s.capacity AND s.est_dep >= %s
        """,
        (origin, destination, exclude, earliest),
    )
    return cur.fetchall()


def _options(cur, current: dict, connection: dict | None) -> list[dict]:
    """Everything the traveler may choose. Each option says what it would replace:
    "service" the current service, "connection" the onward one, "direct" both."""
    earliest = datetime.now(timezone.utc) + timedelta(minutes=load_rules()["rebook_lead_mins"])
    found = [
        {**service, "kind": "service"}
        for service in _search(
            cur, current["origin"], current["destination"], [current["id"]], earliest
        )
        if _makes_connection(service, connection)
    ]
    if connection:
        taken = [current["id"], connection["id"]]
        reachable = _arrival(current) + timedelta(minutes=load_rules()["connection_mins"])
        final = connection["destination"]
        found += [
            {**service, "kind": "connection"}
            for service in _search(
                cur, current["destination"], final, taken, max(earliest, reachable)
            )
        ]
        found += [
            {**service, "kind": "direct"}
            for service in _search(cur, current["origin"], final, taken, earliest)
        ]
    unreliable = _unreliable_services(cur)
    return sorted(
        (service for service in found if service["id"] not in unreliable),
        key=lambda service: (_arrival(service), service["id"]),
    )


def _changes_closed(current: dict, note: dict | None, updating: bool) -> str | None:
    if note is None:
        return "Your journey is not affected by a disruption."
    if updating:
        return "We are preparing an update to your journey. Other options will return shortly."
    if current["status"] == "CANCELLED" or current["est_dep"] <= datetime.now(timezone.utc):
        return "Your service has departed or been cancelled. Please ask for help."
    return None


def get_trip(token: str) -> dict:
    with get_conn() as conn:
        with conn.cursor() as cur:
            booking, incident, updating = _load(cur, token)
            note = _notification(incident, booking["pnr"])
            current = _service(cur, booking["service_id"])
            connection = _service(cur, booking["connecting_service_id"])
            closed = _changes_closed(current, note, updating)
            options = [] if closed else _options(cur, current, connection)
            return {
                "data_status": "SIMULATED",
                "pnr": booking["pnr"],
                "passenger_name": booking["passenger_name"],
                "tier": booking["tier"],
                "special_need": booking["special_need"],
                "affected": note is not None,
                "updating": updating,
                "reason": incident["work_order_json"]["title"] if incident else None,
                "message": note["message"] if note else None,
                "response": note.get("response") if note else None,
                "help_message": note.get("help_message") if note else None,
                "current": _describe(current),
                "original": _describe(
                    _service(cur, note.get("original_service")) if note else None
                ),
                "connection": _describe(connection),
                "original_connection": note.get("original_connection") if note else None,
                "connection_ok": _makes_connection(current, connection) if connection else None,
                "changes_closed": closed,
                "options": [
                    {**_describe(service), "kind": service["kind"]} for service in options
                ],
            }


def _save_response(cur, incident: dict, pnr: str, **changes) -> None:
    notes = incident["notifications_json"]
    for note in notes:
        if note["pnr"] == pnr:
            note.update(changes, responded_at=datetime.now(timezone.utc).isoformat())
    cur.execute(
        "UPDATE incidents SET notifications_json = %s::jsonb WHERE id = %s",
        (json.dumps(notes), incident["id"]),
    )


def _require_affected(incident: dict | None) -> None:
    if incident is None:
        raise TripConflict("Your journey is not affected by a disruption.")


def accept_trip(token: str) -> dict:
    with get_conn() as conn:
        with conn.cursor() as cur:
            booking, incident, updating = _load(cur, token, lock=True)
            _require_affected(incident)
            if updating:
                raise TripConflict("We are preparing an update. Please review it before accepting.")
            _save_response(
                cur, incident, booking["pnr"], response="accepted", confirmed=True
            )
    return get_trip(token)


def request_help(token: str, message: str) -> dict:
    with get_conn() as conn:
        with conn.cursor() as cur:
            booking, incident, _ = _load(cur, token, lock=True)
            _require_affected(incident)
            _save_response(
                cur, incident, booking["pnr"],
                response="help", confirmed=False, help_message=message.strip(),
            )
    return get_trip(token)


def change_trip(token: str, service_id: str, kind: str = "service") -> dict:
    """Apply one option, using the same rules that produced the list."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            booking, incident, updating = _load(cur, token, lock=True)
            _require_affected(incident)
            # Lock in a fixed order so two travelers swapping services cannot block each other.
            cur.execute(
                "SELECT id FROM services WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
                ([booking["service_id"], booking["connecting_service_id"], service_id],),
            )
            cur.fetchall()
            current = _service(cur, booking["service_id"])
            connection = _service(cur, booking["connecting_service_id"])
            closed = _changes_closed(current, _notification(incident, booking["pnr"]), updating)
            if closed:
                raise TripConflict(closed)
            if (service_id, kind) not in {
                (option["id"], option["kind"]) for option in _options(cur, current, connection)
            }:
                raise TripConflict("That service is no longer available. Please choose another.")
            cur.execute("UPDATE services SET booked = booked + 1 WHERE id = %s", (service_id,))
            new_service = current["id"] if kind == "connection" else service_id
            new_connection = {
                "service": booking["connecting_service_id"], "connection": service_id, "direct": None,
            }[kind]
            released = {
                "service": [current["id"]],
                "connection": [booking["connecting_service_id"]],
                "direct": [current["id"], booking["connecting_service_id"]],
            }[kind]
            cur.execute(
                "UPDATE services SET booked = GREATEST(0, booked - 1) WHERE id = ANY(%s)",
                (released,),
            )
            cur.execute(
                "UPDATE bookings SET service_id = %s, connecting_service_id = %s, "
                "status = 'REBOOKED' WHERE pnr = %s",
                (new_service, new_connection, booking["pnr"]),
            )
            _save_response(
                cur, incident, booking["pnr"],
                response="changed", confirmed=True,
                new_service=new_service, new_connection=new_connection, chosen_service=service_id,
            )
    return get_trip(token)


def mark_helped(incident_id: int, pnr: str) -> None:
    """The controller records that a help request has been dealt with."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM incidents WHERE id = %s FOR UPDATE", (incident_id,))
            incident = cur.fetchone()
            if not incident:
                raise TripNotFound("Incident not found")
            note = next((n for n in incident["notifications_json"] if n["pnr"] == pnr), None)
            if note is None or note.get("response") != "help":
                raise TripConflict("This traveler has no open help request.")
            _save_response(cur, incident, pnr, response="helped")
