"""Agent 4: Recovery Planning Agent.

Builds feasible recovery plans from live schedule, seat, connection, and crew data.
Every action and number is calculated here; the language model only explains the result
(see plan_explainer.py).
"""

from datetime import datetime, timedelta, timezone

from backend.core.database import get_conn
from backend.core.rules import load_rules

_STRATEGY_TITLES = {
    "fastest": "Move travelers who arrive sooner",
    "priority": "Protect priority travelers",
    "certainty": "Reduce exposure to a repair overrun",
}


def _is_priority(passenger: dict) -> bool:
    return passenger["tier"] == "VIP" or passenger["special_need"] != "NONE"


def _load_inventory(hub: str, impact: dict) -> tuple[list[dict], list[dict], list[dict]]:
    direct_ids = [service["id"] for service in impact["direct_services"]]
    # A service already slipping because its vehicle is late is not a safe alternate.
    excluded = direct_ids + impact.get("downstream_turnarounds", [])
    destinations = list({service["destination"] for service in impact["direct_services"]})
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT b.pnr, b.passenger_name, b.tier, b.special_need, b.service_id,
                       c.est_dep AS connection_departure, c.status AS connection_status,
                       c.id AS connection_id, c.destination AS final_destination,
                       c.est_dep + c.duration_mins * interval '1 minute' AS connection_arrival
                FROM bookings b
                LEFT JOIN services c ON c.id = b.connecting_service_id
                WHERE b.service_id = ANY(%s)
                ORDER BY b.pnr
                """,
                (direct_ids,),
            )
            passengers = [dict(row) for row in cur.fetchall()]
            cur.execute(
                """
                SELECT id, mode, destination, capacity - booked AS free_seats, est_dep, duration_mins
                FROM services
                WHERE origin = %s AND status = 'ON_TIME' AND capacity > booked
                  AND destination = ANY(%s) AND NOT (id = ANY(%s))
                ORDER BY est_dep, id
                """,
                (hub, destinations, excluded),
            )
            alternates = [dict(row) for row in cur.fetchall()]
            missed = set(impact["missed_connection_pnrs"])
            finals = list({p["final_destination"] for p in passengers if p["pnr"] in missed})
            cur.execute(
                """
                SELECT id, mode, origin, destination, capacity - booked AS free_seats,
                       est_dep, duration_mins
                FROM services
                WHERE destination = ANY(%s) AND (origin = %s OR origin = ANY(%s))
                  AND status != 'CANCELLED' AND capacity > booked
                ORDER BY est_dep, id
                """,
                (finals, hub, destinations),
            )
            onward = [dict(row) for row in cur.fetchall()]
    # Use the departures these services will really have once the outage has run its course.
    new_departures = {
        item["id"]: datetime.fromisoformat(item["new_dep"])
        for item in impact["direct_services"] + impact.get("downstream_delays", [])
    }
    for service in onward:
        service["est_dep"] = new_departures.get(service["id"], service["est_dep"])
    return passengers, alternates, onward


def _find_onward(
    passengers: list[dict],
    onward: list[dict],
    services: dict[str, dict],
    missed: set[str],
    now: datetime,
    rules: dict,
) -> dict[str, list[dict]]:
    """List ways to still reach the final destination, earliest arrival first.

    A "connection" keeps the delayed first service and takes a later onward one. A "direct"
    service replaces both.
    """
    connection_time = timedelta(minutes=rules["connection_mins"])
    earliest = now + timedelta(minutes=rules["rebook_lead_mins"])
    found: dict[str, list[dict]] = {}
    for passenger in passengers:
        if passenger["pnr"] not in missed:
            continue
        service = services[passenger["service_id"]]
        options = []
        for candidate in onward:
            if candidate["destination"] != passenger.get("final_destination"):
                continue
            if candidate["id"] in (passenger["service_id"], passenger["connection_id"]):
                continue
            departure = candidate["est_dep"]
            margin = None
            if candidate["origin"] == service["destination"]:
                kind = "connection"
                margin = int(
                    (departure - service["arrival"] - connection_time).total_seconds() // 60
                )
                feasible = margin >= 0
            elif candidate["origin"] == service["origin"]:
                kind = "direct"
                feasible = departure >= max(service["sched"], earliest)
            else:
                continue
            if feasible:
                options.append({
                    **candidate,
                    "kind": kind,
                    "arrival": departure + timedelta(minutes=candidate["duration_mins"]),
                    "margin_mins": margin,
                })
        found[passenger["pnr"]] = sorted(options, key=lambda item: (item["arrival"], item["id"]))
    return found


def _allocate_onward(
    passengers: list[dict], onward_options: dict[str, list[dict]], chosen: dict[str, dict]
) -> dict[str, dict]:
    """Rebook everyone still missing a connection, priority travelers first."""
    used: dict[str, int] = {}
    for option in chosen.values():
        used[option["id"]] = used.get(option["id"], 0) + 1
    result: dict[str, dict] = {}
    for passenger in sorted(passengers, key=lambda p: (not _is_priority(p), p["pnr"])):
        pnr = passenger["pnr"]
        if pnr in chosen:
            continue
        for option in onward_options.get(pnr, []):
            if used.get(option["id"], 0) < option["free_seats"]:
                used[option["id"]] = used.get(option["id"], 0) + 1
                result[pnr] = option
                break
    return result


def _leaving(chosen: dict[str, dict], onward: dict[str, dict]) -> set[str]:
    """Travelers who no longer board their disrupted service."""
    return set(chosen) | {pnr for pnr, option in onward.items() if option["kind"] == "direct"}


def _boarding(onward: dict[str, dict]) -> set[str]:
    return {option["id"] for option in onward.values()}


def _find_options(
    passengers: list[dict], alternates: list[dict], services: dict[str, dict], now: datetime, rules: dict
) -> dict[str, list[dict]]:
    """List each traveler's feasible alternates, earliest arrival first."""
    connection_time = timedelta(minutes=rules["connection_mins"])
    earliest_departure = now + timedelta(minutes=rules["rebook_lead_mins"])
    options: dict[str, list[dict]] = {}
    for passenger in passengers:
        service = services[passenger["service_id"]]
        connection = passenger["connection_departure"]
        feasible = []
        for alternate in alternates:
            arrival = alternate["est_dep"] + timedelta(minutes=alternate["duration_mins"])
            if (
                alternate["destination"] != service["destination"]
                or alternate["est_dep"] < max(service["sched"], earliest_departure)
                or (connection is not None and arrival + connection_time > connection)
                or passenger["connection_status"] == "CANCELLED"
            ):
                continue
            feasible.append({
                **alternate,
                "arrival": arrival,
                "margin_mins": (
                    None if connection is None
                    else int((connection - arrival - connection_time).total_seconds() // 60)
                ),
            })
        options[passenger["pnr"]] = sorted(feasible, key=lambda item: (item["arrival"], item["id"]))
    return options


def _allocate(
    strategy: str,
    passengers: list[dict],
    options: dict[str, list[dict]],
    services: dict[str, dict],
    missed: set[str],
    rules: dict,
) -> dict[str, dict]:
    """Assign seats in priority order, according to the strategy's reason for moving someone."""
    seats: dict[str, int] = {}
    chosen: dict[str, dict] = {}
    order = sorted(
        passengers,
        key=lambda p: (not _is_priority(p), p["pnr"] not in missed, p["pnr"]),
    )
    for passenger in order:
        pnr = passenger["pnr"]
        delayed_arrival = services[passenger["service_id"]]["arrival"]
        for option in options[pnr]:
            gain = (delayed_arrival - option["arrival"]).total_seconds() / 60
            helps = pnr in missed or gain >= rules["min_benefit_mins"]
            if strategy == "fastest":
                wanted = helps
            elif strategy == "priority":
                wanted = helps and (_is_priority(passenger) or pnr in missed)
            else:  # certainty: accept a somewhat later arrival to leave the outage behind
                wanted = pnr in missed or gain >= -rules["max_later_arrival_mins"]
            if wanted and seats.setdefault(option["id"], option["free_seats"]) > 0:
                seats[option["id"]] -= 1
                chosen[pnr] = option
                break
    return chosen


def _assign_crew(impact: dict, services: dict[str, dict], cancelled: set[str]) -> list[dict]:
    """Give each timed-out service the standby crew with the least sufficient duty time."""
    standby = sorted(impact["standby_crew"], key=lambda crew: crew["duty_remaining_mins"])
    timeouts = sorted(
        impact["crew_timeouts"], key=lambda t: -services[t["service_id"]]["duration_mins"]
    )
    swaps = []
    for timeout in timeouts:
        service_id = timeout["service_id"]
        if service_id in cancelled:
            continue
        needed = services[service_id]["duration_mins"]
        match = next((crew for crew in standby if crew["duty_remaining_mins"] >= needed), None)
        if match:
            standby.remove(match)
            swaps.append({
                "service_id": service_id,
                "new_crew_id": match["crew_id"],
                "new_crew_name": match["name"],
            })
    return swaps


def _measure(
    passengers: list[dict],
    chosen: dict[str, dict],
    services: dict[str, dict],
    impact: dict,
    missed: set[str],
    swaps: list[dict],
    cancelled: set[str],
    rules: dict,
    onward: dict[str, dict] | None = None,
) -> dict:
    onward = onward or {}
    costs = rules["costs_usd"]
    delays = []
    long_waits = 0
    for passenger in passengers:
        service = services[passenger["service_id"]]
        option = chosen.get(passenger["pnr"])
        if option:
            on_time_arrival = service["sched"] + timedelta(minutes=service["duration_mins"])
            delays.append(max(0, (option["arrival"] - on_time_arrival).total_seconds() / 60))
        elif passenger["pnr"] in onward:
            # Measured at the final destination, against the original connection.
            target = onward[passenger["pnr"]]
            late = (target["arrival"] - passenger["connection_arrival"]).total_seconds() / 60
            delays.append(max(0, late))
            wait = (
                (target["est_dep"] - service["sched"]).total_seconds() / 60
                if target["kind"] == "direct" else service["total_delay_mins"]
            )
            long_waits += wait >= rules["long_delay_mins"]
        else:
            delays.append(service["total_delay_mins"])
            long_waits += service["total_delay_mins"] >= rules["long_delay_mins"]

    same_mode = sum(option["mode"] == impact["mode"] for option in chosen.values())
    still_missed = len(missed - chosen.keys() - onward.keys())
    # A direct service from the same hub may itself be waiting for the repair.
    left_outage = len(chosen) + sum(
        option["kind"] == "direct" and option["id"] not in services for option in onward.values()
    )
    breakdown = {
        "Rebooking, same mode": same_mode * costs["rebook_same_mode"],
        "Rebooking, other mode": (len(chosen) - same_mode) * costs["rebook_cross_mode"],
        "Onward rebooking": len(onward) * costs["rebook_onward"],
        "Standby crew": len(swaps) * costs["crew_swap"],
        "Cancelled services": len(cancelled) * costs["cancel_service"],
        "Care for long delays": long_waits * costs["long_delay_care"],
        "Missed connections": still_missed * costs["missed_connection"],
    }
    covered = {swap["service_id"] for swap in swaps} | cancelled
    total = len(passengers)
    return {
        "estimated_cost_usd": sum(breakdown.values()),
        "cost_breakdown": {label: amount for label, amount in breakdown.items() if amount},
        "avg_delay_mins": round(sum(delays) / total) if total else 0,
        "pax_rerouted": len(chosen),
        "pax_waiting": total - left_outage,
        "pax_saved_pct": round(100 * len(chosen) / total) if total else 0,
        "missed_connections": still_missed,
        "connections_rebooked": len(onward),
        "crew_violations": sum(
            timeout["service_id"] not in covered for timeout in impact["crew_timeouts"]
        ),
    }


def _score_confidence(
    metrics: dict, changes: list[dict], fault: dict, total: int
) -> tuple[int, list[dict]]:
    """Heuristic score with every deduction listed; it is not a calibrated probability."""
    waiting_share = metrics["pax_waiting"] / total if total else 0
    uncertainty = 1 - float(fault.get("base_confidence", 0.8))
    tight = sum(
        option["margin_mins"] is not None and option["margin_mins"] < 15
        for option in changes
    )
    used: dict[str, int] = {}
    for option in changes:
        used[option["id"]] = used.get(option["id"], 0) + 1
    nearly_full = any(option["free_seats"] - used[option["id"]] < 5 for option in changes)
    deductions = [
        ("Repair time is uncertain for travelers who wait", round(uncertainty * 60 * waiting_share)),
        ("More bookings to coordinate", round(8 * len(changes) / total) if total else 0),
        ("Tight onward connections", min(10, 2 * tight)),
        ("An alternate service would be nearly full", 5 if nearly_full else 0),
        ("Connections still missed", min(10, metrics["missed_connections"])),
        ("Services without a legal crew", 15 * metrics["crew_violations"]),
    ]
    factors = [{"label": "Starting score", "points": 95}]
    factors += [{"label": label, "points": -points} for label, points in deductions if points]
    return max(5, sum(factor["points"] for factor in factors)), factors


def _explain_tradeoff(metrics: dict, baseline: dict, strategy: str, total: int) -> str:
    """State gains and costs against doing nothing, using only calculated values."""
    gains, losses = [], []
    if metrics["pax_rerouted"]:
        gains.append(
            f"moves {metrics['pax_rerouted']} of {total} travelers to services outside the outage"
        )
    before, after = baseline["avg_delay_mins"], metrics["avg_delay_mins"]
    if after < before:
        gains.append(f"cuts the average delay from {before} to {after} minutes")
    elif after > before:
        losses.append(f"raises the average delay from {before} to {after} minutes")
    fixed_crew = baseline["crew_violations"] - metrics["crew_violations"]
    if fixed_crew:
        gains.append(f"resolves {fixed_crew} crew duty-time problem{'s' if fixed_crew != 1 else ''}")
    rebooked = metrics["connections_rebooked"]
    if rebooked:
        gains.append(
            f"rebooks {rebooked} traveler{'s' if rebooked != 1 else ''} who would miss a connection"
        )
    saved = baseline["missed_connections"] - metrics["missed_connections"] - rebooked
    if saved:
        gains.append(f"saves {saved} connection{'s' if saved != 1 else ''}")
    cost_change = metrics["estimated_cost_usd"] - baseline["estimated_cost_usd"]
    if cost_change > 0:
        losses.append(f"costs ${cost_change:,} more than doing nothing")
    elif cost_change < 0:
        gains.append(f"costs ${-cost_change:,} less than doing nothing")
    if metrics["pax_waiting"]:
        losses.append(f"leaves {metrics['pax_waiting']} travelers waiting for the repair")

    def sentence(prefix: str, parts: list[str]) -> str:
        joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
        return f"{prefix} {joined}."

    text = [sentence("Gain:", gains) if gains else "Gain: keeps every booking unchanged."]
    if losses:
        text.append(sentence("Give up:", losses))
    if strategy == "certainty" and metrics["pax_rerouted"]:
        text.append("Travelers who move are no longer affected if the repair takes longer.")
    return " ".join(text)


def _context(
    impact: dict,
    fault: dict,
    passengers: list[dict],
    alternates: list[dict],
    now: datetime,
    onward: list[dict] | tuple = (),
) -> dict:
    """Gather what every plan, generated or edited, is checked and measured against."""
    rules = load_rules()
    services = {
        service["id"]: {
            **service,
            "sched": datetime.fromisoformat(service["sched_dep"]),
            "arrival": datetime.fromisoformat(service["new_dep"])
            + timedelta(minutes=service["duration_mins"]),
        }
        for service in impact["direct_services"]
    }
    missed = set(impact["missed_connection_pnrs"])
    return {
        "impact": impact,
        "fault": fault,
        "passengers": passengers,
        "alternates": alternates,
        "services": services,
        "missed": missed,
        "rules": rules,
        "options": _find_options(passengers, alternates, services, now, rules),
        "onward_options": _find_onward(passengers, onward, services, missed, now, rules),
        "baseline": _measure(passengers, {}, services, impact, missed, [], set(), rules),
    }


def _cancel_blocker(
    service: dict, passengers: list[dict], moved: set[str], boarding: set[str] = frozenset()
) -> str | None:
    """Explain why a service cannot be cancelled, or return None when it safely can."""
    onboard = [p["pnr"] for p in passengers if p["service_id"] == service["id"]]
    staying = sum(pnr not in moved for pnr in onboard)
    if service["next_leg"]:
        return f"its vehicle is needed for {service['next_leg']}"
    if service["id"] in boarding:
        return "other travelers are being moved onto it"
    if len(onboard) != service["booked"]:
        return f"{service['booked']} seats are sold but only {len(onboard)} bookings are known"
    if staying or not onboard:
        return f"{staying} travelers are still on it" if staying else "it has no bookings"
    return None


def _build_plan(strategy: str, ctx: dict) -> dict:
    passengers, services = ctx["passengers"], ctx["services"]
    chosen = _allocate(
        strategy, passengers, ctx["options"], services, ctx["missed"], ctx["rules"]
    )

    onward = _allocate_onward(passengers, ctx["onward_options"], chosen)
    cancelled = {
        service["id"]
        for service in services.values()
        if _cancel_blocker(
            service, passengers, _leaving(chosen, onward), _boarding(onward)
        ) is None
    }
    swaps = _assign_crew(ctx["impact"], services, cancelled)
    title = _STRATEGY_TITLES[strategy] if chosen else "Keep services running with delays"
    extras = ["rebook missed connections"] * bool(onward) + ["use standby crew"] * bool(swaps)
    if len(extras) == 2:
        title += ", " + " and ".join(extras)
    elif extras:
        title += f" and {extras[0]}"
    return _assemble(
        ctx, strategy if chosen else "hold", title, chosen, cancelled, swaps, onward
    )


def _assemble(
    ctx: dict,
    strategy: str,
    title: str,
    chosen: dict[str, dict],
    cancelled: set[str],
    swaps: list[dict],
    onward: dict[str, dict],
) -> dict:
    """Turn a set of actions into a measured plan."""
    passengers, services = ctx["passengers"], ctx["services"]
    metrics = _measure(
        passengers, chosen, services, ctx["impact"], ctx["missed"], swaps, cancelled,
        ctx["rules"], onward,
    )
    changes = [*chosen.values(), *onward.values()]
    confidence, factors = _score_confidence(metrics, changes, ctx["fault"], len(passengers))

    warnings = []
    if metrics["crew_violations"]:
        warnings.append(
            f"{metrics['crew_violations']} service(s) have no legal crew. "
            "Arrange crew before departure."
        )
    if metrics["missed_connections"]:
        warnings.append(
            f"{metrics['missed_connections']} traveler(s) still miss a connection "
            "and need onward rebooking."
        )

    passenger_by_pnr = {passenger["pnr"]: passenger for passenger in passengers}
    return {
        "option": None,
        "strategy": strategy,
        "title": title,
        "metrics": metrics,
        "confidence_pct": confidence,
        "confidence_factors": factors,
        "tradeoff_explanation": _explain_tradeoff(
            metrics, ctx["baseline"], strategy, len(passengers)
        ),
        "warnings": warnings,
        "mutations": {
            "rebook_pax": [
                {
                    "pnr": pnr,
                    "passenger_name": passenger_by_pnr[pnr]["passenger_name"],
                    "tier": passenger_by_pnr[pnr]["tier"],
                    "special_need": passenger_by_pnr[pnr]["special_need"],
                    "from_service": passenger_by_pnr[pnr]["service_id"],
                    "to_service": option["id"],
                    "to_mode": option["mode"],
                    "to_departure": option["est_dep"].isoformat(),
                }
                for pnr, option in sorted(chosen.items())
            ],
            "onward_pax": [
                {
                    "pnr": pnr,
                    "passenger_name": passenger_by_pnr[pnr]["passenger_name"],
                    "kind": option["kind"],
                    "mode": option["mode"],
                    "destination": option["destination"],
                    "from_service": passenger_by_pnr[pnr]["service_id"],
                    "from_connection": passenger_by_pnr[pnr]["connection_id"],
                    "to_service": option["id"],
                    "departure": option["est_dep"].isoformat(),
                    "arrival": option["arrival"].isoformat(),
                }
                for pnr, option in sorted(onward.items())
            ],
            # Later legs of a delayed vehicle slip whatever is decided, so record them too.
            "delay_services": [
                {
                    "id": service["id"],
                    "delay_mins": service["delay_mins"],
                    "from_est_dep": service["est_dep"],
                    "new_est_dep": service["new_dep"],
                    "knock_on": service["id"] not in services,
                }
                for service in [
                    *services.values(), *ctx["impact"].get("downstream_delays", [])
                ]
                if service["id"] not in cancelled
            ],
            "cancel_services": sorted(cancelled),
            "crew_swaps": swaps,
        },
    }


def build_plans(
    impact: dict,
    fault: dict,
    passengers: list[dict],
    alternates: list[dict],
    now: datetime,
    onward: list[dict] | tuple = (),
) -> tuple[list[dict], dict]:
    """Return up to two distinct plans and the do-nothing baseline."""
    ctx = _context(impact, fault, passengers, alternates, now, onward)
    plans: list[dict] = []
    for strategy in ("fastest", "priority", "certainty"):
        plan = _build_plan(strategy, ctx)
        if any(plan["mutations"] == other["mutations"] for other in plans):
            continue
        plan["option"] = "AB"[len(plans)]
        plans.append(plan)
        if len(plans) == 2:
            break
    return plans, ctx["baseline"]


def editable_choices(
    hub: str, impact: dict, now: datetime | None = None
) -> dict:
    """List every change a controller may make to a plan, using current seats."""
    passengers, alternates, onward = _load_inventory(hub, impact)
    ctx = _context(impact, {}, passengers, alternates, now or datetime.now(timezone.utc), onward)
    used = {option["id"] for choices in ctx["options"].values() for option in choices}
    onward_used = {
        option["id"]: option for choices in ctx["onward_options"].values() for option in choices
    }
    return {
        "travelers": [
            {
                "pnr": p["pnr"],
                "passenger_name": p["passenger_name"],
                "tier": p["tier"],
                "special_need": p["special_need"],
                "service_id": p["service_id"],
                "misses_connection": p["pnr"] in ctx["missed"],
                "options": [option["id"] for option in ctx["options"][p["pnr"]]],
                "connection_id": p["connection_id"],
                "onward": [option["id"] for option in ctx["onward_options"].get(p["pnr"], [])],
            }
            for p in passengers
        ],
        "onward": [
            {
                "id": option["id"],
                "kind": option["kind"],
                "mode": option["mode"],
                "destination": option["destination"],
                "free_seats": option["free_seats"],
                "departure": option["est_dep"].isoformat(),
                "arrival": option["arrival"].isoformat(),
            }
            for option in onward_used.values()
        ],
        "alternates": [
            {
                "id": alternate["id"],
                "mode": alternate["mode"],
                "destination": alternate["destination"],
                "free_seats": alternate["free_seats"],
                "departure": alternate["est_dep"].isoformat(),
                "arrival": (
                    alternate["est_dep"] + timedelta(minutes=alternate["duration_mins"])
                ).isoformat(),
            }
            for alternate in alternates
            if alternate["id"] in used
        ],
        "services": [
            {
                "id": service["id"],
                "destination": service["destination"],
                "delayed_arrival": service["arrival"].isoformat(),
                # With everyone moved, whatever still blocks cancelling cannot be edited away.
                "cancel_blocker": _cancel_blocker(
                    service, passengers, {p["pnr"] for p in passengers}
                ),
            }
            for service in ctx["services"].values()
        ],
        "crew": [
            {
                "service_id": timeout["service_id"],
                "current_crew": timeout["name"],
                "candidates": [
                    crew for crew in impact["standby_crew"]
                    if crew["duty_remaining_mins"]
                    >= ctx["services"][timeout["service_id"]]["duration_mins"]
                ],
            }
            for timeout in impact["crew_timeouts"]
        ],
    }


def build_edited_plan(
    original: dict,
    impact: dict,
    fault: dict,
    moves: dict[str, str],
    crew: dict[str, str],
    cancel: list[str],
    passengers: list[dict],
    alternates: list[dict],
    now: datetime,
    onward_moves: dict[str, str] | None = None,
    onward: list[dict] | tuple = (),
) -> dict:
    """Check a controller's complete set of actions and measure it like any other plan.

    Raises ValueError listing every problem when the edit breaks an operating rule.
    """
    ctx = _context(impact, fault, passengers, alternates, now, onward)
    services = ctx["services"]
    errors = []

    chosen: dict[str, dict] = {}
    seats: dict[str, int] = {}
    unknown, infeasible = [], []
    for pnr, service_id in moves.items():
        if pnr not in ctx["options"]:
            unknown.append(pnr)
            continue
        option = next((o for o in ctx["options"][pnr] if o["id"] == service_id), None)
        if option is None:
            infeasible.append(f"{pnr} to {service_id}")
            continue
        chosen[pnr] = option
        seats[service_id] = seats.get(service_id, 0) + 1
    rebooked: dict[str, dict] = {}
    for pnr, service_id in (onward_moves or {}).items():
        option = next(
            (o for o in ctx["onward_options"].get(pnr, []) if o["id"] == service_id), None
        )
        if pnr in moves:
            errors.append(f"{pnr} cannot be moved and rebooked onward at the same time.")
        elif option is None:
            infeasible.append(f"{pnr} onward on {service_id}")
        else:
            rebooked[pnr] = option
            seats[service_id] = seats.get(service_id, 0) + 1
    if unknown:
        errors.append(f"{', '.join(unknown[:3])} is not on an affected service.")
    if infeasible:
        extra = f" and {len(infeasible) - 3} more" if len(infeasible) > 3 else ""
        errors.append(
            f"Not possible: {', '.join(infeasible[:3])}{extra} "
            "(wrong route, too late to board, or misses the connection)."
        )
    free = {service["id"]: service["free_seats"] for service in [*alternates, *onward]}
    for service_id, wanted in seats.items():
        if wanted > free[service_id]:
            errors.append(f"{service_id} has {free[service_id]} free seats, but {wanted} are needed.")

    cancelled = set()
    for service_id in dict.fromkeys(cancel):
        if service_id not in services:
            errors.append(f"{service_id} is not an affected service.")
            continue
        blocker = _cancel_blocker(
            services[service_id], passengers, _leaving(chosen, rebooked), _boarding(rebooked)
        )
        if blocker:
            errors.append(f"{service_id} cannot be cancelled: {blocker}.")
        cancelled.add(service_id)

    timed_out = {timeout["service_id"] for timeout in impact["crew_timeouts"]}
    standby = {member["crew_id"]: member for member in impact["standby_crew"]}
    swaps = []
    for service_id, crew_id in crew.items():
        member = standby.get(crew_id)
        if service_id not in timed_out:
            errors.append(f"{service_id} does not need a replacement crew.")
        elif member is None:
            errors.append(f"{crew_id} is not on standby.")
        elif service_id in cancelled:
            errors.append(f"{service_id} is cancelled, so it cannot use a standby crew.")
        elif member["duty_remaining_mins"] < services[service_id]["duration_mins"]:
            errors.append(f"{member['name']} does not have enough duty time for {service_id}.")
        elif any(swap["new_crew_id"] == crew_id for swap in swaps):
            errors.append(f"{member['name']} can be assigned to one service only.")
        else:
            swaps.append({
                "service_id": service_id, "new_crew_id": crew_id, "new_crew_name": member["name"],
            })
    if errors:
        raise ValueError(" ".join(errors))

    plan = _assemble(
        ctx, "edited", "Controller-edited plan", chosen, cancelled, swaps, rebooked
    )
    plan["option"] = original["option"]
    plan["edited"] = True
    # Always keep the first calculated version, so repeated edits can still be undone.
    plan["original"] = original.get("original", original)
    return plan


def edit_plan(
    hub: str,
    original: dict,
    impact: dict,
    fault: dict,
    moves: dict[str, str],
    crew: dict[str, str],
    cancel: list[str],
    onward_moves: dict[str, str],
) -> dict:
    passengers, alternates, onward = _load_inventory(hub, impact)
    return build_edited_plan(
        original, impact, fault, moves, crew, cancel, passengers, alternates,
        datetime.now(timezone.utc), onward_moves, onward,
    )


def generate_plans(
    hub: str, impact: dict, fault: dict, now: datetime | None = None
) -> tuple[list[dict], dict]:
    passengers, alternates, onward = _load_inventory(hub, impact)
    return build_plans(
        impact, fault, passengers, alternates, now or datetime.now(timezone.utc), onward
    )


def recovery_planning_node(state: dict) -> dict:
    plans, baseline = generate_plans(state["hub"], state["impact"], state["fault"])
    impact = {**state["impact"], "baseline": baseline}
    if len(plans) == 1:
        impact["plan_note"] = (
            "Only one feasible plan exists: no seats, connections, or crew allow a different one."
        )
    trace = list(state.get("agent_trace", []))
    trace.append({
        "agent": "Recovery Planning Agent",
        "action": "Calculated " + " and ".join(
            f"Plan {plan['option']}: {plan['title']} ({plan['confidence_pct']}% confidence)"
            for plan in plans
        ) + ".",
    })
    return {"plans": plans, "impact": impact, "agent_trace": trace}
