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
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS asset_events_latest ON asset_events (asset_id, id DESC);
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


def record_reading(cur, asset: dict, value: float) -> dict:
    cur.execute(
        "INSERT INTO asset_events (asset_id, value, severity) VALUES (%s, %s, %s) RETURNING *",
        (asset["asset_id"], value, classify(asset, value)),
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


def link_incident(cur, event_id: int, incident_id: int) -> None:
    cur.execute("UPDATE asset_events SET incident_id = %s WHERE id = %s", (incident_id, event_id))


def list_assets(cur) -> list[dict]:
    """Every asset with its recent readings, oldest first."""
    cur.execute("SELECT * FROM assets ORDER BY hub, asset_id")
    assets = [dict(row) for row in cur.fetchall()]
    for asset in assets:
        cur.execute(
            """
            SELECT id, value, severity, incident_id, recorded_at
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
    }
