import axios from "axios";

const API_BASE_URL = (import.meta.env.VITE_API_URL || "/api").replace(/\/$/, "");

const api = axios.create({
  baseURL: API_BASE_URL,
  headers: { "Content-Type": "application/json" },
  timeout: 0,
});

export const fetchDashboard = () => api.get("/dashboard").then(({ data }) => data);

export const setOperatingMode = (mode) =>
  api.put("/mode", { mode }).then(({ data }) => data);

export const refreshLiveData = () =>
  api.post("/integrations/refresh").then(({ data }) => data);

export const triggerDisruption = async (scenarioId, onProgress) => {
  const response = await fetch(`${API_BASE_URL}/simulate/stream`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify({ scenario_id: scenarioId }),
  });

  if (!response.ok) {
    let detail = `Scenario request failed (${response.status})`;
    try {
      const body = await response.json();
      if (typeof body.detail === "string" && body.detail.trim()) {
        detail = body.detail;
      }
    } catch {
      // Keep the HTTP status message when the response is not JSON.
    }
    throw new Error(detail);
  }
  if (!response.body) {
    throw new Error("The scenario progress stream is unavailable.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let result;

  function dispatch(block) {
    const dataLine = block.split("\n").find((line) => line.startsWith("data:"));
    if (!dataLine) return;

    let event;
    try {
      event = JSON.parse(dataLine.slice(5).trim());
    } catch {
      throw new Error("The backend sent an invalid scenario progress event.");
    }

    if (event.type === "progress") {
      onProgress?.(event);
    } else if (event.type === "error") {
      const detail = event.detail;
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    } else if (event.type === "result") {
      result = event.data;
    }
  }

  try {
    while (true) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      buffer = buffer.replace(/\r\n/g, "\n");

      let boundary = buffer.indexOf("\n\n");
      while (boundary !== -1) {
        dispatch(buffer.slice(0, boundary));
        buffer = buffer.slice(boundary + 2);
        boundary = buffer.indexOf("\n\n");
      }

      if (done) {
        if (buffer.trim()) dispatch(buffer);
        break;
      }
    }
  } finally {
    reader.releaseLock();
  }

  if (!result) {
    throw new Error("The scenario progress stream ended before returning a result.");
  }
  return result;
};

export const sendAssetReading = (assetId, value) =>
  api.post(`/assets/${encodeURIComponent(assetId)}/readings`, { value }).then(({ data }) => data);

export const checkLiveWeather = () =>
  api.post("/weather/check").then(({ data }) => data);

export const approvePlan = (incidentId, option) =>
  api.post(`/incidents/${incidentId}/approve`, null, { params: { option } })
    .then(({ data }) => data);

export const rejectPlans = (incidentId, reason) =>
  api.post(`/incidents/${incidentId}/reject`, null, { params: { reason } })
    .then(({ data }) => data);

export const fetchPlanChoices = (incidentId, option) =>
  api.get(`/incidents/${incidentId}/plans/${option}/choices`).then(({ data }) => data);

export const previewPlanEdit = (incidentId, option, edit) =>
  api.post(`/incidents/${incidentId}/plans/${option}/preview`, edit).then(({ data }) => data.plan);

export const savePlanEdit = (incidentId, option, edit) =>
  api.put(`/incidents/${incidentId}/plans/${option}`, edit).then(({ data }) => data);

export const undoPlanEdits = (incidentId, option) =>
  api.delete(`/incidents/${incidentId}/plans/${option}/edits`).then(({ data }) => data);

export const replanIncident = (incidentId, extraDelayMins = 60) =>
  api.post(`/incidents/${incidentId}/replan`, null, {
    params: { extra_delay_mins: extraDelayMins },
  }).then(({ data }) => data);

export const markTravelerHelped = (incidentId, pnr) =>
  api.post(`/incidents/${incidentId}/helped`, null, { params: { pnr } })
    .then(({ data }) => data);

const tripPath = (token) => `/trips/${encodeURIComponent(token)}`;

export const fetchTrip = (token) => api.get(tripPath(token)).then(({ data }) => data);

export const acceptTrip = (token) =>
  api.post(`${tripPath(token)}/accept`).then(({ data }) => data);

export const changeTrip = (token, serviceId, kind) =>
  api.post(`${tripPath(token)}/change`, { service_id: serviceId, kind }).then(({ data }) => data);

export const requestTripHelp = (token, message) =>
  api.post(`${tripPath(token)}/help`, { message }).then(({ data }) => data);

export const resetDataset = () =>
  api.post("/reset").then(({ data }) => data);
