import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from backend.agents.disruption_detection import detect_disruption_node
from backend.agents.plan_explainer import explain_plans
from backend.agents.recovery_planning import build_plans
from backend.services.impact_engine import project_departures

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
FAULT = {"base_confidence": 0.85}


def at(minutes):
    return NOW + timedelta(minutes=minutes)


def direct(service_id="FL1", dep=30, outage_end=150, booked=2, next_leg=None, duration=60):
    return {
        "id": service_id, "mode": "AIR", "origin": "LHR", "destination": "MAN",
        "booked": booked, "capacity": 100, "crew_id": "CR1", "duration_mins": duration,
        "sched_dep": at(dep).isoformat(), "est_dep": at(dep).isoformat(),
        "new_dep": at(outage_end).isoformat(), "delay_mins": outage_end - dep,
        "total_delay_mins": outage_end - dep, "next_leg": next_leg,
    }


def traveler(pnr, tier="STANDARD", connection=None):
    return {
        "pnr": pnr, "passenger_name": pnr, "tier": tier, "special_need": "NONE",
        "service_id": "FL1", "connection_departure": connection, "connection_status": "ON_TIME",
    }


def train(dep=50, seats=50, duration=90):
    return {
        "id": "TR1", "mode": "RAIL", "destination": "MAN", "free_seats": seats,
        "est_dep": at(dep), "duration_mins": duration,
    }


def impact(services=None, timeouts=(), standby=(), missed=()):
    return {
        "hub": "LHR", "mode": "AIR", "direct_services": services or [direct()],
        "missed_connection_pnrs": list(missed), "crew_timeouts": list(timeouts),
        "standby_crew": list(standby), "total_passengers": 2,
    }


class PlannerTests(unittest.TestCase):
    def test_metrics_match_the_actions_and_plans_differ(self):
        people = [traveler("P1", "VIP"), traveler("P2")]
        plans, baseline = build_plans(
            impact([direct(next_leg="FL9")]), FAULT, people, [train()], NOW
        )

        self.assertEqual([p["option"] for p in plans], ["A", "B"])
        self.assertEqual([p["metrics"]["pax_rerouted"] for p in plans], [2, 1])
        self.assertEqual(plans[1]["mutations"]["rebook_pax"][0]["pnr"], "P1")
        self.assertEqual(baseline["avg_delay_mins"], 120)
        # Train arrives at +140 against an on-time +90.
        self.assertEqual(plans[0]["metrics"]["avg_delay_mins"], 50)
        for plan in plans:
            metrics = plan["metrics"]
            self.assertEqual(metrics["pax_rerouted"], len(plan["mutations"]["rebook_pax"]))
            self.assertEqual(metrics["estimated_cost_usd"], sum(metrics["cost_breakdown"].values()))
            self.assertEqual(
                plan["confidence_pct"], sum(f["points"] for f in plan["confidence_factors"])
            )

    def test_never_exceeds_seats_and_priority_travelers_get_them_first(self):
        people = [traveler("P1"), traveler("P2"), traveler("P3", "VIP")]
        plans, _ = build_plans(
            impact([direct(booked=3)]), FAULT, people, [train(seats=1)], NOW
        )
        self.assertEqual([r["pnr"] for r in plans[0]["mutations"]["rebook_pax"]], ["P3"])

    def test_rejects_alternates_that_break_a_connection_or_leave_too_soon(self):
        people = [traveler("P1", connection=at(150))]  # Train arrives +140, needs 25 minutes.
        plans, _ = build_plans(
            impact([direct(booked=1)], missed=["P1"]), FAULT, people, [train()], NOW
        )
        self.assertEqual(plans[0]["mutations"]["rebook_pax"], [])
        self.assertTrue(any("connection" in warning for warning in plans[0]["warnings"]))

        plans, _ = build_plans(
            impact([direct(dep=0, booked=1)]), FAULT, [traveler("P1")], [train(dep=10)], NOW
        )
        self.assertEqual(plans[0]["mutations"]["rebook_pax"], [])

    def test_cancels_only_emptied_services_without_a_later_leg(self):
        people = [traveler("P1"), traveler("P2")]
        plans, _ = build_plans(impact(), FAULT, people, [train()], NOW)
        self.assertEqual(plans[0]["mutations"]["cancel_services"], ["FL1"])
        self.assertEqual(plans[0]["mutations"]["delay_services"], [])

        for service in (direct(next_leg="FL9"), direct(booked=9)):
            plans, _ = build_plans(impact([service]), FAULT, people, [train()], NOW)
            self.assertEqual(plans[0]["mutations"]["cancel_services"], [])

    def test_standby_crew_needs_enough_duty_time(self):
        timeout = {"service_id": "FL1", "crew_id": "CR1"}
        for minutes, violations in ((59, 1), (60, 0)):
            plans, _ = build_plans(
                impact(timeouts=[timeout], standby=[
                    {"crew_id": "SB", "name": "Standby", "duty_remaining_mins": minutes}
                ]),
                FAULT, [traveler("P1")], [], NOW,
            )
            self.assertEqual(plans[0]["metrics"]["crew_violations"], violations)
            self.assertEqual(len(plans[0]["mutations"]["crew_swaps"]), 1 - violations)

    def test_returns_one_plan_when_no_real_alternative_exists(self):
        plans, baseline = build_plans(impact(), FAULT, [traveler("P1")], [], NOW)
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["strategy"], "hold")
        self.assertEqual(plans[0]["metrics"], baseline)

    def test_no_travelers_claims_nothing_saved(self):
        plans, _ = build_plans(impact([direct(booked=0)]), FAULT, [], [train()], NOW)
        self.assertEqual(plans[0]["metrics"]["pax_saved_pct"], 0)


