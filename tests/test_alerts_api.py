import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
from pipeline import auth


def _setup_db(db_file: Path):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        conn.close()


def _connect(db_file: Path):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _make_client(db_file, monkeypatch):
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    from app.main import app
    from fastapi.testclient import TestClient
    return TestClient(app)


def _login(client, email, password):
    return client.post("/v1/auth/login",
                       json={"email": email, "password": password},
                       headers={"X-Requested-With": "XMLHttpRequest"})


def _make_viewer_client(db_file, monkeypatch):
    conn = _connect(db_file)
    user_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (user_id, "viewer@test.local", auth.hash_password("testpw"),
         "viewer", now))
    conn.commit()
    conn.close()
    client = _make_client(db_file, monkeypatch)
    _login(client, "viewer@test.local", "testpw")
    return client


def _seed_full_scenario(conn):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Zone
    zone_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
        "timezone, categories, threshold, created_at) VALUES (?, 'local', ?, ?, ?, ?, ?, ?)",
        (zone_id, "Zone A",
         '{"type":"Polygon","coordinates":[[[0,0],[1,0],[1,1],[0,1],[0,0]]]}',
         "UTC", '["fire"]', 0.5, now))

    # Event + event_index
    event_id = str(uuid.uuid4())
    brief = json.dumps({"headline": "Test headline", "signal_count": 1,
                        "origins": [], "signal_ids": [],
                        "last_material_change": True, "material_reason": "initial",
                        "place": None})
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (event_id, 1, "local", "fire", "high", 0.8,
         "88589c9847fffff", "87589c984ffffff", "exact", brief, "active",
         now, now))
    conn.execute(
        "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
        "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (event_id, 1, "local", "fire", "high", 0.8, "87589c984ffffff",
         "active", now, now))

    # Alert 1: SSE delivered
    alert_id_1 = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO alerts (alert_id, event_id, version, zone_id, channel, created_at) "
        "VALUES (?,?,1,?,'sse',?)",
        (alert_id_1, event_id, zone_id, now))
    conn.execute(
        "INSERT INTO outbox (alert_id, attempts, next_attempt_at, sent_at, last_error) "
        "VALUES (?,1,'2027-01-01',?,NULL)",
        (alert_id_1, now))

    # Alert 2: Telegram pending (attempts == 0, no sent_at)
    alert_id_2 = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO alerts (alert_id, event_id, version, zone_id, channel, created_at) "
        "VALUES (?,?,1,?,'telegram',?)",
        (alert_id_2, event_id, zone_id, now))
    conn.execute(
        "INSERT INTO outbox (alert_id, attempts, next_attempt_at, sent_at, last_error) "
        "VALUES (?,0,'2027-01-01',NULL,NULL)",
        (alert_id_2,))

    conn.commit()
    return zone_id, event_id


def test_alerts_empty_returns_empty_list(tmp_path, monkeypatch):
    db_file = tmp_path / "alerts_empty.db"
    _setup_db(db_file)
    client = _make_viewer_client(db_file, monkeypatch)
    resp = client.get("/v1/alerts?limit=10")
    assert resp.status_code == 200
    data = resp.json()
    assert data["alerts"] == []


def test_alerts_requires_auth(tmp_path, monkeypatch):
    db_file = tmp_path / "alerts_auth.db"
    _setup_db(db_file)
    conn = _connect(db_file)
    conn.commit()
    conn.close()
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/v1/alerts?limit=10")
    assert resp.status_code == 401


def test_alerts_returns_joined_fields(tmp_path, monkeypatch):
    db_file = tmp_path / "alerts_joined.db"
    _setup_db(db_file)
    conn = _connect(db_file)
    zone_id, event_id = _seed_full_scenario(conn)
    conn.close()
    client = _make_viewer_client(db_file, monkeypatch)
    resp = client.get("/v1/alerts?limit=10")
    assert resp.status_code == 200
    data = resp.json()
    alerts = data["alerts"]
    assert len(alerts) == 1

    e = alerts[0]
    assert e["event_id"] == event_id
    assert e["version"] == 1
    assert e["category"] == "fire"
    assert e["severity"] == "high"
    assert e["confidence"] == 0.8
    assert e["h3_r7"] == "87589c984ffffff"
    assert e["brief"]["headline"] == "Test headline"
    assert e["zones"] == [{"zone_id": zone_id, "name": "Zone A"}]
    assert len(e["channels"]) == 2
    sse_ch = [c for c in e["channels"] if c["channel"] == "sse"][0]
    assert sse_ch["sent_count"] == 1
    assert sse_ch["pending_count"] == 0
    telegram_ch = [c for c in e["channels"] if c["channel"] == "telegram"][0]
    assert telegram_ch["pending_count"] == 1
    assert telegram_ch["sent_count"] == 0


