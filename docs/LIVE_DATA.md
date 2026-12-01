# Live data integrations (priorities 1–3)

The control room supports **SIMULATED** and **LIVE** modes. The mode is stored in PostgreSQL and can be changed in the dashboard or through `PUT /api/mode` with `{"mode":"LIVE"}` or `{"mode":"SIMULATED"}`. A live refresh is `POST /api/integrations/refresh`; the dashboard shows each provider's status, last success, and any error.

The integration boundary deliberately keeps provider records out of the seeded `services`, `bookings`, `crew`, and asset-definition tables. OpenSky aircraft positions are not airline schedules. Public rail feed identifiers are not assumed to be the IDs in the demo database. Until an operator authorizes schedule, booking, and crew connections, recovery calculations continue to use those existing demo records and are labeled **SIMULATED**, including in LIVE mode.

## What is connected

| Source | Normalized data | Access and limits |
|---|---|---|
| OpenSky Network | Current ADS-B state vectors in a configured bounding box: ICAO24, callsign, position, altitude, speed, heading, on-ground flag, and observation time. No airline schedule, passenger, delay, or cancellation data is inferred. | Anonymous access is documented with 400 credits/day; standard authenticated access has 4,000 credits/day per endpoint bucket. Authentication uses OAuth2 client credentials; tokens expire after 30 minutes. OpenSky describes the API as for research and non-commercial use; contact OpenSky before any commercial use. |
| Operator GTFS Schedule | Active-day trips, route, origin/destination stops, schedule times, and agency timezone from an operator-configured GTFS ZIP. | GTFS is an open format, not a hosted API. Feed availability, authentication, rate limits, license, and commercial permissions are operator-specific. Confirm these for every URL before use. |
| Operator GTFS-Realtime | Trip delays/cancellations, service alerts, and vehicle positions when the configured feed publishes those entities. Missing feed types remain unavailable; the adapter does not invent them. | The GTFS-Realtime specification is Apache-2.0, but that does not license a particular operator's feed. Feed terms apply. |
| ThingsBoard | Latest numeric telemetry values for explicitly mapped devices and keys. | Requires an operator-managed ThingsBoard instance and API key. The deployed edition/hosting terms apply; no hosted service or device is included. |
| MQTT | JSON sensor messages from a configured MQTT broker, validated against the existing asset metric and thresholds. | MQTT is a protocol, not a free data service. A broker, credentials, device authorization, and secure network access are required. TLS is enabled for `mqtts://`. |

OpenSky source documentation explicitly says its live API is for research/non-commercial purposes and that commercial flight data such as schedules and delays is not provided. This project therefore does not present OpenSky tracking as schedules or delays. AviationStack advertises a 100-request/month free tier for personal/non-commercial use; commercial use requires a paid plan. AirLabs requires an API key, but its free-tier quota and commercial-use permissions were not verified for this implementation. Neither schedule provider is integrated; no paid aviation source is enabled.

## Configuration

Copy the optional variables from `.env.example` into the untracked `.env`. Leave them unset to run the full simulated demo. Never commit credentials.

### OpenSky

The supplied `.env.example` and this workspace's `.env` use a bounded box covering the four configured hubs in `south,west,north,east` decimal degrees. Narrow it if you only need one area. OAuth credentials are optional for anonymous access, but configured credentials use OpenSky's current OAuth2 client-credentials flow.

```env
OPENSKY_BOUNDS=48.9,-2.4,53.5,8.7
OPENSKY_CLIENT_ID=
OPENSKY_CLIENT_SECRET=
```

Bounding-box area affects API credits. This demo box covers London, Manchester, Paris, and Frankfurt; OpenSky may restrict cloud-provider IP ranges. The provider is only queried when Live mode is refreshed.

### GTFS and GTFS-Realtime

Set one JSON array entry per operator. Supply whichever feeds exist; each URL is optional. `headers_env` maps HTTP header names to environment-variable names so feed tokens remain outside the JSON configuration.

```env
GTFS_FEEDS_JSON=[{"operator":"Operator name","schedule_url":"https://operator.example/gtfs.zip","trip_updates_url":"https://operator.example/trip-updates.pb","alerts_url":"https://operator.example/alerts.pb","vehicle_positions_url":"https://operator.example/vehicles.pb","headers_env":{"Authorization":"OPERATOR_GTFS_AUTH"}}]
OPERATOR_GTFS_AUTH=Bearer replace-with-authorized-token
```

