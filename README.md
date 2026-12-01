# AI Disruption Recovery & Asset Response Orchestrator

All operational data lives exclusively in `data/*.json` and PostgreSQL — **zero seed data is hardcoded in Python**.

## Project layout

```text
backend/
  agents/       Specialized LangGraph agents
  core/         Database and data-seeding utilities
  services/     Weather, impact, planning, and AI integrations
  workflows/    Human-in-the-loop orchestration workflows
frontend/
  src/
    components/ Reusable React components
    services/   Frontend API client
data/           External JSON datasets
main.py         FastAPI application entry point
```

## Quick Start

### 1. Start PostgreSQL with Docker Compose
```bash
docker compose up -d postgres
docker compose ps
```

Copy [.env.example](.env.example) to `.env` and set `GROQ_API_KEY`. The default database URL already matches the Compose database.

The AI only writes notes. Detection, triage, impact, plans, approval, and notifications are calculated in code and keep working without it.

### 2. Start the backend
In the project root:
```bash
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python -m backend.core.seed
venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1 --port 8001
```

Backend API: **http://127.0.0.1:8001**  
API docs: **http://127.0.0.1:8001/docs**

New to the app? Read the [user manual](./docs/USER_MANUAL.md) for controllers and travelers.

See [SCENARIOS.md](./SCENARIOS.md) for the selectable demo presets and their expected impact counts.

