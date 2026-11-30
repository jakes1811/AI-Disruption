import { useEffect, useMemo, useState } from "react";
import { fetchPlanChoices, previewPlanEdit } from "../services/api";

const PAGE_SIZE = 12;

function time(iso) {
  return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function errorText(err, fallback) {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

function isPriority(traveler) {
  return traveler.tier === "VIP" || traveler.special_need !== "NONE";
}

function priorityLabel(traveler) {
  if (traveler.special_need === "WHEELCHAIR") return "Wheelchair assistance";
  return traveler.tier === "VIP" ? "VIP" : "—";
}

export default function PlanEditor({ incidentId, plan, busy, onSave, onCancel }) {
  const original = plan.mutations;
  const [choices, setChoices] = useState(null);
  const [loadError, setLoadError] = useState("");
  const [moves, setMoves] = useState(
    () => Object.fromEntries(original.rebook_pax.map((move) => [move.pnr, move.to_service])));
  const [onward, setOnward] = useState(
    () => Object.fromEntries((original.onward_pax || []).map((move) => [move.pnr, move.to_service])));
  const [crew, setCrew] = useState(
    () => Object.fromEntries(original.crew_swaps.map((swap) => [swap.service_id, swap.new_crew_id])));
  const [cancels, setCancels] = useState(() => new Set(original.cancel_services));
  const [service, setService] = useState("");
  const [search, setSearch] = useState("");
  const [limit, setLimit] = useState(PAGE_SIZE);
  const [preview, setPreview] = useState(null);
  const [previewError, setPreviewError] = useState("");
  const [checking, setChecking] = useState(true);

  useEffect(() => {
    fetchPlanChoices(incidentId, plan.option)
      .then((data) => {
        setChoices(data);
        setService(data.services[0]?.id || "");
      })
      .catch((err) => setLoadError(errorText(err, "The available changes could not be loaded.")));
  }, [incidentId, plan.option]);

  const onboard = useMemo(() => {
    const groups = {};
    (choices?.travelers || []).forEach((traveler) => {
      (groups[traveler.service_id] ||= []).push(traveler);
    });
    return groups;
  }, [choices]);

  // A cancelled service must be empty, and cannot also use a standby crew.
  const onwardById = Object.fromEntries((choices?.onward || []).map((item) => [item.id, item]));
  const leaves = (pnr) => Boolean(moves[pnr]) || onwardById[onward[pnr]]?.kind === "direct";
  const staying = (id) => (onboard[id] || []).filter((traveler) => !leaves(traveler.pnr)).length;
  const cancelReason = (item) => item.cancel_blocker
    || (Object.values(onward).includes(item.id) ? "other travelers are being moved onto it" : "")
    || (staying(item.id) ? `${staying(item.id)} travelers are still on it` : "");
  const edit = useMemo(() => {
    const cancelled = (choices?.services || [])
      .filter((item) => cancels.has(item.id) && !cancelReason(item)).map((item) => item.id);
    return {
      moves,
      onward,
      crew: Object.fromEntries(
        Object.entries(crew).filter(([id, member]) => member && !cancelled.includes(id))),
      cancel_services: cancelled,
    };
  }, [choices, moves, onward, crew, cancels]);

  // Recalculate after a short pause; ignore replies to older edits.
  useEffect(() => {
    if (!choices) return undefined;
    let current = true;
    setChecking(true);
    const timer = setTimeout(() => {
      previewPlanEdit(incidentId, plan.option, edit)
        .then((result) => { if (current) { setPreview(result); setPreviewError(""); } })
        .catch((err) => { if (current) setPreviewError(errorText(err, "The edit could not be checked.")); })
        .finally(() => { if (current) setChecking(false); });
    }, 300);
    return () => { current = false; clearTimeout(timer); };
  }, [choices, edit]);

  if (loadError) {
    return (
      <div className="plan-editor">
        <p className="flow-error" role="alert">{loadError}</p>
        <button className="button button--outline" type="button" onClick={onCancel}>Close editor</button>
      </div>
    );
  }
  if (!choices) return <p className="flow-empty">Loading the available changes…</p>;

  const alternates = Object.fromEntries(choices.alternates.map((item) => [item.id, item]));
  const used = {};
  [...Object.values(moves), ...Object.values(onward)].forEach((id) => { used[id] = (used[id] || 0) + 1; });
  const seatsLeft = (id) => ((alternates[id] || onwardById[id])?.free_seats ?? 0) - (used[id] || 0);
  const optionLabel = (id, traveler) => {
    const next = traveler.onward.includes(id) && onwardById[id];
    if (next) {
      return next.kind === "direct"
        ? `${id} direct to ${next.destination}, leaves ${time(next.departure)}, arrives ${time(next.arrival)}`
        : `${traveler.service_id}, then ${id} to ${next.destination}, arrives ${time(next.arrival)}`;
    }
    const item = alternates[id];
    if (!item) return `${id} (no longer available)`;
    return `${id} ${item.mode.toLowerCase()}, leaves ${time(item.departure)}, arrives ${time(item.arrival)}`;
  };

  const query = search.trim().toLowerCase();
  const listed = (onboard[service] || [])
    .filter((traveler) => !query
      || traveler.passenger_name.toLowerCase().includes(query)
      || traveler.pnr.toLowerCase().includes(query))
    .sort((a, b) => b.misses_connection - a.misses_connection || isPriority(b) - isPriority(a)
      || (b.options.length > 0) - (a.options.length > 0)
      || a.pnr.localeCompare(b.pnr));

  // A traveler is either moved or rebooked onward, never both.
  function setMove(traveler, target) {
    const isOnward = traveler.onward.includes(target);
    const assign = (current, value) => {
      const next = { ...current };
      if (value) next[traveler.pnr] = value;
      else delete next[traveler.pnr];
      return next;
    };
    setMoves(assign(moves, isOnward ? "" : target));
    setOnward(assign(onward, isOnward ? target : ""));
  }

  // Fill free seats in the order shown; travelers already moved keep their choice.
  function moveGroup(onlyPriority) {
    const next = { ...moves };
    const nextOnward = { ...onward };
    const left = Object.fromEntries(
      [...choices.alternates, ...choices.onward].map((item) => [item.id, seatsLeft(item.id)]));
    [...(onboard[service] || [])]
      .sort((a, b) => isPriority(b) - isPriority(a) || a.pnr.localeCompare(b.pnr))
      .filter((traveler) => !next[traveler.pnr] && !nextOnward[traveler.pnr] && (!onlyPriority || isPriority(traveler)))
      .forEach((traveler) => {
        const target = traveler.options.find((id) => left[id] > 0);
        if (target) {
          next[traveler.pnr] = target;
          left[target] -= 1;
          return;
        }
        const later = traveler.onward.find((id) => left[id] > 0);
        if (later) {
          nextOnward[traveler.pnr] = later;
          left[later] -= 1;
        }
      });
    setMoves(next);
    setOnward(nextOnward);
  }

  function keepGroup() {
    const next = { ...moves };
    const nextOnward = { ...onward };
    (onboard[service] || []).forEach((traveler) => {
      delete next[traveler.pnr];
      delete nextOnward[traveler.pnr];
    });
    setMoves(next);
    setOnward(nextOnward);
  }

  function toggleCancel(id) {
    const next = new Set(cancels);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setCancels(next);
  }

  const sameCrew = JSON.stringify(Object.entries(edit.crew).sort())
    === JSON.stringify(original.crew_swaps.map((swap) => [swap.service_id, swap.new_crew_id]).sort());
  const firstOnward = original.onward_pax || [];
  const unchanged = sameCrew
    && firstOnward.length === Object.keys(onward).length
    && firstOnward.every((move) => onward[move.pnr] === move.to_service)
    && original.rebook_pax.length === Object.keys(moves).length
    && original.rebook_pax.every((move) => moves[move.pnr] === move.to_service)
    && original.cancel_services.length === edit.cancel_services.length
    && original.cancel_services.every((id) => edit.cancel_services.includes(id));
  const metrics = [
    ["Travelers moved", (item) => item.metrics.pax_rerouted],
    ["Average delay", (item) => `${item.metrics.avg_delay_mins} min`],
    ["Connections rebooked", (item) => item.metrics.connections_rebooked ?? 0],
    ["Missed connections left", (item) => item.metrics.missed_connections],
    ["Crew over duty limit", (item) => item.metrics.crew_violations],
    ["Services cancelled", (item) => item.mutations.cancel_services.length],
    ["Estimated cost", (item) => `$${item.metrics.estimated_cost_usd.toLocaleString()}`],
    ["Confidence", (item) => `${item.confidence_pct}%`],
  ];

  return (
    <div className="plan-editor">
      <p className="plan-note">
        <strong>Editing Plan {plan.option}.</strong> Saving stores your version for review. Nothing is applied until you approve it.
        Delay lengths come from the repair estimate; use “Report a change” to change them.
      </p>

      <h3>1. Travelers</h3>
      <div className="flow-tabs">
        {choices.services.map((item) => {
          const total = (onboard[item.id] || []).length;
          return (
            <button
              key={item.id} type="button"
              className={service === item.id ? "flow-tab flow-tab--current" : "flow-tab"}
              onClick={() => { setService(item.id); setLimit(PAGE_SIZE); }}
            >{item.id} to {item.destination} · {total - staying(item.id)} of {total} moved</button>
          );
        })}
      </div>
      <div className="editor-tools">
        <input
          type="search" placeholder="Find a name or booking" aria-label="Find a traveler"
          value={search} onChange={(event) => setSearch(event.target.value)}
        />
        <button className="button button--outline" type="button" onClick={() => moveGroup(false)}>Move everyone possible</button>
        <button className="button button--outline" type="button" onClick={() => moveGroup(true)}>Move priority only</button>
        <button className="button button--outline" type="button" onClick={keepGroup}>Keep all on {service}</button>
      </div>
      <p className="flow-empty">
        Seats left: {choices.alternates.length + choices.onward.length
          ? [...choices.alternates, ...choices.onward].map((item) => `${item.id} ${seatsLeft(item.id)}`).join(" · ")
          : "no other service can take these travelers"}
      </p>
      <div className="table-wrap">
        <table>
          <thead><tr><th>Traveler</th><th>Booking</th><th>Priority</th><th>Travels on</th></tr></thead>
          <tbody>
            {listed.slice(0, limit).map((traveler) => {
              const value = moves[traveler.pnr] || onward[traveler.pnr] || "";
              const possible = [...traveler.options, ...traveler.onward];
              const ids = value && !possible.includes(value) ? [value, ...possible] : possible;
              return (
                <tr key={traveler.pnr}>
                  <td><strong>{traveler.passenger_name}</strong></td>
                  <td>{traveler.pnr}</td>
                  <td>{priorityLabel(traveler)}</td>
                  <td>
                    {ids.length ? (
                      <select
                        className="editor-select" aria-label={`Service for ${traveler.passenger_name}`}
                        value={value} onChange={(event) => setMove(traveler, event.target.value)}
                      >
                        <option value="">{traveler.service_id} (stay, delayed{traveler.misses_connection ? `, misses ${traveler.connection_id}` : ""})</option>
                        {ids.map((id) => (
                          <option key={id} value={id} disabled={id !== value && seatsLeft(id) < 1}>
                            {optionLabel(id, traveler)}{id !== value && seatsLeft(id) < 1 ? " (full)" : ""}
                          </option>
                        ))}
                      </select>
                    ) : `${traveler.service_id} (no other service possible)`}
                  </td>
                </tr>
              );
            })}
            {!listed.length && <tr><td className="table-empty" colSpan="4">No traveler matches.</td></tr>}
          </tbody>
        </table>
      </div>
      {listed.length > limit && (
        <button className="button button--quiet flow-more" type="button" onClick={() => setLimit(listed.length)}>
          Show all {listed.length} travelers
        </button>
      )}

      <h3>2. Crew</h3>
      {!choices.crew.length && <p className="flow-empty">No service needs a replacement crew.</p>}
      {choices.crew.map((item) => {
        const cancelled = edit.cancel_services.includes(item.service_id);
        return (
          <label className="editor-row" key={item.service_id}>
            <span><strong>{item.service_id}</strong> · {item.current_crew} would exceed duty limits</span>
            <select
              className="editor-select" disabled={cancelled} value={cancelled ? "" : crew[item.service_id] || ""}
              onChange={(event) => setCrew({ ...crew, [item.service_id]: event.target.value })}
            >
              <option value="">{cancelled ? "Not needed (cancelled)" : "No replacement assigned"}</option>
              {item.candidates.map((member) => (
                <option key={member.crew_id} value={member.crew_id}>
                  {member.name}, {member.duty_remaining_mins} min left
                </option>
              ))}
            </select>
          </label>
        );
      })}

      <h3>3. Cancellations</h3>
      {choices.services.map((item) => {
        const blocked = cancelReason(item);
        return (
          <label className="editor-row" key={item.id}>
            <span>
              <input
                type="checkbox" disabled={Boolean(blocked)} checked={!blocked && cancels.has(item.id)}
                onChange={() => toggleCancel(item.id)}
              /> Cancel <strong>{item.id}</strong>
            </span>
            <small>{blocked ? `Not possible: ${blocked}` : "Possible: everyone on board has been moved"}</small>
          </label>
        );
      })}

      <h3>Result of your changes</h3>
      <div className="table-wrap" aria-live="polite">
        <table className="flow-compare editor-result">
          <thead><tr><th /><th>Before</th><th>With your changes</th></tr></thead>
          <tbody>
            {metrics.map(([label, read]) => {
              const before = read(plan);
              const after = preview && !previewError ? read(preview) : "—";
              return (
                <tr key={label} className={preview && before !== after ? "editor-changed" : ""}>
                  <td>{label}</td><td>{before}</td><td><strong>{after}</strong></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {previewError && <p className="flow-error" role="alert">{previewError}</p>}
      {!previewError && preview?.warnings?.length > 0 && (
        <ul className="plan-warnings">{preview.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>
      )}

      <div className="flow-decision">
        <button
          className="button button--primary" type="button"
          disabled={busy || checking || unchanged || Boolean(previewError)}
          onClick={() => onSave(edit)}
        >{checking ? "Checking…" : unchanged ? "No changes yet" : "Save changes for review"}</button>
        <button className="button button--outline" type="button" disabled={busy} onClick={onCancel}>Discard changes</button>
      </div>
    </div>
  );
}
