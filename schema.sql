-- 7 tables (assets and asset_events are defined in backend/services/asset_health.py) for a real-system compatible backend (hubs + operations + incidents)

DROP TABLE IF EXISTS asset_events;
DROP TABLE IF EXISTS assets;
DROP TABLE IF EXISTS bookings;
DROP TABLE IF EXISTS services;
DROP TABLE IF EXISTS crew;
DROP TABLE IF EXISTS incidents;
DROP TABLE IF EXISTS hubs;

-- 1. Airports & Rail Stations
CREATE TABLE hubs (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    latitude DOUBLE PRECISION NOT NULL,
    longitude DOUBLE PRECISION NOT NULL
);

-- 2. Every flight and train in the schedule
CREATE TABLE services (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,                       -- 'AIR' or 'RAIL'
    origin TEXT NOT NULL REFERENCES hubs(code),
    destination TEXT NOT NULL REFERENCES hubs(code),
    sched_dep TIMESTAMPTZ NOT NULL,
    est_dep TIMESTAMPTZ NOT NULL,
    duration_mins INT NOT NULL,
    vehicle_id TEXT NOT NULL,
    crew_id TEXT NOT NULL,
    capacity INT NOT NULL,
    booked INT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ON_TIME'    -- 'ON_TIME', 'DELAYED', 'CANCELLED'
);

-- 3. Every passenger ticket
CREATE TABLE bookings (
    pnr TEXT PRIMARY KEY,
    passenger_name TEXT NOT NULL,
    tier TEXT NOT NULL DEFAULT 'STANDARD',    -- 'VIP' or 'STANDARD'
    special_need TEXT NOT NULL DEFAULT 'NONE',-- 'NONE' or 'WHEELCHAIR'
    service_id TEXT REFERENCES services(id),
    connecting_service_id TEXT REFERENCES services(id),
    status TEXT NOT NULL DEFAULT 'CONFIRMED', -- 'CONFIRMED', 'AT_RISK', 'REBOOKED'
    trip_token TEXT NOT NULL UNIQUE DEFAULT gen_random_uuid()::text -- private traveler link
);

-- 4. Every pilot / train driver crew
CREATE TABLE crew (
    crew_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    home_hub TEXT NOT NULL REFERENCES hubs(code),
    mode TEXT NOT NULL,                       -- 'AIR' or 'RAIL'
    duty_remaining_mins INT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE'     -- 'ACTIVE', 'STANDBY', 'TIMED_OUT'
);

-- 5. Active & historical disruptions, repair tickets, plans, and traveler alerts
CREATE TABLE incidents (
    id SERIAL PRIMARY KEY,
    hub TEXT NOT NULL REFERENCES hubs(code),
    trigger_type TEXT NOT NULL,               -- 'WEATHER', 'ASSET', 'COMBINED'
    summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING_APPROVAL', -- 'PENDING_APPROVAL', 'APPROVED', 'REPLANNED', 'SUPERSEDED', 'NO_IMPACT', 'REJECTED'
    impact_json JSONB NOT NULL,
    work_order_json JSONB NOT NULL,
    plans_json JSONB NOT NULL,
    approved_option TEXT,
    controller_note TEXT,                     -- reason given when plans are rejected
    notifications_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    workflow_thread_id TEXT,
    agent_trace_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    ai_explanation_json JSONB NOT NULL DEFAULT '{}'::jsonb, -- status: pending, ready, unavailable, skipped
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
