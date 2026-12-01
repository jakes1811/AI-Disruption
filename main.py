"""FastAPI backend: full REST endpoints for real systems, weather/telemetry ingestion, and UI."""

import json
import logging
import math
from queue import Empty, Queue
from threading import Lock, Thread
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi import FastAPI, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field
import psycopg

from backend.core.database import ensure_runtime_schema, get_conn
from backend.core.rules import load_rules
from backend.core.seed import seed_database
from backend.services import asset_health, trips
from backend.services import integration_service
from backend.services.weather_service import get_all_hubs, get_hub_weather
from backend.agents.disruption_detection import detect_disruption_node
from backend.agents.plan_explainer import explanations_enabled, start_explanation
from backend.agents.recovery_planning import edit_plan, editable_choices
from backend.workflows.human_controller import (
    resume_after_controller_approval,
    start_disruption_workflow,
)

logger = logging.getLogger(__name__)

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


class PlanEditIn(BaseModel):
    """The complete set of actions the controller wants, replacing the plan's own."""

    moves: dict[str, str] = Field(default_factory=dict, max_length=1000)
    onward: dict[str, str] = Field(default_factory=dict, max_length=1000)
    crew: dict[str, str] = Field(default_factory=dict, max_length=100)
    cancel_services: list[str] = Field(default_factory=list, max_length=100)


class OperatingModeIn(BaseModel):
    mode: str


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
    progress_callback=None,
    replaces_incident_id: int | None = None,
    previous: dict | None = None,
    asset_reading: dict | None = None,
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
            "asset_reading": asset_reading,
        }, progress_callback=progress_callback)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail=f"Weather service unavailable: {exc}") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=f"Disruption workflow returned invalid output: {exc}") from exc

    required = ("weather", "impact", "work_order")
    if any(not state.get(key) for key in required):
        raise HTTPException(status_code=422, detail="The agent workflow did not produce an actionable incident.")

    weather = state["weather"]
    impact = {**state["impact"], "weather": weather}
    operating_mode = integration_service.get_operating_mode()
    impact["data_sources"] = {
        "operating_mode": operating_mode,
        "service_schedule": "SIMULATED",
        "passenger_manifest": "SIMULATED",
        "crew_roster": "SIMULATED",
        "asset_telemetry": (
            asset_reading.get("data_status", "SIMULATED")
            if asset_reading else "SIMULATED"
        ),
        "weather": weather.get("data_status", "UNAVAILABLE"),
    }
    if previous:
        impact["previous"] = previous
    if asset_reading:
        impact["asset_reading"] = asset_reading
    work_order = state["work_order"]
    plans = state.get("plans", [])
    status = "PENDING_APPROVAL" if plans else "NO_IMPACT"
    explain = bool(plans) and explanations_enabled()
    summary = f"{hub} {trigger_type}: {work_order['title']} ({impact['outage_mins']} min outage)"
    if progress_callback:
        progress_callback("save", "started")
    with get_conn() as conn:
        with conn.cursor() as cur:
            if replaces_incident_id is not None:
                # Recheck here: the incident may have been replaced while planning ran.
                cur.execute(
                    "UPDATE incidents SET status = 'REPLANNED' "
                    "WHERE id = %s AND status IN ('PENDING_APPROVAL', 'APPROVED', 'REJECTED') RETURNING id",
                    (replaces_incident_id,),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=409, detail="This incident was already replaced.")
            # A newer assessment of the same fault makes earlier unapproved plans obsolete.
            cur.execute(
                """
                UPDATE incidents SET status = 'SUPERSEDED'
                WHERE hub = %s AND work_order_json->>'fault_code' = %s AND status = 'PENDING_APPROVAL'
                """,
                (hub, work_order["fault_code"]),
            )
            cur.execute(
                """
                INSERT INTO incidents (
                    hub, trigger_type, summary, status, impact_json, work_order_json, plans_json,
                    workflow_thread_id, agent_trace_json, ai_explanation_json
                )
                VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s::jsonb, %s::jsonb)
                RETURNING *
                """,
                (
                    hub, trigger_type, summary, status, json.dumps(impact), json.dumps(work_order),
                    json.dumps(plans), thread_id, json.dumps(state.get("agent_trace", [])),
                    json.dumps({"status": "pending"} if explain else {}),
                ),
            )
            incident = cur.fetchone()

    if explain:
        start_explanation(incident["id"])
    if progress_callback:
        progress_callback("save", "completed")
    return weather, incident