class ProjectionTests(unittest.TestCase):
    def leg(self, service_id, origin, destination, dep, vehicle="V1"):
        return {
            "id": service_id, "mode": "AIR", "origin": origin, "destination": destination,
            "vehicle_id": vehicle, "est_dep": at(dep), "duration_mins": 60,
        }

    def test_delay_is_time_until_reopening_and_slack_absorbs_knock_on(self):
        legs = [
            self.leg("OLD", "PAR", "LHR", -120),
            self.leg("D1", "LHR", "MAN", 90),
            self.leg("LATE", "MAN", "FRA", 200),
            self.leg("FINE", "FRA", "PAR", 400),
            self.leg("D2", "LHR", "PAR", 30, "V2"),
            self.leg("ELSEWHERE", "FRA", "MAN", 100, "V2"),
        ]
        projected = project_departures({"D1", "D2"}, legs, at(150), {"AIR": 30, "RAIL": 15})

        self.assertNotIn("OLD", projected)
        self.assertEqual(projected["D1"], at(150))
        self.assertEqual(projected["LATE"], at(240))  # 150 + 60 flight + 30 turnaround
        self.assertEqual(projected["FINE"], at(400))
        self.assertEqual(projected["ELSEWHERE"], at(100))


class DetectionTests(unittest.TestCase):
    def _severity(self, visibility):
        weather = {"wind_gusts_kmh": 5, "visibility_m": visibility, "weather_code": 0}
        with patch(
            "backend.agents.disruption_detection.get_hub_weather", return_value=weather
        ):
            return detect_disruption_node({"hub": "LHR"})["severity"]

    def test_zero_visibility_is_critical_but_a_missing_reading_is_not(self):
        self.assertEqual(self._severity(0), "CRITICAL")
        self.assertEqual(self._severity(None), "NORMAL")


class ExplainerTests(unittest.TestCase):
    def _explain(self, text):
        people = [traveler("P1", "VIP"), traveler("P2")]
        data = impact([direct(next_leg="FL9")])
        plans, data["baseline"] = build_plans(data, FAULT, people, [train()], NOW)
        with patch("backend.agents.plan_explainer.generate_text", return_value=text):
            return explain_plans(plans, data)

    def test_keeps_only_complete_sentences_whose_numbers_match_the_plans(self):
        text = self._explain(
            "Doing nothing means a 120 minute delay. Plan A rebooked 600 seats. Plan B is chea"
        )
        self.assertEqual(text, "Doing nothing means a 120 minute delay.")
        with self.assertRaises(ValueError):
            self._explain("Plan A rebooked 600 seats.")


if __name__ == "__main__":
    unittest.main()
