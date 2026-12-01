import { useEffect, useRef, useState } from "react";
import MetricCard from "./MetricCard";
import PlanEditor from "./PlanEditor";

const STEPS = [
  { title: "Detect", question: "What happened?" },
  { title: "Impact", question: "Who and what is affected?" },
  { title: "Fault & repair", question: "What broke, and for how long?" },
  { title: "Compare plans", question: "What can we do?" },
  { title: "Decide", question: "What will change if I approve?" },
  { title: "Notify & track", question: "Did it work?" },
];

const STATUS_LABELS = {
  PENDING_APPROVAL: "Decision needed",
  APPROVED: "Approved",
  REJECTED: "Plans rejected",
  NO_IMPACT: "No impact",
  REPLANNED: "Replaced",
  SUPERSEDED: "Replaced",
};

function time(iso) {
  return iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "—";
}

function count(number, word) {
  return `${number} ${word}${number === 1 ? "" : "s"}`;
}

function usd(amount) {
  return `$${(amount ?? 0).toLocaleString()}`;
}

const RESPONSES = {
  accepted: "Accepted",
  changed: "Chose another service",
  help: "Needs help",
  helped: "Helped",
};

function priorityLabel(person) {
  if (person.special_need === "WHEELCHAIR") return "Wheelchair assistance";
  return person.tier === "VIP" ? "VIP" : "—";
}

function Limited({ items, limit = 10, noun, children }) {
  const [showAll, setShowAll] = useState(false);
  return (
    <>
      {children(showAll ? items : items.slice(0, limit))}
      {items.length > limit && (
        <button className="button button--quiet flow-more" type="button" onClick={() => setShowAll(!showAll)}>
          {showAll ? "Show fewer" : `Show all ${items.length} ${noun}`}
        </button>
      )}
    </>
  );
}

