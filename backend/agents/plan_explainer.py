"""Writes AI notes for each agent's result in the background.

The explanation is advisory text only. It never changes plan actions or numbers, and
approval never waits for it.
"""

import json
import logging
import os
import re
from threading import Lock, Thread

from backend.core.database import get_conn
from backend.core.llm import generate_text

logger = logging.getLogger("uvicorn.error")

_one_at_a_time = Lock()


def explanations_enabled() -> bool:
    value = os.getenv("AI_EXPLANATIONS_ENABLED", "true").strip().lower()
    return value in {"1", "true", "yes", "on"}


def _numbers(text: str) -> set[float]:
    return {float(value.replace(",", "")) for value in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def _facts(plans: list[dict], impact: dict) -> str:
    rows = [("Do nothing", impact["baseline"], None)]
    rows += [(f"Plan {plan['option']} ({plan['title']})", plan["metrics"], plan) for plan in plans]
    lines = [f"Travelers affected: {impact['total_passengers']}."]
    for label, metrics, plan in rows:
        line = (
            f"{label}: {metrics['pax_rerouted']} moved, {metrics['pax_waiting']} waiting, "
            f"average delay {metrics['avg_delay_mins']} min, cost ${metrics['estimated_cost_usd']}, "
            f"{metrics['crew_violations']} crew over limit, "
            f"{metrics['missed_connections']} still miss a connection"
        )
        lines.append(line + (f", confidence {plan['confidence_pct']}%." if plan else "."))
    return "\n".join(lines)


def _write(task: str, facts: str) -> str:
    """Ask for short text, keeping only complete sentences whose numbers appear in the facts."""
    reply = generate_text(
        f"{task} Write two short plain sentences for an operations controller. "
        f"Use only these facts, add nothing, and do not recommend a plan.\n{facts}",
        max_completion_tokens=700,
    )
    known = _numbers(facts)
    sentences = [
        sentence.strip()
        for sentence in re.findall(r"[^.!?]+(?:\.\d+[^.!?]*)*[.!?](?=\s|$)", reply.replace("*", ""))
        if _numbers(sentence) <= known
    ]
    if not sentences:
        raise ValueError("The model returned no sentence consistent with the facts.")
    return " ".join(sentences[:3])


def explain_plans(plans: list[dict], impact: dict) -> str:
    return _write("Say how these recovery plans differ.", _facts(plans, impact))


def _brief_requests(impact: dict, work_order: dict) -> dict[str, tuple[str, str]]:
    """The task and facts for each agent's note. Traveler and crew names are never included."""
    weather = impact.get("weather") or {}
    late = ", ".join(
        f"{service['id']} by {service['total_delay_mins']} min" for service in impact["direct_services"]
    )
    crew = ", ".join(
        f"{item['service_id']} needs {item['needed_mins']} min but has {item['duty_remaining_mins']} min"
        for item in impact["crew_timeouts"]
    )
    later = ", ".join(
        f"{leg['id']} by {leg['delay_mins']} min" for leg in impact.get("downstream_delays", [])
    )
    return {
        "detect": (
            "Explain why this was flagged as a disruption.",
            f"Severity {weather.get('severity')}. Reason: {weather.get('reason')}. "
            + (
                "Weather readings unavailable." if weather.get("source") == "UNAVAILABLE"
                else f"Wind gusts {weather.get('wind_gusts_kmh')} km/h, "
                f"visibility {weather.get('visibility_m')} m."
            ),
        ),
        "triage": (
            "Explain this fault and its repair estimate.",
            f"Fault: {work_order['title']}. Diagnosis: {work_order['diagnosis']} "
            f"Repair window: {work_order['repair_window']}. Planned outage: {impact['outage_mins']} min. "
            f"Team: {work_order['assigned_team']}.",
        ),
        "impact": (
            "Summarise who and what is affected.",
            f"Services late: {late}. Travelers: {impact['total_passengers']}, of whom "
            f"{impact['vip_count']} VIP and {impact['wheelchair_count']} needing a wheelchair. "
            f"Missed connections: {impact['missed_connections_count']}. "
            f"Crew over duty limit: {crew or 'none'}. Later services late: {later or 'none'}.",
        ),
    }


def _store(incident_id: int, plans: list[dict], value: dict) -> None:
    """Save the result unless the plans it describes were edited in the meantime."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE incidents SET ai_explanation_json = %s::jsonb "
                "WHERE id = %s AND plans_json = %s::jsonb",
                (json.dumps(value), incident_id, json.dumps(plans)),
            )


def _run(incident_id: int) -> None:
    with _one_at_a_time:
        try:
            with get_conn() as conn:
                with conn.cursor() as cur:
                    # Read now, not when queued: the controller may have edited a plan since.
                    cur.execute(
                        "SELECT * FROM incidents WHERE id = %s",
                        (incident_id,),
                    )
                    row = cur.fetchone()
        except Exception:
            logger.exception("[explain] Could not read incident %s", incident_id)
            return
        if not row:
            return
        value = {"status": "unavailable"}
        try:
            if row["status"] != "PENDING_APPROVAL":
                value = {"status": "skipped"}
            else:
                # Keep notes already written: editing a plan does not change them.
                briefs = dict(row["ai_explanation_json"].get("briefs") or {})
                requests = _brief_requests(row["impact_json"], row["work_order_json"])
                for agent, (task, facts) in requests.items():
                    if agent in briefs:
                        continue
                    try:
                        briefs[agent] = _write(task, facts)
                    except Exception as exc:
                        logger.warning("[explain] No %s note for incident %s: %s", agent, incident_id, exc)
                value = {"status": "unavailable", "briefs": briefs}
                value.update(
                    status="ready", text=explain_plans(row["plans_json"], row["impact_json"])
                )
        except Exception as exc:
            logger.warning("[explain] Incident %s has no AI explanation: %s", incident_id, exc)
        try:
            _store(incident_id, row["plans_json"], value)
        except Exception:
            logger.exception("[explain] Could not save explanation for incident %s", incident_id)


def start_explanation(incident_id: int) -> None:
    Thread(target=_run, args=(incident_id,), daemon=True).start()
