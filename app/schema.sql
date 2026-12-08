-- FuelSense application database (blueprint §5.4). Times are epoch milliseconds.
-- Reference events are deliberately absent: they live in the evaluation's reference logs
-- (data/reference/*.json) and are never stored where online processing can read them.

CREATE TABLE IF NOT EXISTS devices (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    key_hash      TEXT NOT NULL,
    active        INTEGER NOT NULL DEFAULT 1,
    created_at_ms INTEGER NOT NULL,
    last_seen_ms  INTEGER
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('admin', 'viewer')),
    created_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id                  TEXT PRIMARY KEY,
    device_id           TEXT NOT NULL REFERENCES devices (id),
    started_at_ms       INTEGER NOT NULL,
    closed_at_ms        INTEGER,
    config_version      TEXT NOT NULL,
    calibration_version TEXT NOT NULL,
    note                TEXT
);

CREATE TABLE IF NOT EXISTS measurements (
    id             INTEGER PRIMARY KEY,
    session_id     TEXT NOT NULL REFERENCES sessions (id),
    sample_id      INTEGER NOT NULL,
    acquired_at_ms INTEGER NOT NULL,
    distance_cm    REAL,              -- raw reading; NULL when the sensor timed out, never 0
    sensor_status  TEXT NOT NULL,
    received_at_ms INTEGER NOT NULL,
    volume_l       REAL,              -- NULL unless quality = 'valid'
    quality        TEXT NOT NULL CHECK (quality IN ('valid', 'sensor_error', 'out_of_range', 'spike')),
    water_raw      INTEGER,           -- resistive water-level sensor, ADC 0-1023 (Uno node)
    temperature_c  REAL,              -- DHT11 air temperature next to the tank
    humidity_pct   REAL,              -- DHT11 relative humidity
    UNIQUE (session_id, sample_id)
);
CREATE INDEX IF NOT EXISTS ix_measurements_session_time ON measurements (session_id, acquired_at_ms);

CREATE TABLE IF NOT EXISTS detector_outputs (
    measurement_id INTEGER NOT NULL REFERENCES measurements (id),
    method         TEXT NOT NULL CHECK (method IN ('iforest', 'threshold')),
    score          REAL,              -- iforest: anomaly score; threshold: trailing rate (L/min)
    raw_flag       INTEGER NOT NULL,
    final_flag     INTEGER NOT NULL,
    config_version TEXT NOT NULL,
    PRIMARY KEY (measurement_id, method)
);

CREATE TABLE IF NOT EXISTS alerts (
    id              INTEGER PRIMARY KEY,
    session_id      TEXT NOT NULL REFERENCES sessions (id),
    method          TEXT NOT NULL CHECK (method IN ('iforest', 'threshold')),
    onset_sample    INTEGER NOT NULL,
    onset_at_ms     INTEGER NOT NULL,
    start_volume_l  REAL NOT NULL,
    last_volume_l   REAL NOT NULL,
    peak_score      REAL NOT NULL,
    peak_rate_lpm   REAL NOT NULL,
    threshold       REAL NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('open', 'closed', 'interrupted')),
    closed_sample   INTEGER,
    closed_at_ms    INTEGER,
    raised_at_ms    INTEGER NOT NULL,  -- server time the alert was raised
    displayed_at_ms INTEGER,           -- browser time it first appeared (F25)
    label           TEXT,              -- researcher annotation; processing never reads it
    config_version  TEXT NOT NULL,
    UNIQUE (session_id, method, onset_sample)
);
CREATE INDEX IF NOT EXISTS ix_alerts_session ON alerts (session_id, onset_at_ms);

-- Email notifications (app/notify.py). Delivery bookkeeping only: never read by
-- processing or the evaluation.
CREATE TABLE IF NOT EXISTS email_batches (
    id              INTEGER PRIMARY KEY,
    kind            TEXT NOT NULL CHECK (kind IN ('alerts', 'test')),
    created_at_ms   INTEGER NOT NULL,   -- the attempt; the 20 s limit counts these
    status          TEXT NOT NULL CHECK (status IN ('sending', 'sent', 'failed')),
    finished_at_ms  INTEGER,
    message_id      TEXT NOT NULL,
    recipients      TEXT NOT NULL,
    subject         TEXT NOT NULL,
    alerts          INTEGER NOT NULL DEFAULT 0,
    error           TEXT
);
CREATE TABLE IF NOT EXISTS alert_emails (
    alert_id        INTEGER PRIMARY KEY REFERENCES alerts (id),  -- one email per alert, never two
    queued_at_ms    INTEGER NOT NULL,
    batch_id        INTEGER REFERENCES email_batches (id),        -- the attempt holding it
    sent_at_ms      INTEGER
);
CREATE INDEX IF NOT EXISTS ix_alert_emails_pending ON alert_emails (sent_at_ms, batch_id);
CREATE TABLE IF NOT EXISTS app_state (
    key             TEXT PRIMARY KEY,
    value           TEXT NOT NULL
);
