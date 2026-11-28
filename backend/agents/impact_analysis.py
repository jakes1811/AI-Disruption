"""Agent 3: Impact Analysis Agent.

Delegates cascading schedule, turnaround, passenger connection, and crew timeout calculations
to backend.services.impact_engine.analyze_impact.
"""

from backend.services.impact_engine import analyze_impact


def impact_analysis_node(state: dict) -> dict:
    """LangGraph node: runs cascading impact analysis across services, pax, and crew."""
    impact = analyze_impact(
        hub=state["hub"],
        outage_mins=state["outage_mins"],
        mode=state.get("mode", "AIR"),
        reference_time=state.get("reference_time"),
    )
    trace = list(state.get("agent_trace", []))
    trace.append({
        "agent": "Impact Analysis Agent",
        "action": (
            f"Found {len(impact['direct_services'])} direct services, "
            f"{len(impact['downstream_turnarounds'])} domino turnarounds, "
            f"{impact['total_passengers']} passengers ({impact['missed_connections_count']} missed connections), "
            f"and {len(impact['crew_timeouts'])} crew duty-time timeouts."
        ),
    })
    return {"impact": impact, "agent_trace": trace}