def test_overview_returns_kpi_keys(tmp_path, monkeypatch):
    db_file = tmp_path / "overview.db"
    _setup_db(db_file)
    client = _make_viewer_client(db_file, monkeypatch)
    resp = client.get("/v1/overview")
    assert resp.status_code == 200
    data = resp.json()
    expected_keys = {"alerts_24h", "telegram_sent_24h", "telegram_failed_24h",
                     "telegram_pending_24h", "review_pending", "zones_active",
                     "events_active", "sources_enabled"}
    assert set(data.keys()) == expected_keys
    for k in expected_keys:
        assert isinstance(data[k], int)


def test_review_pending_band(tmp_path, monkeypatch):
    db_file = tmp_path / "review_band.db"
    _setup_db(db_file)
    conn = _connect(db_file)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Insert watch_zone (needed for zones_active count but not review_pending)
    zone_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
        "timezone, categories, threshold, created_at) VALUES (?, 'local', ?, ?, ?, ?, ?, ?)",
        (zone_id, "Zone A",
         '{"type":"Polygon","coordinates":[[[0,0],[1,0],[1,1],[0,1],[0,0]]]}',
         "UTC", '["fire"]', 0.5, now))

    # Below band: confidence 0.30 -> not counted
    e1 = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (e1, 1, "local", "fire", "high", 0.30,
         "88589c9847fffff", "87589c984ffffff", "exact",
         json.dumps({"headline": "h"}), "active", now, now))
    conn.execute(
        "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
        "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (e1, 1, "local", "fire", "high", 0.30, "87589c984ffffff",
         "active", now, now))

    # In band: confidence 0.50 -> counted
    e2 = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (e2, 1, "local", "fire", "high", 0.50,
         "88589c9847fffff", "87589c984ffffff", "exact",
         json.dumps({"headline": "h"}), "active", now, now))
    conn.execute(
        "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
        "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (e2, 1, "local", "fire", "high", 0.50, "87589c984ffffff",
         "active", now, now))

    # Above band: confidence 0.70 -> not counted
    e3 = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (e3, 1, "local", "fire", "high", 0.70,
         "88589c9847fffff", "87589c984ffffff", "exact",
         json.dumps({"headline": "h"}), "active", now, now))
    conn.execute(
        "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
        "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (e3, 1, "local", "fire", "high", 0.70, "87589c984ffffff",
         "active", now, now))

    conn.commit()
    conn.close()

    client = _make_viewer_client(db_file, monkeypatch)
    resp = client.get("/v1/overview")
    assert resp.status_code == 200
    data = resp.json()
    assert data["review_pending"] == 1

def test_overview_review_pending_counts_distinct_events(tmp_path, monkeypatch):
    """review_pending must count distinct events (event_index), not version rows."""
    from pipeline.alerts_api import overview_counts

    db_file = tmp_path / "overview_distinct.db"
    _setup_db(db_file)
    conn = _connect(db_file)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Create 3 events in event_index (state=active) with confidence 0.50, 0.55, 0.60
    # Each of the first two gets an extra version row in `events` to simulate versions.
    for conf in [0.50, 0.55, 0.60]:
        eid = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO events (event_id, version, tenant_id, category, severity, "
            "confidence, h3_r8, h3_r7, location_precision, brief, state, "
            "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (eid, 1, "local", "fire", "high", conf,
             "88589c9847fffff", "87589c984ffffff", "exact",
             json.dumps({"headline": "h"}), "active", now, now))
        if conf == 0.50:
            # extra version for first event (2 version rows total for event 1)
            conn.execute(
                "INSERT INTO events (event_id, version, tenant_id, category, severity, "
                "confidence, h3_r8, h3_r7, location_precision, brief, state, "
                "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (eid, 2, "local", "fire", "high", conf,
                 "88589c9847fffff", "87589c984ffffff", "exact",
                 json.dumps({"headline": "h"}), "active", now, now))
        conn.execute(
            "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
            "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (eid, 1, "local", "fire", "high", conf, "87589c984ffffff",
             "active", now, now))

    conn.commit()
    counts = overview_counts(conn)
    assert counts["review_pending"] == 3, counts["review_pending"]
    conn.close()


