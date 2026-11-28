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

### 1. Start PostgreSQL and Ollama with Docker Compose
```bash
docker compose up -d postgres ollama
docker compose ps
```

Ollama model files persist on `D:\ollama` and its API is available at **http://localhost:11434**. Download a model into the persistent volume with `docker compose exec ollama ollama pull <model-name>` (see the [Ollama model library](https://ollama.com/library)).

Copy [.env.example](.env.example) to `.env`. The app uses the local Ollama service and the `deepseek-r1:1.5b` model; scenario, weather-check, replan, and approval requests return an error if Ollama is unavailable rather than falling back to rule-generated decisions. The default database URL already matches the Compose database:
```env
DATABASE_URL=postgresql://postgres:postgres@localhost:5432/disruption_db
OLLAMA_API_URL=http://localhost:11434
OLLAMA_MODEL=deepseek-r1:1.5b
OLLAMA_TIMEOUT_SECONDS=120
```

Download the model into the Docker-backed `D:\ollama` volume:
```powershell
docker compose exec ollama ollama pull deepseek-r1:1.5b
```

The backend runs on the host and connects to Ollama through `http://localhost:11434`. If you later run the backend in Compose too, use `http://ollama:11434` for its `OLLAMA_API_URL`.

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

## Demo boundaries

- Ollama running `deepseek-r1:1.5b` performs disruption assessment, fault triage, recovery proposals, confidence/impact estimates, and notification wording. It is required for these agent decisions; there is no rule-based AI fallback.
- Exact schedule, capacity, connection, crew, input-validation, and database-transaction checks remain deterministic safeguards.
- Live weather is fetched from Open-Meteo. Other flight/train status and asset-health systems are not connected; scenarios use the seeded data and simulated event endpoint.
- Traveler messages are generated and shown in the app, not delivered through an SMS/email provider. Rebooking is applied after controller approval; the traveler button records confirmation.
- Recovery confidence and cost/delay/saved-passenger values are model estimates, not statistically calibrated or externally priced values.

## Ollama configuration and retries

The Ollama client is configured through the project-root `.env` file:

```env
OLLAMA_API_URL=http://localhost:11434
OLLAMA_MODEL=deepseek-r1:1.5b
OLLAMA_TIMEOUT_SECONDS=120
```

Requests use Ollama's non-streaming `/api/chat` endpoint with JSON output mode. The client retries connection errors, timeouts, HTTP 429 responses, and temporary server failures up to two times with bounded exponential backoff. Other HTTP errors fail immediately. Token usage returned by Ollama is written to the backend logger.

Agent completion budgets are intentionally bounded: detection 256 tokens, asset triage
384 tokens, recovery planning 1536 tokens, and passenger messages scale with the number
of affected travelers up to 2048 tokens. These are output ceilings, not guaranteed usage.
The recovery planner retains its existing two-attempt validation correction; the correction
prompt is kept short so a retry does not resend a long validation error.

Local inference avoids a hosted API key or account quota. DeepSeek R1 may take longer on first use while Ollama loads the model into memory.

