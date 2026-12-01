"""Simple PostgreSQL connection helper."""

import os
from contextlib import contextmanager
from pathlib import Path
import psycopg
from psycopg.rows import dict_row
from dotenv import load_dotenv

load_dotenv(dotenv_path=Path(__file__).resolve().parents[2] / ".env")

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://postgres:postgres@localhost:5432/disruption_db",
)


@contextmanager
def get_conn():
    """Open a Postgres connection that returns rows as dictionaries."""
    conn = psycopg.connect(DATABASE_URL, row_factory=dict_row)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema():
    """Create the 4 tables from schema.sql."""
    schema_path = Path(__file__).parents[2] / "schema.sql"
    sql = schema_path.read_text(encoding="utf-8")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql)


def ensure_runtime_schema():
    """Apply additive columns required by the running API without resetting operational data."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.incidents') AS tbl")
            if cur.fetchone()["tbl"] is None:
                schema_path = Path(__file__).parents[2] / "schema.sql"
                cur.execute(schema_path.read_text(encoding="utf-8"))
            cur.execute("ALTER TABLE incidents ADD COLUMN IF NOT EXISTS workflow_thread_id TEXT")
            cur.execute(
                "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS "
                "agent_trace_json JSONB NOT NULL DEFAULT '[]'::jsonb"
            )
            cur.execute(
                "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS "
                "ai_explanation_json JSONB NOT NULL DEFAULT '{}'::jsonb"
            )
            cur.execute("ALTER TABLE incidents ADD COLUMN IF NOT EXISTS controller_note TEXT")
            # A private link per booking; booking numbers are easy to guess.
            cur.execute(
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS "
                "trip_token TEXT NOT NULL UNIQUE DEFAULT gen_random_uuid()::text"
            )
            # Background explanations do not survive a restart.
            cur.execute(
                "UPDATE incidents SET ai_explanation_json = '{\"status\": \"unavailable\"}'::jsonb "
                "WHERE ai_explanation_json->>'status' = 'pending'"
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS operational_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cur.execute(
                """
                INSERT INTO operational_settings (setting_key, setting_value)
                VALUES ('operating_mode', 'SIMULATED')
                ON CONFLICT (setting_key) DO NOTHING
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS integration_sources (
                    provider TEXT NOT NULL,
                    category TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('LIVE', 'STALE', 'SIMULATED', 'UNAVAILABLE')),
                    last_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    last_success_at TIMESTAMPTZ,
                    error TEXT,
                    record_count INT NOT NULL DEFAULT 0,
                    PRIMARY KEY (provider, category)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS external_data_records (
                    provider TEXT NOT NULL,
                    category TEXT NOT NULL,
                    record_key TEXT NOT NULL,
                    data_json JSONB NOT NULL,
                    observed_at TIMESTAMPTZ,
                    fetched_at TIMESTAMPTZ NOT NULL,
                    PRIMARY KEY (provider, category, record_key)
                )
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS external_data_records_recent "
                "ON external_data_records (category, fetched_at DESC)"
            )
            cur.execute(
                "ALTER TABLE IF EXISTS asset_events ADD COLUMN IF NOT EXISTS "
                "source TEXT NOT NULL DEFAULT 'SIMULATED'"
            )
            cur.execute(
                "ALTER TABLE IF EXISTS asset_events ADD COLUMN IF NOT EXISTS "
                "data_status TEXT NOT NULL DEFAULT 'SIMULATED'"
            )
            cur.execute(
                "ALTER TABLE IF EXISTS asset_events ADD COLUMN IF NOT EXISTS "
                "provider_timestamp TIMESTAMPTZ"
            )
            cur.execute(
                "ALTER TABLE IF EXISTS asset_events ADD COLUMN IF NOT EXISTS source_record_id TEXT"
            )
            cur.execute("SELECT to_regclass('public.asset_events') AS tbl")
            if cur.fetchone()["tbl"] is not None:
                cur.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS asset_events_provider_record "
                    "ON asset_events (asset_id, source, source_record_id) "
                    "WHERE source_record_id IS NOT NULL"
                )
