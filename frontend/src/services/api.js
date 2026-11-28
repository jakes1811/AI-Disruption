import axios from "axios";

const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL || "/api",
  headers: { "Content-Type": "application/json" },
  timeout: 60000,
});

export const fetchDashboard = () => api.get("/dashboard").then(({ data }) => data);

export const triggerDisruption = (scenarioId) =>
  api.post("/simulate", {
    scenario_id: scenarioId,
  }).then(({ data }) => data);

export const checkLiveWeather = () =>
  api.post("/weather/check").then(({ data }) => data);

export const approvePlan = (incidentId, option) =>
  api.post(`/incidents/${incidentId}/approve`, null, { params: { option } })
    .then(({ data }) => data);

export const replanIncident = (incidentId, extraDelayMins = 60) =>
  api.post(`/incidents/${incidentId}/replan`, null, {
    params: { extra_delay_mins: extraDelayMins },
  }).then(({ data }) => data);

export const confirmTravelerPnr = (incidentId, pnr) =>
  api.post(`/incidents/${incidentId}/confirm-pnr`, null, { params: { pnr } })
    .then(({ data }) => data);

export const resetDataset = () =>
  api.post("/reset").then(({ data }) => data);