# ---------------------------------------------------------------------------
# UI & Health
# ---------------------------------------------------------------------------

@app.on_event("startup")
def migrate_runtime_schema():
    ensure_runtime_schema()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM hubs")
            if cur.fetchone()["cnt"]:
                asset_health.seed_assets(cur)
    try:
        integration_service.MQTT_TELEMETRY.start()
    except Exception:
        logger.exception("MQTT telemetry adapter could not start; other data sources remain available.")


@app.on_event("shutdown")
def stop_mqtt_adapter():
    integration_service.MQTT_TELEMETRY.stop()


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
    mode = integration_service.get_operating_mode()
    integrations = integration_service.get_integration_snapshot(mode)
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
            sample_services = [
                {**service, "data_status": "SIMULATED"}
                for service in cur.fetchall()
            ]
            cur.execute("SELECT * FROM incidents ORDER BY id DESC LIMIT 1")
            latest_incident = cur.fetchone()
            assets = asset_health.list_assets(cur)

    return {
        "hubs": hubs,
        "faults": faults,
        "scenarios": scenarios,
        "weather": weather,
        "assets": assets,
        "mode": mode,
        "integrations": integrations,
        "data_sources": {
            "operating_mode": mode,
            "flight_tracking": integrations["category_status"]["flight_tracking"],
            "rail_schedule": integrations["category_status"]["rail_schedule"],
            "rail_realtime": integrations["category_status"]["rail_realtime"],
            "asset_telemetry": integrations["category_status"]["asset_telemetry"],
            "service_schedule": "SIMULATED",
            "passenger_manifest": "SIMULATED",
            "crew_roster": "SIMULATED",
        },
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
    return {
        "hubs": [
            {**hub, "data_status": "SIMULATED"}
            for hub in get_all_hubs()
        ]
    }


@app.get("/api/mode", tags=["Operations Data"])
def read_operating_mode():
    return {"mode": integration_service.get_operating_mode()}


@app.put("/api/mode", tags=["Operations Data"])
def update_operating_mode(request: OperatingModeIn):
    try:
        mode = integration_service.set_operating_mode(request.mode)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"mode": mode}


@app.post("/api/integrations/refresh", tags=["Operations Data"])
def refresh_integrations():
    """Fetch configured live flight, rail, and sensor data without modifying demo schedules."""
    try:
        result = integration_service.refresh_live_data(_ingest_live_sensor)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {**result, "snapshot": integration_service.get_integration_snapshot("LIVE")}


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
            return {
                "services": [
                    {**service, "data_status": "SIMULATED"}
                    for service in cur.fetchall()
                ]
            }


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
            # Leave out trip_token: it is the traveler's private link.
            cur.execute(
                "SELECT pnr, passenger_name, tier, special_need, service_id, "
                f"connecting_service_id, status FROM bookings {where} ORDER BY pnr LIMIT %s",
                params,
            )
            return {"bookings": cur.fetchall(), "data_status": "SIMULATED"}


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
            return {"crew": cur.fetchall(), "data_status": "SIMULATED"}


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


class AssetReadingIn(BaseModel):
    value: float = Field(allow_inf_nan=False)


# One reading at a time, so a burst of critical readings opens a single incident.
_asset_lock = Lock()


