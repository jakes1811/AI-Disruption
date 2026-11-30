"""Agent 2: Asset Triage Agent.

Uses approved engineering playbook definitions
to classify faults and generate work orders.
"""

import json
from pathlib import Path


PLAYBOOK_PATH = (
    Path(__file__).parents[2]
    / "data"
    / "playbook.json"
)


def load_playbook() -> dict:
    """Load fault definitions from playbook.json."""

    return json.loads(
        PLAYBOOK_PATH.read_text(encoding="utf-8")
    )


def triage_asset_node(state: dict) -> dict:
    """Triage the disruption using approved playbook definitions."""

    hub = state["hub"]

    fault_code = state.get("fault_code") or "WEATHER"

    playbook = load_playbook()

    reference = playbook.get(fault_code, {})

    if reference:

        assessment = {
            "mode": reference["mode"],
            "title": reference["title"],
            "diagnosis": reference["diagnosis"],
            "repair_min_mins": reference["repair_min_mins"],
            "repair_max_mins": reference["repair_max_mins"],
            "team": reference["team"],
            "confidence_pct": round(
                float(reference.get("base_confidence", 0.8)) * 100
            ),
        }

    else:

        weather = state.get("weather", {})

        assessment = {
            "mode": "AIR",
            "title": "Severe Weather Operational Disruption",
            "diagnosis": str(
                weather.get("reason")
                or "Weather conditions require operational assessment."
            ),
            "repair_min_mins": 45,
            "repair_max_mins": 90,
            "team": "Airport Operations and Safety Team",
            "confidence_pct": 80,
        }

    mode = assessment.get("mode")

    if mode not in {"AIR", "RAIL"}:
        raise ValueError(
            "Asset triage agent returned an invalid transport mode."
        )

    try:

        repair_min = int(assessment["repair_min_mins"])

        repair_max = int(assessment["repair_max_mins"])

        confidence = int(assessment["confidence_pct"])

    except (KeyError, TypeError, ValueError) as exc:

        raise ValueError(
            "Asset triage agent returned invalid repair estimates."
        ) from exc

    if (
        repair_min < 1
        or repair_max < repair_min
        or not 0 <= confidence <= 100
    ):

        raise ValueError(
            "Asset triage agent returned out-of-range estimates."
        )

    for field in ("title", "diagnosis", "team"):

        if (
            not isinstance(assessment.get(field), str)
            or not assessment[field].strip()
        ):

            raise ValueError(
                f"Asset triage agent omitted {field}."
            )

    fault = {
        **reference,
        **assessment,
        "mode": mode,
        "repair_min_mins": repair_min,
        "repair_max_mins": repair_max,
        "base_confidence": confidence / 100,
    }

    outage_mins = int(
        state.get("override_outage_mins") or repair_max
    )

    if outage_mins < repair_min:

        raise ValueError(
            "Replanned outage cannot be shorter than the triaged minimum."
        )

    fault["repair_max_mins"] = outage_mins

    work_order = {
        "wo_id": f"WO-{hub}-{fault_code[:6]}",
        "fault_code": fault_code,
        "title": fault["title"],
        "diagnosis": fault["diagnosis"],
        "repair_window": (
            f"{fault['repair_min_mins']}–{outage_mins} mins"
        ),
        "assigned_team": fault["team"],
        "status": "DISPATCHED",
    }

    reading = state.get("asset_reading")

    if reading:
        work_order["asset_id"] = reading["asset_id"]
        work_order["asset_name"] = reading["name"]

    trace = list(state.get("agent_trace", []))

    trace.append({
        "agent": "Asset Triage Agent",
        "action": (
            f"Triaged '{fault['title']}' "
            f"({work_order['repair_window']}); "
            f"created work order {work_order['wo_id']} "
            f"for {fault['team']}."
        ),
        "confidence_pct": confidence,
    })

    return {
        "fault": fault,
        "mode": fault.get("mode", "AIR"),
        "outage_mins": outage_mins,
        "work_order": work_order,
        "agent_trace": trace,
    }