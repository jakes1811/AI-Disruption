"""Regenerate data/services.json, data/crew.json, and data/bookings.json.

Run from the project root:  python tools/generate_demo_data.py
The output is always the same. tests/test_data.py checks that it is consistent.
"""

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA = Path(__file__).parents[1] / "data"
START = datetime(2026, 11, 27, 17, 0, tzinfo=timezone.utc)  # Reset moves this to the current time.

MINUTES = {
    "AIR": {("LHR", "MAN"): 65, ("LHR", "PAR"): 75, ("LHR", "FRA"): 95,
            ("MAN", "PAR"): 85, ("MAN", "FRA"): 95, ("PAR", "FRA"): 85},
    "RAIL": {("LHR", "MAN"): 115, ("LHR", "PAR"): 135, ("PAR", "FRA"): 235},
}

# Each vehicle's day: (service, origin, destination, minutes after START).
ROTATIONS = {
    "AC-04": [("FL101", "LHR", "MAN", 30), ("FL202", "MAN", "FRA", 180), ("FL206", "FRA", "LHR", 420)],
    "AC-09": [("FL103", "LHR", "PAR", 45), ("FL204", "PAR", "FRA", 200), ("FL208", "FRA", "LHR", 435)],
    "AC-12": [("FL105", "LHR", "PAR", 75)],
    "AC-15": [("FL107", "LHR", "FRA", 90), ("FL108", "FRA", "LHR", 330), ("FL110", "LHR", "FRA", 480)],
    "AC-18": [("FL109", "LHR", "MAN", 165), ("FL111", "MAN", "LHR", 270),
              ("FL113", "LHR", "PAR", 375), ("FL115", "PAR", "LHR", 490)],
    "AC-19": [("FL112", "LHR", "FRA", 260), ("FL114", "FRA", "LHR", 395)],
    "AC-20": [("FL117", "LHR", "PAR", 210), ("FL118", "PAR", "LHR", 330), ("FL119", "LHR", "MAN", 450)],
    "AC-21": [("FL301", "MAN", "FRA", 175), ("FL311", "FRA", "MAN", 320), ("FL321", "MAN", "FRA", 460)],
    "AC-22": [("FL302", "PAR", "FRA", 195), ("FL312", "FRA", "PAR", 330), ("FL322", "PAR", "FRA", 460)],
    "AC-23": [("FL303", "MAN", "FRA", 230), ("FL313", "FRA", "MAN", 380), ("FL323", "MAN", "PAR", 520)],
    "AC-24": [("FL305", "MAN", "FRA", 320), ("FL315", "FRA", "MAN", 460)],
    "AC-30": [("FL401", "PAR", "LHR", 40), ("FL402", "LHR", "PAR", 185), ("FL403", "PAR", "LHR", 300)],
    "AC-31": [("FL405", "PAR", "MAN", 60), ("FL406", "MAN", "PAR", 200), ("FL407", "PAR", "MAN", 330)],
    "AC-32": [("FL409", "PAR", "FRA", 80), ("FL410", "FRA", "PAR", 215), ("FL411", "PAR", "FRA", 345)],
    "AC-33": [("FL413", "PAR", "LHR", 100), ("FL414", "LHR", "PAR", 240), ("FL415", "PAR", "LHR", 360)],
    "TRN-01": [("TR204", "LHR", "MAN", 55), ("TR205", "MAN", "LHR", 200), ("TR206", "LHR", "MAN", 345)],
    "TRN-02": [("TR208", "LHR", "PAR", 75), ("TR209", "PAR", "LHR", 240), ("TR210", "LHR", "PAR", 405)],
    "TRN-03": [("TR212", "LHR", "MAN", 110), ("TR213", "MAN", "LHR", 255), ("TR215", "LHR", "MAN", 400)],
    "TRN-04": [("TR214", "LHR", "PAR", 130), ("TR216", "PAR", "LHR", 300)],
    "TRN-05": [("TR220", "PAR", "LHR", 60), ("TR221", "LHR", "PAR", 225), ("TR222", "PAR", "LHR", 390)],
    "TRN-06": [("TR224", "MAN", "LHR", 65), ("TR225", "LHR", "MAN", 215)],
    "TRN-07": [("TR230", "PAR", "FRA", 45)],
    "TRN-08": [("TR232", "FRA", "PAR", 70)],
}

