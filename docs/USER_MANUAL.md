# User manual

Disruption Response helps an operations team recover from a flight or rail disruption, and keeps affected travelers informed.

- **Controllers** use the control room to understand a disruption and approve a recovery plan. Start at [Part 1](#part-1-controller).
- **Travelers** use a private page to see and change their own journey. Start at [Part 2](#part-2-traveler).

```text
CONTROLLER                                                        TRAVELER
Run scenario → Detect → Impact → Repair → Compare → Decide → Track
                                                       │              ▲
                                                 plan approved        │ reply
                                                       ▼              │
                                                  private page → Accept / Change / Ask for help
```

All people, flights, and costs in the demo are made up.

## Before you start

The person setting up the demo needs PostgreSQL, the backend, and the frontend running; see the [README](../README.md).

1. Open the control room in a browser: `http://localhost:5173`, or `http://127.0.0.1:8001` when using the built version.
2. Check that the top right says **Backend connected**.
3. Select **Reset demo workspace** at the bottom left. Do this at the start of every demo, because the timetable is set relative to the time of the reset.

> Resetting deletes all incidents and replies, and makes earlier traveler links stop working.

---

## Part 1: Controller

### Start a disruption

![Choosing a scenario](images/01-start.png)

Choose a scenario and select **Run scenario**. The result appears within a few seconds.

| Scenario | What it shows |
|---|---|
| **Severe storm and runway outage** | The fullest demo: delays, missed connections, crew limits, and rail alternatives |
| **Rail corridor signal failure** | Four trains held, with flights as the alternative |
| **Paris runway lighting power failure** | A disruption outside London, with knock-on delays across the network |
| **Baggage belt motor overheat** | A short delay where crew limits are the main problem |

**Check live weather** reads current weather for each hub and creates an incident only if it is severe.

### Or let equipment raise the alert

![Equipment readings](images/11-assets.png)

Select **Asset health** in the sidebar. Each card shows a piece of equipment, its latest reading, its recent trend, and its critical limit (the red dashed line).

- **Simulate failure** sends readings that drift past the limit. The incident opens by itself and the page moves to it.
- **Send** records any reading you type. A warning is only displayed; a critical reading opens an incident.
- **Return to normal** sends a normal reading after a failure. It does not close the incident or undo a plan.

| Equipment | Critical reading | Disruption |
|---|---|---|
| ILS-27R, runway guidance | 60% signal or less | Flights wait about 150 minutes |
| SIG-B4, rail track circuit | 4 V or less | Trains wait about 150 minutes |
| RWL-08L, Paris runway lights | 190 V or less | Paris flights wait about 150 minutes |
| BAG-T5-M3, baggage motor | 95 °C or more | Flights wait about 60 minutes |

### The summary and the steps

The blue box always tells you how long the outage is, who is affected, and what is expected of you. Below it are six steps. Move with **Next** and **Back**, or select a step.

| Step | Question it answers |
|---|---|
| 1. Detect | What happened? |
| 2. Impact | Who and what is affected? |
| 3. Fault & repair | What broke, and for how long? |
| 4. Compare plans | What can we do? |
| 5. Decide | What will change if I approve? |
| 6. Notify & track | Did it work? |

A box marked **AI note** or **AI summary** is wording written by an AI model. It cannot change any plan or number, and you never have to wait for it.

### Steps 1 to 3: understand the situation

![Impact step](images/02-impact.png)

- **Detect** shows the place, time, and the reading that raised the alert.
- **Impact** has four tabs. **Services** shows new departure times. **Travelers** lists everyone, priority travelers first. **Crew** shows who would exceed duty limits. **Later services** shows flights delayed because their aircraft arrives late.
- **Fault & repair** shows the diagnosis, work order, team, and repair window.

### Step 4: compare plans

![Comparing plans](images/03-compare.png)

Each plan is shown beside **Do nothing**. Read across a row to compare.

| Row | Meaning |
|---|---|
| Travelers moved | People given a seat on a service outside the outage |
| Still waiting for the repair | People whose service still depends on the repair |
| Average delay | Average late arrival per affected traveler |
| Connections rebooked | People who would miss a connection and now have another way to their final destination |
| Missed connections left | People still without a way onward |
| Crew over duty limit | Services without a crew that may legally operate them |
| Estimated cost | Uses the example costs in `data/planning_rules.json`, not real prices |
| Confidence | A rule-based score, not a measured probability |

**How these numbers are calculated** shows every part of the cost and confidence. Yellow boxes are warnings to settle before you approve. Sometimes only one plan is possible, and the screen says so.

Select **Review Plan A** or **Review Plan B** to continue. This does not approve anything.

### Step 5: approve, edit, or reject

![Deciding](images/04-decide.png)

You see exactly who moves, which connections are rebooked, and which services and crews change. Nothing changes until you approve.

| Button | What it does |
|---|---|
| **Approve Plan** | Applies all the changes together and creates the traveler messages. If any part is no longer possible, nothing is changed and you are told why. |
| **Edit Plan** | Lets you change the plan first |
| **Undo edits** | Restores the calculated plan; shown only after an edit |
| **Reject both plans** | Records your reason. Nothing is changed. Use **Report a change** to get new plans. |

#### Editing a plan

![Editing a plan](images/05-edit.png)

1. **Travelers:** choose a service tab, then set what each person travels on, or use the group buttons. People who would miss a connection are listed first, with direct flights and later connections as choices.
2. **Crew:** choose a standby crew for each service that needs one.
3. **Cancellations:** tick a service to cancel it. If it isn't possible, the reason is shown.
4. Check **Result of your changes**. Changed rows are highlighted. If an edit breaks a rule, the reason appears in red and you can't save.
5. Select **Save changes for review**, then approve as usual.

You can't edit delay lengths. They follow the repair estimate.

### Step 6: notify and track

![Tracking replies](images/06-track.png)

The four numbers show how travelers replied, and update by themselves within about 10 seconds. Filter the messages with the buttons below them.

- **Open traveler page** shows what that traveler sees. Use it in the demo in place of a text message or email, which the app does not send.
- **Need help** lists open requests with what the traveler wrote. Select **Mark as helped** once you have dealt with one.

### When the situation changes

Enter the extra minutes at the top right and select **Report a change**. A new assessment replaces the current one, and **What changed** shows the difference.

![What changed](images/10-changed.png)

Until you approve a new plan, the travelers it affects are told an update is being prepared, and can't change their journey. Their links keep working.

---

## Part 2: Traveler

Open the private link you were given. It shows only your own journey and updates by itself.

> Keep the link private. Anyone who has it can change your trip.

### Read your page

![Traveler page](images/07-traveler-direct.png)

- **Original** is crossed out if you have been moved. **You now travel on** is your current service.
- **Why** explains the disruption.
- **Connection** tells you whether your onward journey still works, was replaced, or will be missed.
- **Assistance** shows any request on your booking.

Times are shown in your device's time zone.

### Reply

**Accept this journey** confirms that the journey works for you.

**See other options** lists services that reach your destination, have a free seat, and still give you time to connect. Choose one and confirm. Your seat changes immediately, and you can change again while other seats remain.

![Choosing another option](images/08-traveler-options.png)

| Option says | Meaning |
|---|---|
| *Train TR204* | Replaces your current service; your connection stays the same |
| *as your connection to…* | Keeps your current service and replaces only the connection |
| *direct to…* | Replaces both with one service |

**I need help** sends a message to the operations team. Say what you need, such as a wheelchair on the new service.

![Asking for help](images/09-traveler-help.png)

### What the messages mean

| Message | What to do |
|---|---|
| You accepted this journey | Nothing more |
| Your new seat is booked | Nothing more |
| The situation changed | Wait; the page shows your new journey once it is approved |
| You will miss your connection | Select **See other options** or **I need help** |
| That service is no longer available | Someone took the last seat; choose another |
| This trip link is not valid | Check that you opened the full link, or ask for a new one |

---

## A five-minute demo

1. **Reset demo workspace**, then run **Severe storm and runway outage**. To show automatic detection, open **Asset health** and select **Simulate failure** on ILS-27R instead.
2. Step 2: show 190 travelers affected and 14 missed connections.
3. Step 4: compare "Do nothing" (14 missed) with the plans (0 missed).
4. Step 5: select **Review Plan A**, then **Edit Plan A**. Change one traveler, save, and approve.
5. Step 6: select **Open traveler page** on two messages. Accept on one. Ask for help on the other.
6. Return to the control room, show the replies, and select **Mark as helped**.
7. **Report a change** with 60 minutes. Show **What changed**, and the traveler page saying an update is being prepared.

## Troubleshooting

| Problem | Solution |
|---|---|
| "Nothing is affected" | The timetable is old. Select **Reset demo workspace** and run again. |
| "Backend unavailable" | Start PostgreSQL and the backend, then refresh. |
| "…replan required" when approving | Seats or services changed after planning. Edit the plan, or use **Report a change**. |
| "A newer assessment replaced this incident" | Refresh and use the latest one. |
| AI summary unavailable | Check the Groq keys in `.env`. Everything else still works. |
| A traveler link stopped working | The workspace was reset. Open the page again from step 6. |

## Limits of the demo

- The control room has no login. Do not put it on the public internet.
- Messages are not sent by SMS or email.
- Weather can be live. Equipment readings are stored and checked, but come from the demo screen rather than real sensors. Flight and train status is simulated.
- Rebooking uses one direct service or one connection, not longer routes.
