const STATUS_LABELS = {
  LIVE: "LIVE",
  STALE: "STALE",
  SIMULATED: "SIMULATED",
  UNAVAILABLE: "UNAVAILABLE",
};

const CATEGORY_LABELS = {
  flight_tracking: "Aircraft tracking",
  rail_schedule: "Rail schedule",
  rail_realtime: "Rail real-time updates",
  asset_telemetry: "Asset telemetry",
  service_schedule: "Recovery schedule",
  passenger_manifest: "Passenger manifest",
  crew_roster: "Crew roster",
};

function Status({ value }) {
  const status = STATUS_LABELS[value] ? value : "UNAVAILABLE";
  return <span className={`source-status source-status--${status.toLowerCase()}`}>{status}</span>;
}

function displayTime(value) {
  return value ? new Date(value).toLocaleString() : "—";
}

export default function IntegrationPanel({ mode, integrations, dataSources }) {
  const sources = integrations?.sources || [];
  const aircraft = integrations?.aircraft || [];
  const railServices = integrations?.rail_services || [];
  const alerts = integrations?.rail_alerts || [];

  return (
    <section className="integration-panel" aria-label="Operational data sources">
      <div className="section-heading section-heading--compact">
        <div>
          <p className="eyebrow">{mode === "LIVE" ? "PROVIDER FEEDS" : "DATA PROVENANCE"}</p>
          <h2>{mode === "LIVE" ? "Live source status" : "Data mode and source status"}</h2>
        </div>
        <span className="muted-caption">Live public data stays separate from demo planning records</span>
      </div>

      <div className="source-status-grid">
        {Object.entries(CATEGORY_LABELS).map(([category, label]) => (
          <article className="source-status-card" key={category}>
            <span>{label}</span>
            <Status value={dataSources?.[category] || "UNAVAILABLE"} />
          </article>
        ))}
      </div>

      {sources.length > 0 && (
        <div className="provider-list" aria-label="Configured provider details">
          {sources.map((source) => (
            <div className="provider-row" key={`${source.provider}-${source.category}`}>
              <strong>{source.provider}</strong>
              <span>{CATEGORY_LABELS[source.category] || source.category.replaceAll("_", " ")}</span>
              <Status value={source.status} />
              <time>{displayTime(source.last_success_at)}</time>
              {source.error && <small>{source.error}</small>}
            </div>
          ))}
        </div>
      )}

      {mode === "LIVE" && (
        <>
          <p className="integration-disclaimer">
            OpenSky positions are aircraft tracking only, not airline schedules, passenger flights, or delay status.
            The recovery schedule, bookings, crew, and asset definitions remain demo/internal data until operator systems are connected.
          </p>
          <div className="live-observations">
            <h3>Observed aircraft <span>{aircraft.length}</span></h3>
            {aircraft.length ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Callsign / ICAO24</th><th>Position</th><th>Altitude</th><th>Speed</th><th>Observed</th></tr></thead>
                  <tbody>
                    {aircraft.slice(0, 10).map((item) => (
                      <tr key={item.icao24}>
                        <td><strong>{item.callsign || item.icao24}</strong><small>{item.icao24} · ADS-B state</small></td>
                        <td>{item.latitude ?? "—"}, {item.longitude ?? "—"}</td>
                        <td>{item.barometric_altitude_m == null ? "—" : `${Math.round(item.barometric_altitude_m)} m`}</td>
                        <td>{item.velocity_mps == null ? "—" : `${Math.round(item.velocity_mps * 3.6)} km/h`}</td>
                        <td>{displayTime(item.observed_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="flow-empty">No aircraft tracking records are cached. Configure OpenSky and refresh live feeds.</p>}
          </div>
          <div className="live-observations">
            <h3>Operator rail feeds <span>{railServices.length} services · {alerts.length} alerts</span></h3>
            {railServices.length ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Trip / route</th><th>Operator route</th><th>From → to</th><th>Departure / delay</th><th>Status</th></tr></thead>
                  <tbody>
                    {railServices.slice(0, 20).map((item) => (
                      <tr key={`${item.operator}-${item.record_id}`}>
                        <td><strong>{item.trip_id || item.record_id}</strong><small>{item.operator}</small></td>
                        <td>{item.route_name || item.route_id || "—"}</td>
                        <td>{item.origin || "—"} → {item.destination || "—"}</td>
                        <td>{displayTime(item.estimated_departure || item.scheduled_departure)}
                          {item.delay_seconds != null && <small>{Math.round(item.delay_seconds / 60)} min delay</small>}
                        </td>
                        <td><span className="service-status">{(item.status || "SCHEDULED").replaceAll("_", " ")}</span></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="flow-empty">No configured GTFS operator feed data is available.</p>}
            {alerts.map((alert) => (
              <p className="integration-alert" key={`${alert.operator}-${alert.record_id}`}>
                <strong>{alert.operator}: {alert.header || "Service alert"}</strong>
                {alert.description && <span>{alert.description}</span>}
              </p>
            ))}
          </div>
        </>
      )}
    </section>
  );
}