# These crews work one service with little duty time to spare: legal on schedule, but not once
# their service is delayed. A fresh crew takes over the rest of the vehicle's day.
TIGHT_CREW = {"FL101": ("CR-11", 80), "FL103": ("CR-14", 80), "FL405": ("CR-31", 110), "TR208": ("CR-R2", 200)}
CREW_IDS = {"FL105": "CR-15", "FL107": "CR-16", "TR204": "CR-R1"}

STANDBY = [
    ("CR-SB1", "Capt. Brooks", "LHR", "AIR", 360),
    ("CR-20", "Capt. Novak", "LHR", "AIR", 303),
    ("CR-26", "Capt. Laurent", "PAR", "AIR", 300),
    ("CR-27", "Capt. Doyle", "MAN", "AIR", 300),
    ("CR-28", "Capt. Vogel", "FRA", "AIR", 300),
    ("CR-32", "Driver Hughes", "LHR", "RAIL", 320),
    ("CR-33", "Driver Petit", "PAR", "RAIL", 320),
]
CREW_NAMES = {"CR-11": "Capt. Hayes", "CR-14": "Capt. Lopez", "CR-15": "Capt. Kapoor"}
CREW_SURNAMES = [
    "Adeyemi", "Bauer", "Castellano", "Dahl", "Eriksen", "Fontaine", "Gupta", "Hansen", "Ivanova",
    "Jansen", "Kowalski", "Lindqvist", "Marsh", "Nakamura", "Okafor", "Pereira", "Quinn", "Rossi",
    "Schmidt", "Takahashi", "Ueda", "Vargas", "Whitfield", "Xu", "Yilmaz", "Zimmer", "Abbott", "Bello",
    "Cohen", "Duarte",
]

CAPACITY = {"FL101": 120, "FL103": 120, "FL105": 180, "FL107": 160, "FL202": 120, "FL204": 120,
            "TR204": 200, "TR208": 220}
OWN_BOOKINGS = {"FL202": 10, "FL204": 10, "TR204": 60, "TR208": 70, "TR212": 40, "TR214": 35,
                "FL401": 45, "FL405": 38, "FL409": 42, "FL413": 36}
CONNECTIONS = {"TR204": ("FL303", 6), "FL401": ("FL109", 8)}  # (onward service, travelers)
STORM = ("FL101", "FL103", "FL105", "FL107")  # Kept as they are; the main demo relies on them.

FIRST = ("Aarav Ethan Liam Chloe Noah Maya Omar Zara Sofia Lucas Amelia Hugo Priya Mateo Ines Yusuf "
         "Freya Daniel Leila Oscar Nadia Felix Hana Ivan Grace Tomas Aisha Victor Clara Samir Elena "
         "Jonas Mei Rafael Isla Kofi Anya Marco Thea Arjun Lena Pablo Ruth Emil Dalia Finn Nora Idris").split()
LAST = ("Chen Ali Tanaka Silva Smith Khan Garcia Patel Brown Müller Dubois Rossi Novak Haddad Jensen "
        "Okoye Moreau Schneider Walsh Costa Ahmed Larsen Fischer Mendes Singh Kaya Laurent Murphy "
        "Weber Romero Yamada Bianchi Fraser Osei Petrov Lindholm Nguyen Sharma Clarke Delgado Bakker "
        "Reyes Morris Kim Johansson Farah Baptiste Evans").split()


def duration(mode: str, origin: str, destination: str) -> int:
    table = MINUTES[mode]
    return table.get((origin, destination)) or table[(destination, origin)]


def build_services(rng: random.Random) -> list[dict]:
    services = []
    for vehicle, legs in ROTATIONS.items():
        mode = "RAIL" if vehicle.startswith("TRN") else "AIR"
        for service_id, origin, destination, minute in legs:
            departure = (START + timedelta(minutes=minute)).isoformat()
            services.append({
                "id": service_id,
                "mode": mode,
                "origin": origin,
                "destination": destination,
                "sched_dep": departure,
                "est_dep": departure,
                "duration_mins": duration(mode, origin, destination),
                "vehicle_id": vehicle,
                "crew_id": "",
                "capacity": CAPACITY.get(service_id) or rng.choice(
                    [120, 150, 180] if mode == "AIR" else [200, 220]
                ),
                "booked": 0,
                "status": "ON_TIME",
            })
    return services


