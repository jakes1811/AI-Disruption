"""End-to-end approval and replanning tests on a separate PostgreSQL database.

These reseed their database before every test, so they only ever use `disruption_test`.
"""

import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import psycopg
from fastapi import HTTPException
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import main
from backend.core import database
from backend.core.seed import seed_database

TEST_DATABASE = "disruption_test"
TEST_URL = make_conninfo(database.DATABASE_URL, dbname=TEST_DATABASE)


def _prepare_database():
    try:
        admin = psycopg.connect(
            make_conninfo(database.DATABASE_URL, dbname="postgres"), autocommit=True, connect_timeout=3
        )
    except psycopg.OperationalError as exc:
        raise unittest.SkipTest(f"PostgreSQL is not available: {exc}")
    with admin:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DATABASE,)
        ).fetchone()
        if not exists:
            admin.execute(f"CREATE DATABASE {TEST_DATABASE}")


class WorkflowDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _prepare_database()

    def setUp(self):
        for patcher in (
            patch.object(database, "DATABASE_URL", TEST_URL),
            patch.dict(os.environ, {"AI_EXPLANATIONS_ENABLED": "false"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.assertEqual(conninfo_to_dict(database.DATABASE_URL)["dbname"], TEST_DATABASE)
        seed_database()

    def run_scenario(self, scenario_id="lhr_runway_storm"):
        return main.simulate_event(main.DisruptionEventIn(scenario_id=scenario_id))["incident"]

    def rows(self, query, params=()):
        with database.get_conn() as conn:
            return conn.execute(query, params).fetchall()

    def service(self, service_id):
        return self.rows("SELECT * FROM services WHERE id = %s", (service_id,))[0]

    def execute(self, query, params=()):
        with database.get_conn() as conn:
            conn.execute(query, params)

    def assert_status(self, code, function, *args):
        with self.assertRaises(HTTPException) as raised:
            function(*args)
        self.assertEqual(raised.exception.status_code, code)
        return raised.exception.detail

    def test_every_scenario_offers_two_distinct_plans_and_either_can_be_approved(self):
        for scenario_id in main._load_scenarios():
            for option in "AB":
                with self.subTest(scenario=scenario_id, option=option):
                    seed_database()
                    incident = self.run_scenario(scenario_id)
                    plans = incident["plans_json"]
                    self.assertEqual(len(plans), 2)
                    self.assertNotEqual(plans[0]["mutations"], plans[1]["mutations"])

                    approved = main.approve_plan(incident["id"], option)["incident"]

                    self.assertEqual(approved["status"], "APPROVED")
                    self.assertEqual(
                        len(approved["notifications_json"]),
                        incident["impact_json"]["total_passengers"]
                        + incident["impact_json"]["knock_on_passengers"],
                    )

    def test_storm_approval_applies_crew_swaps_delays_and_seat_counts(self):
        incident = self.run_scenario()
        impact = incident["impact_json"]
        plan = incident["plans_json"][0]
        muts = plan["mutations"]
        self.assertEqual(impact["total_passengers"], 190)
        self.assertEqual(len(muts["crew_swaps"]), 2)
        before = {row["id"]: row for row in self.rows("SELECT * FROM services")}

        main.approve_plan(incident["id"], "A")

        for swap in muts["crew_swaps"]:
            self.assertEqual(self.service(swap["service_id"])["crew_id"], swap["new_crew_id"])
        for delay in muts["delay_services"]:
            row = self.service(delay["id"])
            self.assertEqual(row["status"], "DELAYED")
            self.assertEqual(row["est_dep"], datetime.fromisoformat(delay["new_est_dep"]))
        for service_id in muts["cancel_services"]:
            self.assertEqual(self.service(service_id)["status"], "CANCELLED")
        for target in {move["to_service"] for move in muts["rebook_pax"]}:
            moved = sum(move["to_service"] == target for move in muts["rebook_pax"])
            row = self.service(target)
            self.assertEqual(row["booked"], before[target]["booked"] + moved)
            self.assertLessEqual(row["booked"], row["capacity"])

    def test_delays_run_only_until_the_outage_ends(self):
        impact = self.run_scenario()["impact_json"]
        delays = {s["id"]: s["delay_mins"] for s in impact["direct_services"]}
        expected = {"FL101": 120, "FL103": 105, "FL105": 75, "FL107": 60}
        self.assertEqual(delays.keys(), expected.keys())
        for service_id, minutes in expected.items():
            # Seeding rounds down to the minute, so up to two minutes can pass.
            self.assertTrue(minutes <= delays[service_id] <= minutes + 2)
        self.assertEqual(impact["downstream_turnarounds"], ["FL202", "FL204"])

    def test_failed_approval_changes_nothing_and_retry_sends_the_new_plans_messages(self):
        incident = self.run_scenario()
        plan_a, plan_b = incident["plans_json"]
        target = plan_a["mutations"]["rebook_pax"][0]["to_service"]
        free = self.service(target)["capacity"] - self.service(target)["booked"]
        # Leave too few seats for Plan A but enough for Plan B.
        needed_b = sum(m["to_service"] == target for m in plan_b["mutations"]["rebook_pax"])
        needed_a = sum(m["to_service"] == target for m in plan_a["mutations"]["rebook_pax"])
        self.assertLess(needed_b, needed_a)
        self.execute(
            "UPDATE services SET booked = booked + %s WHERE id = %s", (free - needed_b, target)
        )
        before = self.rows("SELECT * FROM services ORDER BY id")

        self.assert_status(409, main.approve_plan, incident["id"], "A")

        self.assertEqual(self.rows("SELECT * FROM services ORDER BY id"), before)
        self.assertEqual(
            self.rows("SELECT status FROM incidents WHERE id = %s", (incident["id"],))[0]["status"],
            "PENDING_APPROVAL",
        )

        approved = main.approve_plan(incident["id"], "B")["incident"]
        moved = {m["pnr"]: m["to_service"] for m in plan_b["mutations"]["rebook_pax"]}
        for note in approved["notifications_json"]:
            if note["pnr"] in moved:
                self.assertEqual(note["new_service"], moved[note["pnr"]])
                self.assertIn(f"moved you to train {moved[note['pnr']]}", note["message"])
            elif note["pnr"] not in {m["pnr"] for m in plan_b["mutations"]["onward_pax"]}:
                self.assertIn("late", note["message"])
        self.assertEqual(
            sum("Controller approved" in step["action"] for step in approved["agent_trace_json"]), 1
        )

    def test_replan_after_approval_adds_only_the_extra_delay_and_can_be_approved(self):
        first = self.run_scenario()
        main.approve_plan(first["id"], "B")
        delayed = {s["id"]: self.service(s["id"])["est_dep"] for s in first["impact_json"]["direct_services"]}

        second = main.dynamic_replan(first["id"], 60)["incident"]

        # Departures at 150-210 minutes are newly caught; earlier ones slip by exactly 60.
        for service in second["impact_json"]["direct_services"]:
            if service["id"] in delayed:
                self.assertEqual(service["delay_mins"], 60)
        self.assertEqual(
            self.rows("SELECT status FROM incidents WHERE id = %s", (first["id"],))[0]["status"],
            "REPLANNED",
        )
        self.assertEqual(second["impact_json"]["weather"]["visibility_m"], 450.0)

        main.approve_plan(second["id"], "A")
        for service_id, departure in delayed.items():
            row = self.service(service_id)
            if row["status"] != "CANCELLED":
                self.assertEqual(row["est_dep"], departure + timedelta(minutes=60))

    def test_replan_after_the_window_passed_starts_from_now(self):
        first = self.run_scenario()
        past = datetime.now(timezone.utc) - timedelta(hours=5)
        self.execute(
            "UPDATE incidents SET impact_json = jsonb_set(impact_json, '{outage_start}', to_jsonb(%s::text)) "
            "WHERE id = %s",
            (past.isoformat(), first["id"]),
        )
        second = main.dynamic_replan(first["id"], 120)["incident"]
        self.assertEqual(second["impact_json"]["outage_mins"], 120)
        start = datetime.fromisoformat(second["impact_json"]["outage_start"])
        self.assertLess(abs(datetime.now(timezone.utc) - start), timedelta(minutes=1))

    def test_rebooked_travelers_count_when_their_new_service_is_disrupted(self):
        storm = self.run_scenario()
        main.approve_plan(storm["id"], "A")
        muts = storm["plans_json"][0]["mutations"]
        moved = {m["pnr"] for m in muts["rebook_pax"]}
        onward = {m["pnr"] for m in muts["onward_pax"]}

        rail = self.run_scenario("lhr_rail_signal")

        on_rail = {
            row["pnr"] for row in self.rows("SELECT pnr FROM bookings WHERE status = 'REBOOKED'")
        }
        self.assertEqual(on_rail, moved | onward)
        trains = [s["id"] for s in rail["impact_json"]["direct_services"]]
        self.assertEqual(sorted(trains), ["TR204", "TR208", "TR212", "TR214"])
        aboard = {p["pnr"] for p in rail["impact_json"]["passengers"]}
        self.assertTrue(moved <= aboard)
        self.assertEqual(len(aboard), 60 + 70 + 40 + 35 + len(moved))

    def test_replaced_incidents_cannot_be_approved_or_replanned(self):
        first = self.run_scenario()
        second = self.run_scenario()
        self.assertIn("newer assessment", self.assert_status(409, main.approve_plan, first["id"], "A"))
        self.assert_status(409, main.dynamic_replan, first["id"], 60)

        third = main.dynamic_replan(second["id"], 60)["incident"]
        self.assert_status(409, main.approve_plan, second["id"], "A")
        main.approve_plan(third["id"], "A")
        self.assert_status(400, main.approve_plan, third["id"], "A")

    def test_rejected_plans_cannot_be_approved_but_can_be_replanned(self):
        first = self.run_scenario()
        people = first["impact_json"]["passengers"]
        self.assertEqual(len(people), 190)
        self.assertEqual(sum(p["misses_connection"] for p in people), 14)

        rejected = main.reject_plans(first["id"], "Rail capacity is needed elsewhere")["incident"]

        self.assertEqual(rejected["status"], "REJECTED")
        self.assertEqual(rejected["controller_note"], "Rail capacity is needed elsewhere")
        self.assertEqual(self.service("FL101")["status"], "ON_TIME")
        self.assertIn("rejected", self.assert_status(409, main.approve_plan, first["id"], "A"))
        self.assert_status(409, main.reject_plans, first["id"], "Again")

        second = main.dynamic_replan(first["id"], 60)["incident"]
        self.assertEqual(second["status"], "PENDING_APPROVAL")
        self.assertEqual(second["impact_json"]["previous"], {
            "incident_id": first["id"], "outage_mins": 150, "services": 4,
            "passengers": 190, "missed_connections": 14, "crew_timeouts": 2,
        })

    def edit_of(self, plan):
        muts = plan["mutations"]
        return {
            "moves": {m["pnr"]: m["to_service"] for m in muts["rebook_pax"]},
            "crew": {s["service_id"]: s["new_crew_id"] for s in muts["crew_swaps"]},
            "cancel_services": list(muts["cancel_services"]),
            "onward": {m["pnr"]: m["to_service"] for m in muts["onward_pax"]},
        }

    def test_unchanged_edit_measures_the_same_as_the_calculated_plan(self):
        incident = self.run_scenario()
        for plan in incident["plans_json"]:
            edit = main.PlanEditIn(**self.edit_of(plan))
            preview = main.preview_plan_edit(incident["id"], plan["option"], edit)["plan"]
            self.assertEqual(preview["metrics"], plan["metrics"])
            self.assertEqual(preview["confidence_pct"], plan["confidence_pct"])
            self.assert_status(422, main.save_plan_edit, incident["id"], plan["option"], edit)

    def test_approval_applies_the_edited_plan_and_its_messages(self):
        incident = self.run_scenario()
        plan = incident["plans_json"][0]
        edit = self.edit_of(plan)
        # Keep two FL101 travelers on their flight and leave FL103 without a standby crew.
        kept = [m["pnr"] for m in plan["mutations"]["rebook_pax"] if m["from_service"] == "FL101"][:2]
        for pnr in kept:
            del edit["moves"][pnr]
        old_crew = self.service("FL103")["crew_id"]
        del edit["crew"]["FL103"]

        saved = main.save_plan_edit(incident["id"], "A", main.PlanEditIn(**edit))["incident"]

        edited = saved["plans_json"][0]
        self.assertTrue(edited["edited"])
        self.assertEqual(edited["metrics"]["pax_rerouted"], plan["metrics"]["pax_rerouted"] - 2)
        self.assertEqual(edited["metrics"]["crew_violations"], 1)
        self.assertTrue(any("crew" in warning for warning in edited["warnings"]))
        self.assertEqual(saved["plans_json"][1], incident["plans_json"][1])
        self.assertEqual(self.service("FL101")["status"], "ON_TIME")

        approved = main.approve_plan(incident["id"], "A")["incident"]

        notes = {note["pnr"]: note for note in approved["notifications_json"]}
        for pnr in kept:
            self.assertEqual(notes[pnr]["new_service"], "FL101")
            self.assertIn("late", notes[pnr]["message"])
            row = self.rows("SELECT service_id FROM bookings WHERE pnr = %s", (pnr,))[0]
            self.assertEqual(row["service_id"], "FL101")
        self.assertEqual(self.service("FL103")["crew_id"], old_crew)
        actions = [step["action"] for step in approved["agent_trace_json"]]
        self.assertTrue(any("edited Plan A" in action for action in actions))
        self.assertTrue(any("approved Plan A" in action for action in actions))

    def test_edits_that_break_a_rule_are_refused_and_change_nothing(self):
        incident = self.run_scenario()
        plan = incident["plans_json"][0]
        choices = main.get_plan_choices(incident["id"], "A")
        stuck = next(t for t in choices["travelers"] if t["misses_connection"])
        self.assertEqual(stuck["options"], [])
        self.assertIn("FL107", stuck["onward"])
        self.assertNotIn("FL204" if stuck["service_id"] == "FL101" else "FL202", stuck["onward"])
        fl105 = next(m["pnr"] for m in plan["mutations"]["rebook_pax"] if m["from_service"] == "FL105")

        def attempt(change):
            edit = self.edit_of(plan)
            change(edit)
            return self.assert_status(
                422, main.save_plan_edit, incident["id"], "A", main.PlanEditIn(**edit)
            )

        self.assertIn("misses the connection", attempt(lambda e: e["moves"].update({stuck["pnr"]: "TR204"})))
        self.assertIn("same time", attempt(lambda e: e["moves"].update({stuck["pnr"]: "TR204"})))
        self.assertIn("onward on FL301", attempt(lambda e: e["onward"].update({stuck["pnr"]: "FL301"})))
        self.assertIn("not on an affected", attempt(lambda e: e["moves"].update({"NOBODY": "TR204"})))
        self.assertIn("still on it", attempt(lambda e: e["moves"].pop(fl105)))
        self.assertIn("needed for FL202", attempt(lambda e: e["cancel_services"].append("FL101")))
        self.assertIn("not on standby", attempt(lambda e: e["crew"].update({"FL101": "CR-15"})))
        self.assertIn("one service only", attempt(lambda e: e["crew"].update({"FL101": e["crew"]["FL103"]})))
        self.assertIn("does not need", attempt(lambda e: e["crew"].update({"FL107": "CR-20"})))

        self.execute("UPDATE services SET booked = capacity - 1 WHERE id = 'TR208'")
        self.assertIn("1 free seats", attempt(lambda e: e["crew"].clear()))

        stored = self.rows("SELECT plans_json FROM incidents WHERE id = %s", (incident["id"],))[0]
        self.assertEqual(stored["plans_json"], incident["plans_json"])

    def test_repeated_edits_can_be_undone(self):
        incident = self.run_scenario()
        plan = incident["plans_json"][0]
        self.assert_status(409, main.undo_plan_edits, incident["id"], "A")
        edit = self.edit_of(plan)
        for _ in range(2):
            edit["moves"].pop(next(p for p, s in edit["moves"].items() if s == "TR204"))
            saved = main.save_plan_edit(incident["id"], "A", main.PlanEditIn(**edit))["incident"]
        self.assertNotIn("original", saved["plans_json"][0]["original"])
        restored = main.undo_plan_edits(incident["id"], "A")["incident"]
        self.assertEqual(restored["plans_json"], incident["plans_json"])

    def test_each_agent_gets_a_note_without_personal_data(self):
        from backend.agents import plan_explainer

        incident = self.run_scenario()
        prompts = []

        def write(prompt, **_):
            prompts.append(prompt)
            return "The situation is described."

        with patch.object(plan_explainer, "generate_text", side_effect=write):
            plan_explainer._run(incident["id"])
            stored = main.get_incident(incident["id"])["ai_explanation_json"]
            self.assertEqual(set(stored["briefs"]), {"detect", "triage", "impact"})
            self.assertEqual(stored["status"], "ready")
            self.assertEqual(len(prompts), 4)
            edit = self.edit_of(incident["plans_json"][0])
            edit["crew"].clear()
            main.save_plan_edit(incident["id"], "A", main.PlanEditIn(**edit))
        sent = " ".join(prompts)
        for person in incident["impact_json"]["passengers"]:
            self.assertNotIn(person["pnr"], sent)
            self.assertNotIn(person["passenger_name"], sent)
        for crew in incident["impact_json"]["crew_timeouts"]:
            self.assertNotIn(crew["name"], sent)

    def test_summary_of_an_older_plan_is_not_saved_over_an_edit(self):
        from backend.agents import plan_explainer

        incident = self.run_scenario()
        edit = self.edit_of(incident["plans_json"][0])
        edit["crew"].clear()

        def edit_while_generating(*_, **__):
            main.save_plan_edit(incident["id"], "A", main.PlanEditIn(**edit))
            return "Plan A differs from Plan B."

        with patch.object(plan_explainer, "generate_text", side_effect=edit_while_generating):
            plan_explainer._run(incident["id"])
        stored = self.rows("SELECT * FROM incidents WHERE id = %s", (incident["id"],))[0]
        self.assertEqual(stored["ai_explanation_json"], {})

    def test_decided_incidents_cannot_be_edited(self):
        incident = self.run_scenario()
        edit = main.PlanEditIn()
        self.assert_status(400, main.preview_plan_edit, incident["id"], "C", edit)
        main.approve_plan(incident["id"], "B")
        self.assert_status(400, main.save_plan_edit, incident["id"], "A", edit)
        self.assert_status(400, main.get_plan_choices, incident["id"], "A")

    def approved_storm(self, option="A"):
        incident = self.run_scenario()
        approved = main.approve_plan(incident["id"], option)["incident"]
        return approved, {note["pnr"]: note for note in approved["notifications_json"]}

    def test_traveler_page_shows_only_their_journey_and_can_be_accepted(self):
        incident, notes = self.approved_storm()
        moved = next(n for n in notes.values() if n["new_service"] == "TR204")

        trip = main.get_trip(moved["trip_token"])
        self.assertEqual(trip["pnr"], moved["pnr"])
        self.assertEqual((trip["original"]["id"], trip["current"]["id"]), ("FL101", "TR204"))
        self.assertIsNone(trip["response"])
        self.assertNotIn("trip_token", trip)
        for other in notes:
            if other != moved["pnr"]:
                self.assertNotIn(other, str(trip))

        self.assertEqual(main.accept_trip(moved["trip_token"])["response"], "accepted")
        stored = main.get_incident(incident["id"])["notifications_json"]
        self.assertEqual([n["pnr"] for n in stored if n["response"]], [moved["pnr"]])

    def test_traveler_links_are_private(self):
        _, notes = self.approved_storm()
        self.assertEqual(len({n["trip_token"] for n in notes.values()}), 210)
        self.assert_status(404, main.get_trip, "PNR001")
        self.assertNotIn("trip_token", main.list_bookings(limit=1)["bookings"][0])

    def test_traveler_can_change_service_and_seats_stay_correct(self):
        incident, notes = self.approved_storm()
        moved = next(
            n for n in notes.values()
            if n["new_service"] == "TR204" and main.get_trip(n["trip_token"])["connection"] is None
        )
        token = moved["trip_token"]
        options = [o["id"] for o in main.get_trip(token)["options"]]
        self.assertEqual(options[0], "FL101")  # The delayed flight still has seats.
        before = {i: self.service(i)["booked"] for i in ("TR204", "FL101")}

        trip = main.change_trip(token, main.TripChangeIn(service_id="FL101"))

        self.assertEqual((trip["current"]["id"], trip["response"]), ("FL101", "changed"))
        self.assertEqual(self.service("TR204")["booked"], before["TR204"] - 1)
        self.assertEqual(self.service("FL101")["booked"], before["FL101"] + 1)
        for bad in ("FL105", "TR208", "FL301", "NOPE", "FL101"):
            self.assert_status(409, main.change_trip, token, main.TripChangeIn(service_id=bad))
        self.assertEqual(self.service("FL101")["booked"], before["FL101"] + 1)

        # A later replan counts the traveler on the service they chose.
        again = main.dynamic_replan(incident["id"], 60)["incident"]
        mine = [p for p in again["impact_json"]["passengers"] if p["pnr"] == moved["pnr"]]
        self.assertEqual(mine[0]["service_id"], "FL101")

    def test_full_services_and_missed_connections_are_not_offered(self):
        _, notes = self.approved_storm()
        token = next(n for n in notes.values() if n["new_service"] == "TR204")["trip_token"]
        self.execute("UPDATE services SET booked = capacity WHERE origin = 'LHR' AND destination = 'MAN'")
        self.assertEqual(main.get_trip(token)["options"], [])
        self.assert_status(409, main.change_trip, token, main.TripChangeIn(service_id="FL101"))

    def test_every_missed_connection_is_rebooked_in_both_plans(self):
        incident = self.run_scenario()
        self.assertEqual(incident["impact_json"]["missed_connections_count"], 14)
        self.assertEqual(incident["impact_json"]["baseline"]["missed_connections"], 14)
        for plan in incident["plans_json"]:
            self.assertEqual(plan["metrics"]["missed_connections"], 0)
            self.assertEqual(plan["metrics"]["connections_rebooked"], 14)
            self.assertFalse(any("connection" in w for w in plan["warnings"]))

    def test_direct_rebooking_replaces_both_legs(self):
        before = {i: self.service(i)["booked"] for i in ("FL107", "FL301", "FL302")}
        incident, notes = self.approved_storm()
        onward = incident["plans_json"][0]["mutations"]["onward_pax"]
        self.assertEqual({(m["kind"], m["to_service"]) for m in onward}, {("direct", "FL107")})
        self.assertEqual(self.service("FL107")["booked"], before["FL107"] + 14)
        self.assertEqual(self.service("FL301")["booked"], before["FL301"] - 7)
        self.assertEqual(self.service("FL302")["booked"], before["FL302"] - 7)
        for move in onward:
            row = self.rows("SELECT * FROM bookings WHERE pnr = %s", (move["pnr"],))[0]
            self.assertEqual((row["service_id"], row["connecting_service_id"]), ("FL107", None))
        note = notes[onward[0]["pnr"]]
        self.assertIn("flight FL107 direct to Frankfurt", note["message"])
        trip = main.get_trip(note["trip_token"])
        self.assertEqual(trip["original_connection"], onward[0]["from_connection"])
        self.assertEqual(trip["current"]["destination"], "FRA")

    def test_later_connection_is_used_when_no_direct_seat_is_left(self):
        self.execute("UPDATE services SET booked = capacity - 3 WHERE id = 'FL107'")
        incident, notes = self.approved_storm()
        onward = incident["plans_json"][0]["mutations"]["onward_pax"]
        self.assertEqual(sum(m["kind"] == "direct" for m in onward), 3)
        self.assertEqual(sum(m["kind"] == "connection" for m in onward), 11)
        vips = {p["pnr"] for p in incident["impact_json"]["passengers"]
                if p["misses_connection"] and (p["tier"] == "VIP" or p["special_need"] != "NONE")}
        self.assertTrue({m["pnr"] for m in onward if m["kind"] == "direct"} <= vips)
        for move in onward:
            if move["kind"] == "connection":
                row = self.rows("SELECT * FROM bookings WHERE pnr = %s", (move["pnr"],))[0]
                self.assertEqual(row["service_id"], move["from_service"])
                self.assertEqual(row["connecting_service_id"], move["to_service"])
                self.assertTrue(main.get_trip(notes[move["pnr"]]["trip_token"])["connection_ok"])
        self.assertEqual(self.service("FL107")["booked"], self.service("FL107")["capacity"])

    def test_travelers_on_a_service_delayed_by_its_vehicle_are_told(self):
        incident, notes = self.approved_storm()
        self.assertEqual(incident["impact_json"]["knock_on_passengers"], 20)
        self.assertEqual(self.service("FL202")["status"], "DELAYED")
        late = [n for n in notes.values() if n["original_service"] == "FL202"]
        self.assertEqual(len(late), 10)
        self.assertIn("its vehicle was delayed", late[0]["message"])

    def test_traveler_without_any_rebooking_can_choose_one_later(self):
        self.execute("UPDATE services SET booked = capacity WHERE destination = 'FRA'")
        incident, notes = self.approved_storm()
        self.assertEqual(incident["plans_json"][0]["metrics"]["missed_connections"], 14)
        note = next(n for n in notes.values() if "will miss your connection FL301" in n["message"])
        token = note["trip_token"]
        trip = main.get_trip(token)
        self.assertFalse(trip["connection_ok"])
        self.assertEqual(trip["options"], [])

        self.execute("UPDATE services SET booked = booked - 1 WHERE id IN ('FL107', 'FL202')")
        kinds = {(o["id"], o["kind"]) for o in main.get_trip(token)["options"]}
        self.assertEqual(kinds, {("FL107", "direct"), ("FL202", "connection")})
        for bad in (("FL107", "connection"), ("FL204", "connection"), ("FL202", "service")):
            self.assert_status(
                409, main.change_trip, token, main.TripChangeIn(service_id=bad[0], kind=bad[1])
            )
        old = self.service("FL301")["booked"]
        trip = main.change_trip(token, main.TripChangeIn(service_id="FL202", kind="connection"))
        self.assertEqual((trip["current"]["id"], trip["connection"]["id"]), ("FL101", "FL202"))
        self.assertTrue(trip["connection_ok"])
        self.assertEqual(self.service("FL301")["booked"], old - 1)
        self.assertEqual(self.service("FL202")["booked"], self.service("FL202")["capacity"])
        trip = main.change_trip(token, main.TripChangeIn(service_id="FL107", kind="direct"))
        self.assertEqual((trip["current"]["id"], trip["connection"]), ("FL107", None))
        self.assertEqual(self.service("FL202")["booked"], self.service("FL202")["capacity"] - 1)

    def test_full_onward_service_blocks_approval_and_changes_nothing(self):
        incident = self.run_scenario()
        self.execute("UPDATE services SET booked = capacity WHERE id = 'FL107'")
        before = self.rows("SELECT * FROM services ORDER BY id")
        detail = self.assert_status(409, main.approve_plan, incident["id"], "A")
        self.assertIn("Onward", detail)
        self.assertEqual(self.rows("SELECT * FROM services ORDER BY id"), before)

    def test_traveler_choices_close_while_a_new_plan_is_pending(self):
        incident, notes = self.approved_storm()
        token = next(n for n in notes.values() if n["new_service"] == "FL107")["trip_token"]
        second = main.dynamic_replan(incident["id"], 60)["incident"]
        trip = main.get_trip(token)
        self.assertTrue(trip["updating"])
        self.assertEqual(trip["options"], [])
        self.assert_status(409, main.accept_trip, token)

        main.approve_plan(second["id"], "A")
        trip = main.get_trip(token)  # Same link, new message.
        self.assertFalse(trip["updating"])
        self.assertRegex(trip["message"], r"12[0-2] minutes late")
        self.assertEqual(main.accept_trip(token)["response"], "accepted")

    def test_help_request_reaches_the_controller_and_can_be_closed(self):
        incident, notes = self.approved_storm()
        note = next(iter(notes.values()))
        self.assert_status(409, main.mark_traveler_helped, incident["id"], note["pnr"])
        main.request_trip_help(note["trip_token"], main.TripHelpIn(message="I need a hotel"))
        stored = main.get_incident(incident["id"])["notifications_json"]
        mine = next(n for n in stored if n["pnr"] == note["pnr"])
        self.assertEqual((mine["response"], mine["help_message"]), ("help", "I need a hotel"))
        main.mark_traveler_helped(incident["id"], note["pnr"])
        self.assertEqual(main.get_trip(note["trip_token"])["response"], "helped")

    def test_unaffected_travelers_see_their_trip_but_cannot_change_it(self):
        self.approved_storm()
        token = self.rows("SELECT trip_token FROM bookings WHERE service_id = 'FL301' LIMIT 1")
        if not token:
            token = self.rows(
                "SELECT trip_token FROM bookings WHERE status = 'CONFIRMED' "
                "AND service_id NOT IN ('FL101', 'FL103', 'FL105', 'FL107', 'FL202', 'FL204') LIMIT 1"
            )
        token = token[0]["trip_token"]
        self.assertFalse(main.get_trip(token)["affected"])
        self.assert_status(409, main.accept_trip, token)
        self.assert_status(409, main.request_trip_help, token, main.TripHelpIn())

    def test_every_scenario_shows_its_own_problem(self):
        expected = {  # services, missed connections, crew over limit
            "lhr_runway_storm": (4, 14, 2),
            "lhr_rail_signal": (4, 6, 1),
            "par_runway_lights": (4, 8, 1),
            "lhr_baggage_motor": (2, 0, 2),
        }
        for name, figures in expected.items():
            with self.subTest(scenario=name):
                seed_database()
                impact = self.run_scenario(name)["impact_json"]
                self.assertEqual((
                    len(impact["direct_services"]),
                    impact["missed_connections_count"],
                    len(impact["crew_timeouts"]),
                ), figures)
                for timeout in impact["crew_timeouts"]:
                    crew = self.rows("SELECT * FROM crew WHERE crew_id = %s", (timeout["crew_id"],))[0]
                    planned = self.service(timeout["service_id"])["duration_mins"]
                    self.assertLessEqual(planned, crew["duty_remaining_mins"])

    LIVE = {
        "hub": "LHR", "source": "OPEN_METEO_LIVE", "temperature_c": 12.0,
        "wind_gusts_kmh": 20.0, "visibility_m": 9000.0, "weather_code": 1, "severity": "UNASSESSED",
    }

    def read_asset(self, asset_id, value, weather=None):
        with patch(
            "backend.agents.disruption_detection.get_hub_weather",
            **(weather or {"return_value": self.LIVE}),
        ):
            return main.record_asset_reading(asset_id, main.AssetReadingIn(value=value))

    def test_every_asset_uses_a_known_hub_and_fault(self):
        assets = main.list_assets()["assets"]
        self.assertEqual(len(assets), 4)
        for asset in assets:
            self.assertIn(asset["fault_code"], main._load_playbook())
            self.assertEqual([r["severity"] for r in asset["readings"]], ["NORMAL"])

    def test_readings_are_classified_against_the_limits(self):
        for asset_id, value, severity in (
            ("BAG-T5-M3", 79.9, "NORMAL"), ("BAG-T5-M3", 80, "WARNING"), ("BAG-T5-M3", 94.9, "WARNING"),
            ("SIG-B4", 5.1, "NORMAL"), ("SIG-B4", 5, "WARNING"), ("SIG-B4", 4.1, "WARNING"),
        ):
            result = self.read_asset(asset_id, value)
            self.assertEqual((result["event"]["severity"], result["incident"]), (severity, None))
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM incidents")[0]["n"], 0)

    def test_critical_reading_opens_one_incident_with_its_evidence(self):
        for asset_id, value, services in (
            ("BAG-T5-M3", 95, 2), ("ILS-27R", 55, 4), ("SIG-B4", 3.2, 4), ("RWL-08L", 180, 4),
        ):
            with self.subTest(asset=asset_id):
                seed_database()
                first = self.read_asset(asset_id, value)
                incident = first["incident"]
                self.assertEqual(incident["trigger_type"], "ASSET")
                self.assertEqual(len(incident["impact_json"]["direct_services"]), services)
                self.assertEqual(len(incident["plans_json"]), 2)
                self.assertEqual(incident["work_order_json"]["asset_id"], asset_id)
                self.assertIn(f"{value:g}", incident["impact_json"]["weather"]["reason"])
                self.assertIn("critical at", incident["agent_trace_json"][0]["action"])

                again = self.read_asset(asset_id, value)
                self.assertIsNone(again["incident"])
                self.assertEqual(again["event"]["incident_id"], incident["id"])
                self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM incidents")[0]["n"], 1)
                main.approve_plan(incident["id"], "A")
        self.assertEqual(self.LIVE["severity"], "UNASSESSED")  # Shared weather is untouched.

    def test_asset_that_fails_again_after_recovering_opens_a_new_incident(self):
        first = self.read_asset("BAG-T5-M3", 99)["incident"]
        self.assertIsNone(self.read_asset("BAG-T5-M3", 62)["event"]["incident_id"])
        second = self.read_asset("BAG-T5-M3", 99)["incident"]
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(main.get_incident(first["id"])["status"], "SUPERSEDED")

    def test_equipment_fault_is_handled_when_weather_is_unavailable(self):
        import httpx

        down = {"side_effect": httpx.ConnectError("offline")}
        incident = self.read_asset("BAG-T5-M3", 99, down)["incident"]
        self.assertEqual(incident["impact_json"]["weather"]["source"], "UNAVAILABLE")
        with patch("backend.agents.disruption_detection.get_hub_weather", **down):
            second = main.dynamic_replan(incident["id"], 30)["incident"]
        self.assertEqual(second["impact_json"]["asset_reading"]["asset_id"], "BAG-T5-M3")

    def test_failed_incident_is_retried_on_the_next_critical_reading(self):
        with patch("main._create_incident", side_effect=HTTPException(status_code=503)):
            self.assert_status(503, self.read_asset, "BAG-T5-M3", 99)
        stored = main.list_assets()["assets"]
        self.assertEqual(
            next(a for a in stored if a["asset_id"] == "BAG-T5-M3")["readings"][-1]["value"], 99
        )
        self.assertIsNotNone(self.read_asset("BAG-T5-M3", 99)["incident"])

    def test_bad_readings_are_refused(self):
        self.assert_status(404, self.read_asset, "NOPE", 1)
        for value in (float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                main.AssetReadingIn(value=value)

    def test_startup_adds_asset_tables_to_an_older_database(self):
        self.execute("DROP TABLE asset_events")
        self.execute("DROP TABLE assets")
        main.migrate_runtime_schema()
        main.migrate_runtime_schema()
        self.assertEqual(len(main.list_assets()["assets"]), 4)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM asset_events")[0]["n"], 4)

    def test_a_different_fault_does_not_replace_a_pending_incident(self):
        storm = self.run_scenario()
        self.run_scenario("lhr_rail_signal")
        main.approve_plan(storm["id"], "B")

    def test_stale_timetable_is_reported_as_no_impact(self):
        self.execute("UPDATE services SET est_dep = est_dep - interval '3 days'")
        incident = self.run_scenario()
        self.assertEqual(incident["status"], "NO_IMPACT")
        self.assertEqual(incident["plans_json"], [])
        self.assertIn("Reset", incident["impact_json"]["note"])
        self.assert_status(409, main.approve_plan, incident["id"], "A")

    def test_approval_survives_a_restart(self):
        from backend.workflows import human_controller

        incident = self.run_scenario()
        with patch.object(human_controller, "WORKFLOW", human_controller._build_graph()):
            approved = main.approve_plan(incident["id"], "A")["incident"]
        self.assertEqual(len(approved["notifications_json"]), 210)

    def test_ai_failure_never_blocks_the_plan(self):
        with patch.dict(os.environ, {"AI_EXPLANATIONS_ENABLED": "true"}), patch(
            "main.start_explanation"
        ) as start:
            incident = self.run_scenario()
        start.assert_called_once()
        self.assertEqual(incident["ai_explanation_json"], {"status": "pending"})

        from backend.agents import plan_explainer

        with patch.object(plan_explainer, "generate_text", side_effect=RuntimeError("offline")):
            plan_explainer._run(incident["id"])
        stored = self.rows("SELECT * FROM incidents WHERE id = %s", (incident["id"],))[0]
        self.assertEqual(stored["ai_explanation_json"]["status"], "unavailable")
        main.approve_plan(incident["id"], "A")


if __name__ == "__main__":
    unittest.main()
