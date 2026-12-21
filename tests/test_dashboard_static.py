import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from fastapi.testclient import TestClient

import pytest

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
from pipeline import auth


def _setup_db(db_file: Path):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.close()


def _fresh_db(tmp_path):
    db_file = tmp_path / "dashboard.db"
    _setup_db(db_file)
    import uuid
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (str(uuid.uuid4()), "admin@test.local", auth.hash_password("testpw"),
         "admin", datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.commit()
    conn.close()
    return db_file


def _make_client(db_file, monkeypatch):
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    from app.main import app
    return TestClient(app)


def test_root_returns_html(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    body = resp.text
    assert "<title>Sentinel Grid</title>" in body
    assert "icon-sprite" in body
    assert "<svg" in body


def test_app_js_served(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    assert "javascript" in resp.headers["content-type"]
    body = resp.text
    assert "checkAuth" in body
    assert "api(" in body


def test_style_css_served(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/style.css")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/css")
    body = resp.text
    assert ":root" in body
    assert "--bg-base" in body


def test_api_routes_still_work_after_static_mount(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    # Login (CSRF header required)
    resp = client.post("/v1/auth/login",
                       json={"email": "admin@test.local", "password": "testpw"},
                       headers={"X-Requested-With": "XMLHttpRequest"})
    assert resp.status_code == 200
    # Health
    resp = client.get("/health")
    assert resp.status_code == 200
    # GET /v1/events without auth -> 401 (route exists, not shadowed by static mount)
    client2 = _make_client(db_file, monkeypatch)
    resp = client2.get("/v1/events")
    assert resp.status_code == 401


def test_index_has_tabs_and_kpi_strip(tmp_path, monkeypatch):
    """Verify index.html has three tabs and KPI strip."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert 'data-tab="alerts"' in body
    assert 'data-tab="review"' in body
    assert 'data-tab="background"' in body
    assert "kpi-strip" in body
    assert "maplibre-gl" in body
    assert "bg-canvas" in body


def test_app_js_has_three_tab_renderers(tmp_path, monkeypatch):
    """Verify app.js has three-tab rendering functions."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "renderAlertsTab" in body
    assert "renderReviewTab" in body
    assert "renderBackgroundTab" in body
    assert "loadAll" in body
    assert "submitReview" in body
    assert "/v1/alerts" in body
    assert "/v1/overview" in body


def test_app_js_back_button_uses_delegation(tmp_path, monkeypatch):
    """Verify back button uses delegated listener on #detail-view."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    # index.html has static back button with data-action="back"
    html = client.get("/").text
    assert 'data-action="back"' in html
    # app.js has delegated click listener on detail-view
    assert "detail-view" in body
    assert 'data-action' in body


def test_style_css_has_kpi_and_tab_styles(tmp_path, monkeypatch):
    """Verify style.css has KPI strip and tab styles."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/style.css")
    assert resp.status_code == 200
    body = resp.text
    assert ".kpi-strip" in body
    assert ".kpi" in body
    assert ".tab-bar" in body
    assert ".alert-row" in body
    assert ".delivery-badge" in body
    assert ".tab-panel" in body
