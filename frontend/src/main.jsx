import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import TravelerTrip from "./components/TravelerTrip";
import "./index.css";

const tripToken = new URLSearchParams(window.location.search).get("trip");

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    {tripToken ? <TravelerTrip token={tripToken} /> : <App />}
  </React.StrictMode>
);
