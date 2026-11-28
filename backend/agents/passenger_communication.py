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

    with get_conn() as conn:

        with conn.cursor() as cur:

            cur.execute(
                """
                SELECT b.pnr, b.passenger_name, b.tier,
                       b.special_need, b.service_id,
                       s.origin, s.destination
                FROM bookings b
                JOIN services s ON s.id = b.service_id
                WHERE b.service_id = ANY(%s)
                  AND b.status != 'REBOOKED'
                ORDER BY b.pnr
                """,
                (direct_ids or [""],),
            )

            passengers = [
                dict(row)
                for row in cur.fetchall()
            ]

    rebookings = {
        item["pnr"]: item
        for item in chosen_plan["mutations"]["rebook_pax"]
    }

    if not passengers:
        return []

    passenger_refs = {
        passenger["pnr"]: f"TRAVELER_{index + 1}"
        for index, passenger in enumerate(passengers)
    }

    messages_by_pnr = {}

    for passenger in passengers:

        pnr = passenger["pnr"]

        rebooking = rebookings.get(pnr)

        if rebooking:

            action = (
                "You have been rebooked to an "
                f"alternative {rebooking['to_mode']} service."
            )

        else:

            action = (
                "Your current service is delayed by "
                f"approximately {impact['outage_mins']} minutes."
            )

        messages_by_pnr[passenger_refs[pnr]] = (
            f"We’re sorry: an operational disruption at {hub} "
            f"affects your journey. {action} "
            "Please check the latest service updates before travelling."
        )

    notifications = []

    for passenger in passengers:

        rebooking = rebookings.get(passenger["pnr"])

        notifications.append({
            "pnr": passenger["pnr"],
            "passenger_name": passenger["passenger_name"],
            "badge": (
                "Wheelchair Assist"
                if passenger["special_need"] == "WHEELCHAIR"
                else passenger["tier"]
            ),
            "channel": "In-app",
            "new_service": (
                rebooking["to_service"]
                if rebooking
                else passenger["service_id"]
            ),
            "message": messages_by_pnr[
                passenger_refs[passenger["pnr"]]
            ],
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