def build_crew(services: list[dict]) -> list[dict]:
    """One crew follows each vehicle; tight crews hand over after their single service."""
    by_id = {service["id"]: service for service in services}
    taken = {crew_id for crew_id, _ in TIGHT_CREW.values()} | set(CREW_IDS.values())
    taken |= {row[0] for row in STANDBY}
    spare_ids = (f"CR-{number}" for number in range(40, 99))
    surnames = iter(CREW_SURNAMES)
    crew = []

    def add(crew_id: str, legs: list[dict], duty: int | None = None) -> None:
        first, last = legs[0], legs[-1]
        begins = datetime.fromisoformat(first["sched_dep"])
        ends = datetime.fromisoformat(last["sched_dep"]) + timedelta(minutes=last["duration_mins"])
        span = int((ends - begins).total_seconds() // 60)
        title = "Driver" if first["mode"] == "RAIL" else "Capt."
        for leg in legs:
            leg["crew_id"] = crew_id
        crew.append({
            "crew_id": crew_id,
            "name": CREW_NAMES.get(crew_id) or f"{title} {next(surnames)}",
            "home_hub": first["origin"],
            "mode": first["mode"],
            "duty_remaining_mins": duty or (span + 180) // 10 * 10,
            "status": "ACTIVE",
        })

    for rows in ROTATIONS.values():
        legs = [by_id[row[0]] for row in rows]
        first = legs[0]["id"]
        if first in TIGHT_CREW:
            add(TIGHT_CREW[first][0], legs[:1], TIGHT_CREW[first][1])
            legs = legs[1:]
        if legs:
            add(CREW_IDS.get(legs[0]["id"]) or next(i for i in spare_ids if i not in taken), legs)
    for crew_id, name, hub, mode, duty in STANDBY:
        crew.append({
            "crew_id": crew_id, "name": name, "home_hub": hub, "mode": mode,
            "duty_remaining_mins": duty, "status": "STANDBY",
        })
    return crew


def build_bookings(services: list[dict], existing: list[dict], rng: random.Random) -> list[dict]:
    names = [f"{first} {last}" for first in FIRST for last in LAST]
    rng.shuffle(names)
    used: set[str] = set()

    def fresh_name() -> str:
        while True:
            name = names.pop()
            if name not in used:
                used.add(name)
                return name

    bookings = [dict(row) for row in existing if row["service_id"] in STORM]
    kept = {row["passenger_name"] for row in bookings}
    names = [name for name in names if name not in kept]
    for row in bookings:
        if row["passenger_name"] in used:
            row["passenger_name"] = fresh_name()
        used.add(row["passenger_name"])

    number = max(int(row["pnr"][3:]) for row in bookings)
    for service in services:
        service_id = service["id"]
        if service_id in STORM:
            continue
        total = OWN_BOOKINGS.get(service_id) or rng.randint(*((14, 34) if service["mode"] == "AIR" else (20, 40)))
        onward, connecting = CONNECTIONS.get(service_id, (None, 0))
        for position in range(total):
            number += 1
            roll = rng.random()
            bookings.append({
                "pnr": f"PNR{number:03d}",
                "passenger_name": fresh_name(),
                "tier": "VIP" if position == 0 or roll < 0.07 else "STANDARD",
                "special_need": "WHEELCHAIR" if position == 1 and total >= 20 or roll > 0.99 else "NONE",
                "service_id": service_id,
                "connecting_service_id": onward if position < connecting else None,
                "status": "CONFIRMED",
            })
    return bookings


def main() -> None:
    rng = random.Random(2026)
    existing = json.loads((DATA / "bookings.json").read_text(encoding="utf-8"))
    services = build_services(rng)
    crew = build_crew(services)
    bookings = build_bookings(services, existing, rng)
    by_id = {service["id"]: service for service in services}
    for row in bookings:  # A connecting traveler holds a seat on both services.
        for service_id in (row["service_id"], row["connecting_service_id"]):
            if service_id:
                by_id[service_id]["booked"] += 1
    services.sort(key=lambda service: (service["sched_dep"], service["id"]))
    for name, rows in (("services", services), ("crew", crew), ("bookings", bookings)):
        text = json.dumps(rows, indent=2, ensure_ascii=False) + "\n"
        (DATA / f"{name}.json").write_text(text, encoding="utf-8")
    print(f"{len(services)} services, {len(crew)} crew, {len(bookings)} bookings")


if __name__ == "__main__":
    main()
