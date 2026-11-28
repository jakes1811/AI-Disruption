import unittest
from unittest.mock import patch

from fastapi import HTTPException

import main


class _FakeCursor:
    def __init__(self):
        self.query = ""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, query, *_):
        self.query = query

    def fetchone(self):
        return None if "FROM incidents" in self.query else {"cnt": 0}

    def fetchall(self):
        return []


class _FakeConnection:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return _FakeCursor()


class ScenarioSimulationTests(unittest.TestCase):
    def test_dashboard_exposes_scenario_catalog(self):
        with patch("main.get_all_hubs", return_value=[]), patch(
            "main.get_conn", return_value=_FakeConnection()
        ):
            dashboard = main.get_dashboard()

        scenario_ids = [scenario["id"] for scenario in dashboard["scenarios"]]
        self.assertEqual(scenario_ids, [
            "lhr_runway_storm",
            "lhr_rail_signal",
            "lhr_baggage_motor",
        ])

    def test_scenario_request_uses_configured_simulation_inputs(self):
        weather = {"severity": "CRITICAL"}
        incident = {"id": 7}
        with patch("main._create_incident", return_value=(weather, incident)) as create_incident:
            response = main.simulate_event(main.DisruptionEventIn(scenario_id="lhr_rail_signal"))

        self.assertEqual(response, {"weather": weather, "incident": incident})
        self.assertEqual(create_incident.call_args.kwargs, {
            "hub": "LHR",
            "fault_code": "RAIL_SIG_402",
            "trigger_type": "ASSET",
            "weather_override": {
                "wind_gusts_kmh": 18.0,
                "visibility_m": 10000.0,
                "weather_code": 2,
                "temperature_c": 14.0,
            },
            "reference_time": None,
            "raw_log": "Simulated preset event: lhr_rail_signal.",
            "override_outage_mins": 75,
        })

    def test_unknown_scenario_returns_not_found(self):
        with self.assertRaises(HTTPException) as raised:
            main.simulate_event(main.DisruptionEventIn(scenario_id="not-a-scenario"))

        self.assertEqual(raised.exception.status_code, 404)

    def test_legacy_hub_and_fault_request_still_works(self):
        with patch("main._create_incident", return_value=({}, {})) as create_incident:
            main.simulate_event(main.DisruptionEventIn(
                hub="lhr",
                fault_code="RAIL_SIG_402",
                trigger_type="ASSET",
            ))

        self.assertEqual(create_incident.call_args.kwargs["hub"], "LHR")
        self.assertEqual(create_incident.call_args.kwargs["fault_code"], "RAIL_SIG_402")
        self.assertEqual(create_incident.call_args.kwargs["trigger_type"], "ASSET")
        self.assertIsNone(create_incident.call_args.kwargs["override_outage_mins"])


if __name__ == "__main__":
    unittest.main()
