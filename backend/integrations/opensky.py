"""OpenSky ADS-B state-vector adapter; this is tracking data, not a timetable."""

import os
import time
from datetime import datetime, timezone

from backend.integrations.http import request

TOKEN_URL = (
    "https://auth.opensky-network.org/auth/realms/opensky-network/"
    "protocol/openid-connect/token"
)
API_URL = "https://opensky-network.org/api/states/all"
_token: str | None = None
_token_expires_at = 0.0


def _access_token() -> str | None:
    global _token, _token_expires_at
    client_id = os.getenv("OPENSKY_CLIENT_ID", "").strip()
    client_secret = os.getenv("OPENSKY_CLIENT_SECRET", "").strip()
    if not client_id and not client_secret:
        return None
    if not client_id or not client_secret:
        raise ValueError("Both OPENSKY_CLIENT_ID and OPENSKY_CLIENT_SECRET are required.")
    if _token and time.time() < _token_expires_at - 30:
        return _token
    response = request(
        "POST",
        TOKEN_URL,
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    body = response.json()
    token = body.get("access_token")
    if not isinstance(token, str) or not token:
        raise ValueError("OpenSky authentication response omitted access_token.")
    _token = token
    _token_expires_at = time.time() + int(body.get("expires_in", 1800))
    return token


def _bounds(value: str) -> dict[str, float]:
    try:
        south, west, north, east = [float(part.strip()) for part in value.split(",")]
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "OPENSKY_BOUNDS must be south,west,north,east decimal coordinates."
        ) from exc
    if not (-90 <= south < north <= 90 and -180 <= west < east <= 180):
        raise ValueError("OPENSKY_BOUNDS contains invalid geographic bounds.")
    return {"lamin": south, "lomin": west, "lamax": north, "lomax": east}


def fetch_aircraft(now: datetime | None = None) -> list[dict]:
    """Fetch current aircraft states inside the configured WGS84 bounding box."""
    raw_bounds = os.getenv("OPENSKY_BOUNDS", "").strip()
    if not raw_bounds:
        raise ValueError("OPENSKY_BOUNDS is not configured.")
    headers = {}
    token = _access_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = request("GET", API_URL, params=_bounds(raw_bounds), headers=headers).json()
    states = body.get("states") if isinstance(body, dict) else None
    states = states or []
    if not isinstance(body, dict) or not isinstance(states, list):
        raise ValueError("OpenSky returned an invalid state-vector response.")
    fetched_at = (now or datetime.now(timezone.utc)).isoformat()
    aircraft = []
    for state in states:
        if not isinstance(state, list) or len(state) < 17:
            continue
        observed = state[3] or state[4]
        aircraft.append({
            "icao24": str(state[0]).strip().lower(),
            "callsign": (state[1] or "").strip() or None,
            "origin_country": state[2],
            "observed_at": datetime.fromtimestamp(observed, timezone.utc).isoformat()
            if observed is not None else fetched_at,
            "longitude": state[5],
            "latitude": state[6],
            "barometric_altitude_m": state[7],
            "on_ground": state[8],
            "velocity_mps": state[9],
            "heading_degrees": state[10],
            "vertical_rate_mps": state[11],
            "squawk": state[14],
            "position_source": state[16],
            "data_kind": "AIRCRAFT_TRACKING",
        })
    return aircraft