def test_alerts_api_channel_counts_match_outbox(tmp_path, monkeypatch):
    """Verify that alert channel sent/pending/failed counts match outbox state."""
    db_file = tmp_path / "alerts_channel_counts.db"
    _setup_db(db_file)
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    # Execute schema
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Zone
    zone_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
        "timezone, categories, threshold, created_at) VALUES (?, 'local', ?, ?, ?, ?, ?, ?)",
        (zone_id, "Zone A",
         '{"type":"Polygon","coordinates":[[[0,0],[1,0],[1,1],[0,1],[0,0]]]}',
         "UTC", '["fire"]', 0.5, now))

    # Event
    event_id = str(uuid.uuid4())
    brief = json.dumps({"headline": "Test headline", "signal_count": 1,
                        "origins": [], "last_material_change": True, "material_reason": "initial",
                        "place": None})
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (event_id, 1, "local", "fire", "high", 0.8,
         "88589c9847fffff", "87589c984ffffff", "exact", brief, "active",
         now, now))
    conn.execute(
        "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
        "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (event_id, 1, "local", "fire", "high", 0.8, "87589c984ffffff",
         "active", now, now))

    # Alert 1: SSE delivered (outbox sent_at set)
    alert_id_1 = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO alerts (alert_id, event_id, version, zone_id, channel, created_at) "
        "VALUES (?,?,1,?,'sse',?)",
        (alert_id_1, event_id, zone_id, now))
    conn.execute(
        "INSERT INTO outbox (alert_id, attempts, next_attempt_at, sent_at, last_error) "
        "VALUES (?,1,'2027-01-01',?,NULL)",
        (alert_id_1, now))

    # Alert 2: Telegram pending (attempts == 0, no sent_at)
    alert_id_2 = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO alerts (alert_id, event_id, version, zone_id, channel, created_at) "
        "VALUES (?,?,1,?,'telegram',?)",
        (alert_id_2, event_id, zone_id, now))
    conn.execute(
        "INSERT INTO outbox (alert_id, attempts, next_attempt_at, sent_at, last_error) "
        "VALUES (?,0,'2027-01-01',NULL,NULL)",
        (alert_id_2,))

    # Alert 3: Telegram failed (attempts > 0, no sent_at, has last_error)
    # Must use a *different* zone_id because (event_id, version, zone_id, channel) is unique.
    alert_id_3 = str(uuid.uuid4())
    zone_id_3 = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
        "timezone, categories, threshold, created_at) VALUES (?, 'local', ?, ?, ?, ?, ?, ?)",
        (zone_id_3, "Zone B",
         '{"type":"Polygon","coordinates":[[[2,2],[3,2],[3,3],[2,3],[2,2]]]}',
         "UTC", '["fire"]', 0.5, now))
    conn.execute(
        "INSERT INTO alerts (alert_id, event_id, version, zone_id, channel, created_at) "
        "VALUES (?,?,1,?,'telegram',?)",
        (alert_id_3, event_id, zone_id_3, now))
    conn.execute(
        "INSERT INTO outbox (alert_id, attempts, next_attempt_at, sent_at, last_error) "
        "VALUES (?,3,'2027-01-01',NULL,'chat not found')",
        (alert_id_3,))

    conn.commit()
    conn.close()

    # Now run via API client (authenticated viewer)
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    from app.main import app
    client = _make_viewer_client(db_file, monkeypatch)
    resp = client.get("/v1/alerts?limit=10")
    assert resp.status_code == 200
    data = resp.json()
    alerts = data["alerts"]
    # All 3 alerts share the same event_id + version, so they collapse to one group.
    assert len(alerts) == 1
    assert alerts[0]["delivery_status"] == "partial"

    # Channel 1 (SSE): sent_count == 1
    sse_chan = [c for c in alerts[0]["channels"] if c["channel"] == "sse"][0]
    assert sse_chan["sent_count"] == 1
    assert sse_chan["pending_count"] == 0
    assert sse_chan["failed_count"] == 0

    # Channel 2 (Telegram): pending_count == 1 AND failed_count == 1
    tg_chan = [c for c in alerts[0]["channels"] if c["channel"] == "telegram"][0]
    assert tg_chan["pending_count"] == 1
    assert tg_chan["failed_count"] == 1
    assert tg_chan["sent_count"] == 0