### 3. Start the frontend
Open a second terminal:
```bash
cd frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

Frontend: **http://127.0.0.1:5173**

Vite proxies `/api/*` to FastAPI on port `8001`.

### Production build
```bash
cd frontend
npm run build
cd ..
venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8001
```

In production mode, FastAPI serves the built React app at **http://127.0.0.1:8001**.

## Controller flow

After a scenario runs, the control room guides the controller through six steps, each answering one question:

1. **Detect** - what happened, and which reading triggered it.
2. **Impact** - affected services, travelers (priority first), crew over duty limits, and later services delayed by a late vehicle.
3. **Fault & repair** - diagnosis, work order, team, and repair window.
4. **Compare plans** - each plan beside a "do nothing" baseline, with the trade-off and how the numbers are calculated.
5. **Decide** - the exact rebookings, delays, cancellations, and crew changes; approve the plan, edit it, or reject the plans with a reason. An edit can change who moves and to which service, standby crew, and cancellations. The server checks it against the same rules as a calculated plan and shows the new numbers before it is saved; it still needs approval, and it can be undone.
6. **Notify & track** - what was applied, each traveler's message and reply, and open help requests.

**Report a change** extends the repair estimate and produces a new assessment that states what changed. A link such as `/?step=4` opens that step directly.

## Asset-health feed

`data/assets.json` defines the monitored equipment, its warning and critical limits, and the fault it maps to in `data/playbook.json`. Readings are stored in `asset_events`:

```bash
curl -X POST http://127.0.0.1:8001/api/assets/BAG-T5-M3/readings -H "Content-Type: application/json" -d "{\"value\": 98}"
```

When an asset becomes critical, the agents run and an incident opens with the reading as its evidence. Further critical readings join the same incident; failing again after a non-critical reading opens a new one. A fault is handled even if the weather feed is unavailable. Changes to `data/assets.json` take effect after a demo reset.

## Live data modes

The dashboard offers **Simulated** and **Live** modes. Simulated mode retains the original seed data and demo workflows. Live mode can show OpenSky aircraft tracking, operator-configured GTFS/GTFS-Realtime information, and ThingsBoard/MQTT asset readings when those providers are configured. Public tracking/schedule records are stored separately from internal demo schedules, passenger manifests, and crew rosters; the latter remain labeled simulated in recovery calculations. See [live data setup, limits, and terms](./docs/LIVE_DATA.md).

## Traveler page

After a plan is approved, each affected traveler has a private page at `/?trip=<token>`, opened in the demo with **Open traveler page** in step 6. It shows their own journey, why it changed, and whether their connection still works. They can accept it, choose another service, or ask for help, and the reply appears in step 6 within about 10 seconds.

Other services are listed only if they reach the same destination, have a free seat, leave late enough to board, and still make the connection; this is checked again when the traveler chooses. Choices close while a newer plan for that traveler awaits approval. The token is random and stays the same across replans, but anyone with the link can use it, and resetting the demo replaces every link.

## Demo boundaries

- Every decision is rule-based and calculated in code: detection uses weather thresholds, triage uses `data/playbook.json`, impact follows the timetable and vehicle rotations, and recovery plans are built from seats, connections, and crew duty time. Traveler messages are templates.
- AI (Groq) writes a short note for the detection, triage, and impact results and a comparison of the plans. It runs in the background, is labeled as AI wording, and cannot change any action or number. Sentences containing a number that is not in the facts are discarded.
- Approval rechecks routes, seats, connection times, and departure times inside one database transaction, so a failed approval changes nothing.
- A new assessment of the same fault replaces earlier unapproved ones. Replaced incidents cannot be approved.
- Scenario runs stream LangGraph stage progress to the UI and log each agent's start, completion, and duration in the backend terminal; model token-by-token output is not streamed.
- Live weather is fetched from Open-Meteo. The integrations described in [docs/LIVE_DATA.md](./docs/LIVE_DATA.md) connect optional aircraft tracking, operator GTFS feeds, and configured sensor sources. Demo passenger, crew, recovery inventory, and internal planning rules remain simulated/internal.
- Traveler messages are shown on the traveler page, not delivered through an SMS/email provider. The controller screens and their API have no login, so anyone who can reach the server can read traveler links.
- Delay, traveler, connection, and crew figures are calculated from the seeded data. Costs use the illustrative unit costs in `data/planning_rules.json`, not real prices. Confidence is a rule-based score whose deductions are listed in the UI, not a measured probability.

## Planning rules

`data/planning_rules.json` holds the constraints and cost assumptions the planner uses: minimum connection time, vehicle turnaround time, the lead time needed to rebook someone, and unit costs. Edit that file to change them.

Travelers who would miss a connection are rebooked in every plan, priority travelers first, onto whichever reaches their final destination earliest: a direct service from the same hub, or a later connection they can reach. Services that slip because their vehicle arrives late are recorded on approval, and their travelers are told.

Each incident compares up to two plans against a "do nothing" baseline. The planner tries three strategies and keeps the first two that produce different actions: move everyone who would arrive sooner, move only priority travelers, or move travelers off the disrupted services to reduce exposure to a longer repair. If no seats, connections, or crew allow a second plan, it returns one and says so.

## AI configuration

Every AI call uses Groq when a key is set in `.env`:

```env
GROQ_API_KEY=
GROQ_API_KEY_FALLBACK=
GROQ_API_KEY_FALLBACK_2=
GROQ_MODEL=openai/gpt-oss-20b
AI_EXPLANATIONS_ENABLED=true
```

The keys are tried in order when the previous one fails (rate limit, revoked key, or outage). Each incident makes four small calls; editing a plan repeats only the comparison. Facts about services, totals, weather, and the fault are sent, never traveler names, crew names, booking references, or traveler messages.

If no Groq key is set, the local Ollama model is used instead (`docker compose up -d ollama`, `OLLAMA_API_URL`, `OLLAMA_MODEL`, `OLLAMA_TIMEOUT_SECONDS`), which can take several minutes on a CPU. Set `AI_EXPLANATIONS_ENABLED=false` to skip AI notes entirely.

## Tests

```bash
venv\Scripts\python.exe -m unittest discover -s tests
```

`tests/test_workflow_database.py` runs scenarios, approval, and replanning end to end. It creates and reseeds a separate `disruption_test` database on the configured PostgreSQL server and never touches `disruption_db`. It is skipped when PostgreSQL is not running.

