import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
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


def _make_viewer_client(db_file, monkeypatch):
    conn = _connect(db_file)
    user_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    existing = conn.execute(
        "SELECT user_id FROM users WHERE email = 'viewer@test.local'").fetchone()
    if not existing:
        conn.execute(
            "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
            (user_id, "viewer@test.local", auth.hash_password("testpw"),
             "viewer", now))
        conn.commit()
    conn.close()
    client = _make_client(db_file, monkeypatch)
    client.post("/v1/auth/login",
                json={"email": "viewer@test.local", "password": "testpw"},
                headers={"X-Requested-With": "XMLHttpRequest"})
    return client


def _seed_signals_for_anomaly(conn, h3_r7, baseline_count, current_count, tag="a"):
    """Seed signals table for anomaly detection.
    baseline_count signals in (now-24h, now-6h]
    current_count signals in (now-1h, now]"""
    now = datetime.now(timezone.utc)
    # Baseline: 24h to 6h ago
    for i in range(baseline_count):
        t = now - timedelta(hours=24 - (i % 18))  # 18h window
        conn.execute(
            "INSERT INTO signals (signal_id, tenant_id, source_id, source_type, external_id, text, "
            "published_at, ingested_at, h3_r7, h3_r8, category, category_confidence) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), "local", "src-" + tag, "report",
             "ext-" + tag + "-" + str(i) + "-b", "test signal",
             t.isoformat(), t.isoformat(), h3_r7, "88589c9847fffff", "fire", 0.9))
    # Current: last 1h
    for i in range(current_count):
        t = now - timedelta(minutes=(i % 60))
        conn.execute(
            "INSERT INTO signals (signal_id, tenant_id, source_id, source_type, external_id, text, "
            "published_at, ingested_at, h3_r7, h3_r8, category, category_confidence) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), "local", "src-" + tag, "report",
             "ext-" + tag + "-" + str(i) + "-c", "test signal",
             t.isoformat(), t.isoformat(), h3_r7, "88589c9847fffff", "fire", 0.9))
    conn.commit()


# ---- tests ----

class TestAnomaliesAPI:
    def test_anomalies_endpoint_returns_expected_shape(self, monkeypatch, tmp_path):
        """GET /v1/anomalies with viewer returns 200 and anomalies list."""
        db_file = tmp_path / "anomalies_shape.db"
        _setup_db(db_file)
        client = _make_viewer_client(db_file, monkeypatch)
        resp = client.get("/v1/anomalies")
        assert resp.status_code == 200
        data = resp.json()
        assert "anomalies" in data
        assert isinstance(data["anomalies"], list)

    def test_telegram_test_endpoint_requires_admin(self, monkeypatch, tmp_path):
        """POST /v1/telegram/test requires admin role."""
        db_file = tmp_path / "anomalies_auth.db"
        _setup_db(db_file)
        conn = _connect(db_file)
        user_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn.execute(
            "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
            (user_id, "viewer@test.local", auth.hash_password("testpw"), "viewer", now))
        conn.commit()
        conn.close()
        monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
        monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
        from app.main import app
        from fastapi.testclient import TestClient
        client = TestClient(app)
        client.post("/v1/auth/login",
                    json={"email": "viewer@test.local", "password": "testpw"},
                    headers={"X-Requested-With": "XMLHttpRequest"})
        resp = client.post("/v1/telegram/test")
        assert resp.status_code in (403, 401, 400)

    def test_list_alerts_channel_counts_match_outbox(self, monkeypatch, tmp_path):
        """Test that alerts endpoint channel counts derive from outbox."""
        db_file = tmp_path / "anomalies_alerts.db"
        _setup_db(db_file)
        conn = _connect(db_file)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        # Create viewer user
        conn.execute(
            "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
            ("user-id", "viewer@test.local", auth.hash_password("testpw"), "viewer", now))
        # Create zone
        zone_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
            "timezone, categories, threshold, created_at) VALUES (?, 'local', ?, ?, ?, ?, ?, ?)",
            (zone_id, "Zone A",
             '{"type":"Polygon","coordinates":[[[0,0],[1,0],[1,1],[0,1],[0,0]]]}',
             "UTC", '["fire"]', 0.5, now))
        # Create event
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
            "VALUES (?,0,'2027-01-01 00:00:00',NULL,'rate limit')",
            (alert_id_2,))
        conn.commit()
        conn.close()

        client = _make_viewer_client(db_file, monkeypatch)
        resp = client.get("/v1/alerts?limit=10")
        assert resp.status_code == 200
        data = resp.json()
        assert "alerts" in data
        assert len(data["alerts"]) == 1
        # Channel 1: SSE delivered
        sse_chan = [c for c in data["alerts"][0]["channels"] if c["channel"] == "sse"][0]
        assert sse_chan["sent_count"] == 1
        assert sse_chan["pending_count"] == 0
        # Channel 2: Telegram pending
        tg_chan = [c for c in data["alerts"][0]["channels"] if c["channel"] == "telegram"][0]
        assert tg_chan["pending_count"] == 1
        assert tg_chan["sent_count"] == 0