def test_telegram_test_tool_exists(tmp_path):
    """Verify that tools/test_telegram.py exists and can be compiled."""
    import importlib.util
    import os
    tool_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools", "test_telegram.py")
    assert os.path.isfile(tool_path), f"Telegram test tool not found at {tool_path}"
    # Verify it compiles
    spec = importlib.util.spec_from_file_location("test_telegram", tool_path)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    print(f"Telegram test tool loaded OK from {tool_path}")


def test_overview_and_alert_delivery_status(tmp_path, monkeypatch):
    """Verify that KPI overview counts align with actual outbox delivery status."""
    db_file = tmp_path / "overview_delivery.db"
    _setup_db(db_file)
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Zone
    zone_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
        "timezone, categories, threshold, created_at) VALUES (?, 'local', ?, ?, ?, ?, ?, ?)",
        (zone_id, "Zone A",
         '{"type":"Polygon","coordinates":[[[0,0],[1,0],[1,1],[0,1],[0,0]]]}',
         "UTC", '["fire"]', 0.5, now))

    # Event
    event_id = str(uuid.uuid4())
    brief = json.dumps({"headline": "Test headline", "signal_count": 1,
                        "origins": [], "last_material_change": True, "material_reason": "initial",
                        "place": None})
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (event_id, 1, "local", "fire", "high", 0.8,
         "88589c9847fffff", "87589c984ffffff", "exact", brief, "active",
         now, now))
    conn.execute(
        "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
        "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (event_id, 1, "local", "fire", "high", 0.8, "87589c984ffffff",
         "active", now, now))

    # Alert 1: SSE delivered (sent_at set → counts as delivered)
    alert_id_1 = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO alerts (alert_id, event_id, version, zone_id, channel, created_at) "
        "VALUES (?,?,1,?,'sse',?)",
        (alert_id_1, event_id, zone_id, now))
    conn.execute(
        "INSERT INTO outbox (alert_id, attempts, next_attempt_at, sent_at, last_error) "
        "VALUES (?,1,'2027-01-01',?,NULL)",
        (alert_id_1, now))

    # Alert 2: Telegram pending (no sent_at → counts as pending)
    alert_id_2 = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO alerts (alert_id, event_id, version, zone_id, channel, created_at) "
        "VALUES (?,?,1,?,'telegram',?)",
        (alert_id_2, event_id, zone_id, now))
    conn.execute(
        "INSERT INTO outbox (alert_id, attempts, next_attempt_at, sent_at, last_error) "
        "VALUES (?,0,'2027-01-01',NULL,NULL)",
        (alert_id_2,))

    conn.commit()
    conn.close()

    # Run via API client (authenticated viewer)
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    from app.main import app
    client = _make_viewer_client(db_file, monkeypatch)

    # Check overview
    resp = client.get("/v1/overview")
    assert resp.status_code == 200
    data = resp.json()
    # alerts_24h should be 2 (two alerts within last 24h)
    assert data["alerts_24h"] == 2, f"Expected 2 alert_24h, got {data['alerts_24h']}"
    # review_pending should be 0 (no events in review band)
    assert data["review_pending"] == 0
    # telegram_sent_24h should be 0 (pending, not sent)
    assert data["telegram_sent_24h"] == 0, f"Expected 0 telegram_sent_24h, got {data['telegram_sent_24h']}"
    # telegram_failed_24h should be 0 (pending, not failed)
    assert data["telegram_failed_24h"] == 0, f"Expected 0 telegram_failed_24h, got {data['telegram_failed_24h']}"

    # Check alerts list
    resp2 = client.get("/v1/alerts?limit=10")
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert len(data2["alerts"]) == 1  # one alert group (event_id + version)

    # sse sent (1/2 total alerts) + telegram pending → mixed delivery → "partial"
    assert data2["alerts"][0]["delivery_status"] == "partial"

    # Channel breakdown must match the seeded outbox state
    sse_chan = [c for c in data2["alerts"][0]["channels"] if c["channel"] == "sse"][0]
    assert sse_chan["sent_count"] == 1
    assert sse_chan["pending_count"] == 0
    assert sse_chan["failed_count"] == 0
    tg_chan = [c for c in data2["alerts"][0]["channels"] if c["channel"] == "telegram"][0]
    assert tg_chan["sent_count"] == 0
    assert tg_chan["pending_count"] == 1
    assert tg_chan["failed_count"] == 0
