"""Fetches live weather from Open-Meteo using hub coordinates stored in Postgres."""

import time
import httpx
from backend.core.database import get_conn

_CACHE: dict[str, dict] = {}
_CACHE_TTL_SECS = 600


def _evaluate_weather(hub: str, gusts: float, vis: float, code: int, temp: float, source: str) -> dict:
    return {
        "hub": hub,
        "source": source,
        "data_status": "LIVE" if source == "OPEN_METEO_LIVE" else "SIMULATED",
        "temperature_c": temp,
        "wind_gusts_kmh": gusts,
        "visibility_m": vis,
        "weather_code": code,
        "severity": "UNASSESSED",
        "reason": "Weather readings require disruption-agent assessment.",
    }


def get_all_hubs() -> list[dict]:
    """Load configured hubs from Postgres."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT code, name, latitude, longitude FROM hubs ORDER BY code")
            return cur.fetchall()


def get_hub_weather(hub: str, weather_override: dict | None = None) -> dict:
    """Return live Open-Meteo weather for any hub in Postgres, or apply an external alert payload."""
    if weather_override:
        return _evaluate_weather(
            hub=hub,
            gusts=float(weather_override.get("wind_gusts_kmh", 76.0)),
            vis=float(weather_override.get("visibility_m", 450.0)),
            code=int(weather_override.get("weather_code", 95)),
            temp=float(weather_override.get("temperature_c", 11.0)),
            source=weather_override.get("source", "EXTERNAL_WEATHER_ALERT"),
        )

    now = time.time()
    cached = _CACHE.get(hub)
    if cached and (now - cached["fetched_at"] < _CACHE_TTL_SECS):
        return cached["data"]

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT latitude, longitude FROM hubs WHERE code = %s", (hub,))
            row = cur.fetchone()

    if not row:
        raise ValueError(f"Unknown hub '{hub}' — not found in hubs table")

    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={row['latitude']}&longitude={row['longitude']}"
        "&current=temperature_2m,wind_gusts_10m,visibility,weather_code"
    )

    resp = httpx.get(url, timeout=5.0)
    resp.raise_for_status()
    cur_data = resp.json().get("current", {})
    data = _evaluate_weather(
        hub=hub,
        gusts=float(cur_data.get("wind_gusts_10m", 20.0)),
        vis=float(cur_data.get("visibility", 10000.0)),
        code=int(cur_data.get("weather_code", 0)),
        temp=float(cur_data.get("temperature_2m", 15.0)),
        source="OPEN_METEO_LIVE",
    )

    _CACHE[hub] = {"fetched_at": now, "data": data}
    return data
