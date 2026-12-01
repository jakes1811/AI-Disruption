import { useEffect, useState } from "react";
import AssetHealth from "./components/AssetHealth";
import IncidentFlow from "./components/IncidentFlow";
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
  triggerDisruption,
} from "./services/api";

function readableStatus(value) {
  return (value || "in progress").replaceAll("_", " ").toLowerCase();
}

function formatApiError(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => item?.msg || (typeof item === "string" ? item : JSON.stringify(item))).filter(Boolean).join("; ");
  }
  if (detail && typeof detail === "object") return JSON.stringify(detail);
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
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [activeView, setActiveView] = useState("overview");

  async function refresh({ quiet = false } = {}) {
    try {
      if (!quiet) setError("");
      const response = await fetchDashboard();
      setData(response);
      setConnected(true);
      if (!selectedScenario && response.scenarios?.length) setSelectedScenario(response.scenarios[0].id);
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
      window.scrollTo({ top: 0 });
      return false;
    } finally {
      setBusy(false);
    }
  }

  function recordScenarioProgress(event) {
    if (event.stage === "workflow") return;
    setScenarioProgress((current) => {
      const progress = current || [];
      const index = progress.findIndex((step) => step.stage === event.stage);
      if (index === -1) return [...progress, event];
      return progress.map((step, stepIndex) => stepIndex === index ? event : step);
    });
  }

  async function runScenario() {
    setScenarioProgress([]);
    const ok = await runAction(() => triggerDisruption(selectedScenario, recordScenarioProgress));
    setScenarioProgress(null);
    if (ok) setActiveView("incident");
  }

  async function sendReadings(asset, values) {
    let opened = null;
    const ok = await runAction(async () => {
      for (const value of values) {
        const result = await sendAssetReading(asset.asset_id, value);
        opened = result.incident || opened;
        if (values.length > 1) {
          await refresh({ quiet: true });
          await new Promise((resolve) => setTimeout(resolve, 900));
        }
      }
    });
    if (ok && opened) setActiveView("incident");
  }

  function handleReset() {
    if (window.confirm("Reset the demo workspace and restore the seeded data?")) runAction(resetDataset);
  }

  const scenario = data?.scenarios?.find((item) => item.id === selectedScenario);
  const incident = data?.incident;
  const impact = incident?.impact_json;
  const workOrder = incident?.work_order_json;
  const aiPending = incident?.ai_explanation_json?.status === "pending";
  const watching = aiPending || incident?.status === "APPROVED";

  useEffect(() => {
    if (!watching) return undefined;
    const timer = setInterval(() => refresh({ quiet: true }), aiPending ? 3000 : 10000);
    return () => clearInterval(timer);
  }, [watching, aiPending]);

  const viewTitles = {
    overview: ["Operations overview", "NETWORK OPERATIONS"],
    incident: ["Incident response", "ACTIVE DISRUPTION"],
    assets: ["Asset health", "EQUIPMENT MONITORING"],
    schedule: ["Service schedule", "OPERATIONS DATA"],
  };
  const navItems = [
    { id: "overview", label: "Overview", icon: "▦" },
    { id: "incident", label: "Incident response", icon: "⚡" },
    { id: "assets", label: "Asset health", icon: "◫" },
    { id: "schedule", label: "Service schedule", icon: "≡" },
  ];

  return (
    <div className={`app-shell ${sidebarCollapsed ? "app-shell--collapsed" : ""}`}>
      <aside className="sidebar" aria-label="Primary navigation">
        <button className="brand" type="button" onClick={() => setActiveView("overview")} aria-label="JARVIS overview">
          <span className="brand-mark">JV</span>
          <span className="brand-copy"><strong>JARVIS</strong><small>Operations Console</small></span>
        </button>

        <nav className="side-nav" aria-label="Workspace navigation">
          {navItems.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`side-nav-link ${activeView === item.id ? "side-nav-link--active" : ""}`}
              onClick={() => setActiveView(item.id)}
              title={sidebarCollapsed ? item.label : undefined}
              aria-label={item.label}
              aria-current={activeView === item.id ? "page" : undefined}
            >
              <span className="nav-icon" aria-hidden="true">{item.icon}</span>
              <span className="nav-label">{item.label}</span>
            </button>
          ))}
        </nav>

        <div className="sidebar-bottom">
          <div className="human-note" title="Human in control">
            <span className="human-note-icon">H</span>
            <div><strong>Human in control</strong><p>Approval required</p></div>
          </div>
          <button className="sidebar-reset" type="button" disabled={busy} onClick={handleReset} title="Reset demo workspace">
            <span aria-hidden="true">↻</span><span className="sidebar-reset-label">Reset workspace</span>
          </button>
        </div>
        <button
          className="sidebar-toggle"
          type="button"
          onClick={() => setSidebarCollapsed((current) => !current)}
          aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
        >
          {sidebarCollapsed ? "›" : "‹"}
        </button>
      </aside>

      <div className="main-column">
        <header className="topbar">
          <div className="breadcrumb"><span>JARVIS</span><b>/</b>{viewTitles[activeView][0]}</div>
          <div className={`system-status ${connected ? "" : "system-status--offline"}`}>
            <i />{loading ? "Connecting…" : connected ? "Backend connected" : "Backend unavailable"}
          </div>
        </header>

        <main className="workspace" id="overview">
          <section className="page-heading">
            <div><p className="eyebrow">{viewTitles[activeView][1]}</p><h1>{viewTitles[activeView][0]}</h1></div>
            {activeView === "overview" && (
              <div className="scenario-controls scenario-controls--header">
                <label>
                  <span>Demo scenario</span>
                  <select value={selectedScenario} onChange={(event) => setSelectedScenario(event.target.value)} disabled={busy || loading}>
                    {(data?.scenarios || []).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                  </select>
                </label>
                <button className="button button--primary" type="button" disabled={busy || loading || !selectedScenario} onClick={runScenario}>
                  {busy ? <><span className="button-spinner" /> Processing</> : "Run scenario"} {!busy && <span aria-hidden="true">→</span>}
                </button>
              </div>
            )}
          </section>

          {error && (
            <div className="alert" role="alert">
              <span className="alert-mark">!</span><div><strong>Something needs attention</strong><p>{error}</p></div>
            </div>
          )}

          {loading && !data ? (
            <section className="loading-state" aria-live="polite"><span className="button-spinner" /><p>Connecting to operations data…</p></section>
          ) : (
            <div className="view-shell">
              {activeView === "overview" && (
                <div className="overview-layout">
                  <section className="scenario-panel scenario-panel--compact" aria-labelledby="scenario-title">
                    <div className="scenario-copy">
                      <span className="scenario-icon" aria-hidden="true">＋</span>
                      <div>
                        <p className="eyebrow">SIMULATION CONSOLE</p>
                        <h2 id="scenario-title">{scenario?.name || "Start a disruption scenario"}</h2>
                        <p>{scenario?.description || "Choose a prepared event. The agents will assess impact and prepare recovery options."}</p>
                      </div>
                    </div>
                    <button className="button button--quiet weather-action" type="button" disabled={busy} onClick={() => runAction(checkLiveWeather)}>
                      Check live weather
                    </button>
                    {busy && scenarioProgress !== null && (
                      <div className="scenario-progress" role="status" aria-live="polite">
                        <div className="scenario-progress-heading"><span className="button-spinner" /><strong>
                          {scenarioProgress.length > 0
                            ? [...scenarioProgress].reverse().find((step) => step.status === "started")?.message || "Workflow complete"
                            : "Starting the scenario workflow…"}
                        </strong></div>
                      </div>
                    )}
                  </section>

                  <section className="metric-grid">
                    <div className="metric-card"><span>Active incidents</span><strong>{incident ? 1 : 0}</strong></div>
                    <div className="metric-card metric-card--warning"><span>Travelers affected</span><strong>{impact?.total_passengers ?? 0}</strong></div>
                    <div className="metric-card metric-card--danger"><span>Services affected</span><strong>{impact?.direct_services?.length ?? 0}</strong></div>
                    <div className="metric-card"><span>Assets monitored</span><strong>{data?.assets?.length ?? 0}</strong></div>
                  </section>

                  <section className="overview-grid">
                    <article className="panel overview-incident">
                      <div className="section-heading section-heading--compact">
                        <div><p className="eyebrow">CURRENT STATUS</p><h2>{incident ? `${incident.hub} incident` : "No active disruption"}</h2></div>
                        {incident && <span className="status-chip">{readableStatus(incident.status)}</span>}
                      </div>
                      {incident ? (
                        <>
                          <p className="overview-copy">{incident.summary || workOrder?.title || "Operational impact assessment is available."}</p>
                          <div className="overview-actions">
                            <button className="button button--primary" type="button" onClick={() => setActiveView("incident")}>Open incident workflow →</button>
                            <span>{impact?.outage_mins ?? 0} min outage</span>
                          </div>
                        </>
                      ) : <p className="overview-copy">Run a disruption scenario to open the six-step incident workflow.</p>}
                    </article>
                    <article className="panel overview-weather">
                      <div className="section-heading section-heading--compact"><div><p className="eyebrow">NETWORK CONDITIONS</p><h2>Hub weather</h2></div></div>
                      <div className="compact-weather">
                        {(data?.weather || []).slice(0, 4).map((weather) => (
                          <div key={weather.hub}><strong>{weather.hub}</strong><span>{weather.wind_gusts_kmh ?? "—"} km/h</span><small>{weather.severity || "Unknown"}</small></div>
                        ))}
                        {!data?.weather?.length && <p className="flow-empty">No weather readings available.</p>}
                      </div>
                    </article>
                  </section>
                </div>
              )}

              {activeView === "incident" && (
                incident && impact?.direct_services && workOrder ? (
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
                  <section className="empty-state">
                    <span className="empty-illustration" aria-hidden="true"><span className="empty-center">JV</span></span>
                    <p className="eyebrow">READY WHEN YOU ARE</p><h2>No active disruption</h2>
                    <p>Run a scenario from the overview to begin incident response.</p>
                    <button className="button button--primary" type="button" onClick={() => setActiveView("overview")}>Go to overview</button>
                  </section>
                )
              )}

              {activeView === "assets" && (
                (data?.assets || []).length > 0
                  ? <AssetHealth assets={data.assets} busy={busy} onFail={sendReadings} onReading={(asset, value) => sendReadings(asset, [value])} />
                  : <section className="empty-state"><h2>No asset data available</h2></section>
              )}

              {activeView === "schedule" && (
                <section className="schedule-panel view-panel">
                  <div className="section-heading">
                    <div><p className="eyebrow">OPERATIONS DATA</p><h2>Service schedule</h2></div>
                    <span className="notification-count">{data?.sample_services?.length || 0} services</span>
                  </div>
                  <div className="table-wrap table-wrap--tall">
                    <table>
                      <thead><tr><th>Service</th><th>Mode</th><th>Route</th><th>Booked / capacity</th><th>Status</th></tr></thead>
                      <tbody>
                        {(data?.sample_services || []).map((service) => (
                          <tr key={service.id}>
                            <td><strong>{service.id}</strong></td><td>{service.mode}</td>
                            <td>{service.origin} <span className="route-arrow">→</span> {service.destination}</td>
                            <td>{service.booked} <span className="table-muted">/ {service.capacity}</span></td>
                            <td><span className={`service-status service-status--${service.status?.toLowerCase()}`}>{readableStatus(service.status)}</span></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
