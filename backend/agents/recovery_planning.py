"""AI recovery planning constrained by live schedule, booking, and crew inventory."""

import json
from datetime import timedelta

from backend.core.database import get_conn
from backend.core.llm import generate_json

RECOVERY_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "plans": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "rationale": {"type": "string"},
                    "confidence_pct": {"type": "integer"},
                    "estimated_cost_usd": {"type": "integer"},
                    "avg_delay_mins": {"type": "integer"},
                    "pax_saved_pct": {"type": "integer"},
                    "rebookings": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "cohort_ref": {"type": "string"},
                                "alternate_ref": {"type": "string"},
                                "count": {"type": "integer"},
                            },
                            "required": ["cohort_ref", "alternate_ref", "count"],
                            "additionalProperties": False,
                        },
                    },
                    "cancel_service_refs": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "crew_swaps": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "disrupted_service_ref": {"type": "string"},
                                "standby_crew_ref": {"type": "string"},
                            },
                            "required": ["disrupted_service_ref", "standby_crew_ref"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": [
                    "title",
                    "rationale",
                    "confidence_pct",
                    "estimated_cost_usd",
                    "avg_delay_mins",
                    "pax_saved_pct",
                    "rebookings",
                    "cancel_service_refs",
                    "crew_swaps",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": ["plans"],
    "additionalProperties": False,
}


def _build_traveler_cohorts(
    passengers: dict[str, dict],
    feasible_alternates: dict[str, set[str]],
    direct_service_refs: dict[str, str],
) -> tuple[dict[str, dict], dict[str, int]]:
    """Group passengers with identical service, priority, assistance, and eligible alternates."""
    grouped: dict[tuple[str, str, str, tuple[str, ...]], list[str]] = {}
    rebookable_by_service: dict[str, int] = {}

    for pnr, passenger in passengers.items():
        elig = tuple(sorted(feasible_alternates.get(pnr, set())))
        if not elig:
            continue
        rebookable_by_service[passenger["service_id"]] = (
            rebookable_by_service.get(passenger["service_id"], 0) + 1
        )
        key = (
            passenger["service_id"],
            passenger["tier"],
            passenger["special_need"],
            elig,
        )
        grouped.setdefault(key, []).append(pnr)

    def _sort_key(item: tuple[tuple[str, str, str, tuple[str, ...]], list[str]]):
        (service_id, tier, special_need, elig), _ = item
        return (
            0 if tier == "VIP" else 1,
            0 if special_need == "WHEELCHAIR" else 1,
            direct_service_refs.get(service_id, service_id),
            elig,
        )

    cohorts: dict[str, dict] = {}
    for index, ((service_id, tier, special_need, elig), pnrs) in enumerate(
        sorted(grouped.items(), key=_sort_key), start=1
    ):
        ref = f"C{index}"
        cohorts[ref] = {
            "ref": ref,
            "service_id": service_id,
            "service_ref": direct_service_refs[service_id],
            "priority": tier,
            "assistance": special_need,
            "eligible": list(elig),
            "pnrs": pnrs,
            "count": len(pnrs),
        }

    return cohorts, rebookable_by_service


