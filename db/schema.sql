PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS schema_version (
  version    INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS users (
  user_id       TEXT PRIMARY KEY,
  email         TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  role          TEXT NOT NULL CHECK (role IN ('viewer','analyst','admin')),
  created_at    TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS signals (
  signal_id      TEXT PRIMARY KEY,
  tenant_id      TEXT NOT NULL DEFAULT 'local',
  source_id      TEXT NOT NULL,
  source_type    TEXT NOT NULL CHECK (source_type IN
                   ('report','rss','weather','official','sensor')),
  external_id    TEXT NOT NULL,
  text           TEXT NOT NULL,
  language       TEXT NOT NULL DEFAULT 'und',
  lat            REAL,
  lon            REAL,
  geo_precision  TEXT CHECK (geo_precision IN ('exact','street','area','unknown')),
  published_at   TEXT NOT NULL,
  ingested_at    TEXT NOT NULL,
  status         TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending','claimed','done','failed','dead')),
  attempts       INTEGER NOT NULL DEFAULT 0,
  last_error     TEXT,
  h3_r7               TEXT,
  h3_r8               TEXT,
  category            TEXT,
  category_confidence REAL,
  claimed_at            TEXT,
  processed_at          TEXT,
  processing_duration_ms INTEGER,
  locate_duration_ms    INTEGER,
  classify_duration_ms  INTEGER,
  location_source       TEXT CHECK (location_source IN ('explicit','geocoder','unknown')),
  uncertainty_radius_m  INTEGER,
  classification_basis  TEXT,
  processor_version     TEXT,
  raw_payload    TEXT,
  UNIQUE (source_id, external_id)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_signals_queue
  ON signals(status, ingested_at) WHERE status IN ('pending','failed');

CREATE INDEX IF NOT EXISTS idx_signals_geo
  ON signals(lat, lon) WHERE lat IS NOT NULL;

CREATE TABLE IF NOT EXISTS events (
  event_id           TEXT NOT NULL,
  version            INTEGER NOT NULL,
  tenant_id          TEXT NOT NULL DEFAULT 'local',
  category           TEXT NOT NULL,
  severity           TEXT NOT NULL CHECK (severity IN ('low','medium','high','critical')),
  confidence         REAL NOT NULL CHECK (confidence BETWEEN 0 AND 1),
  h3_r8              TEXT NOT NULL,
  h3_r7              TEXT NOT NULL,
  location_precision TEXT NOT NULL,
  brief              TEXT NOT NULL,
  state              TEXT NOT NULL DEFAULT 'active'
                     CHECK (state IN ('active','merged','resolved','rejected')),
  first_seen_at      TEXT NOT NULL,
  last_updated_at    TEXT NOT NULL,
  PRIMARY KEY (event_id, version)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_events_h3 ON events(h3_r7);

CREATE TABLE IF NOT EXISTS event_index (
  event_id        TEXT PRIMARY KEY,
  current_version INTEGER NOT NULL,
  tenant_id       TEXT NOT NULL,
  category        TEXT NOT NULL,
  severity        TEXT NOT NULL,
  confidence      REAL NOT NULL,
  h3_r7           TEXT NOT NULL,
  state           TEXT NOT NULL,
  first_seen_at   TEXT NOT NULL,
  last_updated_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_event_index_feed
  ON event_index(tenant_id, first_seen_at DESC);

CREATE INDEX IF NOT EXISTS idx_event_index_h3
  ON event_index(h3_r7, state);

CREATE TABLE IF NOT EXISTS event_signals (
  signal_id    TEXT PRIMARY KEY REFERENCES signals(signal_id),
  event_id     TEXT NOT NULL,
  origin_group TEXT NOT NULL,
  added_at     TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_event_signals_event ON event_signals(event_id);

CREATE TABLE IF NOT EXISTS watch_zones (
  zone_id         TEXT PRIMARY KEY,
  tenant_id       TEXT NOT NULL DEFAULT 'local',
  name            TEXT NOT NULL,
  polygon_geojson TEXT NOT NULL,
  timezone        TEXT NOT NULL DEFAULT 'UTC',
  categories      TEXT NOT NULL DEFAULT '[]',
  threshold       REAL NOT NULL DEFAULT 0.60,
  created_at      TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS zone_cells (
  zone_id TEXT NOT NULL REFERENCES watch_zones(zone_id) ON DELETE CASCADE,
  h3_r7   TEXT NOT NULL,
  PRIMARY KEY (zone_id, h3_r7)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_zone_cells_h3 ON zone_cells(h3_r7);

CREATE TABLE IF NOT EXISTS alerts (
  alert_id   TEXT PRIMARY KEY,
  event_id   TEXT NOT NULL,
  version    INTEGER NOT NULL,
  zone_id    TEXT NOT NULL REFERENCES watch_zones(zone_id) ON DELETE CASCADE,
  channel    TEXT NOT NULL CHECK (channel IN ('sse','telegram')),
  created_at TEXT NOT NULL,
  UNIQUE (event_id, version, zone_id, channel)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_alerts_zone ON alerts(zone_id, created_at DESC);

CREATE TABLE IF NOT EXISTS outbox (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  alert_id        TEXT NOT NULL REFERENCES alerts(alert_id) ON DELETE CASCADE,
  attempts        INTEGER NOT NULL DEFAULT 0,
  next_attempt_at TEXT NOT NULL,
  sent_at         TEXT,
  last_error      TEXT
) STRICT;

CREATE INDEX IF NOT EXISTS idx_outbox_due
  ON outbox(next_attempt_at) WHERE sent_at IS NULL;

CREATE TABLE IF NOT EXISTS audit_log (
  id     INTEGER PRIMARY KEY AUTOINCREMENT,
  actor  TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT NOT NULL,
  at     TEXT NOT NULL,
  detail TEXT
) STRICT;

CREATE INDEX IF NOT EXISTS idx_audit_target ON audit_log(target, at DESC);

CREATE TABLE IF NOT EXISTS sources (
  source_id       TEXT PRIMARY KEY,
  source_type     TEXT NOT NULL CHECK (source_type IN ('rss','weather')),
  config          TEXT NOT NULL,
  enabled         INTEGER NOT NULL DEFAULT 1,
  last_poll_at    TEXT,
  last_success_at TEXT,
  last_error      TEXT,
  state           TEXT,
  created_at      TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_sources_enabled
  ON sources(source_type, enabled);

CREATE TABLE IF NOT EXISTS sessions (
  session_id    TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  created_at    TEXT NOT NULL,
  expires_at    TEXT NOT NULL,
  last_seen_at  TEXT
) STRICT;

CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expiry ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS geocode_cache (
  query      TEXT PRIMARY KEY,
  lat        REAL NOT NULL,
  lon        REAL NOT NULL,
  precision  TEXT NOT NULL CHECK (precision IN ('exact','street','area')),
  cached_at  TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS worker_lock (
  id           INTEGER PRIMARY KEY CHECK (id = 1),
  pid          INTEGER NOT NULL,
  heartbeat_at TEXT NOT NULL
) STRICT;

