import json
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
        ), patch(
            "main.integration_service.get_operating_mode", return_value="SIMULATED"
        ), patch(
            "main.integration_service.get_integration_snapshot",
            return_value={
                "category_status": {
                    "flight_tracking": "UNAVAILABLE",
                    "rail_schedule": "SIMULATED",
                    "rail_realtime": "SIMULATED",
                    "asset_telemetry": "SIMULATED",
                },
                "sources": [],
                "aircraft": [],
                "rail_services": [],
                "rail_alerts": [],
                "rail_vehicles": [],
            },
        ):
            dashboard = main.get_dashboard()

        scenario_ids = [scenario["id"] for scenario in dashboard["scenarios"]]
        self.assertEqual(scenario_ids, [
            "lhr_runway_storm",
            "lhr_rail_signal",
            "par_runway_lights",
            "lhr_baggage_motor",
        ])

    def test_scenario_request_uses_configured_simulation_inputs(self):
        weather = {"severity": "CRITICAL"}
        incident = {"id": 7}
        with patch("main.integration_service.get_operating_mode", return_value="SIMULATED"), patch(
            "main._create_incident", return_value=(weather, incident)
        ) as create_incident:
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
            "override_outage_mins": 150,
        })

    def test_unknown_scenario_returns_not_found(self):
        with patch("main.integration_service.get_operating_mode", return_value="SIMULATED"):
            with self.assertRaises(HTTPException) as raised:
                main.simulate_event(main.DisruptionEventIn(scenario_id="not-a-scenario"))

        self.assertEqual(raised.exception.status_code, 404)

    def test_workflow_validation_errors_are_labeled_as_workflow_errors(self):
        with patch(
            "main.start_disruption_workflow",
            side_effect=ValueError("Plan A references unknown cohort 'C9'."),
        ):
            with self.assertRaises(HTTPException) as raised:
                main._create_incident("LHR", "RAIL_SIG_402")

        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(
            raised.exception.detail,
            "Disruption workflow returned invalid output: "
            "Plan A references unknown cohort 'C9'.",
        )

    def test_legacy_hub_and_fault_request_still_works(self):
        with patch("main.integration_service.get_operating_mode", return_value="SIMULATED"), patch(
            "main._create_incident", return_value=({}, {})
        ) as create_incident:
            main.simulate_event(main.DisruptionEventIn(
                hub="lhr",
                fault_code="RAIL_SIG_402",
                trigger_type="ASSET",
            ))

        self.assertEqual(create_incident.call_args.kwargs["hub"], "LHR")
        self.assertEqual(create_incident.call_args.kwargs["fault_code"], "RAIL_SIG_402")
        self.assertEqual(create_incident.call_args.kwargs["trigger_type"], "ASSET")
        self.assertIsNone(create_incident.call_args.kwargs["override_outage_mins"])

    def test_scenario_progress_stream_emits_updates_and_final_result(self):
        def fake_execute(_, progress_callback):
            progress_callback("detect", "started")
            progress_callback("detect", "completed")
            return {"weather": [], "incident": {"id": 7}}

        with patch("main._execute_simulation", side_effect=fake_execute):
            chunks = list(main._simulation_event_stream({"hub": "LHR"}))

        events = [
            json.loads(chunk[6:])
            for chunk in chunks
            if chunk.startswith("data: ")
        ]
        self.assertEqual(events[0]["stage"], "workflow")
        self.assertEqual(
            [(event["stage"], event["status"]) for event in events[1:3]],
            [("detect", "started"), ("detect", "completed")],
        )
        self.assertEqual(events[-1], {
            "type": "result",
            "data": {"weather": [], "incident": {"id": 7}},
        })


if __name__ == "__main__":
    unittest.main()
