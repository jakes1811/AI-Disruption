"""Asset-health feed: stores equipment readings and classifies them against each asset's limits."""

import json
from pathlib import Path

ASSETS_PATH = Path(__file__).parents[2] / "data" / "assets.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    asset_id TEXT PRIMARY KEY,
    hub TEXT NOT NULL REFERENCES hubs(code),
    name TEXT NOT NULL,
    metric TEXT NOT NULL,
    unit TEXT NOT NULL,
    normal_value DOUBLE PRECISION NOT NULL,
    warning_limit DOUBLE PRECISION NOT NULL,
    critical_limit DOUBLE PRECISION NOT NULL,
    fails_when TEXT NOT NULL CHECK (fails_when IN ('ABOVE', 'BELOW')),
    fault_code TEXT NOT NULL                  -- key in data/playbook.json
);
CREATE TABLE IF NOT EXISTS asset_events (
    id BIGSERIAL PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES assets(asset_id),
    value DOUBLE PRECISION NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('NORMAL', 'WARNING', 'CRITICAL')),
    incident_id INT REFERENCES incidents(id), -- the incident this reading raised or belongs to
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    source TEXT NOT NULL DEFAULT 'SIMULATED',
    data_status TEXT NOT NULL DEFAULT 'SIMULATED'
        CHECK (data_status IN ('LIVE', 'STALE', 'SIMULATED', 'UNAVAILABLE')),
    provider_timestamp TIMESTAMPTZ,
    source_record_id TEXT
);
CREATE INDEX IF NOT EXISTS asset_events_latest ON asset_events (asset_id, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS asset_events_provider_record
    ON asset_events (asset_id, source, source_record_id)
    WHERE source_record_id IS NOT NULL;
"""


def seed_assets(cur, path: Path = ASSETS_PATH) -> int:
    """Create the tables if needed and load data/assets.json, with one normal reading each."""
    cur.execute(SCHEMA)
    cur.execute("SELECT COUNT(*) AS cnt FROM assets")
    if cur.fetchone()["cnt"]:
        return 0
    assets = json.loads(path.read_text(encoding="utf-8"))
    for asset in assets:
        cur.execute(
            """
            INSERT INTO assets (asset_id, hub, name, metric, unit, normal_value,
                                warning_limit, critical_limit, fails_when, fault_code)
            VALUES (%(asset_id)s, %(hub)s, %(name)s, %(metric)s, %(unit)s, %(normal_value)s,
                    %(warning_limit)s, %(critical_limit)s, %(fails_when)s, %(fault_code)s)
            """,
            asset,
        )
        record_reading(cur, asset, asset["normal_value"])
    return len(assets)


def classify(asset: dict, value: float) -> str:
    """A reading exactly at a limit counts as past it."""
    direction = 1 if asset["fails_when"] == "ABOVE" else -1
    if direction * (value - asset["critical_limit"]) >= 0:
        return "CRITICAL"
    if direction * (value - asset["warning_limit"]) >= 0:
        return "WARNING"
    return "NORMAL"


def record_reading(
    cur,
    asset: dict,
    value: float,
    source: str = "SIMULATED",
    data_status: str = "SIMULATED",
    provider_timestamp=None,
    source_record_id: str | None = None,
) -> dict:
    if data_status not in {"LIVE", "STALE", "SIMULATED", "UNAVAILABLE"}:
        raise ValueError(f"Unknown asset reading data status: {data_status}")
    cur.execute(
        """
        INSERT INTO asset_events
            (asset_id, value, severity, source, data_status, provider_timestamp, source_record_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING *
        """,
        (
            asset["asset_id"], value, classify(asset, value), source,
            data_status, provider_timestamp, source_record_id,
        ),
    )
    return cur.fetchone()


def get_asset(cur, asset_id: str) -> dict | None:
    cur.execute("SELECT * FROM assets WHERE asset_id = %s", (asset_id,))
    return cur.fetchone()


def latest_event(cur, asset_id: str) -> dict | None:
    cur.execute(
        "SELECT * FROM asset_events WHERE asset_id = %s ORDER BY id DESC LIMIT 1", (asset_id,)
    )
    return cur.fetchone()


def provider_event_exists(
    cur, asset_id: str, source: str, provider_timestamp, source_record_id: str | None = None
) -> bool:
    if source_record_id is not None:
        cur.execute(
            """
            SELECT 1 FROM asset_events
            WHERE asset_id = %s AND source = %s AND source_record_id = %s
            LIMIT 1
            """,
            (asset_id, source, source_record_id),
        )
    elif provider_timestamp is not None:
        cur.execute(
            """
            SELECT 1 FROM asset_events
            WHERE asset_id = %s AND source = %s AND provider_timestamp = %s
            LIMIT 1
            """,
            (asset_id, source, provider_timestamp),
        )
    else:
        return False
    return cur.fetchone() is not None


def link_incident(cur, event_id: int, incident_id: int) -> None:
    cur.execute("UPDATE asset_events SET incident_id = %s WHERE id = %s", (incident_id, event_id))


def list_assets(cur) -> list[dict]:
    """Every asset with its recent readings, oldest first."""
    cur.execute("SELECT * FROM assets ORDER BY hub, asset_id")
    assets = [dict(row) for row in cur.fetchall()]
    for asset in assets:
        cur.execute(
            """
            SELECT id, value, severity, incident_id, recorded_at,
                   source, data_status, provider_timestamp
            FROM asset_events WHERE asset_id = %s ORDER BY id DESC LIMIT 12
            """,
            (asset["asset_id"],),
        )
        asset["readings"] = cur.fetchall()[::-1]
    return assets


def evidence(asset: dict, event: dict) -> dict:
    """What the detection agent receives as proof of the fault."""
    return {
        "asset_id": asset["asset_id"],
        "name": asset["name"],
        "metric": asset["metric"],
        "unit": asset["unit"],
        "value": event["value"],
        "critical_limit": asset["critical_limit"],
        "fails_when": asset["fails_when"],
        "severity": event["severity"],
        "recorded_at": event["recorded_at"].isoformat(),
        "source": event.get("source", "SIMULATED"),
        "data_status": event.get("data_status", "SIMULATED"),
        "provider_timestamp": (
            event["provider_timestamp"].isoformat()
            if event.get("provider_timestamp") else None
        ),
    }
