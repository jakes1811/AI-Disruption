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
                return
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
