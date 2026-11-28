"""Agent 1: Disruption Detection Agent.

Uses weather thresholds and explicit fault information
to classify operational disruptions.
"""

from backend.services.weather_service import get_hub_weather


def detect_disruption_node(state: dict) -> dict:
    """Classify incoming operational evidence."""

    hub = state["hub"]

    weather = get_hub_weather(
        hub,
        weather_override=state.get("weather_override")
    )

    fault_code = state.get("fault_code")

    gusts = float(
        weather.get("wind_gusts_kmh", 0) or 0
    )

    visibility = float(
        weather.get("visibility_m", 10000) or 10000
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

    if explicit_fault:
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

    evidence = [
        f"Wind gusts: {gusts:g} km/h",
        f"Visibility: {visibility:g} m",
        f"Weather code: {weather_code}",
    ]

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