@app.get("/api/assets", tags=["Asset Health"])
def list_assets():
    """Equipment with its limits and recent readings."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            return {"assets": asset_health.list_assets(cur)}


@app.post("/api/assets/{asset_id}/readings", tags=["Asset Health"])
def record_asset_reading(asset_id: str, reading: AssetReadingIn):
    """Store a reading. When an asset becomes critical, run the agents and open an incident."""
    if integration_service.get_operating_mode() != integration_service.SIMULATED:
        raise HTTPException(
            status_code=409,
            detail="Manual/demo readings are disabled in LIVE mode; use a configured sensor provider.",
        )
    with _asset_lock:
        with get_conn() as conn:
            with conn.cursor() as cur:
                asset = asset_health.get_asset(cur, asset_id)
                if not asset:
                    raise HTTPException(status_code=404, detail=f"Unknown asset: {asset_id}")
                before = asset_health.latest_event(cur, asset_id)
                event = asset_health.record_reading(cur, asset, reading.value)
        # The reading is kept even if opening an incident fails; the next one tries again.
        incident = None
        if event["severity"] == "CRITICAL":
            known = before["incident_id"] if before and before["severity"] == "CRITICAL" else None
            if known is None:
                _, incident = _create_incident(
                    hub=asset["hub"],
                    fault_code=asset["fault_code"],
                    trigger_type="ASSET",
                    raw_log=f"Critical reading from asset {asset_id}.",
                    asset_reading=asset_health.evidence(asset, event),
                )
                known = incident["id"]
            with get_conn() as conn:
                with conn.cursor() as cur:
                    asset_health.link_incident(cur, event["id"], known)
            event["incident_id"] = known
    return {"event": event, "incident": incident}


def _provider_timestamp(value) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(
            value / 1000 if value > 10_000_000_000 else value,
            timezone.utc,
        )
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    raise ValueError("Sensor timestamp must be ISO 8601 or a Unix timestamp.")


def _ingest_live_sensor(record: dict) -> bool:
    """Validate and persist one provider reading; only fresh critical readings open incidents."""
    if integration_service.get_operating_mode() != integration_service.LIVE:
        return False
    asset_id = record.get("asset_id")
    if not isinstance(asset_id, str) or not asset_id:
        raise ValueError("Sensor telemetry must include asset_id.")
    if isinstance(record.get("value"), bool):
        raise ValueError("Sensor telemetry value must be numeric.")
    try:
        value = float(record["value"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Sensor telemetry for {asset_id} has no numeric value.") from exc
    if not math.isfinite(value):
        raise ValueError(f"Sensor telemetry for {asset_id} must be finite.")
    metric = record.get("metric")
    timestamp = record.get("observed_at", record.get("timestamp"))
    event_id = record.get("event_id")
    if str(record.get("source") or "").upper() == "MQTT" and timestamp is None and not event_id:
        raise ValueError("MQTT telemetry requires timestamp or event_id for deduplication.")
    observed_at = _provider_timestamp(timestamp)
    now = datetime.now(timezone.utc)
    data_status = (
        "STALE"
        if now - observed_at > timedelta(minutes=5)
        or observed_at - now > timedelta(minutes=1)
        else "LIVE"
    )
    source = str(record.get("source") or "External sensor")
    with _asset_lock:
        with get_conn() as conn:
            with conn.cursor() as cur:
                asset = asset_health.get_asset(cur, asset_id)
                if not asset:
                    raise ValueError(f"Sensor telemetry references unknown asset {asset_id}.")
                if metric and str(metric).strip().casefold() != asset["metric"].strip().casefold():
                    raise ValueError(
                        f"Sensor metric for {asset_id} does not match configured asset metric."
                    )
                source_record_id = str(event_id) if event_id else observed_at.isoformat()
                if asset_health.provider_event_exists(
                    cur, asset_id, source, observed_at, source_record_id
                ):
                    return False
                before = asset_health.latest_event(cur, asset_id)
                event = asset_health.record_reading(
                    cur,
                    asset,
                    value,
                    source=source,
                    data_status=data_status,
                    provider_timestamp=observed_at,
                    source_record_id=source_record_id,
                )
        if data_status == "LIVE" and event["severity"] == "CRITICAL":
            known = before["incident_id"] if before and before["severity"] == "CRITICAL" else None
            if known is None:
                _, incident = _create_incident(
                    hub=asset["hub"],
                    fault_code=asset["fault_code"],
                    trigger_type="ASSET",
                    raw_log=f"Live {source} reading from asset {asset_id}.",
                    asset_reading=asset_health.evidence(asset, event),
                )
                known = incident["id"]
            else:
                incident = None
            with get_conn() as conn:
                with conn.cursor() as cur:
                    asset_health.link_incident(cur, event["id"], known)
        return data_status == "LIVE"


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


def _resolve_simulation(event: DisruptionEventIn | None) -> dict:
    """Resolve a preset or explicit event into workflow inputs."""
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

    return {
        "hub": hub,
        "fault_code": fault_code,
        "trigger_type": trigger_type,
        "weather_override": override,
        "reference_time": reference_time,
        "raw_log": raw_log,
        "override_outage_mins": override_outage_mins,
    }


_SIMULATION_STAGE_MESSAGES = {
    "detect": "Detecting disruption and identifying the fault",
    "triage": "Diagnosing the affected asset",
    "impact": "Assessing affected services, passengers, and crew",
    "plan": "Generating and validating recovery plans",
    "save": "Saving the incident for controller review",
}


def _execute_simulation(parameters: dict, progress_callback=None) -> dict:
    if progress_callback is None:
        weather, incident = _create_incident(**parameters)
    else:
        weather, incident = _create_incident(
            **parameters,
            progress_callback=progress_callback,
        )
    return {"weather": weather, "incident": incident}


def _simulation_event_stream(parameters: dict):
    events: Queue[dict | None] = Queue()

    def report_progress(stage: str, status: str) -> None:
        message = _SIMULATION_STAGE_MESSAGES.get(stage)
        if message:
            events.put({
                "type": "progress",
                "stage": stage,
                "status": status,
                "message": message,
            })

    def run_simulation() -> None:
        try:
            result = _execute_simulation(parameters, report_progress)
            events.put({"type": "result", "data": jsonable_encoder(result)})
        except HTTPException as exc:
            events.put({
                "type": "error",
                "detail": jsonable_encoder(exc.detail),
            })
        except Exception as exc:
            logger.exception("Unexpected error while streaming scenario progress")
            events.put({
                "type": "error",
                "detail": str(exc) or "Scenario processing failed.",
            })
        finally:
            events.put(None)

    def event_stream():
        yield 'data: {"type":"progress","stage":"workflow","status":"started","message":"Starting scenario workflow"}\n\n'
        Thread(target=run_simulation, daemon=True).start()
        while True:
            try:
                event = events.get(timeout=15)
            except Empty:
                yield ": keep-alive\n\n"
                continue
            if event is None:
                break
            yield f"data: {json.dumps(event, separators=(',', ':'))}\n\n"

    return event_stream()


@app.post("/api/simulate", tags=["Disruptions & Recovery"])
def simulate_event(event: DisruptionEventIn | None = None):
    """Trigger a simulated storm + fault using hub/fault from request or DB defaults."""
    if integration_service.get_operating_mode() != integration_service.SIMULATED:
        raise HTTPException(status_code=409, detail="Switch to SIMULATED mode to run demo scenarios.")
    return _execute_simulation(_resolve_simulation(event))


@app.post("/api/simulate/stream", tags=["Disruptions & Recovery"])
def simulate_event_stream(event: DisruptionEventIn | None = None):
    """Stream LangGraph task progress, then return the completed simulation result."""
    if integration_service.get_operating_mode() != integration_service.SIMULATED:
        raise HTTPException(status_code=409, detail="Switch to SIMULATED mode to run demo scenarios.")
    parameters = _resolve_simulation(event)
    return StreamingResponse(
        _simulation_event_stream(parameters),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def _require_pending(status: str) -> None:
    if status == "APPROVED":
        raise HTTPException(status_code=400, detail="Incident already approved")
    if status == "NO_IMPACT":
        raise HTTPException(status_code=409, detail="Nothing is affected, so there is no plan to approve.")
    if status == "REJECTED":
        raise HTTPException(
            status_code=409, detail="These plans were rejected; report a change to get new plans."
        )
    if status != "PENDING_APPROVAL":
        raise HTTPException(
            status_code=409, detail="A newer assessment replaced this incident; approve that one instead."
        )


def _apply_onward(cur, move: dict, connection_time: timedelta) -> None:
    """Rebook one traveler who would miss a connection, rechecking route, time, and seat."""
    cur.execute(
        """
        SELECT first.origin, first.destination, first.est_dep, first.duration_mins,
               old.destination AS final_destination,
               target.origin AS target_origin, target.destination AS target_destination,
               target.est_dep AS target_departure, target.status AS target_status
        FROM bookings b
        JOIN services first ON first.id = b.service_id
        JOIN services old ON old.id = b.connecting_service_id
        JOIN services target ON target.id = %s
        WHERE b.pnr = %s AND b.service_id = %s AND b.connecting_service_id = %s
        FOR UPDATE OF b, target
        """,
        (move["to_service"], move["pnr"], move["from_service"], move["from_connection"]),
    )
    row = cur.fetchone()
    direct = move["kind"] == "direct"
    if (
        not row
        or row["target_status"] == "CANCELLED"
        or row["target_destination"] != row["final_destination"]
        or row["target_origin"] != (row["origin"] if direct else row["destination"])
    ):
        raise HTTPException(status_code=409, detail="A proposed onward route is no longer valid; replan required.")
    ready = (
        datetime.now(timezone.utc) if direct
        else row["est_dep"] + timedelta(minutes=row["duration_mins"]) + connection_time
    )
    if row["target_departure"] < ready:
        raise HTTPException(status_code=409, detail="A proposed onward service can no longer be reached; replan required.")
    cur.execute(
        "UPDATE services SET booked = booked + 1 WHERE id = %s AND booked < capacity RETURNING id",
        (move["to_service"],),
    )
    if not cur.fetchone():
        raise HTTPException(status_code=409, detail="Onward service capacity changed; replan required.")
    released = [move["from_connection"]] + ([move["from_service"]] if direct else [])
    cur.execute(
        "UPDATE services SET booked = GREATEST(0, booked - 1) WHERE id = ANY(%s)", (released,)
    )
    cur.execute(
        """
        UPDATE bookings SET service_id = %s, connecting_service_id = %s, status = 'REBOOKED'
        WHERE pnr = %s
        """,
        (
            move["to_service"] if direct else move["from_service"],
            None if direct else move["to_service"],
            move["pnr"],
        ),
    )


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
    _require_pending(workflow["status"])
    if not any(plan["option"] == option for plan in workflow["plans_json"]):
        raise HTTPException(status_code=400, detail="Invalid option")
    if any(
        "from_est_dep" not in delay
        for plan in workflow["plans_json"]
        for delay in plan["mutations"]["delay_services"]
    ):
        raise HTTPException(
            status_code=409, detail="This plan was made by an older version; replan required."
        )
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
            _require_pending(inc["status"])
            if inc["plans_json"] != workflow["plans_json"]:
                raise HTTPException(
                    status_code=409, detail="A plan was edited while approving; review it and approve again."
                )

            chosen = next((p for p in inc["plans_json"] if p["option"] == option), None)
            if not chosen:
                raise HTTPException(status_code=400, detail="Invalid option")

            muts = chosen["mutations"]
            connection_time = timedelta(minutes=load_rules()["connection_mins"])
            for rb in muts["rebook_pax"]:
                cur.execute(
                    """
                    SELECT source.destination AS source_destination, source.sched_dep AS source_departure,
                           target.origin AS target_origin, target.destination AS target_destination,
                           target.est_dep AS target_departure, target.duration_mins AS target_duration,
                           target.status AS target_status, connector.est_dep AS connection_departure
                    FROM bookings b
                    JOIN services source ON source.id = b.service_id
                    JOIN services target ON target.id = %s
                    LEFT JOIN services connector ON connector.id = b.connecting_service_id
                    WHERE b.pnr = %s AND b.service_id = %s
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
                if route["target_departure"] <= datetime.now(timezone.utc):
                    raise HTTPException(
                        status_code=409, detail="An alternate service already departed; replan required."
                    )
                if route["target_departure"] < route["source_departure"] or (
                    route["connection_departure"] is not None
                    and arrival + connection_time > route["connection_departure"]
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
                    WHERE pnr = %s AND service_id = %s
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
                    "UPDATE services SET est_dep = %s, status = 'DELAYED' "
                    "WHERE id = %s AND est_dep = %s AND status != 'CANCELLED' RETURNING id",
                    (d["new_est_dep"], d["id"], d["from_est_dep"]),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=409, detail="A service changed since planning; replan required.")

            for cid in muts["cancel_services"]:
                cur.execute(
                    "UPDATE services SET status = 'CANCELLED' WHERE id = %s AND status != 'CANCELLED' RETURNING id",
                    (cid,),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=409, detail="A service changed since planning; replan required.")

            # After delays and cancellations, so connection times are checked as they will be.
            for move in muts.get("onward_pax", []):
                _apply_onward(cur, move, connection_time)

            for cs in muts["crew_swaps"]:
                cur.execute(
                    "UPDATE crew SET status = 'ACTIVE' WHERE crew_id = %s AND status = 'STANDBY' RETURNING crew_id",
                    (cs["new_crew_id"],),
                )
                if not cur.fetchone():
                    raise HTTPException(status_code=409, detail="Standby crew assignment changed; replan required.")
                cur.execute(
                    "UPDATE services SET crew_id = %s WHERE id = %s AND status != 'CANCELLED' RETURNING id",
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


def _load_editable(cur, incident_id: int, option: str, lock: bool = False) -> tuple[dict, dict]:
    cur.execute(
        "SELECT * FROM incidents WHERE id = %s" + (" FOR UPDATE" if lock else ""), (incident_id,)
    )
    inc = cur.fetchone()
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")
    _require_pending(inc["status"])
    plan = next((p for p in inc["plans_json"] if p["option"] == option), None)
    if not plan:
        raise HTTPException(status_code=400, detail="Invalid option")
    if "standby_crew" not in inc["impact_json"]:
        raise HTTPException(
            status_code=409, detail="This plan was made by an older version; replan required."
        )
    return inc, plan


def _checked_edit(inc: dict, plan: dict, edit: PlanEditIn) -> dict:
    fault = _load_playbook().get(inc["work_order_json"]["fault_code"], {})
    try:
        return edit_plan(
            inc["hub"], plan, inc["impact_json"], fault, edit.moves, edit.crew,
            edit.cancel_services, edit.onward,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _save_plan(cur, inc: dict, plan: dict, action: str) -> dict:
    """Store a changed plan, and discard the AI summary that described the old one."""
    plans = [plan if p["option"] == plan["option"] else p for p in inc["plans_json"]]
    trace = inc["agent_trace_json"] + [{"agent": "Human Controller Workflow", "action": action}]
    cur.execute(
        """
        UPDATE incidents
        SET plans_json = %s::jsonb, agent_trace_json = %s::jsonb, ai_explanation_json = %s::jsonb
        WHERE id = %s
        RETURNING *
        """,
        (
            json.dumps(plans), json.dumps(trace),
            json.dumps(
                {"status": "pending", "briefs": inc["ai_explanation_json"].get("briefs") or {}}
                if explanations_enabled() else {}
            ),
            inc["id"],
        ),
    )
    return cur.fetchone()


@app.get("/api/incidents/{incident_id}/plans/{option}/choices", tags=["Disruptions & Recovery"])
def get_plan_choices(incident_id: int, option: str):
    """List the changes a controller may make to a plan."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            inc, _ = _load_editable(cur, incident_id, option)
    return editable_choices(inc["hub"], inc["impact_json"])


@app.post("/api/incidents/{incident_id}/plans/{option}/preview", tags=["Disruptions & Recovery"])
def preview_plan_edit(incident_id: int, option: str, edit: PlanEditIn):
    """Check and measure an edit without saving it."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            inc, plan = _load_editable(cur, incident_id, option)
    return {"plan": _checked_edit(inc, plan, edit)}


@app.put("/api/incidents/{incident_id}/plans/{option}", tags=["Disruptions & Recovery"])
def save_plan_edit(incident_id: int, option: str, edit: PlanEditIn):
    """Save the controller's version of a plan. It still needs approval before anything changes."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            inc, plan = _load_editable(cur, incident_id, option, lock=True)
            edited = _checked_edit(inc, plan, edit)
            if edited["mutations"] == plan["mutations"]:
                raise HTTPException(status_code=422, detail="Nothing was changed.")
            before, after = plan["metrics"], edited["metrics"]
            updated = _save_plan(
                cur, inc, edited,
                f"Controller edited Plan {option}: travelers moved "
                f"{before['pax_rerouted']} to {after['pax_rerouted']}, estimated cost "
                f"${before['estimated_cost_usd']:,} to ${after['estimated_cost_usd']:,}.",
            )
    if explanations_enabled():
        start_explanation(incident_id)
    return {"incident": updated}


@app.delete("/api/incidents/{incident_id}/plans/{option}/edits", tags=["Disruptions & Recovery"])
def undo_plan_edits(incident_id: int, option: str):
    """Restore the calculated version of an edited plan."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            inc, plan = _load_editable(cur, incident_id, option, lock=True)
            if "original" not in plan:
                raise HTTPException(status_code=409, detail="This plan has not been edited.")
            updated = _save_plan(
                cur, inc, plan["original"], f"Controller restored the calculated Plan {option}."
            )
    if explanations_enabled():
        start_explanation(incident_id)
    return {"incident": updated}


@app.post("/api/incidents/{incident_id}/reject", tags=["Disruptions & Recovery"])
def reject_plans(incident_id: int, reason: str = Query(..., min_length=3, max_length=500)):
    """Record that the controller rejected the proposed plans; nothing is changed."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT status, agent_trace_json FROM incidents WHERE id = %s FOR UPDATE",
                (incident_id,),
            )
            inc = cur.fetchone()
            if not inc:
                raise HTTPException(status_code=404, detail="Incident not found")
            _require_pending(inc["status"])
            trace = inc["agent_trace_json"] + [{
                "agent": "Human Controller Workflow",
                "action": f"Controller rejected the plans: {reason.strip()}",
            }]
            cur.execute(
                """
                UPDATE incidents
                SET status = 'REJECTED', controller_note = %s, agent_trace_json = %s::jsonb
                WHERE id = %s
                RETURNING *
                """,
                (reason.strip(), json.dumps(trace), incident_id),
            )
            return {"incident": cur.fetchone()}


@app.post("/api/incidents/{incident_id}/replan", tags=["Disruptions & Recovery"])
def dynamic_replan(incident_id: int, extra_delay_mins: int = Query(60, ge=1, le=1440)):
    """Re-run the agent workflow with an extended repair estimate and refreshed operational data."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM incidents WHERE id = %s", (incident_id,))
            old = cur.fetchone()
            if not old:
                raise HTTPException(status_code=404, detail="Incident not found")

    if old["status"] not in {"PENDING_APPROVAL", "APPROVED", "REJECTED"}:
        raise HTTPException(
            status_code=409, detail="Only a current incident can be replanned; run a new event instead."
        )

    impact = old["impact_json"]
    now = datetime.now(timezone.utc)
    start = (
        datetime.fromisoformat(impact["outage_start"]) if "outage_start" in impact else old["created_at"]
    )
    if start + timedelta(minutes=impact["outage_mins"]) > now:
        # Extend the same outage, so time already counted is not added twice.
        new_outage = impact["outage_mins"] + extra_delay_mins
    else:
        # The earlier window has passed, so the extra time is a new outage from now.
        start = now
        playbook = _load_playbook().get(old["work_order_json"]["fault_code"], {})
        new_outage = max(extra_delay_mins, playbook.get("repair_min_mins", 45))
    known_weather = impact.get("weather")
    weather, new_inc = _create_incident(
        hub=old["hub"],
        fault_code=old["work_order_json"]["fault_code"],
        trigger_type="REPLAN",
        reference_time=start,
        # Keep a simulated storm in force; refresh live readings.
        weather_override=(
            known_weather
            if known_weather and known_weather.get("source") not in {"OPEN_METEO_LIVE", "UNAVAILABLE"}
            else None
        ),
        replaces_incident_id=incident_id,
        asset_reading=impact.get("asset_reading"),
        previous={
            "incident_id": incident_id,
            "outage_mins": impact["outage_mins"],
            "services": len(impact["direct_services"]),
            "passengers": impact["total_passengers"],
            "missed_connections": impact["missed_connections_count"],
            "crew_timeouts": len(impact["crew_timeouts"]),
        },
        override_outage_mins=new_outage,
        raw_log=f"Repair estimate increased by {extra_delay_mins} minutes after new operational information.",
    )
    return {"weather": weather, "incident": new_inc}


class TripChangeIn(BaseModel):
    service_id: str = Field(max_length=50)
    kind: str = Field(default="service", pattern="^(service|connection|direct)$")


class TripHelpIn(BaseModel):
    message: str = Field(default="", max_length=300)


def _trip_call(function, *args):
    try:
        return function(*args)
    except trips.TripNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except trips.TripConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/trips/{token}", tags=["Travelers"])
def get_trip(token: str):
    """One traveler's live journey and the options open to them."""
    return _trip_call(trips.get_trip, token)


@app.post("/api/trips/{token}/accept", tags=["Travelers"])
def accept_trip(token: str):
    """The traveler accepts the journey shown to them."""
    return _trip_call(trips.accept_trip, token)


@app.post("/api/trips/{token}/change", tags=["Travelers"])
def change_trip(token: str, change: TripChangeIn):
    """The traveler moves to another service from their list of options."""
    return _trip_call(trips.change_trip, token, change.service_id, change.kind)


@app.post("/api/trips/{token}/help", tags=["Travelers"])
def request_trip_help(token: str, request: TripHelpIn):
    """The traveler asks the operations team for help."""
    return _trip_call(trips.request_help, token, request.message)


@app.post("/api/incidents/{incident_id}/helped", tags=["Travelers"])
def mark_traveler_helped(incident_id: int, pnr: str):
    """The controller records that a help request was dealt with."""
    _trip_call(trips.mark_helped, incident_id, pnr)
    return {"ok": True, "pnr": pnr}


@app.post("/api/reset", tags=["Admin"])
def reset_from_data_files():
    """Reload Postgres tables exclusively from external data/*.json files."""
    try:
        counts = seed_database()
        ensure_runtime_schema()
        integration_service.set_operating_mode(integration_service.SIMULATED)
        return {"ok": True, "seeded": counts}
    except psycopg.Error as exc:
        raise HTTPException(status_code=500, detail=str(exc))
