"""Agent 1: Disruption Detection Agent.

Uses weather thresholds and explicit fault information
to classify operational disruptions.
"""

import httpx

from backend.services.weather_service import get_hub_weather


def detect_disruption_node(state: dict) -> dict:
    """Classify incoming operational evidence."""

    hub = state["hub"]

    reading = state.get("asset_reading")

    try:
        weather = get_hub_weather(
            hub,
            weather_override=state.get("weather_override")
        )
    except httpx.HTTPError:
        # A measured equipment fault does not depend on the weather feed.
        if not reading:
            raise
        weather = {
            "hub": hub,
            "source": "UNAVAILABLE",
            "temperature_c": None,
            "wind_gusts_kmh": None,
            "visibility_m": None,
            "weather_code": None,
        }

    if reading:
        # Do not mark the shared weather reading with an equipment fault.
        weather = dict(weather)

    fault_code = state.get("fault_code")

    gusts = float(
        weather.get("wind_gusts_kmh", 0) or 0
    )

    # Zero visibility is a real (and severe) reading, so only a missing value defaults.
    visibility_reading = weather.get("visibility_m")

    visibility = float(
        10000 if visibility_reading is None else visibility_reading
    )

    weather_code = int(
        weather.get("weather_code", 0) or 0
    )

    explicit_fault = bool(
        fault_code and fault_code not in {"WEATHER", "NONE"}
    )

    severe_weather = weather_code in {95, 96, 99}

    critical = (
        explicit_fault
        or severe_weather
        or gusts >= 80
        or visibility <= 500
    )

    severity = "CRITICAL" if critical else "NORMAL"

    reasons = []

    if reading:
        relation = "or more" if reading["fails_when"] == "ABOVE" else "or less"
        reasons.append(
            f"{reading['name']}: {reading['metric'].lower()} {reading['value']:g} "
            f"{reading['unit']} (critical at {reading['critical_limit']:g} "
            f"{reading['unit']} {relation})"
        )
    elif explicit_fault:
        reasons.append(
            f"Explicit asset fault reported: {fault_code}"
        )

    if severe_weather:
        reasons.append(
            f"Severe weather code {weather_code}"
        )

    if gusts >= 80:
        reasons.append(
            f"Wind gusts {gusts:g} km/h exceed 80 km/h threshold"
        )

    if visibility <= 500:
        reasons.append(
            f"Visibility {visibility:g} m is at or below 500 m threshold"
        )

    reason = (
        "; ".join(reasons)
        if reasons
        else "Weather readings are within configured disruption thresholds."
    )

    evidence = [] if weather.get("source") == "UNAVAILABLE" else [
        f"Wind gusts: {gusts:g} km/h",
        f"Visibility: {visibility:g} m",
        f"Weather code: {weather_code}",
    ]

    if reading:
        evidence.insert(0, f"Asset {reading['asset_id']} reading at {reading['recorded_at']}")

    weather["severity"] = severity
    weather["reason"] = reason

    trace = list(state.get("agent_trace", []))

    trace.append({
        "agent": "Disruption Detection Agent",
        "action": weather["reason"],
        "evidence": evidence,
    })

    return {
        "weather": weather,
        "severity": severity,
        "agent_trace": trace,
    }