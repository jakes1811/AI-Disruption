"""FastAPI backend: full REST endpoints for real systems, weather/telemetry ingestion, and UI."""

import json
from uuid import uuid4
from datetime import datetime, timedelta
from pathlib import Path
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel
import psycopg

from backend.core.database import ensure_runtime_schema, get_conn
from backend.core.seed import seed_database
from backend.services.weather_service import get_all_hubs, get_hub_weather
from backend.agents.disruption_detection import detect_disruption_node
from backend.workflows.human_controller import (
    resume_after_controller_approval,
    start_disruption_workflow,
)

app = FastAPI(
    title="AI Disruption Recovery & Asset Response Orchestrator",
    version="1.0.0",
    description="Real-system compatible API for disruption detection, cascading impact, recovery plans, and traveler comms.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

DATA_DIR = Path(__file__).parent / "data"
PLAYBOOK_PATH = DATA_DIR / "playbook.json"
SCENARIOS_PATH = DATA_DIR / "scenarios.json"
FRONTEND_DIST = Path(__file__).parent / "frontend" / "dist"
INDEX_PATH = FRONTEND_DIST / "index.html"

if (FRONTEND_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="frontend-assets")


class DisruptionEventIn(BaseModel):
    hub: str | None = None
    fault_code: str | None = None
    scenario_id: str | None = None
    trigger_type: str = "COMBINED"
    raw_log: str = ""
    weather_override: dict | None = None
    reference_time: datetime | None = None
    override_outage_mins: int | None = None


def _load_playbook() -> dict:
    return json.loads(PLAYBOOK_PATH.read_text(encoding="utf-8"))


def _load_scenarios() -> dict:
    return json.loads(SCENARIOS_PATH.read_text(encoding="utf-8"))


def _create_incident(
    hub: str,
    fault_code: str,
    trigger_type: str = "COMBINED",
    weather_override: dict | None = None,
    reference_time: datetime | None = None,
    raw_log: str = "",
    override_outage_mins: int | None = None,
) -> tuple[dict, dict]:
    """Run the LangGraph multi-agent workflow and persist its controller-ready result."""
    thread_id = str(uuid4())
    try:
        state = start_disruption_workflow(thread_id, {
            "hub": hub,
            "fault_code": fault_code,
            "trigger_type": trigger_type,
            "weather_override": weather_override,
            "reference_time": reference_time,
            "raw_log": raw_log,
            "override_outage_mins": override_outage_mins,
        })
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=f"Disruption agent returned invalid output: {exc}") from exc

    required = ("weather", "impact", "work_order", "plans")
    if any(not state.get(key) for key in required):
        raise HTTPException(status_code=422, detail="The agent workflow did not produce an actionable incident.")

    weather = state["weather"]
    impact = state["impact"]
    work_order = state["work_order"]
    plans = state["plans"]
    summary = f"{hub} {trigger_type}: {work_order['title']} ({impact['outage_mins']} min outage)"
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO incidents (
                    hub, trigger_type, summary, status, impact_json, work_order_json, plans_json,
                    workflow_thread_id, agent_trace_json
                )
                VALUES (%s, %s, %s, 'PENDING_APPROVAL', %s::jsonb, %s::jsonb, %s::jsonb, %s, %s::jsonb)
                RETURNING *
                """,
                (
                    hub, trigger_type, summary, json.dumps(impact), json.dumps(work_order),
                    json.dumps(plans), thread_id, json.dumps(state.get("agent_trace", [])),
                ),
            )
            incident = cur.fetchone()

    return weather, incident


# ---------------------------------------------------------------------------
# UI & Health
# ---------------------------------------------------------------------------

@app.on_event("startup")
def migrate_runtime_schema():
    ensure_runtime_schema()


@app.get("/", tags=["UI"])
def serve_ui():
    """Serve the interactive operations dashboard."""
    if not INDEX_PATH.is_file():
        raise HTTPException(
            status_code=503,
            detail="Frontend build not found. Run 'npm run build' in frontend/ or use the Vite dev server.",
        )
    return FileResponse(INDEX_PATH)


@app.get("/api/health", tags=["Health"])
def health_check():
    """Verify API and PostgreSQL connectivity."""
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok")
                cur.fetchone()
        return {"status": "healthy", "database": "connected"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable: {exc}")


# ---------------------------------------------------------------------------
# Operational Data Endpoints (Read from Postgres / Playbook)
# ---------------------------------------------------------------------------

@app.get("/api/dashboard", tags=["Operations Data"])
def get_dashboard():
    """Return hubs, live weather, fault catalog, schedule snapshot, and latest incident."""
    hubs = get_all_hubs()
    weather = []
    for h in hubs:
        try:
            weather.append(get_hub_weather(h["code"]))
        except httpx.HTTPError as exc:
            weather.append({
                "hub": h["code"],
                "source": "OPEN_METEO_UNAVAILABLE",
                "temperature_c": None,
                "wind_gusts_kmh": None,
                "visibility_m": None,
                "weather_code": None,
                "severity": "UNKNOWN",
                "reason": f"Live weather unavailable: {exc}",
            })
    playbook = _load_playbook()
    faults = [{"code": k, **v} for k, v in playbook.items()]
    scenarios = [
        {
            "id": scenario_id,
            "name": scenario["name"],
            "description": scenario["description"],
            "hub": scenario["hub"],
            "outage_mins": scenario["outage_mins"],
        }
        for scenario_id, scenario in _load_scenarios().items()
    ]

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM services")
            total_services = cur.fetchone()["cnt"]
            cur.execute("SELECT COUNT(*) AS cnt FROM services WHERE status != 'ON_TIME'")
            disrupted_services = cur.fetchone()["cnt"]
            cur.execute("SELECT COUNT(*) AS cnt FROM bookings")
            total_bookings = cur.fetchone()["cnt"]
            cur.execute(
                "SELECT id, mode, origin, destination, sched_dep, est_dep, capacity, booked, status "
                "FROM services ORDER BY sched_dep LIMIT 12"
            )
            sample_services = cur.fetchall()
            cur.execute("SELECT * FROM incidents ORDER BY id DESC LIMIT 1")
            latest_incident = cur.fetchone()

    return {
        "hubs": hubs,
        "faults": faults,
        "scenarios": scenarios,
        "weather": weather,
        "stats": {
            "total_services": total_services,
            "disrupted_services": disrupted_services,
            "total_bookings": total_bookings,
        },
        "sample_services": sample_services,
        "incident": latest_incident,
    }


@app.get("/api/hubs", tags=["Operations Data"])
def list_hubs():
    """List all configured airport and rail hubs."""
    return {"hubs": get_all_hubs()}


@app.get("/api/weather/{hub}", tags=["Operations Data"])
def read_hub_weather(hub: str):
    """Fetch live Open-Meteo weather for a specific hub."""
    try:
        return get_hub_weather(hub.upper())
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail=f"Weather service unavailable: {exc}") from exc


@app.get("/api/playbook", tags=["Operations Data"])
def list_playbook_faults():
    """Return asset fault triage rules from data/playbook.json."""
    playbook = _load_playbook()
    return {"faults": [{"code": k, **v} for k, v in playbook.items()]}


@app.get("/api/services", tags=["Operations Data"])
def list_services(
    origin: str | None = None,
    mode: str | None = None,
    status: str | None = None,
    limit: int = Query(100, ge=1, le=500),
):
    """List flights and trains from Postgres with optional filters."""
    clauses, params = [], []
    if origin:
        clauses.append("origin = %s")
        params.append(origin.upper())
    if mode:
        clauses.append("mode = %s")
        params.append(mode.upper())
    if status:
        clauses.append("status = %s")
        params.append(status.upper())

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(limit)

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT * FROM services {where} ORDER BY sched_dep LIMIT %s", params)
            return {"services": cur.fetchall()}


@app.get("/api/bookings", tags=["Operations Data"])
def list_bookings(
    service_id: str | None = None,
    status: str | None = None,
    limit: int = Query(100, ge=1, le=500),
):
    """List passenger bookings from Postgres with optional filters."""
    clauses, params = [], []
    if service_id:
        clauses.append("service_id = %s")
        params.append(service_id)
    if status:
        clauses.append("status = %s")
        params.append(status.upper())

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(limit)

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT * FROM bookings {where} ORDER BY pnr LIMIT %s", params)
            return {"bookings": cur.fetchall()}


@app.get("/api/crew", tags=["Operations Data"])
def list_crew(home_hub: str | None = None, mode: str | None = None, status: str | None = None):
    """List crew rosters and remaining legal duty minutes."""
    clauses, params = [], []
    if home_hub:
        clauses.append("home_hub = %s")
        params.append(home_hub.upper())
    if mode:
        clauses.append("mode = %s")
        params.append(mode.upper())
    if status:
        clauses.append("status = %s")
        params.append(status.upper())

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT * FROM crew {where} ORDER BY crew_id", params)
            return {"crew": cur.fetchall()}


# ---------------------------------------------------------------------------
# Disruption Detection, Recovery Planning, Approval & Traveler Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/incidents", tags=["Disruptions & Recovery"])
def list_incidents():
    """List all disruptions, work orders, and recovery plans."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM incidents ORDER BY id DESC")
            return {"incidents": cur.fetchall()}