function Table({ head, rows, empty }) {
  if (!rows.length) return <p className="flow-empty">{empty}</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>{head.map((label) => <th key={label}>{label}</th>)}</tr></thead>
        <tbody>
          {rows.map((cells, index) => (
            <tr key={index}>{cells.map((cell, cellIndex) => <td key={cellIndex}>{cell}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function PlanChanges({ plan, impact, applied }) {
  const {
    rebook_pax: moves, delay_services: delays, cancel_services: cancels, crew_swaps: swaps, onward_pax: onward = [],
  } = plan.mutations;
  const mark = applied ? "✓ " : "";
  return (
    <div className="flow-changes">
      <details open={moves.length > 0 && moves.length <= 10}>
        <summary>{mark}{count(moves.length, "traveler")} moved to another service</summary>
        <Limited items={moves} noun="rebookings">
          {(shown) => (
            <Table
              head={["Traveler", "Booking", "From", "To", "Departs"]}
              rows={shown.map((move) => [
                <strong>{move.passenger_name}</strong>, move.pnr, move.from_service,
                `${move.to_service} (${move.to_mode.toLowerCase()})`, time(move.to_departure),
              ])}
              empty="No traveler is moved."
            />
          )}
        </Limited>
      </details>
      <details open={onward.length > 0}>
        <summary>{mark}{count(onward.length, "missed connection")} rebooked</summary>
        <Limited items={onward} noun="rebookings">
          {(shown) => (
            <Table
              head={["Traveler", "Booking", "Was", "Now", "Final arrival"]}
              rows={shown.map((move) => [
                <strong>{move.passenger_name}</strong>, move.pnr, `${move.from_service} + ${move.from_connection}`,
                move.kind === "direct"
                  ? `${move.to_service} direct to ${move.destination}`
                  : `${move.from_service} + ${move.to_service}`,
                time(move.arrival),
              ])}
              empty="No connection needs rebooking."
            />
          )}
        </Limited>
      </details>
      <details open>
        <summary>{mark}{count(delays.length, "service")} delayed</summary>
        <Table
          head={["Service", "Was", "New departure", "Extra delay", "Cause"]}
          rows={delays.map((delay) => [
            <strong>{delay.id}</strong>, time(delay.from_est_dep), time(delay.new_est_dep), `+${delay.delay_mins} min`,
            delay.knock_on ? "Vehicle arrives late" : "Waiting for the repair",
          ])}
          empty="No service is delayed."
        />
      </details>
      <details open>
        <summary>{mark}{count(cancels.length, "service")} cancelled</summary>
        <p className="flow-empty">
          {cancels.length
            ? `${cancels.join(", ")}: every traveler on board is moved first.`
            : "No service is cancelled."}
        </p>
      </details>
      <details open>
        <summary>{mark}{count(swaps.length, "standby crew")} assigned</summary>
        <Table
          head={["Service", "New crew"]}
          rows={swaps.map((swap) => [<strong>{swap.service_id}</strong>, `${swap.new_crew_name || ""} (${swap.new_crew_id})`])}
          empty="No crew change."
        />
      </details>
      <p className="flow-empty">{mark}{count(impact.total_passengers + (impact.knock_on_passengers || 0), "traveler message")} {applied ? "created" : "will be created"}.</p>
    </div>
  );
}

export default function IncidentFlow({ incident, busy, onApprove, onEdit, onUndoEdits, onReject, onReplan, onHelped }) {
  const impact = incident.impact_json;
  const workOrder = incident.work_order_json;
  const plans = incident.plans_json || [];
  const notifications = incident.notifications_json || [];
  const weather = impact.weather;
  const baseline = impact.baseline;
  const aiSummary = incident.ai_explanation_json;
  const status = incident.status;
  const pending = status === "PENDING_APPROVAL";
  const approved = status === "APPROVED";
  const lastStep = approved ? 5 : status === "NO_IMPACT" ? 2 : 4;
  const vehicle = impact.mode === "RAIL" ? "train" : "flight";

  const [step, setStep] = useState(0);
  const [selectedOption, setSelectedOption] = useState(null);
  const [impactTab, setImpactTab] = useState("services");
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const [editing, setEditing] = useState(false);
  const [extraMins, setExtraMins] = useState(60);
  const [messageFilter, setMessageFilter] = useState("all");
  const linked = useRef(false);

  // Open a new incident at step 1 and an approved one at its result. A link such as
  // ?step=4&plan=A opens that step once.
  useEffect(() => {
    const query = new URLSearchParams(window.location.search);
    const requested = Number(query.get("step"));
    const useLink = !linked.current && requested >= 1 && requested <= lastStep + 1;
    linked.current = true;
    setStep(useLink ? requested - 1 : approved ? 5 : 0);
    setSelectedOption(incident.approved_option || (useLink ? query.get("plan") : null));
    setRejecting(false);
    setEditing(false);
    setReason("");
  }, [incident.id, status]);

  const selectedPlan = plans.find((plan) => plan.option === selectedOption);
  const onwardMoves = selectedPlan?.mutations.onward_pax || [];
  const movedPnrs = new Set([
    ...(selectedPlan?.mutations.rebook_pax || []),
    ...onwardMoves.filter((move) => move.kind === "direct"),
  ].map((move) => move.pnr));
  const people = [...(impact.passengers || [])].sort((a, b) =>
    (priorityLabel(a) === "—") - (priorityLabel(b) === "—")
    || b.misses_connection - a.misses_connection
    || a.pnr.localeCompare(b.pnr));
  const responded = (kind) => notifications.filter((note) => note.response === kind);
  const shownMessages = {
    all: notifications,
    moved: notifications.filter((note) => movedPnrs.has(note.pnr)),
    delayed: notifications.filter((note) => !movedPnrs.has(note.pnr)),
    help: responded("help"),
    accepted: responded("accepted"),
    changed: responded("changed"),
    waiting: notifications.filter((note) => !note.response),
  }[messageFilter];

  const statusLine = {
    PENDING_APPROVAL: "Your decision is needed.",
    APPROVED: `Plan ${incident.approved_option} was approved and ${count(notifications.length, "traveler message")} created.`,
    REJECTED: `The plans were rejected: ${incident.controller_note}. Report a change to get new plans.`,
    NO_IMPACT: impact.note,
  }[status] || "A newer assessment replaced this incident.";

  const compareRows = [
    ["Travelers moved", (m) => m.pax_rerouted],
    ["Still waiting for the repair", (m) => m.pax_waiting],
    ["Average delay", (m) => `${m.avg_delay_mins} min`],
    ["Connections rebooked", (m) => m.connections_rebooked ?? 0],
    ["Missed connections left", (m) => m.missed_connections],
    ["Crew over duty limit", (m) => m.crew_violations],
    ["Estimated cost", (m) => usd(m.estimated_cost_usd)],
  ];

  return (
    <section className="incident-section" id="incident-workflow">
      <div className="workflow-header">
        <div>
          <p className="eyebrow">ACTIVE INCIDENT · #{incident.id}</p>
          <div className="incident-title-row">
            <h2>{workOrder.title} at {incident.hub}</h2>
            <span className={`status-chip ${pending ? "" : "status-chip--neutral"}`}>{STATUS_LABELS[status] || status}</span>
          </div>
        </div>
        {["PENDING_APPROVAL", "APPROVED", "REJECTED"].includes(status) && (
          <form
            className="flow-replan"
            onSubmit={(event) => { event.preventDefault(); onReplan(Number(extraMins)); }}
          >
            <label>
              <span>Repair needs longer? Extra minutes</span>
              <input
                type="number" min="1" max="1440" required value={extraMins}
                onChange={(event) => setExtraMins(event.target.value)} disabled={busy}
              />
            </label>
            <button className="button button--outline" type="submit" disabled={busy}>
              {busy ? "Updating…" : "Report a change"}
            </button>
          </form>
        )}
      </div>

      <div className="flow-summary">
        <p>
          Expected outage: <strong>{impact.outage_mins} minutes</strong> ({time(impact.outage_start)}–{time(impact.outage_end)}).{" "}
          <strong>{count(impact.direct_services.length, vehicle)}</strong> and{" "}
          <strong>{count(impact.total_passengers, "traveler")}</strong> are affected.{" "}
          {impact.crew_timeouts.length > 0 && `${count(impact.crew_timeouts.length, "crew")} would exceed duty limits. `}
          <strong>{statusLine}</strong>
        </p>
        {impact.previous && (
          <p className="flow-changed">
            <b>What changed:</b> repair estimate {impact.previous.outage_mins} → {impact.outage_mins} minutes ·
            services {impact.previous.services} → {impact.direct_services.length} ·
            travelers {impact.previous.passengers} → {impact.total_passengers} ·
            missed connections {impact.previous.missed_connections} → {impact.missed_connections_count} ·
            crew alerts {impact.previous.crew_timeouts} → {impact.crew_timeouts.length}.
            This replaces incident #{impact.previous.incident_id}.
          </p>
        )}
      </div>
      {impact.data_sources && (
        <div className="incident-data-provenance" role="note">
          Recovery calculations use a <strong>SIMULATED</strong> schedule, passenger manifest, and crew roster.
          {impact.data_sources.operating_mode === "LIVE" && (
            <> Live asset/weather evidence is marked separately; this demo inventory is not operator-confirmed.</>
          )}
        </div>
      )}

      <ol className="flow-steps" aria-label="Incident response steps">
        {STEPS.map((item, index) => (
          <li key={item.title}>
            <button
              type="button"
              className={`flow-step ${index === step ? "flow-step--current" : ""} ${index < step ? "flow-step--done" : ""}`}
              disabled={index > lastStep}
              aria-current={index === step ? "step" : undefined}
              onClick={() => { setEditing(false); setStep(index); }}
            >
              <span className="step-number">{index < step ? "✓" : index + 1}</span>
              {item.title}
            </button>
          </li>
        ))}
      </ol>

      <article className="panel flow-panel">
        <p className="eyebrow">STEP {step + 1} OF {STEPS.length}</p>
        <h2 className="flow-question">{STEPS[step].question}</h2>

        {step < 3 && aiSummary?.briefs?.[["detect", "impact", "triage"][step]] && (
          <div className="ai-summary flow-brief">
            <span>AI NOTE · WORDING ONLY</span>
            <p>{aiSummary.briefs[["detect", "impact", "triage"][step]]}</p>
          </div>
        )}

        {step === 0 && (
          <div className="detail-list">
            <div><span>Where</span><p>{incident.hub}</p></div>
            <div><span>Detected</span><p>{new Date(incident.created_at).toLocaleString()}</p></div>
            <div><span>Source</span><p>{{ WEATHER: "Weather feed", ASSET: "Asset-health feed", COMBINED: "Weather and asset-health feeds", REPLAN: "Updated repair estimate" }[incident.trigger_type] || incident.trigger_type}</p></div>
            <div><span>Severity</span><p>{weather?.severity || "—"}</p></div>
            <div><span>Why it was flagged</span><p>{weather?.reason || incident.summary}</p></div>
            {impact.asset_reading && (
              <div>
                <span>Equipment reading</span>
                <p>
                  {impact.asset_reading.name} ({impact.asset_reading.asset_id}) · {impact.asset_reading.metric.toLowerCase()}{" "}
                  {impact.asset_reading.value} {impact.asset_reading.unit} at {time(impact.asset_reading.recorded_at)}
                </p>
              </div>
            )}
            {weather?.source === "UNAVAILABLE" && (
              <div><span>Weather readings</span><p>Not available; the equipment reading alone raised this incident.</p></div>
            )}
            {weather && weather.source !== "UNAVAILABLE" && (
              <div>
                <span>Weather readings</span>
                <p>
                  Wind gusts {weather.wind_gusts_kmh} km/h · visibility {weather.visibility_m} m · {weather.temperature_c} °C
                  {" "}({weather.source === "OPEN_METEO_LIVE" ? "live Open-Meteo reading" : "simulated feed"})
                </p>
              </div>
            )}
          </div>
        )}

        {step === 1 && (
          <>
            <div className="metric-grid">
              <MetricCard label="Services affected" value={impact.direct_services.length} tone="danger" />
              <MetricCard label="Travelers affected" value={impact.total_passengers} />
              <MetricCard label="Missed connections" value={impact.missed_connections_count} tone="warning" />
              <MetricCard label="Crew over duty limit" value={impact.crew_timeouts.length} tone="danger" />
            </div>
            <div className="flow-tabs" role="tablist">
              {[
                ["services", `Services (${impact.direct_services.length})`],
                ["travelers", `Travelers (${impact.total_passengers})`],
                ["crew", `Crew (${impact.crew_timeouts.length})`],
                ["later", `Later services (${impact.downstream_delays?.length || 0})`],
              ].map(([id, label]) => (
                <button
                  key={id} type="button" role="tab" aria-selected={impactTab === id}
                  className={impactTab === id ? "flow-tab flow-tab--current" : "flow-tab"}
                  onClick={() => setImpactTab(id)}
                >{label}</button>
              ))}
            </div>
            {impactTab === "services" && (
              <Table
                head={["Service", "Route", "Scheduled", "New departure", "Delay"]}
                rows={impact.direct_services.map((service) => [
                  <strong>{service.id}</strong>, `${service.origin} → ${service.destination}`,
                  time(service.sched_dep), time(service.new_dep),
                  service.total_delay_mins == null ? "—" : `+${service.total_delay_mins} min`,
                ])}
                empty={impact.note || "No service is affected."}
              />
            )}
            {impactTab === "travelers" && (
              <>
                <p className="flow-empty">{impact.vip_count} VIP · {impact.wheelchair_count} needing wheelchair assistance. Priority travelers are listed first.</p>
                <Limited items={people} limit={12} noun="travelers">
                  {(shown) => (
                    <Table
                      head={["Traveler", "Booking", "Service", "Priority", "Onward connection"]}
                      rows={shown.map((person) => [
                        <strong>{person.passenger_name}</strong>, person.pnr, person.service_id, priorityLabel(person),
                        person.connecting_service_id
                          ? `${person.connecting_service_id} · ${person.misses_connection ? "will be missed" : "still possible"}`
                          : "None",
                      ])}
                      empty="The traveler list was not recorded for this incident."
                    />
                  )}
                </Limited>
              </>
            )}
            {impactTab === "crew" && (
              <>
                <Table
                  head={["Crew", "Service", "Duty time left", "Time needed", "Short by"]}
                  rows={impact.crew_timeouts.map((crew) => [
                    <strong>{crew.name}</strong>, crew.service_id, `${crew.duty_remaining_mins} min`,
                    `${crew.needed_mins} min`, `${crew.needed_mins - crew.duty_remaining_mins} min`,
                  ])}
                  empty="No crew would exceed duty limits."
                />
                <p className="flow-empty">
                  Standby crew at {incident.hub}: {impact.standby_crew?.length
                    ? impact.standby_crew.map((crew) => `${crew.name} (${crew.duty_remaining_mins} min)`).join(", ")
                    : "none"}.
                </p>
              </>
            )}
            {impactTab === "later" && impact.knock_on_passengers > 0 && (
              <p className="flow-empty">{count(impact.knock_on_passengers, "more traveler")} on these services will be told about the delay.</p>
            )}
            {impactTab === "later" && (
              <Table
                head={["Service", "Route", "Delay", "Cause"]}
                rows={(impact.downstream_delays || []).map((leg) => [
                  <strong>{leg.id}</strong>, `${leg.origin} → ${leg.destination}`, `+${leg.delay_mins} min`, "Vehicle arrives late",
                ])}
                empty="No later service is delayed by a late vehicle."
              />
            )}
          </>
        )}

        {step === 2 && (
          <>
            <div className="work-order-id">{workOrder.wo_id}</div>
            <div className="detail-list">
              {workOrder.asset_id && <div><span>Equipment</span><p>{workOrder.asset_name} ({workOrder.asset_id})</p></div>}
              <div><span>Fault</span><p>{workOrder.title}</p></div>
              <div><span>Diagnosis</span><p>{workOrder.diagnosis}</p></div>
              <div><span>Repair window</span><p>{workOrder.repair_window}</p></div>
              <div><span>Planned outage</span><p>{impact.outage_mins} minutes, until {time(impact.outage_end)}</p></div>
              <div><span>Assigned team</span><p>{workOrder.assigned_team}</p></div>
              <div><span>Work order</span><p>{workOrder.status?.toLowerCase()} automatically</p></div>
            </div>
          </>
        )}

        {step === 3 && (
          <>
            <p className="section-description">
              Every number is calculated from the schedule, seats, connections, and crew. Costs use the assumptions in data/planning_rules.json.
            </p>
            {impact.plan_note && <p className="plan-note">{impact.plan_note}</p>}
            <div className="table-wrap">
              <table className="flow-compare">
                <thead>
                  <tr>
                    <th />
                    {baseline && <th>Do nothing</th>}
                    {plans.map((plan) => <th key={plan.option}>Plan {plan.option}: {plan.title}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {compareRows.map(([label, read]) => (
                    <tr key={label}>
                      <td>{label}</td>
                      {baseline && <td>{read(baseline)}</td>}
                      {plans.map((plan) => <td key={plan.option}><strong>{read(plan.metrics)}</strong></td>)}
                    </tr>
                  ))}
                  <tr>
                    <td>Confidence</td>
                    {baseline && <td>—</td>}
                    {plans.map((plan) => <td key={plan.option}><strong>{plan.confidence_pct}%</strong></td>)}
                  </tr>
                </tbody>
              </table>
            </div>
            <div className="plans-grid flow-plans">
              {plans.map((plan) => (
                <article className={`plan-card ${incident.approved_option === plan.option ? "plan-card--chosen" : ""}`} key={plan.option}>
                  <div className="plan-heading"><h3>Plan {plan.option}: {plan.title}</h3></div>
                  {plan.edited && <p className="flow-empty">Edited by the controller. Calculated version: {plan.original.title}.</p>}
                  <div className="tradeoff"><span>TRADE-OFF</span><p>{plan.tradeoff_explanation}</p></div>
                  {plan.warnings?.length > 0 && (
                    <ul className="plan-warnings">{plan.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>
                  )}
                  {plan.confidence_factors && (
                    <details className="plan-details">
                      <summary>How these numbers are calculated</summary>
                      <ul>
                        {plan.confidence_factors.map((factor) => (
                          <li key={factor.label}><span>{factor.label}</span><b>{factor.points > 0 ? factor.points : `−${-factor.points}`}</b></li>
                        ))}
                        <li><span>Confidence score</span><b>{plan.confidence_pct}%</b></li>
                      </ul>
                      <ul>
                        {Object.entries(plan.metrics.cost_breakdown || {}).map(([label, amount]) => (
                          <li key={label}><span>{label}</span><b>{usd(amount)}</b></li>
                        ))}
                      </ul>
                      <p>Confidence is a rule-based score, not a measured probability.</p>
                    </details>
                  )}
                  <button
                    className="button button--primary" type="button"
                    onClick={() => { setSelectedOption(plan.option); setStep(4); }}
                  >
                    {pending ? `Review Plan ${plan.option}` : `View Plan ${plan.option} changes`} <span aria-hidden="true">→</span>
                  </button>
                </article>
              ))}
            </div>
            {aiSummary?.status && aiSummary.status !== "skipped" && (
              <div className="ai-summary" aria-live="polite">
                <span>AI SUMMARY · WORDING ONLY</span>
                <p>
                  {aiSummary.status === "ready" && aiSummary.text}
                  {aiSummary.status === "pending" && "The AI model is writing a summary. You can choose a plan without waiting."}
                  {aiSummary.status === "unavailable" && "The AI model did not produce a usable summary. The plans above are unaffected."}
                </p>
              </div>
            )}
          </>
        )}

        {step === 4 && !selectedPlan && (
          <p className="plan-note">
            {status === "REJECTED" ? statusLine : "Choose a plan in step 4 to see exactly what it would change."}
          </p>
        )}
        {step === 4 && selectedPlan && pending && editing && (
          <PlanEditor
            key={`${incident.id}-${selectedPlan.option}`}
            incidentId={incident.id}
            plan={selectedPlan}
            busy={busy}
            onCancel={() => setEditing(false)}
            onSave={async (edit) => { if (await onEdit(selectedPlan.option, edit)) setEditing(false); }}
          />
        )}
        {step === 4 && selectedPlan && !(pending && editing) && (
          <>
            <p className="plan-note">
              <strong>Plan {selectedPlan.option}: {selectedPlan.title}.</strong>{" "}
              {approved && incident.approved_option === selectedPlan.option
                ? "These changes were applied."
                : pending
                  ? "Nothing changes until you approve."
                  : "These changes were not applied."}
            </p>
            {selectedPlan.warnings?.length > 0 && (
              <ul className="plan-warnings">{selectedPlan.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>
            )}
            <PlanChanges plan={selectedPlan} impact={impact} applied={approved && incident.approved_option === selectedPlan.option} />
            {pending && (
              <div className="flow-decision">
                <button className="button button--primary" type="button" disabled={busy} onClick={() => onApprove(selectedPlan.option)}>
                  {busy ? "Applying…" : `Approve Plan ${selectedPlan.option}`}
                </button>
                <button className="button button--outline" type="button" disabled={busy} onClick={() => { setRejecting(false); setEditing(true); }}>
                  Edit Plan {selectedPlan.option}
                </button>
                {selectedPlan.edited && (
                  <button className="button button--outline" type="button" disabled={busy} onClick={() => onUndoEdits(selectedPlan.option)}>
                    Undo edits
                  </button>
                )}
                <button className="button button--outline" type="button" disabled={busy} onClick={() => setStep(3)}>
                  Compare plans again
                </button>
                <button className="button button--quiet" type="button" disabled={busy} onClick={() => setRejecting(!rejecting)}>
                  {plans.length > 1 ? "Reject both plans" : "Reject plan"}
                </button>
              </div>
            )}
            {pending && rejecting && (
              <form className="flow-reject" onSubmit={(event) => { event.preventDefault(); onReject(reason.trim()); }}>
                <label>
                  <span>Why are you rejecting the plans? This is recorded on the incident.</span>
                  <textarea value={reason} maxLength={500} rows={2} onChange={(event) => setReason(event.target.value)} />
                </label>
                <button className="button button--outline" type="submit" disabled={busy || reason.trim().length < 3}>
                  Confirm rejection
                </button>
              </form>
            )}
          </>
        )}

        {step === 5 && selectedPlan && (
          <>
            <div className="metric-grid">
              <MetricCard label="Accepted" value={responded("accepted").length} />
              <MetricCard label="Chose another service" value={responded("changed").length} />
              <MetricCard label="Need help" value={responded("help").length} tone="danger" />
              <MetricCard label="No reply yet" value={notifications.filter((note) => !note.response).length} tone="warning" />
            </div>
            <p className="plan-note">
              <strong>Plan {selectedPlan.option} applied:</strong>{" "}
              ✓ {count(selectedPlan.mutations.rebook_pax.length, "traveler")} moved ·
              ✓ {count(onwardMoves.length, "missed connection")} rebooked ·
              ✓ {count(selectedPlan.mutations.delay_services.length, "service")} delayed ·
              ✓ {count(selectedPlan.mutations.cancel_services.length, "service")} cancelled ·
              ✓ {count(selectedPlan.mutations.crew_swaps.length, "standby crew")} assigned.{" "}
              {count(notifications.length, "message")} created. Travelers read them on their own page; no SMS or email is sent.
            </p>
            <div className="flow-tabs">
              {[
                ["all", "All"], ["moved", "Moved"], ["delayed", "Delayed"], ["help", "Need help"],
                ["accepted", "Accepted"], ["changed", "Chose another"], ["waiting", "No reply"],
              ].map(([id, label]) => (
                <button
                  key={id} type="button"
                  className={messageFilter === id ? "flow-tab flow-tab--current" : "flow-tab"}
                  onClick={() => setMessageFilter(id)}
                >{label}</button>
              ))}
            </div>
            {!shownMessages.length && <p className="flow-empty">No traveler in this group.</p>}
            <Limited items={shownMessages} limit={9} noun="messages">
              {(shown) => (
                <div className="notification-grid">
                  {shown.map((note) => (
                    <article className="notification-card" key={note.pnr}>
                      <div className="notification-person">
                        <span className="avatar">{note.passenger_name?.charAt(0) || "T"}</span>
                        <div><strong>{note.passenger_name}</strong><span>Booking {note.pnr} · {note.badge}</span></div>
                      </div>
                      <p>{note.message}</p>
                      <div className="note-footer">
                        <span className={`note-response note-response--${note.response || "none"}`}>
                          {RESPONSES[note.response] || "No reply yet"}
                          {note.response === "changed" && ` (${note.chosen_service || note.new_service})`}
                        </span>
                        {note.trip_token && (
                          <a className="text-link" href={`/?trip=${note.trip_token}`} target="_blank" rel="noreferrer">Open traveler page</a>
                        )}
                      </div>
                      {note.response === "help" && (
                        <>
                          <p className="note-help">{note.help_message || "The traveler did not add details."}</p>
                          <button className="button button--outline" type="button" disabled={busy} onClick={() => onHelped(note.pnr)}>
                            Mark as helped
                          </button>
                        </>
                      )}
                    </article>
                  ))}
                </div>
              )}
            </Limited>
          </>
        )}

        {!(step === 4 && editing) && <div className="flow-nav">
          {step > 0 && (
            <button className="button button--quiet" type="button" onClick={() => setStep(step - 1)}>
              ← Back: {STEPS[step - 1].title}
            </button>
          )}
          {step < Math.min(lastStep, 3) && (
            <button className="button button--primary" type="button" onClick={() => setStep(step + 1)}>
              Next: {STEPS[step + 1].title} <span aria-hidden="true">→</span>
            </button>
          )}
        </div>}
      </article>

      {incident.agent_trace_json?.length > 0 && (
        <details className="agent-trace-panel">
          <summary>
            <span><span className="trace-pulse" /> Multi-agent activity</span>
            <span className="trace-count">{incident.agent_trace_json.length} steps <b aria-hidden="true">⌄</b></span>
          </summary>
          <div className="agent-trace-list">
            {incident.agent_trace_json.map((entry, index) => (
              <article className="agent-trace-item" key={`${entry.agent}-${index}`}>
                <span className="trace-step">{String(index + 1).padStart(2, "0")}</span>
                <div>
                  <strong>{entry.agent}</strong>
                  <p>{entry.action}</p>
                  {entry.evidence?.length > 0 && <small>{entry.evidence.join(" · ")}</small>}
                </div>
              </article>
            ))}
          </div>
        </details>
      )}
    </section>
  );
}
