import { useEffect, useRef, useState } from "react";
import { acceptTrip, changeTrip, fetchTrip, requestTripHelp } from "../services/api";

const REPLIES = {
  accepted: "You accepted this journey. No further action is needed.",
  changed: "Your new seat is booked. No further action is needed.",
  help: "We received your request for help. You can stay on this page; it updates by itself.",
  helped: "Our team has dealt with your request for help.",
};

function time(iso) {
  return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function place(name) {
  return name.replace(/ Hub$/, "");
}

function vehicle(service) {
  return service.mode === "RAIL" ? "train" : "flight";
}

function errorText(err) {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : "Something went wrong. Please try again.";
}

function Leg({ label, service, crossed }) {
  const late = service.departure !== service.scheduled_departure;
  return (
    <div className={`trip-leg ${crossed ? "trip-leg--old" : ""}`}>
      <span>{label}</span>
      <strong>{vehicle(service)} {service.id} to {place(service.destination_name)}</strong>
      <p>
        Leaves {late && !crossed && <s>{time(service.scheduled_departure)}</s>}{" "}
        {time(crossed ? service.scheduled_departure : service.departure)}
        {!crossed && <> · arrives {time(service.arrival)}</>}
      </p>
    </div>
  );
}

export default function TravelerTrip({ token }) {
  const [trip, setTrip] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [panel, setPanel] = useState("");
  const [choice, setChoice] = useState("");
  const [help, setHelp] = useState("");
  const working = useRef(false);

  async function load() {
    // A background check must not replace the result of an action in progress.
    if (working.current) return;
    try {
      const data = await fetchTrip(token);
      if (!working.current) setTrip(data);
    } catch (err) {
      setTrip((current) => {
        if (!current) setError(errorText(err));
        return current;
      });
    }
  }

  useEffect(() => {
    document.title = "Your trip";
    load();
    const timer = setInterval(load, 10000);
    return () => clearInterval(timer);
  }, [token]);

  async function act(action) {
    working.current = true;
    setBusy(true);
    setError("");
    try {
      setTrip(await action());
      setPanel("");
      setChoice("");
      setHelp("");
      window.scrollTo({ top: 0 });
    } catch (err) {
      setError(errorText(err));
      setTrip(await fetchTrip(token).catch(() => trip));
      setChoice("");
    } finally {
      working.current = false;
      setBusy(false);
    }
  }

  if (!trip) {
    return (
      <main className="trip-page">
        {error
          ? <p className="flow-error" role="alert">{error} Check that you opened the full link from your message.</p>
          : <p className="trip-muted">Loading your trip…</p>}
      </main>
    );
  }

  const firstName = trip.passenger_name.split(" ")[0];
  const { current, original, connection } = trip;
  const moved = original && original.id !== current.id;
  const stranded = trip.connection_ok === false && !trip.response;
  const optionKey = (option) => `${option.kind}:${option.id}`;
  const chosen = trip.options.find((option) => optionKey(option) === choice);
  const replacesConnection = trip.original_connection && trip.original_connection !== connection?.id;

  let headline = `Hi ${firstName}, your trip to ${place(current.destination_name)} is on schedule.`;
  if (trip.affected) {
    const was = original || current;
    headline = `Hi ${firstName}, your ${time(was.scheduled_departure)} ${vehicle(was)} to ${place(was.destination_name)} is disrupted.`;
  }

  return (
    <main className="trip-page">
      <p className="eyebrow">
        YOUR TRIP · BOOKING {trip.pnr} · {trip.data_status || "SIMULATED"} DEMO DATA
      </p>
      <h1>{headline}</h1>

      {trip.updating && (
        <p className="trip-banner trip-banner--wait" role="status">
          <strong>The situation changed.</strong> We are preparing an update. This page refreshes by itself.
        </p>
      )}
      {trip.response && !trip.updating && (
        <p className="trip-banner trip-banner--done" role="status">
          {REPLIES[trip.response]}
          {trip.response === "help" && trip.help_message && <> You wrote: “{trip.help_message}”</>}
        </p>
      )}
      {error && <p className="flow-error" role="alert">{error}</p>}

      <section className="trip-card">
        {moved && <Leg label="Original" service={original} crossed />}
        <Leg label={moved ? "You now travel on" : "You travel on"} service={current} />
        {trip.affected && !moved && current.status === "DELAYED" && (
          <p className="trip-muted">You keep your seat on this {vehicle(current)}.</p>
        )}
      </section>

      <section className="trip-card trip-facts">
        {trip.reason && trip.affected && <div><span>Why</span><p>{trip.reason}</p></div>}
        <div>
          <span>Connection</span>
          <p className={trip.connection_ok === false ? "trip-bad" : ""}>
            {!connection && (replacesConnection
              ? `Not needed: ${current.id} goes direct to ${place(current.destination_name)} and replaces ${trip.original_connection}.`
              : "No onward connection on this booking.")}
            {connection && trip.connection_ok
              && `${connection.id} to ${place(connection.destination_name)} at ${time(connection.departure)} ${replacesConnection ? `replaces ${trip.original_connection}` : "still works"}.`}
            {connection && !trip.connection_ok
              && `You will miss ${connection.id} to ${place(connection.destination_name)} at ${time(connection.departure)}. Ask for help and our team will look for another way.`}
          </p>
        </div>
        <div>
          <span>Assistance</span>
          <p>
            {trip.special_need === "WHEELCHAIR"
              ? `Your wheelchair assistance request is on your booking.${moved ? " Ask for help if you need it confirmed for the new service." : ""}`
              : "None requested. Ask for help if you need any."}
          </p>
        </div>
      </section>

      {trip.affected && (
        <section className="trip-actions">
          {!["accepted", "changed"].includes(trip.response) && !trip.updating && (
            <button className={`button ${stranded ? "button--outline" : "button--primary"}`} type="button" disabled={busy} onClick={() => act(() => acceptTrip(token))}>
              Accept this journey
            </button>
          )}
          {!trip.updating && (
            <button
              className="button button--outline" type="button" disabled={busy}
              aria-expanded={panel === "options"} onClick={() => setPanel(panel === "options" ? "" : "options")}
            >See other options</button>
          )}
          <button
            className={`button ${stranded ? "trip-first button--primary" : "button--outline"}`} type="button" disabled={busy}
            aria-expanded={panel === "help"} onClick={() => setPanel(panel === "help" ? "" : "help")}
          >I need help</button>
        </section>
      )}

      {panel === "options" && !trip.updating && (
        <section className="trip-card">
          <h2>Other options</h2>
          {!trip.options.length && (
            <p className="trip-muted">
              {trip.changes_closed
                || (connection
                  ? "No other service with free seats reaches your destination in time for your connection."
                  : "No other service with free seats reaches your destination.")}
              {" "}You can ask for help instead.
            </p>
          )}
          {trip.options.map((option) => (
            <label className={`trip-option ${choice === optionKey(option) ? "trip-option--chosen" : ""}`} key={optionKey(option)}>
              <input type="radio" name="option" checked={choice === optionKey(option)} onChange={() => setChoice(optionKey(option))} />
              <span>
                <strong>
                  {vehicle(option)} {option.id}
                  {option.kind === "direct" && ` direct to ${place(option.destination_name)}`}
                  {option.kind === "connection" && ` as your connection to ${place(option.destination_name)}`}
                </strong>
                Leaves {time(option.departure)} · arrives {time(option.arrival)}
                {option.status === "DELAYED" && " · delayed"}
              </span>
            </label>
          ))}
          {chosen && (
            <button className="button button--primary" type="button" disabled={busy} onClick={() => act(() => changeTrip(token, chosen.id, chosen.kind))}>
              {busy ? "Booking…" : chosen.kind === "connection"
                ? `Change my connection from ${connection.id} to ${chosen.id}`
                : `Move me from ${current.id} to ${chosen.id}`}
            </button>
          )}
        </section>
      )}

      {panel === "help" && (
        <form className="trip-card" onSubmit={(event) => { event.preventDefault(); act(() => requestTripHelp(token, help)); }}>
          <h2>Ask for help</h2>
          <label>
            <span className="trip-muted">What do you need? (optional)</span>
            <textarea rows={3} maxLength={300} value={help} onChange={(event) => setHelp(event.target.value)} />
          </label>
          <button className="button button--primary" type="submit" disabled={busy}>Send request</button>
        </form>
      )}

      <p className="trip-muted trip-foot">Keep this link private: anyone who has it can change this trip.</p>
    </main>
  );
}
