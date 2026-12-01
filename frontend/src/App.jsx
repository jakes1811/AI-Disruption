import { useEffect, useState } from "react";
import AssetHealth from "./components/AssetHealth";
import IncidentFlow from "./components/IncidentFlow";
import IntegrationPanel from "./components/IntegrationPanel";
import {
  approvePlan,
  checkLiveWeather,
  markTravelerHelped,
  fetchDashboard,
  savePlanEdit,
  sendAssetReading,
  undoPlanEdits,
  rejectPlans,
  replanIncident,
  resetDataset,
  refreshLiveData,
  setOperatingMode,
  triggerDisruption,
} from "./services/api";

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
  const [scenarioProgress, setScenarioProgress] = useState(null);
  const [loading, setLoading] = useState(true);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState("");

  async function refresh({ quiet = false } = {}) {
    try {
      // A background check must not clear a message the controller has not read yet.
      if (!quiet) setError("");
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
      return true;
    } catch (err) {
      setError(formatApiError(err, "Action failed"));
      // The message is at the top of the page, and the button may be far below it.
      window.scrollTo({ top: 0 });
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function changeMode(mode) {
    await runAction(async () => {
      await setOperatingMode(mode);
      if (mode === "LIVE") await refreshLiveData();
    });
  }

  function refreshProviders() {
    runAction(refreshLiveData);
  }

  function recordScenarioProgress(event) {
    if (event.stage === "workflow") return;
    setScenarioProgress((current) => {
      const progress = current || [];
      const index = progress.findIndex((step) => step.stage === event.stage);
      if (index === -1) return [...progress, event];
      return progress.map((step, stepIndex) =>
        stepIndex === index ? event : step
      );
    });
  }

  async function runScenario() {
    setScenarioProgress([]);
    await runAction(() =>
      triggerDisruption(selectedScenario, recordScenarioProgress)
    );
    setScenarioProgress(null);
  }

  async function sendReadings(asset, values) {
    let opened = null;
    const ok = await runAction(async () => {
      for (const value of values) {
        const result = await sendAssetReading(asset.asset_id, value);
        opened = result.incident || opened;
        // Show the readings drift one by one, as a live feed would.
        if (values.length > 1) {
          await refresh({ quiet: true });
          await new Promise((resolve) => setTimeout(resolve, 900));
        }
      }
    });
    if (ok && opened) {
      document.getElementById("incident-workflow")?.scrollIntoView();
    }
  }

  function handleReset() {
    if (window.confirm("Reset the demo workspace and restore the seeded data?")) {
      runAction(resetDataset);
    }
  }

  const scenario = data?.scenarios?.find((item) => item.id === selectedScenario);
  const mode = data?.mode || "SIMULATED";
  const incident = data?.incident;
  const impact = incident?.impact_json;
  const workOrder = incident?.work_order_json;
  const aiPending = incident?.ai_explanation_json?.status === "pending";

  // The AI summary and traveler replies arrive in the background, so check for them.
  const watching = aiPending || incident?.status === "APPROVED";
  useEffect(() => {
    if (!watching) return undefined;
    const timer = setInterval(() => refresh({ quiet: true }), aiPending ? 3000 : 10000);
    return () => clearInterval(timer);
  }, [watching, aiPending]);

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
          <a className="side-nav-link" href="#asset-health">
            <span className="nav-indicator" />
            Asset health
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
          <div className="mode-selector" role="group" aria-label="Operating mode">
            <span>Mode</span>
            {["SIMULATED", "LIVE"].map((item) => (
              <button
                key={item}
                type="button"
                className={mode === item ? "mode-selector-active" : ""}
                aria-pressed={mode === item}
                disabled={busy || loading || mode === item}
                onClick={() => changeMode(item)}
              >
                {item === "SIMULATED" ? "Simulated" : "Live"}
              </button>
            ))}
          </div>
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

          {data && (
            <IntegrationPanel
              mode={mode}
              integrations={data.integrations}
              dataSources={data.data_sources}
            />
          )}

          <section className="scenario-panel" aria-labelledby="scenario-title">
            <div className="scenario-copy">
              <span className="scenario-icon" aria-hidden="true">＋</span>
              <div>
                <p className="eyebrow">{mode === "LIVE" ? "LIVE OPERATIONS" : "SIMULATION CONSOLE"}</p>
                <h2 id="scenario-title">{mode === "LIVE" ? "Assess configured live data" : "Start a disruption scenario"}</h2>
                <p>{mode === "LIVE"
                  ? "Provider observations refresh independently. Demo schedules, bookings, and crew remain clearly marked as simulated."
                  : scenario?.description || "Choose a prepared event. The agents will assess impact and prepare recovery options."}</p>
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
                disabled={busy || loading || !selectedScenario || mode !== "SIMULATED"}
                onClick={runScenario}
              >
                {busy ? <><span className="button-spinner" /> Processing</> : mode === "LIVE" ? "Switch to Simulated to run a demo" : "Run scenario"}
                {!busy && <span aria-hidden="true">→</span>}
              </button>
              {mode === "LIVE" && (
                <button
                  className="button button--quiet weather-action"
                  type="button"
                  disabled={busy}
                  onClick={refreshProviders}
                >
                  Refresh live feeds
                </button>
              )}
              <button
                className="button button--quiet weather-action"
                type="button"
                disabled={busy}
                onClick={() => runAction(checkLiveWeather)}
              >
                Check current weather
              </button>
            </div>
            {busy && scenarioProgress !== null && (
              <div className="scenario-progress" role="status" aria-live="polite">
                <div className="scenario-progress-heading">
                  <span className="button-spinner" />
                  <strong>
                    {scenarioProgress.length > 0
                      ? [...scenarioProgress]
                        .reverse()
                        .find((step) => step.status === "started")?.message
                        || "Workflow complete; refreshing incident details…"
                      : "Starting the scenario workflow…"}
                  </strong>
                </div>
                {scenarioProgress.length > 0 && (
                  <ol className="scenario-progress-list">
                    {scenarioProgress.map((step) => (
                      <li
                        className={`scenario-progress-item scenario-progress-item--${step.status}`}
                        key={step.stage}
                      >
                        <span className="scenario-progress-marker">
                          {step.status === "completed" ? "✓" : <span className="button-spinner" />}
                        </span>
                        <span>{step.message}</span>
                        <small>{step.status === "completed" ? "Complete" : "In progress"}</small>
                      </li>
                    ))}
                  </ol>
                )}
              </div>
            )}
          </section>

          {loading && !data ? (
            <section className="loading-state" aria-live="polite">
              <span className="button-spinner" />
              <p>Connecting to operations data…</p>
            </section>
          ) : (
            <>
              {incident && impact?.direct_services && workOrder ? (
                <IncidentFlow
                  incident={incident}
                  busy={busy}
                  onApprove={(option) => runAction(() => approvePlan(incident.id, option))}
                  onEdit={(option, edit) => runAction(() => savePlanEdit(incident.id, option, edit))}
                  onUndoEdits={(option) => runAction(() => undoPlanEdits(incident.id, option))}
                  onReject={(reason) => runAction(() => rejectPlans(incident.id, reason))}
                  onReplan={(minutes) => runAction(() => replanIncident(incident.id, minutes))}
                  onHelped={(pnr) => runAction(() => markTravelerHelped(incident.id, pnr))}
                />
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

              {(data?.assets || []).length > 0 && (
                <AssetHealth
                  assets={data.assets}
                  mode={mode}
                  busy={busy}
                  onFail={sendReadings}
                  onReading={(asset, value) => sendReadings(asset, [value])}
                />
              )}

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
                          <div className="asset-statuses">
                            <span className={`source-status source-status--${(weather.data_status || "UNAVAILABLE").toLowerCase()}`}>
                              {weather.data_status || "UNAVAILABLE"}
                            </span>
                            <span className={`severity severity--${weather.severity?.toLowerCase() || "unknown"}`}>
                              {weather.severity || "Unknown"}
                            </span>
                          </div>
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
                          <td>
                            <span className={`service-status service-status--${service.status?.toLowerCase()}`}>{readableStatus(service.status)}</span>
                            <span className="source-status source-status--simulated">SIMULATED</span>
                          </td>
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
