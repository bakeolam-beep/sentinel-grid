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
    """Return a connection with row_factory=sqlite3.Row."""
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _enqueue_signals(conn, entries):
    """Insert signal rows directly. entries: list of dicts with
    signal_id, text, h3_r7, h3_r8, category, geo_precision, lat, lon,
    external_id, source_id, source_type, ingested_at. Returns signal ids."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ids = []
    for e in entries:
        sid = e.get("signal_id") or str(__import__("uuid").uuid4())
        conn.execute(
            "INSERT INTO signals (signal_id, tenant_id, source_id, source_type, "
            "external_id, text, language, lat, lon, geo_precision, published_at, "
            "ingested_at, status, h3_r7, h3_r8, category, category_confidence) "
            "VALUES (?, 'local', ?, ?, ?, ?, 'und', ?, ?, ?, ?, ?, 'done', ?, ?, ?, ?)",
            (sid, e.get("source_id", "report-form"), e.get("source_type", "report"),
             e.get("external_id", sid), e.get("text", ""), e.get("lat"),
             e.get("lon"), e.get("geo_precision", "exact"), now, now,
             e.get("h3_r7"), e.get("h3_r8"), e.get("category", "other"),
             e.get("category_confidence", 0.5)))
        ids.append(sid)
    conn.commit()
    return ids


def _create_event(conn, *, category="fire", state="active", h3_r7="87589c984ffffff",
                  h3_r8="88589c9847fffff", version=1):
    """Insert an events + event_index row directly. Returns event_id."""
    import uuid
    from datetime import datetime, timezone
    event_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    brief = json.dumps({"headline": f"{category} (conf 0.50, 1 signal, 1 origin)",
                        "signal_count": 1, "origin_count": 1,
                        "origins": [], "signal_ids": [],
                        "last_material_change": True, "material_reason": "initial",
                        "place": None})
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (event_id, version, "local", category, "high", 0.5, h3_r8, h3_r7,
         "exact", brief, state, now, now))
    conn.execute(
        "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
        "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (event_id, version, "local", category, "high", 0.5, h3_r7, state, now, now))
    conn.commit()
    return event_id


def _add_signal_to_event(conn, event_id, signal_id):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO event_signals (signal_id, event_id, origin_group, added_at) "
        "VALUES (?,?,?,?)",
        (signal_id, event_id, signal_id, now))
    conn.commit()


def _make_user(conn, email: str, password: str, role: str) -> str:
    import uuid
    from datetime import datetime, timezone
    user_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (user_id, email, auth.hash_password(password), role,
         datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.commit()
    return user_id


def _make_client(db_file: Path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    return TestClient(app)


def _login(client, email, password):
    return client.post("/v1/auth/login",
                       json={"email": email, "password": password},
                       headers={"X-Requested-With": "XMLHttpRequest"})


def _viewer_client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = _connect(db_file)
    _make_user(conn, "viewer@test.local", "testpw", "viewer")
    conn.close()
    client = _make_client(db_file, monkeypatch)
    _login(client, "viewer@test.local", "testpw")
    return client


def _analyst_client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = _connect(db_file)
    _make_user(conn, "analyst@test.local", "testpw", "analyst")
    conn.close()
    client = _make_client(db_file, monkeypatch)
    _login(client, "analyst@test.local", "testpw")
    return client


def _admin_client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = _connect(db_file)
    _make_user(conn, "admin@test.local", "testpw", "admin")
    conn.close()
    client = _make_client(db_file, monkeypatch)
    _login(client, "admin@test.local", "testpw")
    return client


def _create_zone_with_cell(conn, name="Zone A"):
    import uuid
    from datetime import datetime, timezone
    zone_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    h3_r7 = "87589c984ffffff"
    conn.execute(
        "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
        "timezone, categories, threshold, created_at) VALUES (?, 'local', ?, ?, ?, ?, ?, ?)",
        (zone_id, name, '{"type":"Polygon","coordinates":[[[0,0],[1,0],[1,1],[0,1],[0,0]]]}',
         "UTC", '["fire"]', 0.5, now))
    conn.execute(
        "INSERT INTO zone_cells (zone_id, h3_r7) VALUES (?, ?)",
        (zone_id, h3_r7))
    conn.commit()
    return zone_id


import json


def test_get_events_requires_auth(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    with _make_client(db_file, monkeypatch) as client:
        resp = client.get("/v1/events")
        assert resp.status_code == 401
        assert resp.json()["code"] == "not_authenticated"


def test_get_events_viewer_can_list(tmp_path, monkeypatch):
    with _viewer_client(tmp_path, monkeypatch) as client:
        resp = client.get("/v1/events")
        assert resp.status_code == 200
        assert "events" in resp.json()


def test_get_events_default_active_only(tmp_path, monkeypatch):
    with _viewer_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        _create_event(conn, category="fire", state="active")
        _create_event(conn, category="fire", state="active")
        _create_event(conn, category="fire", state="rejected")
        conn.close()
        resp = client.get("/v1/events")
        assert resp.status_code == 200
        assert len(resp.json()["events"]) == 2
        resp = client.get("/v1/events?state=rejected")
        assert len(resp.json()["events"]) == 1
        resp = client.get("/v1/events?state=all")
        assert len(resp.json()["events"]) == 3


def test_get_events_filter_category(tmp_path, monkeypatch):
    with _viewer_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        _create_event(conn, category="fire", state="active")
        _create_event(conn, category="accident", state="active")
        conn.close()
        resp = client.get("/v1/events?category=fire")
        assert resp.status_code == 200
        assert len(resp.json()["events"]) == 1
        assert resp.json()["events"][0]["category"] == "fire"


def test_get_events_filter_zone(tmp_path, monkeypatch):
    with _viewer_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        zone_id = _create_zone_with_cell(conn)
        _create_event(conn, category="fire", h3_r7="87589c984ffffff")
        _create_event(conn, category="fire", h3_r7="87589c986ffffff")
        conn.close()
        resp = client.get(f"/v1/events?zone_id={zone_id}")
        assert resp.status_code == 200
        assert len(resp.json()["events"]) == 1


def test_get_events_limit_validated(tmp_path, monkeypatch):
    with _viewer_client(tmp_path, monkeypatch) as client:
        resp = client.get("/v1/events?limit=0")
        assert resp.status_code == 400
        assert resp.json()["code"] == "invalid_limit"
        resp = client.get("/v1/events?limit=1001")
        assert resp.status_code == 400
        assert resp.json()["code"] == "invalid_limit"
        resp = client.get("/v1/events?limit=50")
        assert resp.status_code == 200


def test_get_events_invalid_state(tmp_path, monkeypatch):
    with _viewer_client(tmp_path, monkeypatch) as client:
        resp = client.get("/v1/events?state=bogus")
        assert resp.status_code == 400
        assert resp.json()["code"] == "invalid_state"


def test_get_event_detail_requires_auth(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    with _make_client(db_file, monkeypatch) as client:
        resp = client.get("/v1/events/nonexistent")
        assert resp.status_code == 401


def test_get_event_detail_returns_versions_signals_reviews(tmp_path, monkeypatch):
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn)
        signal_ids = _enqueue_signals(conn, [
            {"signal_id": "sig-1", "text": "fire report", "lat": 6.5, "lon": 3.4,
             "geo_precision": "exact", "category": "fire"}
        ])
        _add_signal_to_event(conn, event_id, signal_ids[0])
        from pipeline import events
        events.review_event(conn, event_id, "analyst-user-id", "confirm",
                            note="looks good")
        conn.close()
        resp = client.get(f"/v1/events/{event_id}")
        assert resp.status_code == 200
        body = resp.json()
        assert "event" in body
        assert "versions" in body
        assert "signals" in body
        assert "reviews" in body
        assert len(body["versions"]) >= 1
        assert len(body["signals"]) == 1
        assert len(body["reviews"]) == 1


def test_get_event_detail_404(tmp_path, monkeypatch):
    with _viewer_client(tmp_path, monkeypatch) as client:
        resp = client.get("/v1/events/nonexistent-event-id")
        assert resp.status_code == 404
        assert resp.json()["code"] == "event_not_found"


def test_review_confirm_keeps_active(tmp_path, monkeypatch):
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="active")
        conn.close()
        resp = client.post(f"/v1/events/{event_id}/review",
                           json={"action": "confirm", "note": "confirmed"},
                           headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["state"] == "active"
        conn = _connect(tmp_path / "test.db")
        rows = conn.execute(
            "SELECT * FROM audit_log WHERE action='event.review.confirm' "
            "AND target=?", (event_id,)).fetchall()
        assert len(rows) == 1
        conn.close()


def test_review_reject_changes_state(tmp_path, monkeypatch):
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="active")
        conn.close()
        resp = client.post(f"/v1/events/{event_id}/review",
                           json={"action": "reject", "note": "bad"},
                           headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["state"] == "rejected"
        conn = _connect(tmp_path / "test.db")
        ev = conn.execute(
            "SELECT state FROM events WHERE event_id=? ORDER BY version DESC LIMIT 1",
            (event_id,)).fetchone()
        ei = conn.execute(
            "SELECT state FROM event_index WHERE event_id=?", (event_id,)).fetchone()
        assert ev["state"] == "rejected"
        assert ei["state"] == "rejected"
        conn.close()


def test_review_resolve_changes_state(tmp_path, monkeypatch):
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="active")
        conn.close()
        resp = client.post(f"/v1/events/{event_id}/review",
                           json={"action": "resolve", "note": "done"},
                           headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["state"] == "resolved"
        conn = _connect(tmp_path / "test.db")
        ev = conn.execute(
            "SELECT state FROM events WHERE event_id=? ORDER BY version DESC LIMIT 1",
            (event_id,)).fetchone()
        assert ev["state"] == "resolved"
        conn.close()


def test_review_requires_analyst_or_admin(tmp_path, monkeypatch):
    with _viewer_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="active")
        conn.close()
        resp = client.post(f"/v1/events/{event_id}/review",
                           json={"action": "reject"},
                           headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 403


def test_review_requires_csrf(tmp_path, monkeypatch):
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="active")
        conn.close()
        resp = client.post(f"/v1/events/{event_id}/review",
                           json={"action": "reject"})
        assert resp.status_code == 403


def test_review_unknown_event_404(tmp_path, monkeypatch):
    with _analyst_client(tmp_path, monkeypatch) as client:
        resp = client.post("/v1/events/nonexistent-event-id/review",
                           json={"action": "reject"},
                           headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 404
        assert resp.json()["code"] == "event_not_found"


def test_review_merged_event_400(tmp_path, monkeypatch):
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="merged")
        conn.close()
        resp = client.post(f"/v1/events/{event_id}/review",
                            json={"action": "reject"},
                            headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 400
        assert resp.json()["code"] == "event_not_reviewable"


def test_get_event_detail_brief_parsed_place(tmp_path, monkeypatch):
    """GET /v1/events/{id} must return event.brief as a parsed dict with place."""
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        import uuid as _uuid
        event_id = str(_uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        brief = json.dumps({"place": "Aboncourt-sur-Seille, Moselle, Grand Est",
                            "signal_count": 1, "origin_count": 1, "origins": []})
        conn.execute(
            "INSERT INTO events (event_id, version, tenant_id, category, severity, "
            "confidence, h3_r8, h3_r7, location_precision, brief, state, "
            "first_seen_at, last_updated_at) VALUES (?, 1, 'local', 'fire', 'high', 0.5, "
            "'88589c9847fffff', '87589c984ffffff', 'exact', ?, 'active', ?, ?)",
            (event_id, brief, now, now))
        conn.execute(
            "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
            "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
            "VALUES (?, 1, 'local', 'fire', 'high', 0.5, '87589c984ffffff', 'active', ?, ?)",
            (event_id, now, now))
        conn.commit()
        conn.close()
        resp = client.get(f"/v1/events/{event_id}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "event" in body
        ev = body["event"]
        assert isinstance(ev["brief"], dict), "brief must be parsed into a dict"
        assert ev["brief"]["place"] == "Aboncourt-sur-Seille, Moselle, Grand Est"


def test_review_can_be_repeated_to_change_state(tmp_path, monkeypatch):
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="active")
        conn.close()
        resp = client.post(f"/v1/events/{event_id}/review",
                           json={"action": "reject", "note": "bad"},
                           headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 200
        resp = client.post(f"/v1/events/{event_id}/review",
                           json={"action": "confirm", "note": "ok"},
                           headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["state"] == "active"
        conn = _connect(tmp_path / "test.db")
        rows = conn.execute(
            "SELECT action FROM audit_log WHERE target=? AND action LIKE 'event.review.%' "
            "ORDER BY id",
            (event_id,)).fetchall()
        assert [r["action"] for r in rows] == ["event.review.reject", "event.review.confirm"]
        conn.close()


def test_review_invalid_action_400(tmp_path, monkeypatch):
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="active")
        conn.close()
        resp = client.post(f"/v1/events/{event_id}/review",
                           json={"action": "bogus"},
                           headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 400
        assert resp.json()["code"] == "invalid_action"


def test_audit_log_records_review(tmp_path, monkeypatch):
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="active")
        conn.close()
        client.post(f"/v1/events/{event_id}/review",
                    json={"action": "reject", "note": "bad"},
                    headers={"X-Requested-With": "XMLHttpRequest"})
        conn = _connect(tmp_path / "test.db")
        row = conn.execute(
            "SELECT action, target, detail FROM audit_log "
            "WHERE action='event.review.reject' AND target=?",
            (event_id,)).fetchone()
        assert row is not None
        assert row["target"] == event_id
        detail = json.loads(row["detail"])
        assert detail["version"] == 1
        conn.close()


def test_rejected_event_excluded_from_merging(tmp_path, monkeypatch):
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, category="fire", state="active")
        signal_ids = _enqueue_signals(conn, [
            {"signal_id": "sig-1", "text": "fire report", "lat": 6.5, "lon": 3.4,
             "geo_precision": "exact", "category": "fire"},
            {"signal_id": "sig-2", "text": "another fire nearby", "lat": 6.5, "lon": 3.4,
             "geo_precision": "exact", "category": "fire"},
        ])
        _add_signal_to_event(conn, event_id, signal_ids[0])
        from pipeline import events
        events.review_event(conn, event_id, "analyst-user-id", "reject",
                            note="bad")
        events.assign_to_event(
            conn,
            {"signal_id": "sig-2", "text": "another fire nearby",
             "category": "fire", "h3_r7": "87589c984ffffff", "h3_r8": "88589c9847fffff",
             "geo_precision": "exact", "ingested_at": "2026-01-01T00:00:00+00:00",
             "source_type": "report"})
        conn.commit()
        ev_count = conn.execute(
            "SELECT COUNT(*) AS c FROM events").fetchone()["c"]
        assert ev_count == 2
        first = conn.execute(
            "SELECT state FROM events WHERE event_id=?", (event_id,)).fetchone()["state"]
        assert first == "rejected"
        conn.close()


def test_event_outside_all_zones_still_stored_and_listed(tmp_path, monkeypatch):
    """Event outside any zone is still stored and listed; zone filter
    excludes it; no alert fires (outbox empty)."""
    db_file = tmp_path / "test.db"
    with _admin_client(tmp_path, monkeypatch) as client:
        conn = _connect(db_file)
        try:
            # Lagos zone covering lon 3.3-3.4, lat 6.5-6.6, threshold=0.65
            lagos_zone_id = str(uuid.uuid4())
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            conn.execute(
                "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
                "timezone, categories, threshold, created_at) VALUES (?, 'local', ?, ?, ?, ?, ?, ?)",
                (lagos_zone_id, "Lagos Zone",
                 '{"type":"Polygon","coordinates":[[[3.3,6.5],[3.4,6.5],[3.4,6.6],[3.3,6.6],[3.3,6.5]]]}',
                 "UTC", '["fire"]', 0.65, now),
            )
            conn.execute(
                "INSERT INTO zone_cells (zone_id, h3_r7) VALUES (?, ?)",
                (lagos_zone_id, "87589c984ffffff"),
            )
            # Abuja event far from Lagos zone
            abuja_event_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO events (event_id, version, tenant_id, category, severity, "
                "confidence, h3_r8, h3_r7, location_precision, brief, state, "
                "first_seen_at, last_updated_at) VALUES (?, 1, 'local', 'fire', 'high', 0.70, ?, ?, 'exact', ?, 'active', ?, ?)",
                (abuja_event_id, "8858aac6b7fffff", "8758aac6bffffff",
                 '{"headline":"fire (conf 0.70)"}', now, now),
            )
            conn.execute(
                "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
                "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
                "VALUES (?, 1, 'local', 'fire', 'high', 0.70, ?, 'active', ?, ?)",
                (abuja_event_id, "8758aac6bffffff", now, now),
            )
            # Signal + event_signals for Abuja event
            sig_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO signals (signal_id, tenant_id, source_id, source_type, "
                "external_id, text, language, lat, lon, geo_precision, published_at, "
                "ingested_at, status, h3_r7, h3_r8, category, category_confidence) "
                "VALUES (?, 'local', 't', 'report', ?, 'test fire', 'und', ?, ?, 'exact', ?, ?, 'done', ?, ?, 'fire', 0.5)",
                (sig_id, sig_id, 9.06, 7.45, now, now, "8758aac6bffffff", "8858aac6b7fffff"),
            )
            conn.execute(
                "INSERT INTO event_signals (signal_id, event_id, origin_group, added_at) "
                "VALUES (?, ?, ?, ?)",
                (sig_id, abuja_event_id, sig_id, now),
            )
            conn.commit()
        finally:
            conn.close()

        # Event IS present in active list (no zone filter)
        resp = client.get("/v1/events?state=active")
        assert resp.status_code == 200
        event_ids = [e["event_id"] for e in resp.json()["events"]]
        assert abuja_event_id in event_ids, f"Abuja event missing from active list: {event_ids}"

        # Event NOT present when filtered by Lagos zone
        resp = client.get(f"/v1/events?state=active&zone_id={lagos_zone_id}")
        assert resp.status_code == 200
        zone_event_ids = [e["event_id"] for e in resp.json()["events"]]
        assert abuja_event_id not in zone_event_ids, f"Abuja event should be excluded by Lagos zone filter"

        # No outbox rows (no alert fired - zone doesn't cover Abuja)
        conn = _connect(db_file)
        try:
            outbox_count = conn.execute("SELECT COUNT(*) AS c FROM outbox").fetchone()["c"]
            assert outbox_count == 0, f"expected 0 outbox rows, got {outbox_count}"
        finally:
            conn.close()


def test_events_limit_500_returns_200(tmp_path, monkeypatch):
    with _viewer_client(tmp_path, monkeypatch) as client:
        resp = client.get("/v1/events?state=active&limit=500")
        assert resp.status_code == 200
        data = resp.json()
        assert 'events' in data
        assert isinstance(data['events'], list)




def test_review_browser_like_payload_returns_200(tmp_path, monkeypatch):
    """POST /v1/events/{id}/review with browser-like headers and JSON body returns 200."""
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / 'test.db')
        event_id = _create_event(conn, state='active')
        conn.close()
        # browser-like: Content-Type header + json body with note (no double-stringify)
        resp = client.post(
            f"/v1/events/{event_id}/review",
            json={"action": "confirm", "note": "test"},
            headers={"X-Requested-With": "XMLHttpRequest", "Content-Type": "application/json"},
        )
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        body = resp.json()
        assert body['state'] == 'active'
        conn = _connect(tmp_path / 'test.db')
        rows = conn.execute(
            "SELECT action FROM audit_log WHERE target=? AND action='event.review.confirm'",
            (event_id,)).fetchall()
        assert len(rows) == 1
        conn.close()



def test_review_browser_like_payload_returns_200(tmp_path, monkeypatch):
    """POST /v1/events/{id}/review with browser-like headers and JSON body returns 200."""
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / 'test.db')
        event_id = _create_event(conn, state='active')
        conn.close()
        # browser-like: Content-Type header + json body with note (no double-stringify)
        resp = client.post(
            f"/v1/events/{event_id}/review",
            json={"action": "confirm", "note": "test"},
            headers={"X-Requested-With": "XMLHttpRequest", "Content-Type": "application/json"},
        )
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        body = resp.json()
        assert body['state'] == 'active'
        conn = _connect(tmp_path / 'test.db')
        rows = conn.execute(
            "SELECT action FROM audit_log WHERE target=? AND action='event.review.confirm'",
            (event_id,)).fetchall()
        assert len(rows) == 1
        conn.close()

def test_list_events_has_review_flag(tmp_path, monkeypatch):
    """list_events should include has_review boolean for each event."""
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="active")
        conn.close()
        resp = client.get("/v1/events?state=active&limit=50")
        assert resp.status_code == 200
        data = resp.json()
        ev = next((e for e in data["events"] if e["event_id"] == event_id), None)
        assert ev is not None
        assert 'has_review' in ev
        assert ev['has_review'] in (0, False)


def test_review_confirm_excludes_from_review_pending(tmp_path, monkeypatch):
    """Confirming an event via review should decrease review_pending and set has_review."""
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="active")  # confidence=0.5 in review band
        conn.close()

        resp0 = client.get("/v1/overview")
        assert resp0.status_code == 200
        pending0 = resp0.json()["review_pending"]

        resp = client.post(f"/v1/events/{event_id}/review",
                           json={"action": "confirm", "note": "ok"},
                           headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 200

        resp1 = client.get("/v1/overview")
        assert resp1.status_code == 200
        pending1 = resp1.json()["review_pending"]
        assert pending1 == pending0 - 1, f"Expected {pending0-1}, got {pending1}"

        resp2 = client.get("/v1/events?state=active&limit=50")
        assert resp2.status_code == 200
        ev = next((e for e in resp2.json()["events"] if e["event_id"] == event_id), None)
        assert ev is not None
        assert ev['has_review'] in (1, True)


def test_review_reject_sets_rejected_and_excludes(tmp_path, monkeypatch):
    """Rejecting an event sets state=rejected and excludes from review queue."""
    with _analyst_client(tmp_path, monkeypatch) as client:
        conn = _connect(tmp_path / "test.db")
        event_id = _create_event(conn, state="active")
        conn.close()

        resp = client.post(f"/v1/events/{event_id}/review",
                           json={"action": "reject", "note": "bad"},
                           headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 200
        assert resp.json()["state"] == "rejected"

        resp2 = client.get("/v1/events?state=active&limit=50")
        assert resp2.status_code == 200
        ev = next((e for e in resp2.json()["events"] if e["event_id"] == event_id), None)
        assert ev is None, "Rejected event should not be in active list"