class TestAnomalyDetection:
    def test_anomaly_detection_threshold_logic(self, tmp_path):
        """Test detect_anomalies returns anomaly when baseline >= 5 and current < 0.3*baseline."""
        from pipeline.anomalies import detect_anomalies
        db_file = tmp_path / "anomalies_logic.db"
        _setup_db(db_file)
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        try:
            h3_r7 = "87589c984ffffff"
            # baseline_avg = 120/24 = 5.0 (>= 5)
            # current_hourly = 1 (< 0.3 * 5.0 = 1.5) -> anomaly
            _seed_signals_for_anomaly(conn, h3_r7, baseline_count=120, current_count=1)
            anomalies = detect_anomalies(conn)
            assert len(anomalies) == 1
            assert anomalies[0]["h3_r7"] == h3_r7
            assert anomalies[0]["baseline_hourly"] == 5.0
            assert anomalies[0]["current_hourly"] == 1
            assert anomalies[0]["drop_ratio"] < 0.3
        finally:
            conn.close()

    def test_no_anomaly_when_baseline_below_threshold(self, tmp_path):
        """No anomaly when baseline_avg < 5."""
        from pipeline.anomalies import detect_anomalies
        db_file = tmp_path / "anomalies_no_baseline.db"
        _setup_db(db_file)
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        try:
            h3_r7 = "87589c984ffffff"
            # baseline_avg = 100/24 ≈ 4.17 (< 5)
            _seed_signals_for_anomaly(conn, h3_r7, baseline_count=100, current_count=0)
            anomalies = detect_anomalies(conn)
            assert len(anomalies) == 0
        finally:
            conn.close()

    def test_no_anomaly_when_current_above_threshold(self, tmp_path):
        """No anomaly when current >= 0.3 * baseline."""
        from pipeline.anomalies import detect_anomalies
        db_file = tmp_path / "anomalies_no_current.db"
        _setup_db(db_file)
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        try:
            h3_r7 = "87589c984ffffff"
            # baseline_avg = 120/24 = 5.0 (>= 5)
            # current_hourly = 2 (>= 0.3 * 5.0 = 1.5) -> no anomaly
            _seed_signals_for_anomaly(conn, h3_r7, baseline_count=120, current_count=2)
            anomalies = detect_anomalies(conn)
            assert len(anomalies) == 0
        finally:
            conn.close()

    def test_anomaly_drop_ratio_calculation(self, tmp_path):
        """Test drop_ratio = current / baseline (rounded)."""
        from pipeline.anomalies import detect_anomalies
        db_file = tmp_path / "anomalies_drop.db"
        _setup_db(db_file)
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        try:
            h3_r7 = "87589c984ffffff"
            # baseline_avg = 240/24 = 10.0
            # current = 2 -> drop_ratio = 2/10 = 0.2
            _seed_signals_for_anomaly(conn, h3_r7, baseline_count=240, current_count=2)
            anomalies = detect_anomalies(conn)
            assert len(anomalies) == 1
            assert anomalies[0]["drop_ratio"] == 0.2
        finally:
            conn.close()

    def test_multiple_cells_sorted_by_drop_ratio(self, tmp_path):
        """Multiple h3 cells returned, sorted by drop_ratio ascending."""
        from pipeline.anomalies import detect_anomalies
        db_file = tmp_path / "anomalies_multi.db"
        _setup_db(db_file)
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        try:
            # Cell A: baseline=10, current=1 -> drop=0.1
            # Cell B: baseline=10, current=2 -> drop=0.2
            _seed_signals_for_anomaly(conn, "87589c984fffffe", baseline_count=240, current_count=1, tag="A")
            _seed_signals_for_anomaly(conn, "87589c984fffffff", baseline_count=240, current_count=2, tag="B")
            anomalies = detect_anomalies(conn)
            assert len(anomalies) == 2
            assert anomalies[0]["drop_ratio"] <= anomalies[1]["drop_ratio"]
        finally:
            conn.close()

    def test_anomaly_includes_center_and_polygon(self, tmp_path):
        """Anomaly includes center and h3_polygon when h3 library available."""
        from pipeline.anomalies import detect_anomalies
        db_file = tmp_path / "anomalies_geo.db"
        _setup_db(db_file)
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        try:
            h3_r7 = "87589c984ffffff"
            _seed_signals_for_anomaly(conn, h3_r7, baseline_count=120, current_count=1)
            anomalies = detect_anomalies(conn)
            assert len(anomalies) == 1
            a = anomalies[0]
            # center is optional (depends on h3 lib availability)
            if "center" in a:
                assert "lat" in a["center"]
                assert "lon" in a["center"]
            if "h3_polygon" in a:
                assert a["h3_polygon"]["type"] == "Polygon"
                assert len(a["h3_polygon"]["coordinates"][0]) > 0
        finally:
            conn.close()