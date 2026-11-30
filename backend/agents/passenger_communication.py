"""Agent 5: Passenger Communication Agent."""

from backend.core.database import get_conn


def draft_traveler_messages(
    chosen_plan: dict,
    impact: dict,
    work_order: dict
) -> list[dict]:
    """Generate passenger alerts from the approved recovery plan."""

    hub = impact["hub"]

    direct_ids = [
        service["id"]
        for service in impact["direct_services"]
    ]

    # Later services that slip only because their vehicle arrives late.
    knock_on = {
        leg["id"]: leg["delay_mins"]
        for leg in impact.get("downstream_delays", [])
    }

    with get_conn() as conn:

        with conn.cursor() as cur:

            cur.execute(
                """
                SELECT b.pnr, b.passenger_name, b.tier,
                       b.special_need, b.service_id, b.connecting_service_id,
                       b.trip_token, h.name AS destination_name
                FROM bookings b
                JOIN services s ON s.id = b.service_id
                JOIN hubs h ON h.code = s.destination
                WHERE b.service_id = ANY(%s)
                ORDER BY b.pnr
                """,
                (direct_ids + list(knock_on),),
            )

            passengers = [
                dict(row)
                for row in cur.fetchall()
            ]

            cur.execute("SELECT code, name FROM hubs")

            hub_names = {
                row["code"]: row["name"]
                for row in cur.fetchall()
            }

    rebookings = {
        item["pnr"]: item
        for item in chosen_plan["mutations"]["rebook_pax"]
    }

    onward = {
        item["pnr"]: {**item, "destination_name": hub_names[item["destination"]]}
        for item in chosen_plan["mutations"].get("onward_pax", [])
    }

    if not passengers:
        return []

    delays = {
        service["id"]: service["total_delay_mins"]
        for service in impact["direct_services"]
    }

    missed = set(impact["missed_connection_pnrs"])
    reason = work_order["title"].lower()
    notifications = []

    for passenger in passengers:
        pnr = passenger["pnr"]
        service_id = passenger["service_id"]
        rebooking = rebookings.get(pnr)
        next_leg = onward.get(pnr)
        direct = next_leg is not None and next_leg["kind"] == "direct"
        vehicle = "train" if impact["mode"] == "RAIL" else "flight"
        destination = passenger["destination_name"].removesuffix(" Hub")

        if service_id in knock_on:
            parts = [
                f"Hi {passenger['passenger_name'].split()[0]}, your {vehicle} {service_id} "
                f"to {destination} is about {knock_on[service_id]} minutes late, because its "
                f"vehicle was delayed by a disruption at {hub}. You keep your seat."
            ]
        else:
            parts = [
                f"Hi {passenger['passenger_name'].split()[0]}, your {vehicle} {service_id} "
                f"to {destination} is disrupted at {hub} ({reason})."
            ]
        if service_id in knock_on:
            pass
        elif rebooking:
            new_vehicle = "train" if rebooking["to_mode"] == "RAIL" else "flight"
            parts.append(f"We have moved you to {new_vehicle} {rebooking['to_service']}.")
        elif direct:
            new_vehicle = "train" if next_leg["mode"] == "RAIL" else "flight"
            final = next_leg["destination_name"].removesuffix(" Hub")
            parts.append(
                f"You would miss your connection {passenger['connecting_service_id']}, so we have "
                f"booked you on {new_vehicle} {next_leg['to_service']} direct to {final} instead."
            )
        else:
            parts.append(
                f"You keep your seat, and it is now about {delays[service_id]} minutes late."
            )
        if next_leg and not direct:
            parts.append(
                f"You would miss your connection {passenger['connecting_service_id']}, so we have "
                f"moved you to {next_leg['to_service']}."
            )
        elif (
            passenger["connecting_service_id"] and not direct and service_id not in knock_on
        ):
            if rebooking or pnr not in missed:
                parts.append(
                    f"Your connection {passenger['connecting_service_id']} is still possible."
                )
            else:
                parts.append(
                    f"You will miss your connection {passenger['connecting_service_id']}. "
                    "Ask for help on your trip page."
                )
        if passenger["special_need"] == "WHEELCHAIR":
            parts.append("Your wheelchair assistance request stays on your booking.")

        notifications.append({
            "pnr": pnr,
            "passenger_name": passenger["passenger_name"],
            "badge": (
                "Wheelchair Assist"
                if passenger["special_need"] == "WHEELCHAIR"
                else passenger["tier"]
            ),
            "channel": "In-app",
            "original_service": service_id,
            "new_service": (
                rebooking["to_service"] if rebooking
                else next_leg["to_service"] if direct
                else service_id
            ),
            "original_connection": passenger["connecting_service_id"],
            "new_connection": (
                next_leg["to_service"] if next_leg and not direct
                else None if direct
                else passenger["connecting_service_id"]
            ),
            "message": " ".join(parts),
            "trip_token": passenger["trip_token"],
            "response": None,
            "confirmed": False,
        })

    return notifications


def passenger_communication_node(state: dict) -> dict:
    """Create passenger notifications after controller approval."""

    option = state.get("approved_option", "A")

    chosen = next(
        (
            plan
            for plan in state["plans"]
            if plan["option"] == option
        ),
        state["plans"][0],
    )

    notifications = draft_traveler_messages(
        chosen,
        state["impact"],
        state["work_order"],
    )

    trace = list(state.get("agent_trace", []))

    trace.append({
        "agent": "Passenger Communication Agent",
        "action": (
            f"Generated {len(notifications)} personalized "
            f"in-app traveler notifications for Plan {option}."
        ),
    })

    return {
        "notifications": notifications,
        "agent_trace": trace,
    }