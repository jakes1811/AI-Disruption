# Demo scenarios

The simulation console uses the presets in [`data/scenarios.json`](./data/scenarios.json). Each preset selects a hub, an asset fault, a synthetic weather reading, and a disruption window. Impact and recovery plans are calculated from the seeded timetable, crew, and booking JSON. AI (Groq) only writes optional notes.

## Run a scenario

1. Start PostgreSQL, the backend, and the frontend as described in [`README.md`](./README.md).
2. Select **Reset demo workspace**. This re-seeds the schedule relative to the current time and clears earlier incidents.
3. In the control room, choose a preset and select **Run scenario**. Plans appear within a few seconds.
4. Review the impact summary and the recovery plans, then approve one to create in-app traveler updates.
5. Reset the workspace again before trying another preset with the original inventory.

The seed schedule is rebased so its first departure starts 30 minutes after seeding. Run a preset within a few minutes of resetting, because the figures below assume that timing.

## Presets and expected impact

A service is delayed only until the outage ends, so later departures in the window are delayed less.

| Preset | Simulated event | Expected impact right after a reset |
|---|---|---|
| `lhr_runway_storm` | Severe weather and a runway guidance fault at LHR; 150-minute window | 4 air services delayed about 120, 105, 75, and 60 minutes (`FL101`, `FL103`, `FL105`, `FL107`); 190 travelers; 15 VIP and 2 wheelchair-assistance travelers; 14 missed connections; 2 crew duty-time alerts; 2 later flights delayed by late aircraft (`FL202`, `FL204`) with 20 more travelers. Both plans rebook all 14 missed connections on `FL107`. |
| `lhr_rail_signal` | Rail corridor signal fault at LHR; 150-minute window and normal weather | 4 rail services delayed about 95, 75, 40, and 20 minutes (`TR204`, `TR208`, `TR212`, `TR214`); 205 travelers; 29 VIP and 6 wheelchair-assistance travelers; 6 missed connections; 1 crew duty-time alert; 7 later trains delayed. Plan A moves 199 travelers to flights. |
| `par_runway_lights` | Runway lighting power failure at PAR; 150-minute window and normal weather | 4 air services delayed about 110, 90, 70, and 50 minutes (`FL401`, `FL405`, `FL409`, `FL413`); 161 travelers; 14 VIP and 4 wheelchair-assistance travelers; 8 missed connections; 1 crew duty-time alert; 8 later flights delayed. |
| `lhr_baggage_motor` | Baggage belt motor fault at LHR; 60-minute window and normal weather | 2 air services delayed about 30 and 15 minutes (`FL101`, `FL103`); 74 travelers; 8 VIP and 2 wheelchair-assistance travelers; no missed connections; 2 crew duty-time alerts. |

These are synthetic demo data, not live operational forecasts. The schedule has 60 services (42 air, 18 rail), 34 crews, and 1,761 bookings. Seats sold match bookings, and every crew roster is legal on the normal schedule, so each alert is caused by the disruption. `tests/test_data.py` checks this, and `tools/generate_demo_data.py` regenerates the services, crew, and bookings files.

## If a scenario reports that nothing is affected

The incident is saved with the status "no impact" and explains why. The usual cause is a timetable seeded too long ago: reset the demo workspace to rebase it to the current time.
