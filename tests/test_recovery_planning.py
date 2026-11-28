import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from backend.agents.recovery_planning import generate_plans


class _FakeCursor:
    def __init__(self, passengers, alternates):
        self._passengers = passengers
        self._alternates = alternates
        self._last = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, query, *_):
        if "FROM bookings" in query:
            self._last = self._passengers
        else:
            self._last = self._alternates

    def fetchall(self):
        return self._last


class _FakeConn:
    def __init__(self, passengers, alternates):
        self._passengers = passengers
        self._alternates = alternates

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return _FakeCursor(self._passengers, self._alternates)


class RecoveryPlanningCohortTests(unittest.TestCase):
    def test_generate_plans_compresses_travelers_to_cohorts_and_expands_rebookings(self):
        now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
        passengers = [
            {
                "pnr": f"PNR{i:03d}",
                "passenger_name": f"Pax {i}",
                "tier": "VIP" if i <= 3 else "STANDARD",
                "special_need": "NONE",
                "service_id": "FL101",
                "destination": "MAN",
                "source_departure": now,
                "connection_departure": None,
            }
            for i in range(1, 51)
        ]
        alternates = [
            {
                "id": "TR204",
                "mode": "RAIL",
                "destination": "MAN",
                "free_seats": 80,
                "est_dep": now + timedelta(minutes=25),
                "duration_mins": 120,
            }
        ]
        impact = {
            "hub": "LHR",
            "mode": "AIR",
            "outage_mins": 120,
            "direct_services": [{"id": "FL101", "destination": "MAN"}],
            "missed_connections_count": 0,
            "crew_timeouts": [],
            "standby_crew_available": [],
        }
        fault = {"mode": "AIR", "title": "Runway Sensor Fault"}

        llm_response = {
            "plans": [
                {
                    "title": "Cancel and Rebook All",
                    "rationale": "Rebook all 50 passengers onto rail.",
                    "confidence_pct": 90,
                    "estimated_cost_usd": 1500,
                    "avg_delay_mins": 25,
                    "pax_saved_pct": 100,
                    "rebookings": [
                        {"cohort_ref": "C1", "alternate_ref": "A1", "count": 3},
                        {"cohort_ref": "C2", "alternate_ref": "A1", "count": 47},
                    ],
                    "cancel_service_refs": ["D1"],
                    "crew_swaps": [],
                },
                {
                    "title": "VIP Priority Rebook",
                    "rationale": "Rebook VIP passengers only and delay flight.",
                    "confidence_pct": 80,
                    "estimated_cost_usd": 500,
                    "avg_delay_mins": 95,
                    "pax_saved_pct": 6,
                    "rebookings": [
                        {"cohort_ref": "C1", "alternate_ref": "A1", "count": 3},
                    ],
                    "cancel_service_refs": [],
                    "crew_swaps": [],
                },
            ]
        }

        captured = {}

        def fake_generate_json(prompt, **_kwargs):
            captured["prompt"] = prompt
            return llm_response

        with patch(
            "backend.agents.recovery_planning.get_conn",
            return_value=_FakeConn(passengers, alternates),
        ), patch(
            "backend.agents.recovery_planning.generate_json",
            side_effect=fake_generate_json,
        ):
            plans = generate_plans("LHR", impact, fault)

        self.assertLess(len(captured["prompt"]), 1200)
        self.assertEqual(len(plans), 2)
        self.assertEqual(len(plans[0]["mutations"]["rebook_pax"]), 50)
        self.assertEqual(plans[0]["mutations"]["cancel_services"], ["FL101"])
        self.assertEqual(len(plans[1]["mutations"]["rebook_pax"]), 3)
        self.assertEqual(
            [p["pnr"] for p in plans[1]["mutations"]["rebook_pax"]],
            ["PNR001", "PNR002", "PNR003"],
        )


if __name__ == "__main__":
    unittest.main()
