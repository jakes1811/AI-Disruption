import { useState } from "react";

const LABELS = { NORMAL: "Normal", WARNING: "Warning", CRITICAL: "Critical" };

function reading(asset, value) {
  return `${Number(value.toFixed(1))} ${asset.unit}`;
}

// Readings that drift from normal, through the warning limit, past the critical limit.
function failureReadings({ normal_value: normal, warning_limit: warning, critical_limit: critical }) {
  const past = critical + (critical - normal) * 0.1;
  return [(normal + warning) / 2, (warning + critical) / 2, past].map((value) => Math.round(value * 10) / 10);
}

function Trend({ asset }) {
  const values = asset.readings.map((item) => item.value);
  const all = [...values, asset.normal_value, asset.critical_limit];
  const low = Math.min(...all);
  const span = Math.max(...all) - low || 1;
  const y = (value) => 34 - ((value - low) / span) * 30;
  const x = (index) => (values.length > 1 ? (index / (values.length - 1)) * 190 + 5 : 100);
  const points = values.map((value, index) => `${x(index)},${y(value)}`).join(" ");
  const last = values.length - 1;
  return (
    <svg
      className="asset-trend" viewBox="0 0 200 38" role="img"
      aria-label={`Recent readings: ${values.join(", ")} ${asset.unit}. Critical limit ${asset.critical_limit}.`}
    >
      <line x1="0" x2="200" y1={y(asset.critical_limit)} y2={y(asset.critical_limit)} />
      <polyline points={points} />
      <circle cx={x(last)} cy={y(values[last])} r="3" />
    </svg>
  );
}

function AssetCard({ asset, busy, mode, onFail, onReading }) {
  const [value, setValue] = useState("");
  const latest = asset.readings[asset.readings.length - 1];
  const severity = latest?.severity || "NORMAL";
  const dataStatus = latest?.data_status || "SIMULATED";
  return (
    <article className={`asset-card asset-card--${severity.toLowerCase()}`}>
      <div className="weather-card-top">
        <strong>{asset.hub} · {asset.asset_id}</strong>
        <div className="asset-statuses">
          <span className={`source-status source-status--${dataStatus.toLowerCase()}`}>{dataStatus}</span>
          <span className={`severity severity--${severity === "WARNING" ? "medium" : severity.toLowerCase()}`}>{LABELS[severity]}</span>
        </div>
      </div>
      <h3>{asset.name}</h3>
      <div className="weather-reading">
        <strong>{latest ? reading(asset, latest.value) : "—"}</strong>
        <span>{asset.metric.toLowerCase()}</span>
      </div>
      {asset.readings.length > 0 && <Trend asset={asset} />}
      <p>
        Critical at {asset.critical_limit} {asset.unit} or {asset.fails_when === "ABOVE" ? "more" : "less"}
        {latest?.incident_id && ` · incident #${latest.incident_id}`}
      </p>
      {latest && <p className="asset-reading-source">{latest.source || "Seeded demo"} · {new Date(latest.provider_timestamp || latest.recorded_at).toLocaleString()}</p>}
      <div className="asset-actions">
        {mode === "LIVE" ? (
          <span className="muted-caption">Live-mode changes require a configured sensor provider</span>
        ) : severity === "CRITICAL" ? (
          <button className="button button--outline" type="button" disabled={busy} onClick={() => onReading(asset, asset.normal_value)}>
            Return to normal
          </button>
        ) : (
          <button className="button button--outline" type="button" disabled={busy} onClick={() => onFail(asset, failureReadings(asset))}>
            Simulate failure
          </button>
        )}
      </div>
      <form
        className="asset-form"
        onSubmit={(event) => { event.preventDefault(); onReading(asset, Number(value)); setValue(""); }}
      >
        <input
          type="number" step="any" required placeholder={`Reading in ${asset.unit}`} aria-label={`New reading for ${asset.name}`}
          value={value} onChange={(event) => setValue(event.target.value)} disabled={busy || mode === "LIVE"}
        />
        <button className="button button--quiet" type="submit" disabled={busy || mode === "LIVE" || value === ""}>Send</button>
      </form>
    </article>
  );
}

export default function AssetHealth({ assets, busy, mode, onFail, onReading }) {
  return (
    <section className="conditions-section" id="asset-health" aria-label="Asset health">
      <div className="section-heading section-heading--compact">
        <div>
          <p className="eyebrow">ASSET-HEALTH FEED</p>
          <h2>Equipment readings</h2>
        </div>
        <span className="muted-caption">{mode === "LIVE" ? "Live readings are accepted only from configured providers" : "A critical reading opens an incident automatically"}</span>
      </div>
      <div className="asset-grid">
        {assets.map((asset) => (
          <AssetCard key={asset.asset_id} asset={asset} busy={busy} mode={mode} onFail={onFail} onReading={onReading} />
        ))}
      </div>
    </section>
  );
}
