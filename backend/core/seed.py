"""Pure data loader: reads external JSON files in data/ and loads them into Postgres.

Zero schedule, passenger, crew, or hub data is hardcoded in Python.
"""

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from backend.core.database import ensure_runtime_schema, get_conn, init_schema
from backend.services.asset_health import seed_assets

DATA_DIR = Path(__file__).parents[2] / "data"


def _load_json(filename: str):
    return json.loads((DATA_DIR / filename).read_text(encoding="utf-8"))


def seed_database(data_dir: Path | None = None, rebase_to_now: bool = True) -> dict:
    """Reset Postgres schema and load hubs, crew, services, bookings, and assets from JSON files."""
    folder = data_dir or DATA_DIR
    hubs = json.loads((folder / "hubs.json").read_text(encoding="utf-8"))
    crews = json.loads((folder / "crew.json").read_text(encoding="utf-8"))
    services = json.loads((folder / "services.json").read_text(encoding="utf-8"))
    bookings = json.loads((folder / "bookings.json").read_text(encoding="utf-8"))

    # Shift timestamps only if requested so static JSON datasets stay runnable on any day
    shift = timedelta(0)
    if rebase_to_now and services:
        earliest = min(datetime.fromisoformat(s["sched_dep"]) for s in services)
        target_start = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=30)
        shift = target_start - earliest

    init_schema()

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO hubs (code, name, latitude, longitude) VALUES (%s, %s, %s, %s)",
                [(h["code"], h["name"], h["latitude"], h["longitude"]) for h in hubs],
            )
            cur.executemany(
                "INSERT INTO crew (crew_id, name, home_hub, mode, duty_remaining_mins, status) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [
                    (c["crew_id"], c["name"], c["home_hub"], c["mode"], c["duty_remaining_mins"], c["status"])
                    for c in crews
                ],
            )
            cur.executemany(
                "INSERT INTO services (id, mode, origin, destination, sched_dep, est_dep, "
                "duration_mins, vehicle_id, crew_id, capacity, booked, status) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        s["id"],
                        s["mode"],
                        s["origin"],
                        s["destination"],
                        datetime.fromisoformat(s["sched_dep"]) + shift,
                        datetime.fromisoformat(s["est_dep"]) + shift,
                        s["duration_mins"],
                        s["vehicle_id"],
                        s["crew_id"],
                        s["capacity"],
                        s["booked"],
                        s.get("status", "ON_TIME"),
                    )
                    for s in services
                ],
            )
            cur.executemany(
                "INSERT INTO bookings (pnr, passenger_name, tier, special_need, service_id, "
                "connecting_service_id, status) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        b["pnr"],
                        b["passenger_name"],
                        b.get("tier", "STANDARD"),
                        b.get("special_need", "NONE"),
                        b["service_id"],
                        b.get("connecting_service_id"),
                        b.get("status", "CONFIRMED"),
                    )
                    for b in bookings
                ],
            )

            assets = seed_assets(cur, folder / "assets.json")

    ensure_runtime_schema()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO operational_settings (setting_key, setting_value, updated_at)
                VALUES ('operating_mode', 'SIMULATED', NOW())
                ON CONFLICT (setting_key) DO UPDATE
                SET setting_value = 'SIMULATED', updated_at = NOW()
                """
            )

    return {
        "hubs": len(hubs),
        "crew": len(crews),
        "services": len(services),
        "bookings": len(bookings),
        "assets": assets,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Load JSON dataset files into PostgreSQL.")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR, help="Directory with hubs/crew/services/bookings/assets JSON")
    parser.add_argument("--no-rebase", action="store_true", help="Keep exact ISO timestamps from services.json")
    args = parser.parse_args()
    counts = seed_database(data_dir=args.data_dir, rebase_to_now=not args.no_rebase)
    print(f"Loaded data files into Postgres: {counts}")
