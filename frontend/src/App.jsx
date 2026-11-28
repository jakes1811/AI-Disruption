import { useEffect, useState } from "react";
import MetricCard from "./components/MetricCard";
import {
  approvePlan,
  checkLiveWeather,
  confirmTravelerPnr,
  fetchDashboard,
  replanIncident,
  resetDataset,
  triggerDisruption,
} from "./services/api";

const steps = ["Detect", "Assess impact", "Approve recovery", "Notify travelers"];

function getStepIndex(incident) {
  if (!incident) return -1;
  if (incident.status === "APPROVED" || incident.approved_option) return 3;
  return 2;
}

function readableStatus(value) {
  return (value || "in progress").replaceAll("_", " ").toLowerCase();
}

function formatApiError(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) {
    return detail;
  }
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => item?.msg || (typeof item === "string" ? item : JSON.stringify(item)))
      .filter(Boolean);
    if (messages.length) return messages.join("; ");
  }
  if (detail && typeof detail === "object") {
    return JSON.stringify(detail);
  }
  return err?.message || fallback;
}

export default function App() {
  const [data, setData] = useState(null);
  const [selectedScenario, setSelectedScenario] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState("");

  async function refresh() {
    try {
      setError("");
      const response = await fetchDashboard();
      setData(response);
      setConnected(true);
      if (!selectedScenario && response.scenarios?.length) {
        setSelectedScenario(response.scenarios[0].id);
      }
    } catch (err) {
      setConnected(false);
      setError(formatApiError(err, "Unable to reach the backend"));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refresh();
  }, []);

  async function runAction(action) {
    setBusy(true);
    setError("");
    try {
      await action();
      await refresh();
    } catch (err) {
      setError(formatApiError(err, "Action failed"));
    } finally {
      setBusy(false);
    }
  }

  function handleReset() {
    if (window.confirm("Reset the demo workspace and restore the seeded data?")) {
      runAction(resetDataset);
    }
  }

  const scenario = data?.scenarios?.find((item) => item.id === selectedScenario);
  const incident = data?.incident;
  const impact = incident?.impact_json;
  const workOrder = incident?.work_order_json;
  const plans = incident?.plans_json || [];
  const notifications = incident?.notifications_json || [];
  const activeStep = getStepIndex(incident);

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#overview" aria-label="Disruption Response home">
          <span className="brand-mark">DR</span>
          <span className="brand-copy">
            <strong>Disruption Response</strong>
            <small>Operations platform</small>
          </span>
        </a>

        <div className="sidebar-label">WORKSPACE</div>
        <nav className="side-nav" aria-label="Workspace navigation">
          <a className="side-nav-link side-nav-link--active" href="#overview">
            <span className="nav-indicator" />
            Overview
          </a>
          <a className="side-nav-link" href="#incident-workflow">
            <span className="nav-indicator" />
            Incident response
          </a>
          <a className="side-nav-link" href="#schedule">
            <span className="nav-indicator" />
            Service schedule
          </a>
        </nav>

        <div className="sidebar-bottom">
          <div className="human-note">
            <span className="human-note-icon">H</span>
            <div>
              <strong>Human in control</strong>
              <p>Recovery plans need controller approval.</p>
            </div>
          </div>
          <button className="sidebar-reset" type="button" disabled={busy} onClick={handleReset}>
            Reset demo workspace
          </button>
        </div>
      </aside>

      <div className="main-column">
        <header className="topbar">
          <div className="breadcrumb"><span>Operations</span><b>/</b> Control room</div>
          <div className={`system-status ${connected ? "" : "system-status--offline"}`}>
            <i />
            {loading ? "Connecting…" : connected ? "Backend connected" : "Backend unavailable"}
          </div>
        </header>

        <main className="workspace" id="overview">
          <section className="page-heading">
            <div>
              <p className="eyebrow">NETWORK OPERATIONS</p>
              <h1>Control room</h1>
              <p className="page-subtitle">Detect disruption, understand impact, coordinate recovery.</p>
            </div>
            {incident && (
              <a className="text-link" href="#incident-workflow">
                View active incident <span aria-hidden="true">↓</span>
              </a>
            )}
          </section>

          {error && (
            <div className="alert" role="alert">
              <span className="alert-mark">!</span>
              <div><strong>Something needs attention</strong><p>{error}</p></div>
            </div>
          )}

          <section className="scenario-panel" aria-labelledby="scenario-title">
            <div className="scenario-copy">
              <span className="scenario-icon" aria-hidden="true">＋</span>
              <div>
                <p className="eyebrow">SIMULATION CONSOLE</p>
                <h2 id="scenario-title">Start a disruption scenario</h2>
                <p>{scenario?.description || "Choose a prepared event. The agents will assess impact and prepare recovery options."}</p>
                {scenario && (
                  <div className="scenario-summary">
                    <span>{scenario.hub}</span>
                    <span>{scenario.outage_mins} min outage</span>
                    <span>Seeded demo data</span>
                  </div>
                )}
              </div>
            </div>
            <div className="scenario-controls">
              <label>
                <span>Demo scenario</span>
                <select
                  value={selectedScenario}
                  onChange={(event) => setSelectedScenario(event.target.value)}
                  disabled={busy || loading}
                >
                  {(data?.scenarios || []).map((item) => (
                    <option key={item.id} value={item.id}>{item.name}</option>
                  ))}
                </select>
              </label>
              <button
                className="button button--primary scenario-submit"
                type="button"
                disabled={busy || loading || !selectedScenario}
                onClick={() => runAction(() => triggerDisruption(selectedScenario))}
              >
                {busy ? <><span className="button-spinner" /> Processing</> : "Run scenario"}
                {!busy && <span aria-hidden="true">→</span>}
              </button>
              <button
                className="button button--quiet weather-action"
                type="button"
                disabled={busy}
                onClick={() => runAction(checkLiveWeather)}
              >
                Check live weather
              </button>
            </div>
          </section>

          {loading && !data ? (
            <section className="loading-state" aria-live="polite">
              <span className="button-spinner" />
              <p>Connecting to operations data…</p>
            </section>
          ) : (
            <>
              {(data?.weather || []).length > 0 && (
                <section className="conditions-section" aria-label="Current hub conditions">
                  <div className="section-heading section-heading--compact">
                    <div>
                      <p className="eyebrow">NETWORK CONDITIONS</p>
                      <h2>Hub weather</h2>
                    </div>
                    <span className="muted-caption">Latest available readings</span>
                  </div>
                  <div className="weather-grid">
                    {(data?.weather || []).map((weather) => (
                      <article className="weather-card" key={weather.hub}>
                        <div className="weather-card-top">
                          <strong>{weather.hub}</strong>
                          <span className={`severity severity--${weather.severity?.toLowerCase() || "unknown"}`}>
                            {weather.severity || "Unknown"}
                          </span>
                        </div>
                        <div className="weather-reading">
                          <strong>{weather.wind_gusts_kmh ?? "—"}<small> km/h</small></strong>
                          <span>wind gusts</span>
                        </div>
                        <div className="weather-visibility">{weather.visibility_m ?? "—"} m visibility</div>
                      </article>
                    ))}
                  </div>
                </section>
              )}

              {incident && impact && workOrder ? (
                <section className="incident-section" id="incident-workflow">
                  <div className="workflow-header">
                    <div>
                      <p className="eyebrow">ACTIVE INCIDENT</p>
                      <div className="incident-title-row">
                        <h2>{incident.summary}</h2>
                        <span className="status-chip">{readableStatus(incident.status)}</span>
                      </div>
                    </div>
                    <button
                      className="button button--outline"
                      type="button"
                      disabled={busy}
                      onClick={() => runAction(() => replanIncident(incident.id, 60))}
                    >
                      {busy ? "Updating…" : "Simulate +60 min delay"}
                    </button>
                  </div>

                  <div className="workflow-steps" aria-label="Incident response progress">
                    {steps.map((step, index) => (
                      <div
                        className={`workflow-step ${index <= activeStep ? "workflow-step--complete" : ""} ${index === activeStep ? "workflow-step--current" : ""}`}
                        key={step}
                      >
                        <span className="step-number">{index < activeStep ? "✓" : index + 1}</span>
                        <span>{step}</span>
                      </div>
                    ))}
                  </div>

                  <div className="metric-grid">
                    <MetricCard label="Services affected" value={impact.direct_services?.length || 0} tone="danger" />
                    <MetricCard label="Passengers impacted" value={impact.total_passengers || 0} />
                    <MetricCard label="Missed connections" value={impact.missed_connections_count || 0} tone="warning" />
                    <MetricCard label="Crew at risk" value={impact.crew_timeouts?.length || 0} tone="danger" />
                  </div>

                  <section className="plans-section" id="recovery-options">
                    <div className="section-heading">
                      <div>
                        <p className="eyebrow">DECISION REQUIRED</p>
                        <h2>Compare recovery plans</h2>
                        <p className="section-description">Review the trade-offs, then approve the option that best fits your operation.</p>
                      </div>
                      {incident.approved_option && (
                        <span className="approval-badge"><span>✓</span> Plan {incident.approved_option} approved</span>
                      )}
                    </div>
                    <div className="plans-grid">
                      {plans.map((plan, index) => {
                        const chosen = incident.approved_option === plan.option;
                        return (
                          <article className={`plan-card ${chosen ? "plan-card--chosen" : ""}`} key={plan.option}>
                            <div className="plan-card-topline">
                              <span className={`plan-label ${index === 0 ? "plan-label--recommended" : ""}`}>
                                {`OPTION ${index + 1}`}
                              </span>
                              <span className="confidence">{plan.confidence_pct}% confidence</span>
                            </div>
                            <div className="plan-heading">
                              <h3>{plan.title}</h3>
                              {chosen && <span className="approved-indicator">Approved</span>}
                            </div>
                            <div className="plan-metrics">
                              <div><span>Estimated cost</span><strong>${plan.metrics?.estimated_cost_usd?.toLocaleString() ?? "—"}</strong></div>
                              <div><span>Average delay</span><strong>{plan.metrics?.avg_delay_mins ?? "—"} min</strong></div>
                              <div><span>Passengers saved</span><strong>{plan.metrics?.pax_saved_pct ?? "—"}%</strong></div>
                            </div>
                            <div className="tradeoff">
                              <span>TRADE-OFF</span>
                              <p>{plan.tradeoff_explanation}</p>
                            </div>
                            <button
                              className={`button ${chosen ? "button--approved" : "button--primary"}`}
                              type="button"
                              disabled={busy || incident.status === "APPROVED"}
                              onClick={() => runAction(() => approvePlan(incident.id, plan.option))}
                            >
                              {chosen ? "Approved for execution" : "Approve this plan"}
                              {!chosen && <span aria-hidden="true">→</span>}
                            </button>
                          </article>
                        );
                      })}
                    </div>
                  </section>

                  <div className="detail-grid">
                    <article className="panel impact-panel">
                      <div className="section-heading section-heading--compact">
                        <div>
                          <p className="eyebrow">OPERATIONAL IMPACT</p>
                          <h2>What is affected</h2>
                        </div>
                      </div>
                      <div className="impact-summary">
                        <div>
                          <span className="impact-dot impact-dot--red" />
                          <div><strong>{impact.direct_services?.length || 0} direct services</strong><p>Within the disruption window</p></div>
                        </div>
                        <div>
                          <span className="impact-dot impact-dot--amber" />
                          <div><strong>{impact.missed_connections_count || 0} missed connections</strong><p>Passengers requiring onward recovery</p></div>
                        </div>
                      </div>
                      <div className="detail-list">
                        <div>
                          <span>Services</span>
                          <p>{impact.direct_services?.length
                            ? impact.direct_services.map((service) => `${service.id} · ${service.origin}–${service.destination}`).join(", ")
                            : "No direct services in the outage window."}</p>
                        </div>
                        <div>
                          <span>Priority assistance</span>
                          <p>{impact.vip_count || 0} priority travelers · {impact.wheelchair_count || 0} requiring wheelchair assistance</p>
                        </div>
                        <div>
                          <span>Downstream services</span>
                          <p>{impact.downstream_turnarounds?.length
                            ? impact.downstream_turnarounds.join(", ")
                            : "No downstream turnaround impact."}</p>
                        </div>
                        <div>
                          <span>Crew time limits</span>
                          <p>{impact.crew_timeouts?.length
                            ? `${impact.crew_timeouts.length} crew members may exceed duty limits.`
                            : "No crew duty-time alerts."}</p>
                        </div>
                      </div>
                    </article>

                    <article className="panel work-order">
                      <div className="section-heading section-heading--compact">
                        <div>
                          <p className="eyebrow">ASSET RESPONSE</p>
                          <h2>Maintenance work order</h2>
                        </div>
                        <span className="status-chip status-chip--neutral">{readableStatus(workOrder.status)}</span>
                      </div>
                      <div className="work-order-id">{workOrder.wo_id}</div>
                      <h3>{workOrder.title}</h3>
                      <p className="work-order-diagnosis">{workOrder.diagnosis}</p>
                      <div className="work-order-meta">
                        <div><span>Estimated repair window</span><strong>{workOrder.repair_window}</strong></div>
                        <div><span>Assigned team</span><strong>{workOrder.assigned_team}</strong></div>
                      </div>
                    </article>
                  </div>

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

                  {notifications.length > 0 && (
                    <section className="notifications-section">
                      <div className="section-heading">
                        <div>
                          <p className="eyebrow">TRAVELER SERVICE</p>
                          <h2>Traveler updates</h2>
                          <p className="section-description">In-app notifications generated for passengers on the approved recovery plan.</p>
                        </div>
                        <span className="notification-count">{notifications.length} updates</span>
                      </div>
                      <div className="notification-grid">
                        {notifications.map((notification) => (
                          <article className="notification-card" key={notification.pnr}>
                            <div className="notification-person">
                              <span className="avatar">{notification.passenger_name?.charAt(0) || "T"}</span>
                              <div><strong>{notification.passenger_name}</strong><span>Booking {notification.pnr}</span></div>
                            </div>
                            <p>{notification.message}</p>
                            <button
                              className={`button ${notification.confirmed ? "button--approved" : "button--outline"}`}
                              type="button"
                              disabled={busy || notification.confirmed}
                              onClick={() => runAction(() => confirmTravelerPnr(incident.id, notification.pnr))}
                            >
                              {notification.confirmed ? "Rebooking confirmed" : "Confirm rebooking"}
                            </button>
                          </article>
                        ))}
                      </div>
                    </section>
                  )}
                </section>
              ) : (
                <section className="empty-state" id="incident-workflow">
                  <span className="empty-illustration" aria-hidden="true">
                    <span className="empty-orbit empty-orbit--one" />
                    <span className="empty-orbit empty-orbit--two" />
                    <span className="empty-center">DR</span>
                  </span>
                  <p className="eyebrow">READY WHEN YOU ARE</p>
                  <h2>No active disruption</h2>
                  <p>Start a simulation above to see the operational impact and recovery recommendations in one place.</p>
                  <a className="text-link" href="#overview">Go to simulation console <span aria-hidden="true">↑</span></a>
                </section>
              )}

              <section className="schedule-panel" id="schedule">
                <div className="section-heading">
                  <div>
                    <p className="eyebrow">OPERATIONS DATA</p>
                    <h2>Service schedule</h2>
                    <p className="section-description">A snapshot of services and available capacity across the network.</p>
                  </div>
                  <span className="notification-count">{data?.sample_services?.length || 0} services</span>
                </div>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr><th>Service</th><th>Mode</th><th>Route</th><th>Booked / capacity</th><th>Status</th></tr>
                    </thead>
                    <tbody>
                      {(data?.sample_services || []).map((service) => (
                        <tr key={service.id}>
                          <td><strong>{service.id}</strong></td>
                          <td>{service.mode}</td>
                          <td>{service.origin} <span className="route-arrow">→</span> {service.destination}</td>
                          <td>{service.booked} <span className="table-muted">/ {service.capacity}</span></td>
                          <td><span className={`service-status service-status--${service.status?.toLowerCase()}`}>{readableStatus(service.status)}</span></td>
                        </tr>
                      ))}
                      {!data?.sample_services?.length && (
                        <tr><td className="table-empty" colSpan="5">No service data available.</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </section>
              <footer className="workspace-footer">
                <span>Disruption Response</span>
                <span>AI-assisted decisions · Controller approved</span>
              </footer>
            </>
          )}
        </main>
      </div>
    </div>
  );
}
