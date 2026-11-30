"""The demo data must be internally consistent: legal rosters, matching seats, possible journeys."""

import json
import unittest
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

DATA = Path(__file__).parents[1] / "data"


def load(name):
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def departs(service):
    return datetime.fromisoformat(service["sched_dep"])


def arrives(service):
    return departs(service) + timedelta(minutes=service["duration_mins"])


class DemoDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hubs = {hub["code"] for hub in load("hubs")}
        cls.services = load("services")
        cls.by_id = {service["id"]: service for service in cls.services}
        cls.crew = {member["crew_id"]: member for member in load("crew")}
        cls.bookings = load("bookings")
        cls.playbook = load("playbook")
        cls.rules = load("planning_rules")

    def days(self, key):
        groups = defaultdict(list)
        for service in sorted(self.services, key=departs):
            groups[service[key]].append(service)
        return groups

    def test_ids_are_unique_and_references_exist(self):
        self.assertEqual(len(self.by_id), len(self.services))
        self.assertTrue(50 <= len(self.services) <= 100)
        self.assertEqual(len({b["pnr"] for b in self.bookings}), len(self.bookings))
        self.assertEqual(len(self.crew), len(load("crew")))
        for service in self.services:
            self.assertTrue({service["origin"], service["destination"]} <= self.hubs)
            self.assertNotEqual(service["origin"], service["destination"])
            self.assertIn(service["crew_id"], self.crew)
        for row in self.bookings:
            self.assertIn(row["service_id"], self.by_id)
        for item in [*load("scenarios").values(), *load("assets")]:
            self.assertIn(item["hub"], self.hubs)
            self.assertIn(item["fault_code"], self.playbook)

    def test_seats_sold_match_bookings(self):
        seats = Counter(b["service_id"] for b in self.bookings)
        seats.update(b["connecting_service_id"] for b in self.bookings if b["connecting_service_id"])
        for service in self.services:
            self.assertEqual(service["booked"], seats[service["id"]], service["id"])
            self.assertTrue(0 < service["booked"] <= service["capacity"], service["id"])

    def test_every_booking_has_a_different_name(self):
        self.assertEqual(len({b["passenger_name"] for b in self.bookings}), len(self.bookings))

    def test_connections_work_on_schedule(self):
        wait = timedelta(minutes=self.rules["connection_mins"])
        for row in self.bookings:
            if row["connecting_service_id"]:
                first = self.by_id[row["service_id"]]
                second = self.by_id[row["connecting_service_id"]]
                self.assertEqual(first["destination"], second["origin"], row["pnr"])
                self.assertLessEqual(arrives(first) + wait, departs(second), row["pnr"])
                self.assertNotEqual(first["origin"], second["destination"], row["pnr"])

    def test_vehicles_are_in_the_right_place_with_time_to_turn_around(self):
        for vehicle, legs in self.days("vehicle_id").items():
            self.assertEqual(len({leg["mode"] for leg in legs}), 1, vehicle)
            turnaround = timedelta(minutes=self.rules["turnaround_mins"][legs[0]["mode"]])
            for first, second in zip(legs, legs[1:]):
                self.assertEqual(first["destination"], second["origin"], vehicle)
                self.assertLessEqual(arrives(first) + turnaround, departs(second), vehicle)

    def test_rosters_are_legal_on_schedule(self):
        for crew_id, legs in self.days("crew_id").items():
            member = self.crew[crew_id]
            self.assertEqual(member["status"], "ACTIVE", crew_id)
            self.assertEqual(member["home_hub"], legs[0]["origin"], crew_id)
            for leg in legs:
                self.assertEqual(leg["mode"], member["mode"], leg["id"])
            for first, second in zip(legs, legs[1:]):
                self.assertEqual(first["destination"], second["origin"], crew_id)
                self.assertLessEqual(arrives(first), departs(second), crew_id)
            duty = (arrives(legs[-1]) - departs(legs[0])).total_seconds() / 60
            self.assertLessEqual(duty, member["duty_remaining_mins"], crew_id)

    def test_standby_crews_are_free_and_everyone_else_works(self):
        rostered = {service["crew_id"] for service in self.services}
        standby = {c for c, member in self.crew.items() if member["status"] == "STANDBY"}
        self.assertFalse(rostered & standby)
        self.assertEqual(rostered | standby, set(self.crew))

    def test_the_same_route_takes_the_same_time_both_ways(self):
        times = defaultdict(set)
        for service in self.services:
            route = frozenset((service["origin"], service["destination"]))
            times[(service["mode"], route)].add(service["duration_mins"])
        for route, values in times.items():
            self.assertEqual(len(values), 1, route)

    def test_scenarios_fit_the_playbook_repair_window(self):
        for name, scenario in load("scenarios").items():
            fault = self.playbook[scenario["fault_code"]]
            self.assertLessEqual(fault["repair_min_mins"], scenario["outage_mins"], name)
            self.assertLessEqual(scenario["outage_mins"], fault["repair_max_mins"], name)

    def test_assets_start_healthy(self):
        for asset in load("assets"):
            order = [asset["normal_value"], asset["warning_limit"], asset["critical_limit"]]
            self.assertEqual(order, sorted(order, reverse=asset["fails_when"] == "BELOW"))


if __name__ == "__main__":
    unittest.main()
