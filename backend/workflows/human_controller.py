"""Multi-Agent LangGraph Orchestrator with Human-in-the-Loop Controller Approval.

Connects all 5 specialized agents:
  1. disruption_detection_agent
  2. asset_triage_agent
  3. impact_analysis_agent
  4. recovery_planning_agent
  5. human_approval_gate (LangGraph interrupt)
  6. passenger_communication_agent
"""

from typing import Any, TypedDict
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from backend.agents.disruption_detection import detect_disruption_node
from backend.agents.asset_triage import triage_asset_node
from backend.agents.impact_analysis import impact_analysis_node
from backend.agents.recovery_planning import recovery_planning_node
from backend.agents.passenger_communication import passenger_communication_node


class OrchestratorState(TypedDict, total=False):
    hub: str
    fault_code: str
    trigger_type: str
    raw_log: str
    mode: str
    weather_override: dict | None
    reference_time: Any
    override_outage_mins: int | None
    weather: dict
    severity: str
    fault: dict
    outage_mins: int
    work_order: dict
    impact: dict
    plans: list[dict]
    approved_option: str | None
    notifications: list[dict]
    agent_trace: list[dict]


def _route_after_detection(state: OrchestratorState) -> str:
    return "triage" if state.get("severity") == "CRITICAL" else END


def human_approval_gate(state: OrchestratorState) -> dict:
    """Pause the multi-agent graph until the human controller approves Plan A or Plan B."""
    decision = interrupt({
        "message": "Controller approval required before committing rebookings.",
        "hub": state["hub"],
        "plans": state["plans"],
    })
    chosen_option = decision.get("option", "A") if isinstance(decision, dict) else str(decision)
    trace = list(state.get("agent_trace", []))
    trace.append({
        "agent": "Human Controller Workflow",
        "action": f"Controller approved Plan {chosen_option}; committing changes to Postgres.",
    })
    return {"approved_option": chosen_option, "agent_trace": trace}


def _build_graph():
    builder = StateGraph(OrchestratorState)
    builder.add_node("detect", detect_disruption_node)
    builder.add_node("triage", triage_asset_node)
    builder.add_node("impact", impact_analysis_node)
    builder.add_node("plan", recovery_planning_node)
    builder.add_node("human_gate", human_approval_gate)
    builder.add_node("notify", passenger_communication_node)

    builder.add_edge(START, "detect")
    builder.add_conditional_edges("detect", _route_after_detection, {"triage": "triage", END: END})
    builder.add_edge("triage", "impact")
    builder.add_edge("impact", "plan")
    builder.add_edge("plan", "human_gate")
    builder.add_edge("human_gate", "notify")
    builder.add_edge("notify", END)

    return builder.compile(checkpointer=MemorySaver())


WORKFLOW = _build_graph()


def start_disruption_workflow(thread_id: str, initial_state: dict) -> dict:
    """Run Agents 1-4 and pause at human_gate waiting for Controller approval."""
    config = {"configurable": {"thread_id": thread_id}}
    WORKFLOW.invoke(initial_state, config=config)
    return WORKFLOW.get_state(config).values


def resume_after_controller_approval(
    thread_id: str,
    option: str,
    fallback_state: dict | None = None,
) -> dict:
    """Resume paused LangGraph from human_gate -> passenger_communication_agent."""
    config = {"configurable": {"thread_id": thread_id}}
    existing = WORKFLOW.get_state(config).values
    if existing and existing.get("plans"):
        return WORKFLOW.invoke(Command(resume={"option": option}), config=config)

    if not fallback_state:
        raise RuntimeError(
            "Workflow checkpoint not found in memory and no incident fallback state was provided."
        )

    trace = list(fallback_state.get("agent_trace") or [])
    trace.append({
        "agent": "Human Controller Workflow",
        "action": f"Controller approved Plan {option}; committing changes to Postgres.",
    })
    reconstructed = {
        **fallback_state,
        "approved_option": option,
        "agent_trace": trace,
    }
    notify_result = passenger_communication_node(reconstructed)
    reconstructed.update(notify_result)
    return reconstructed