def _validate_plan(
    proposal: dict,
    option: str,
    impact: dict,
    passengers: dict,
    alternates: dict,
    cohorts: dict[str, dict],
    alternate_refs: dict[str, str],
    direct_service_refs: dict[str, str],
    crew_refs: dict[str, str],
    crew_timeouts: set[str],
    standby_crew: set[str],
) -> dict:
    if not isinstance(proposal, dict):
        raise ValueError(f"Recovery agent returned an invalid Plan {option}.")
    title = proposal.get("title")
    rationale = proposal.get("rationale")
    if not isinstance(title, str) or not title.strip() or not isinstance(rationale, str) or not rationale.strip():
        raise ValueError(f"Recovery agent omitted Plan {option} title or rationale.")
    try:
        confidence = int(proposal["confidence_pct"])
        estimated_cost = int(proposal["estimated_cost_usd"])
        average_delay = int(proposal["avg_delay_mins"])
        passengers_saved = int(proposal["pax_saved_pct"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Recovery agent returned invalid Plan {option} estimates.") from exc
    if not 0 <= confidence <= 100 or estimated_cost < 0 or average_delay < 0 or not 0 <= passengers_saved <= 100:
        raise ValueError(f"Recovery agent returned out-of-range Plan {option} estimates.")

    rebookings = proposal.get("rebookings", [])
    cancellation_refs = proposal.get("cancel_service_refs", [])
    crew_swaps_input = proposal.get("crew_swaps", [])
    if not isinstance(rebookings, list) or not isinstance(cancellation_refs, list) or not isinstance(crew_swaps_input, list):
        raise ValueError(f"Recovery agent returned invalid Plan {option} actions.")
    if any(not isinstance(service_ref, str) for service_ref in cancellation_refs):
        raise ValueError(f"Plan {option} contains an invalid cancellation reference.")
    cancellations = [direct_service_refs.get(service_ref) for service_ref in cancellation_refs]
    if any(service_id is None for service_id in cancellations):
        raise ValueError(f"Plan {option} references an unknown disrupted service.")

    available_seats = {service_id: details["free_seats"] for service_id, details in alternates.items()}
    direct_ids = {service["id"] for service in impact["direct_services"]}
    remaining_pnrs_by_cohort = {ref: list(info["pnrs"]) for ref, info in cohorts.items()}
    selected_pnrs = set()
    safe_rebookings = []

    for action in rebookings:
        if not isinstance(action, dict):
            raise ValueError(f"Plan {option} contains an invalid cohort rebooking.")
        cohort_ref = action.get("cohort_ref")
        alternate_ref = action.get("alternate_ref")
        raw_count = action.get("count")
        if not isinstance(cohort_ref, str) or not isinstance(alternate_ref, str):
            raise ValueError(f"Plan {option} contains invalid opaque references.")
        try:
            count = int(raw_count)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Plan {option} contains an invalid rebooking count.") from exc
        if count <= 0:
            raise ValueError(f"Plan {option} rebooking count must be positive.")

        cohort = cohorts.get(cohort_ref)
        service_id = alternate_refs.get(alternate_ref)
        if cohort is None or service_id not in alternates:
            raise ValueError(f"Plan {option} references an unknown cohort or alternate service.")
        if alternate_ref not in cohort["eligible"]:
            raise ValueError(
                f"Plan {option} uses an alternate not listed as eligible for {cohort_ref}."
            )
        remaining_pnrs = remaining_pnrs_by_cohort[cohort_ref]
        if count > len(remaining_pnrs):
            raise ValueError(
                f"Plan {option} allocates {count} travelers from {cohort_ref}, exceeding {len(remaining_pnrs)} remaining."
            )

        alternate = alternates[service_id]
        if available_seats[service_id] < count:
            raise ValueError(f"Plan {option} exceeds seat capacity on {alternate_ref}.")

        allocated_pnrs = remaining_pnrs[:count]
        remaining_pnrs_by_cohort[cohort_ref] = remaining_pnrs[count:]
        available_seats[service_id] -= count

        for pnr in allocated_pnrs:
            passenger = passengers[pnr]
            if passenger["destination"] != alternate["destination"]:
                raise ValueError(f"Plan {option} violates route constraints.")
            if pnr in selected_pnrs:
                raise ValueError(f"Plan {option} rebooks a passenger more than once.")
            selected_pnrs.add(pnr)
            safe_rebookings.append({
                "pnr": pnr,
                "passenger_name": passenger["passenger_name"],
                "tier": passenger["tier"],
                "special_need": passenger["special_need"],
                "from_service": passenger["service_id"],
                "to_service": service_id,
                "to_mode": alternate["mode"],
            })

    if len(cancellations) != len(set(cancellations)) or any(service_id not in direct_ids for service_id in cancellations):
        raise ValueError(f"Plan {option} attempts to cancel a service outside the disruption.")
    if any(
        passenger["service_id"] == service_id and passenger["pnr"] not in selected_pnrs
        for service_id in cancellations
        for passenger in passengers.values()
    ):
        raise ValueError(f"Plan {option} cancels a service without rebooking every affected passenger.")

    safe_swaps = []
    used_crew = set()
    for swap in crew_swaps_input:
        if not isinstance(swap, dict):
            raise ValueError(f"Plan {option} contains an invalid crew swap.")
        service_ref, crew_ref = swap.get("disrupted_service_ref"), swap.get("standby_crew_ref")
        if not isinstance(service_ref, str) or not isinstance(crew_ref, str):
            raise ValueError(f"Plan {option} contains invalid crew references.")
        service_id = direct_service_refs.get(service_ref)
        crew_id = crew_refs.get(crew_ref)
        if service_id not in crew_timeouts or crew_id not in standby_crew or crew_id in used_crew:
            raise ValueError(f"Plan {option} violates crew assignment constraints.")
        used_crew.add(crew_id)
        safe_swaps.append({"service_id": service_id, "new_crew_id": crew_id})

    delay_services = [
        {"id": service_id, "delay_mins": impact["outage_mins"]}
        for service_id in direct_ids
        if service_id not in cancellations
    ]
    rerouted = len(safe_rebookings)

    return {
        "option": option,
        "title": title.strip(),
        "metrics": {
            "estimated_cost_usd": estimated_cost,
            "avg_delay_mins": average_delay,
            "pax_saved_pct": passengers_saved,
            "pax_rerouted": rerouted,
            "crew_violations": max(0, len(crew_timeouts) - len(safe_swaps)),
        },
        "confidence_pct": confidence,
        "tradeoff_explanation": rationale.strip(),
        "mutations": {
            "rebook_pax": safe_rebookings,
            "delay_services": delay_services,
            "cancel_services": cancellations,
            "crew_swaps": safe_swaps,
        },
    }


def generate_plans(hub: str, impact: dict, fault: dict) -> list[dict]:
    """Ask Ollama for competing recovery strategies, then enforce hard operational constraints."""
    direct_ids = [service["id"] for service in impact["direct_services"]]
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT b.pnr, b.passenger_name, b.tier, b.special_need, b.service_id,
                       s.destination, s.est_dep AS source_departure,
                       c.est_dep AS connection_departure
                FROM bookings b
                JOIN services s ON s.id = b.service_id
                LEFT JOIN services c ON c.id = b.connecting_service_id
                WHERE b.service_id = ANY(%s) AND b.status != 'REBOOKED'
                ORDER BY b.pnr
                """,
                (direct_ids or [""],),
            )
            passengers = {row["pnr"]: dict(row) for row in cur.fetchall()}
            cur.execute(
                """
                SELECT id, mode, destination, capacity - booked AS free_seats,
                       est_dep, duration_mins
                FROM services
                WHERE origin = %s AND status = 'ON_TIME'
                  AND (capacity - booked) > 0
                  AND NOT (id = ANY(%s))
                ORDER BY est_dep
                """,
                (hub, direct_ids or [""],),
            )
            rows = cur.fetchall()

    affected_destinations = {
        service["destination"] for service in impact["direct_services"]
    }
    alternates = {
        row["id"]: dict(row)
        for row in rows
        if row["destination"] in affected_destinations
    }
    alternate_refs = {
        service_id: f"A{index + 1}" for index, service_id in enumerate(alternates)
    }
    direct_service_refs = {
        service["id"]: f"D{index + 1}"
        for index, service in enumerate(impact["direct_services"])
    }
    crew_refs = {
        crew_id: f"S{index + 1}"
        for index, crew_id in enumerate(impact["standby_crew_available"])
    }
    feasible_alternates: dict[str, set[str]] = {}
    for pnr, passenger in passengers.items():
        feasible = set()
        for service_id, alternate in alternates.items():
            arrival = alternate["est_dep"] + timedelta(minutes=alternate["duration_mins"])
            connection_departure = passenger["connection_departure"]
            if (
                passenger["destination"] == alternate["destination"]
                and alternate["est_dep"] >= passenger["source_departure"]
                and (
                    connection_departure is None
                    or arrival + timedelta(minutes=25) <= connection_departure
                )
            ):
                feasible.add(alternate_refs[service_id])
        feasible_alternates[pnr] = feasible

    cohorts, rebookable_by_service = _build_traveler_cohorts(
        passengers, feasible_alternates, direct_service_refs
    )
    crew_timeouts = {item["service_id"] for item in impact["crew_timeouts"]}
    standby_crew = set(impact["standby_crew_available"])

    evidence = {
        "hub": hub,
        "fault": f"{fault.get('mode')}: {fault.get('title')}",
        "outage_mins": impact["outage_mins"],
        "missed_conn": impact["missed_connections_count"],
        "services": [
            {
                "ref": direct_service_refs[service["id"]],
                "pax": sum(
                    passenger["service_id"] == service["id"]
                    for passenger in passengers.values()
                ),
                "rebookable": rebookable_by_service.get(service["id"], 0),
            }
            for service in impact["direct_services"]
        ],
        "cohorts": [
            {
                "ref": cohort["ref"],
                "svc": cohort["service_ref"],
                "tier": cohort["priority"],
                "assist": cohort["assistance"],
                "n": cohort["count"],
                "elig": cohort["eligible"],
            }
            for cohort in cohorts.values()
        ],
        "alternates": [
            {
                "ref": alternate_refs[service_id],
                "mode": alternate["mode"],
                "seats": alternate["free_seats"],
            }
            for service_id, alternate in alternates.items()
        ],
        "crew_timeouts": [
            {
                "svc": direct_service_refs[timeout["service_id"]],
                "left": timeout["duty_remaining_mins"],
                "need": timeout["needed_mins"],
            }
            for timeout in impact["crew_timeouts"]
        ],
        "standby_crew": sorted(crew_refs.values()),
    }
    prompt = (
        "Return 2 distinct recovery plans matching the JSON schema. "
        "Allocate rebookings by cohort (cohort_ref, alternate_ref, count <= cohort n and alternate seats). "
        "Prioritize VIP and assistance cohorts. "
        "Cancel a service only if all its pax (including non-rebookable) are rebooked. "
        "Assign standby crew only for crew_timeouts. "
        "Use plain operational terms in title/rationale (no opaque ref codes).\n"
        f"Data:{json.dumps(evidence, separators=(',', ':'))}"
    )

    has_action_choices = bool(cohorts or (crew_timeouts and standby_crew))
    last_rejection = None
    for attempt in range(2):
        retry_prompt = prompt
        if last_rejection:
            retry_prompt += f"\nFix rejected output: {last_rejection}"
        try:
            result = generate_json(
                retry_prompt,
                response_schema=RECOVERY_PLAN_SCHEMA,
                max_completion_tokens=2048,
            )
        except RuntimeError as exc:
            err_msg = str(exc)
            if attempt == 0 and (
                "400" in err_msg
                or "malformed JSON" in err_msg
                or "empty response" in err_msg
                or "must be a JSON object" in err_msg
            ):
                last_rejection = "Ollama returned malformed or incomplete JSON."
                continue
            raise

        proposals = result.get("plans")
        try:
            if not isinstance(proposals, list) or len(proposals) != 2:
                raise ValueError("Recovery agent must return exactly two plans.")
            plans = [
                _validate_plan(
                    proposal,
                    option,
                    impact,
                    passengers,
                    alternates,
                    cohorts,
                    {reference: service_id for service_id, reference in alternate_refs.items()},
                    {reference: service_id for service_id, reference in direct_service_refs.items()},
                    {reference: crew_id for crew_id, reference in crew_refs.items()},
                    crew_timeouts,
                    standby_crew,
                )
                for option, proposal in zip(("A", "B"), proposals)
            ]
            if has_action_choices and plans[0]["mutations"] == plans[1]["mutations"]:
                raise ValueError("Recovery agent returned duplicate plan actions.")
        except ValueError as exc:
            if attempt == 0:
                last_rejection = str(exc)
                continue
            raise
        return plans
    raise RuntimeError("Recovery agent failed to produce valid plans after one correction attempt.")


def recovery_planning_node(state: dict) -> dict:
    plans = generate_plans(
        hub=state["hub"],
        impact=state["impact"],
        fault=state["fault"],
    )
    trace = list(state.get("agent_trace", []))
    trace.append({
        "agent": "Recovery Planning Agent",
        "action": f"Generated {plans[0]['title']} ({plans[0]['confidence_pct']}% confidence) and {plans[1]['title']} ({plans[1]['confidence_pct']}% confidence).",
    })
    return {"plans": plans, "agent_trace": trace}
