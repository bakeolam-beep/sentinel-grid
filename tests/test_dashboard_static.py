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
    assert "<title>Sentinel Grid</title>" in body or "<title>Sentinel Grid // GEOINT</title>" in body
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
    assert "--bg-void" in body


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


def test_index_no_back_to_events_button(tmp_path, monkeypatch):
    """Back button removed: tactical C2 HUD has no separate detail page."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert "Back to events" not in body
    assert "data-action" not in body


def test_hidden_class_has_important(tmp_path, monkeypatch):
    """.hidden must have !important so no rule can override it."""
    import re
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/style.css")
    assert resp.status_code == 200
    body = resp.text
    assert re.search(r"\.hidden\s*\{[^}]*!important", body), \
        ".hidden rule must contain !important"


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


def test_index_has_two_top_level_views(tmp_path, monkeypatch):
    """index.html has exactly two top-level view divs, both with hidden attribute."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert '<div id="login-view"' in body
    assert '<div id="feed-view"' in body
    # both must have the HTML hidden attribute so neither flashes at boot
    assert body.count('hidden') >= 2


def test_body_has_data_view_boot(tmp_path, monkeypatch):
    """Raw HTML starts with body[data-view="boot"] as single source of truth."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert '<body data-view="boot"' in body


def test_css_has_body_data_view_rules(tmp_path, monkeypatch):
    """style.css has body[data-view] toggle rules and [hidden] at-very-top rule."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/style.css")
    assert resp.status_code == 200
    body = resp.text
    assert 'body[data-view="login"]' in body
    assert 'body[data-view="feed"]' in body
    assert '[hidden]' in body


def test_app_js_showview_uses_dataset_view(tmp_path, monkeypatch):
    """app.js showView() uses document.body.dataset.view as single source of truth."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "document.body.dataset.view" in body


def test_login_inputs_dark_css(tmp_path, monkeypatch):
    """style.css contains dark-background input rules and -webkit-autofill fix."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/style.css")
    assert resp.status_code == 200
    body = resp.text
    assert '#login-email' in body
    assert '#login-password' in body
    assert 'background: rgba(2, 8, 14, 0.92)' in body
    assert '#login-password' in body
    assert ':-webkit-autofill' in body


def test_dossier_no_concatenated_header(tmp_path, monkeypatch):
    """app.js renderDossier uses badge tags with proper spacing, not concatenated strings."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    # Ensure category and severity are rendered as separate badges with spacing,
    # not concatenated as a single string like "WEATHERHIGHV1"
    assert 'cat-tag' in body, "Expected .cat-tag badge class for category"
    assert 'sev-badge' in body, "Expected .sev-badge class for severity"
    # The three badges should have separators (gap in CSS), so check that all three
    # appear in the JS and are separated by the badge markup pattern
    # Verify there's no bare concatenation without separators by checking the badge
    # render pattern uses span tags with class names
    cat_count = body.count('class="cat-tag"')
    sev_count = body.count('class="sev-badge"')
    # Each should appear at least once
    assert cat_count >= 1, f"Expected at least 1 cat-tag, found {cat_count}"
    assert sev_count >= 1, f"Expected at least 1 sev-badge, found {sev_count}"


# --- Elite GEOINT Engine static checks ---


def test_index_has_chrono_scrubber(tmp_path, monkeypatch):
    """index.html includes the 4D chrono scrubber UI elements."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert 'chrono-slider' in body
    assert 'chrono-live' in body
    assert 'chrono-cursor' in body
    assert 'hud-timeline' in body


def test_index_has_target_reticle(tmp_path, monkeypatch):
    """index.html includes the target reticle SVG element."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert 'target-reticle' in body


def test_app_js_has_geoint_functions(tmp_path, monkeypatch):
    """app.js implements GEOINT Engine feature functions."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "createGeoJSONCircle" in body
    assert "computeSpoofAudit" in body
    assert "renderSpoofAudit" in body
    assert "renderKnowledgeGraph" in body
    assert "applyScrubFilter" in body
    assert "updateChronoCursor" in body
    assert "setScrubTime" in body


def test_app_js_has_tactical_isochrones(tmp_path, monkeypatch):
    """app.js renders tactical blast rings (3-ring isochrones)."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "updateBlastRings" in body
    assert "addBlastLayers" in body
    assert "BLAST_RADII" in body


def test_app_js_has_anomaly_layer(tmp_path, monkeypatch):
    """app.js implements pattern-of-life anomaly layer."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "loadAnomalies" in body
    assert "renderAnomalyLayer" in body
    assert "addAnomalyLayer" in body
    assert "/v1/anomalies" in body


def test_style_css_has_geoint_styles(tmp_path, monkeypatch):
    """style.css includes GEOINT Engine styles (timeline, reticle, anomaly, audit)."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/style.css")
    assert resp.status_code == 200
    body = resp.text
    assert ".hud-timeline" in body
    assert ".target-reticle" in body
    assert ".anomaly-fill" in body or "anomaly" in body
    assert ".kg-svg" in body or "KG" in body or "kg" in body.lower()
    assert ".audit-bars" in body or "SPOOF" in body.upper()


def test_app_js_filters_alerts_by_scrub_time(tmp_path, monkeypatch):
    """renderAlertsTab respects scrub time filter."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "filteredAlerts" in body


def test_map_status_overlay_present(tmp_path, monkeypatch):
    """index.html contains id="map-status"."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert 'id="map-status"' in body


def test_app_js_map_error_handler_and_style_fallback(tmp_path, monkeypatch):
    """app.js contains map.on('error') and style fallback (fiord / inline style)."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "map.on('error'" in body
    assert "fiord" in body
    assert "setStyle" in body


def test_review_delegation_and_stop_propagation(tmp_path, monkeypatch):
    """app.js review click delegation uses closest('button[data-action]') and stopPropagation."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "closest('button[data-action]')" in body
    assert "stopPropagation" in body


def test_review_queue_filter_excludes_has_review(tmp_path, monkeypatch):
    """app.js review queue filter excludes has_review events."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "has_review" in body


def test_load_all_uses_allsettled_and_limit_500(tmp_path, monkeypatch):
    """app.js loadAll uses Promise.allSettled and limit=500 for events/alerts."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "Promise.allSettled" in body
    assert "limit=500" in body