@app.get("/api/incidents/{incident_id}", tags=["Disruptions & Recovery"])
def get_incident(incident_id: int):
    """Fetch a single incident with its impact, work order, plans, and notifications."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM incidents WHERE id = %s", (incident_id,))
            inc = cur.fetchone()
            if not inc:
                raise HTTPException(status_code=404, detail="Incident not found")
            return inc


@app.post("/api/events/ingest", tags=["Disruptions & Recovery"])
def ingest_real_event(event: DisruptionEventIn):
    """Real-system ingestion webhook for external telemetry or weather alerts."""
    if not event.hub or not event.fault_code:
        raise HTTPException(
            status_code=422,
            detail="Both hub and fault_code are required for event ingestion.",
        )
    weather, incident = _create_incident(
        hub=event.hub.upper(),
        fault_code=event.fault_code,
        trigger_type=event.trigger_type,
        weather_override=event.weather_override,
        reference_time=event.reference_time,
        raw_log=event.raw_log,
        override_outage_mins=event.override_outage_mins,
    )
    return {"weather": weather, "incident": incident}


@app.post("/api/weather/check", tags=["Disruptions & Recovery"])
def check_live_weather_alerts():
    """Poll live weather and use the detection agent to determine whether to create incidents."""
    hubs = get_all_hubs()
    playbook = _load_playbook()
    default_air_fault = next((k for k, v in playbook.items() if v.get("mode") == "AIR"), next(iter(playbook)))
    alerts = []

    for h in hubs:
        try:
            assessment = detect_disruption_node({
                "hub": h["code"],
                "raw_log": "Scheduled live weather-feed assessment.",
            })
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=503, detail=f"Weather service unavailable: {exc}") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=502, detail=f"Detection agent returned invalid output: {exc}") from exc
        w = assessment["weather"]
        if w["severity"] == "CRITICAL":
            _, inc = _create_incident(
                hub=h["code"],
                fault_code=default_air_fault,
                trigger_type="WEATHER",
                weather_override=w,
                raw_log="AI detection agent classified live weather as critical.",
            )
            alerts.append(inc)

    return {"checked_hubs": len(hubs), "critical_incidents_created": len(alerts), "incidents": alerts}


@app.post("/api/simulate", tags=["Disruptions & Recovery"])
def simulate_event(event: DisruptionEventIn | None = None):
    """Trigger a simulated storm + fault using hub/fault from request or DB defaults."""
    if event and event.scenario_id:
        scenario = _load_scenarios().get(event.scenario_id)
        if not scenario:
            raise HTTPException(status_code=404, detail=f"Unknown demo scenario: {event.scenario_id}")
        hub = scenario["hub"]
        fault_code = scenario["fault_code"]
        trigger_type = scenario["trigger_type"]
        override = scenario["weather_override"]
        reference_time = event.reference_time
        raw_log = f"Simulated preset event: {event.scenario_id}."
        override_outage_mins = scenario["outage_mins"]
    elif event is None:
        hubs = get_all_hubs()
        playbook = _load_playbook()
        if not hubs or not playbook:
            raise HTTPException(status_code=400, detail="Database hubs or playbook.json is empty")
        hub = hubs[0]["code"]
        fault_code = next(iter(playbook))
        trigger_type = "COMBINED"
        override = {"wind_gusts_kmh": 76.0, "visibility_m": 450.0, "weather_code": 95, "temperature_c": 11.0}
        reference_time = None
        raw_log = "Simulated severe weather and asset disruption."
        override_outage_mins = None
    else:
        if not event.hub or not event.fault_code:
            raise HTTPException(
                status_code=422,
                detail="Provide either a scenario_id or both hub and fault_code.",
            )
        hub = event.hub.upper()
        fault_code = event.fault_code
        trigger_type = event.trigger_type
        override = event.weather_override or {
            "wind_gusts_kmh": 76.0, "visibility_m": 450.0, "weather_code": 95, "temperature_c": 11.0,
        }
        reference_time = event.reference_time
        raw_log = event.raw_log or "Simulated severe weather and asset disruption."
        override_outage_mins = event.override_outage_mins

    weather, incident = _create_incident(
        hub=hub,
        fault_code=fault_code,
        trigger_type=trigger_type,
        weather_override=override,
        reference_time=reference_time,
        raw_log=raw_log,
        override_outage_mins=override_outage_mins,
    )
    return {"weather": weather, "incident": incident}


@app.post("/api/incidents/{incident_id}/approve", tags=["Disruptions & Recovery"])
def approve_plan(incident_id: int, option: str = Query(..., pattern="^[AB]$")):
    """Resume the paused workflow with controller approval, then apply its plan atomically."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT status, workflow_thread_id, hub, impact_json, work_order_json, plans_json, agent_trace_json
                FROM incidents WHERE id = %s
                """,
                (incident_id,),
            )
            workflow = cur.fetchone()
    if not workflow:
        raise HTTPException(status_code=404, detail="Incident not found")
    if workflow["status"] == "APPROVED":
        raise HTTPException(status_code=400, detail="Incident already approved")
    if not workflow["workflow_thread_id"]:
        raise HTTPException(status_code=409, detail="Incident has no resumable agent workflow.")

    try:
        workflow_state = resume_after_controller_approval(
            workflow["workflow_thread_id"],
            option,
            fallback_state={
                "hub": workflow["hub"],
                "impact": workflow["impact_json"],
                "work_order": workflow["work_order_json"],
                "plans": workflow["plans_json"],
                "agent_trace": workflow["agent_trace_json"],
            },
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=f"Communication agent returned invalid output: {exc}") from exc
    notifications = workflow_state.get("notifications")
    if not isinstance(notifications, list):
        raise HTTPException(status_code=502, detail="Passenger communication agent did not return notifications.")

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM incidents WHERE id = %s FOR UPDATE", (incident_id,))
            inc = cur.fetchone()
            if not inc:
                raise HTTPException(status_code=404, detail="Incident not found")
            if inc["status"] == "APPROVED":
                raise HTTPException(status_code=400, detail="Incident already approved")

            chosen = next((p for p in inc["plans_json"] if p["option"] == option), None)
            if not chosen:
                raise HTTPException(status_code=400, detail="Invalid option")

            muts = chosen["mutations"]
            for rb in muts["rebook_pax"]:
                cur.execute(
                    """
                    SELECT source.destination AS source_destination, source.est_dep AS source_departure,
                           target.origin AS target_origin, target.destination AS target_destination,
                           target.est_dep AS target_departure, target.duration_mins AS target_duration,
                           target.status AS target_status, connector.est_dep AS connection_departure
                    FROM bookings b
                    JOIN services source ON source.id = b.service_id
                    JOIN services target ON target.id = %s
                    LEFT JOIN services connector ON connector.id = b.connecting_service_id
                    WHERE b.pnr = %s AND b.service_id = %s AND b.status != 'REBOOKED'
                    FOR UPDATE OF b, source, target
                    """,
                    (rb["to_service"], rb["pnr"], rb["from_service"]),
                )
                route = cur.fetchone()
                if not route or route["source_destination"] != route["target_destination"]:
                    raise HTTPException(status_code=409, detail="A proposed passenger route is no longer valid.")
                if route["target_origin"] != inc["hub"] or route["target_status"] != "ON_TIME":
                    raise HTTPException(status_code=409, detail="A proposed alternate service is no longer available.")
                arrival = route["target_departure"] + timedelta(minutes=route["target_duration"])
                if route["target_departure"] < route["source_departure"] or (
                    route["connection_departure"] is not None
                    and arrival + timedelta(minutes=25) > route["connection_departure"]
                ):
                    raise HTTPException(status_code=409, detail="A proposed route no longer meets connection timing.")
                cur.execute(
                    """
                    UPDATE services SET booked = booked + 1
                    WHERE id = %s AND status = 'ON_TIME' AND booked < capacity
                    RETURNING id
                    """,
                    (rb["to_service"],),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=409, detail="Alternate service capacity changed; replan required.")
                cur.execute(
                    """
                    UPDATE bookings SET service_id = %s, status = 'REBOOKED'
                    WHERE pnr = %s AND service_id = %s AND status != 'REBOOKED'
                    RETURNING pnr
                    """,
                    (rb["to_service"], rb["pnr"], rb["from_service"]),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=409, detail="Passenger booking changed; replan required.")
                cur.execute(
                    "UPDATE services SET booked = GREATEST(0, booked - 1) WHERE id = %s",
                    (rb["from_service"],),
                )

            for d in muts["delay_services"]:
                cur.execute(
                    "UPDATE services SET est_dep = est_dep + (%s || ' minutes')::interval, "
                    "status = 'DELAYED' WHERE id = %s AND status = 'ON_TIME' RETURNING id",
                    (d["delay_mins"], d["id"]),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=409, detail="A service changed since planning; replan required.")

            for cid in muts["cancel_services"]:
                cur.execute(
                    "UPDATE services SET status = 'CANCELLED' WHERE id = %s AND status = 'ON_TIME' RETURNING id",
                    (cid,),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=409, detail="A service changed since planning; replan required.")

            for cs in muts["crew_swaps"]:
                cur.execute(
                    "UPDATE crew SET status = 'ACTIVE' WHERE crew_id = %s AND status = 'STANDBY' RETURNING crew_id",
                    (cs["new_crew_id"],),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=409, detail="Standby crew assignment changed; replan required.")
                cur.execute(
                    "UPDATE services SET crew_id = %s WHERE id = %s AND status = 'ON_TIME' RETURNING id",
                    (cs["new_crew_id"], cs["service_id"]),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=409, detail="Crew-affected service changed; replan required.")

            cur.execute(
                """
                UPDATE incidents
                SET status = 'APPROVED', approved_option = %s, notifications_json = %s::jsonb,
                    agent_trace_json = %s::jsonb
                WHERE id = %s
                RETURNING *
                """,
                (
                    option, json.dumps(notifications),
                    json.dumps(workflow_state.get("agent_trace", [])), incident_id,
                ),
            )
            updated = cur.fetchone()

    return {"incident": updated}


@app.post("/api/incidents/{incident_id}/replan", tags=["Disruptions & Recovery"])
def dynamic_replan(incident_id: int, extra_delay_mins: int = Query(60, ge=1, le=1440)):
    """Re-run the agent workflow with an extended repair estimate and refreshed operational data."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM incidents WHERE id = %s", (incident_id,))
            old = cur.fetchone()
            if not old:
                raise HTTPException(status_code=404, detail="Incident not found")

    new_outage = old["impact_json"]["outage_mins"] + extra_delay_mins
    weather, new_inc = _create_incident(
        hub=old["hub"],
        fault_code=old["work_order_json"]["fault_code"],
        trigger_type="REPLAN",
        override_outage_mins=new_outage,
        raw_log=f"Repair estimate increased by {extra_delay_mins} minutes after new operational information.",
    )
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE incidents SET status = 'REPLANNED' WHERE id = %s", (incident_id,))
    return {"weather": weather, "incident": new_inc}


@app.post("/api/incidents/{incident_id}/confirm-pnr", tags=["Travelers"])
def confirm_traveler_pnr(incident_id: int, pnr: str):
    """Traveler clicks 'Confirm Rebooking' on their alert."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT notifications_json FROM incidents WHERE id = %s FOR UPDATE", (incident_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Incident not found")
            notifs = row["notifications_json"]
            matched = False
            for n in notifs:
                if n["pnr"] == pnr:
                    n["confirmed"] = True
                    matched = True
            if not matched:
                raise HTTPException(status_code=404, detail=f"Booking {pnr} not found on this incident")
            cur.execute(
                "UPDATE incidents SET notifications_json = %s::jsonb WHERE id = %s",
                (json.dumps(notifs), incident_id),
            )
    return {"ok": True, "pnr": pnr}


@app.post("/api/reset", tags=["Admin"])
def reset_from_data_files():
    """Reload Postgres tables exclusively from external data/*.json files."""
    try:
        counts = seed_database()
        return {"ok": True, "seeded": counts}
    except psycopg.Error as exc:
        raise HTTPException(status_code=500, detail=str(exc))