Feeds must be reachable over HTTP(S). GTFS-Realtime is Protocol Buffers. Schedule trips are limited to the agency's current local service day and the next 24 hours; overnight GTFS times are supported. Public operator feeds frequently omit one or more realtime entity types.

### ThingsBoard telemetry

Map this app's asset ID to a ThingsBoard device UUID and the numeric telemetry key that corresponds to its existing configured metric. Keep its credentials in `.env`.

```env
THINGSBOARD_URL=https://thingsboard.example
THINGSBOARD_API_KEY=
THINGSBOARD_DEVICE_ASSETS_JSON={"BAG-T5-M3":{"device_id":"device-uuid","key":"motor_temperature"}}
```

Only the existing asset's configured numeric metric is stored and classified. Adding pressure, vibration, operating-state, or fault-code sensors requires an authorized device mapping and an asset definition with an approved unit and limits; the platform does not assume thresholds for unconfigured sensors.

### MQTT telemetry

The subscriber accepts JSON with `asset_id`, numeric `value`, and either a provider `timestamp` (ISO 8601 or Unix seconds/milliseconds) or stable `event_id`; `metric` is optional. The message's metric, when supplied, must match the existing asset metric. Readings older than five minutes or more than one minute in the future are stored as **STALE** and cannot raise a new disruption. The stable timestamp/event ID is used to suppress duplicate delivery.

```env
ASSET_MQTT_URL=mqtts://broker.example:8883
ASSET_MQTT_TOPIC=assets/+/telemetry
ASSET_MQTT_USERNAME=
ASSET_MQTT_PASSWORD=
```

Example payload:

```json
{"asset_id":"BAG-T5-M3","value":83.2,"metric":"Motor temperature","timestamp":"2026-12-01T10:00:00Z"}
```

The subscriber starts only when `ASSET_MQTT_URL` is configured. Invalid broker settings are logged and do not prevent the rest of the application from starting.

## Modes, persistence, and fallback

- **SIMULATED** preserves the existing seeded scenarios, schedules, bookings, crew, and manual asset-reading controls. No flight/rail provider records are shown as live in this mode.
- **LIVE** refreshes configured providers and disables demo scenario runs and manual/demo sensor inputs. Provider responses are persisted in additive `external_data_records` and `integration_sources` tables with provider, category, fetched time, observed time, status, and error. Stable provider record keys are upserted to prevent duplicate external records.
- `asset_events` gains additive `source`, `data_status`, `provider_timestamp`, and `source_record_id` columns plus a partial unique index for provider-event deduplication. Existing and seeded readings default to **SIMULATED**. Live sensor readings use the same configured asset thresholds and fault playbooks as before; stale sensor values cannot trigger an incident.
- Aircraft positions are considered fresh for 90 seconds, rail realtime for 3 minutes, asset telemetry for 5 minutes, and rail schedules for 26 hours. Provider fetch caching is 60 seconds for aircraft/sensors, 45 seconds for realtime, and 24 hours for schedules. Failed providers expose their previous data as **STALE**; otherwise they report **UNAVAILABLE**. Retries are bounded and short `Retry-After` responses are respected.
- Returning to SIMULATED hides cached live aircraft and railway data; it does not overwrite or delete provider records. Resetting the demo returns the mode to SIMULATED.
- Recovery impact, passenger communication, crew legality, and cost calculations remain the existing internal workflow. In LIVE mode, these calculations still use seeded/demo schedules, manifests, and crew until authorized operator systems are mapped. Booking, crew, and passenger self-service responses are marked **SIMULATED**; they are not an operational dispatch recommendation.

The schema updates are applied additively by `ensure_runtime_schema()` at API startup (and after a demo reset); `schema.sql` and the existing seed JSON are not replaced. Existing PostgreSQL databases do not need a destructive reseed for the migration.

## References

- [OpenSky REST API](https://openskynetwork.github.io/opensky-api/rest.html) — state vectors, OAuth2, credit quotas, and rate-limit response headers.
- [OpenSky API overview and terms](https://openskynetwork.github.io/opensky-api/) — tracking-data scope and commercial-use restrictions.
- [GTFS overview](https://gtfs.org/documentation/overview/) and [GTFS-Realtime reference](https://gtfs.org/documentation/realtime/reference/) — Schedule and realtime formats and supported entity types.
- [ThingsBoard REST API](https://thingsboard.io/docs/reference/rest-api/) — API-key authentication; [time-series telemetry](https://thingsboard.io/docs/user-guide/digital-twins/time-series-data/).
- [OASIS MQTT 5.0 standard](https://docs.oasis-open.org/mqtt/mqtt/v5.0/mqtt-v5.0.html).
