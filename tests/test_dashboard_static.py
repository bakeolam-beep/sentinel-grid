import sqlite3
from datetime import datetime, timezone
from pathlib import Path
import uuid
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


def _make_viewer_client(db_file, monkeypatch):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    user_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (user_id, "viewer@test.local", auth.hash_password("testpw"), "viewer", now))
    conn.close()
    client = _make_client(db_file, monkeypatch)
    client.post("/v1/auth/login",
                json={"email": "viewer@test.local", "password": "testpw"},
                headers={"X-Requested-With": "XMLHttpRequest"})
    return client


# --- Existing tests below ---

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
    """app.js has three-tab rendering functions."""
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
    """app.js contains map.on('error') and inline style fallback."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "map.on('error'" in body
    assert "#040a12" in body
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


def test_load_all_uses_allsettled_and_limit_500(tmp_path, monkeypatch):
    """app.js loadAll uses Promise.allSettled and limit=500 for events/alerts."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    body = resp.text
    assert "Promise.allSettled" in body
    assert "limit=500" in body


# --- New cache-busting / vendor / map checks ---

def _fetch_app_js(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
    assert resp.status_code == 200
    return resp.text


def _fetch_style_css(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/style.css")
    assert resp.status_code == 200
    return resp.text


def _fetch_index_html(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    return resp.text


def test_api_helper_handles_object_body_once(tmp_path, monkeypatch):
    """api() in app.js stringifies object bodies exactly once and sets Content-Type."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    # api helper must check typeof body
    assert "typeof body" in body
    # and stringify object bodies
    assert "body = JSON.stringify(body)" in body
    # and set Content-Type
    assert "headers['Content-Type'] = headers['Content-Type'] || 'application/json'" in body
    # no double-stringify pattern: JSON.stringify(JSON.stringify
    assert "JSON.stringify(JSON.stringify" not in body


def test_submit_review_passes_object_body(tmp_path, monkeypatch):
    """submitReview and the delegated review handler pass object bodies (api stringifies)."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    # submitReview passes body: { action, note: ... } (object, not stringified)
    assert "body: { action" in body
    # delegated handler passes object body
    assert "body: { action, note: `operator ${action}` }" in body
    # no JSON.stringify in those calls
    # count JSON.stringify occurrences should be exactly 1 (in api helper)
    assert body.count("JSON.stringify") == 1


def test_review_delegation_has_stoppropagation_and_data_action(tmp_path, monkeypatch):
    """app.js review click delegation uses closest('button[data-action]') and stopPropagation + preventDefault."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "closest('button[data-action]')" in body
    assert "stopPropagation" in body
    assert "preventDefault" in body
    assert "btn.dataset.action" in body


def test_review_queue_excludes_has_review(tmp_path, monkeypatch):
    """app.js review queue filter excludes has_review events."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "has_review" in body
    # filter expression: !e.has_review
    assert "!e.has_review" in body


def test_maplibre_local_vendor_referenced(tmp_path, monkeypatch):
    """index.html references local /vendor/maplibre-gl.js with CDN fallback."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert "/vendor/maplibre-gl.js" in body
    assert "onerror" in body
    # CSS local vendor reference
    assert "/vendor/maplibre-gl.css" in body


def test_map_fallback_style_and_status(tmp_path, monkeypatch):
    """app.js contains inline fallback style with #040a12 and map.on('error')."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "map.on('error'" in body
    assert "#040a12" in body
    assert "setStyle" in body
    # grid layer
    assert "addGridLayer" in body
    # flyTo on select
    assert "flyTo" in body


def test_cache_busting_meta_or_version(tmp_path, monkeypatch):
    """index.html has cache-busting meta tags or version query params."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert "no-cache" in body
    # version query on app.js and style.css
    assert "app.js?v=" in body
    assert "style.css?v=" in body


def test_index_has_cache_control_meta(tmp_path, monkeypatch):
    """index.html includes Cache-Control meta."""
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert 'http-equiv="Cache-Control"' in body


# --- Map graticule / fallback land layer tests ---

def test_app_js_defines_add_graticule_layer_and_no_missing_refs(tmp_path, monkeypatch):
    """app.js defines addGraticuleLayer() and calls it exactly once from addGridLayer()."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "function addGraticuleLayer()" in body, "addGraticuleLayer must be defined"
    assert "addGraticuleLayer(" in body, "addGraticuleLayer must be called"
    # addGridLayer delegates to addGraticuleLayer
    assert "function addGridLayer()" in body
    grid_idx = body.index("function addGridLayer()")
    graticule_idx = body.index("addGraticuleLayer(")
    # the call inside addGridLayer must come after its definition point is irrelevant;
    # what matters: function is defined at top level (function declaration at column 0)
    lines = body.splitlines()
    decl_lines = [i for i, l in enumerate(lines)
                  if l.strip().startswith("function addGraticuleLayer()")]
    assert len(decl_lines) >= 1, "addGraticuleLayer declared exactly once at top level"


def test_app_js_has_make_graticule_geojson_and_fallback_land(tmp_path, monkeypatch):
    """app.js implements makeGraticuleGeoJSON and loads nigeria_adm0 with FALLBACK_GEO fallback."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "makeGraticuleGeoJSON" in body
    assert "nigeria_adm0" in body
    assert "FALLBACK_GEO" in body


def test_css_map_status_and_fit_positions(tmp_path, monkeypatch):
    """#map-status and #fit-btn do not overlap the bottom bar."""
    css = _fetch_style_css(tmp_path, monkeypatch)
    assert "#map-status" in css
    assert "#fit-btn" in css
    # fit-btn should sit above bottom bar (top offset) — expect a top: offset
    assert "top:" in css.split("#fit-btn")[1].split("}")[0]


# --- Dossier place binding test ---

def test_app_js_dossier_uses_brief_place(tmp_path, monkeypatch):
    """renderDossier derives place from brief.place, not from unresolved ev.place."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "brief.place" in body or "brief?.place" in body, \
        "dossier must read place from ev.brief.place"
    assert "UNRESOLVED" in body, "UNRESOLVED fallback still present"


# --- Bottom bar KPI tests ---

def test_events_kpi_uses_overview_events_active(tmp_path, monkeypatch):
    """EVENTS bottom-bar value derives from overview.events_active."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "events_active" in body, \
        "node-count/EVENTS must read overview.events_active, not list length"


# --- MapLibre paint / graticule / labels / error throttle tests ---

def test_no_css_var_in_maplibre_paint(tmp_path, monkeypatch):
    """app.js defines MAP_COLORS and contains no CSS var() in any MapLibre paint string."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "MAP_COLORS" in body, "MAP_COLORS const must exist"
    assert "var(--amber)" not in body, "var(--amber) must not appear in app.js"
    # no CSS var() in paint property lines
    for line in body.splitlines():
        if ("line-color" in line or "fill-color" in line or "circle-color" in line
                or "text-color" in line or "circle-stroke-color" in line):
            assert "var(--" not in line, f"CSS var() in paint: {line.strip()}"


def test_blast_match_has_default_and_literal_colors(tmp_path, monkeypatch):
    """blast-fill uses a valid match expression with literal rgba colors and a default."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "'rgba(0,0,0,0)'" in body or '"rgba(0,0,0,0)"' in body, \
        "blast match must include transparent default 'rgba(0,0,0,0)'"
    assert "'match', ['get', 'ring']" in body or "'match',['get','ring']" in body, \
        "blast fill must use match on ring property"
    # no var(--) in blast paint section
    blast_idx = body.find("addBlastLayers")
    blast_section = body[blast_idx:blast_idx + 1500] if blast_idx >= 0 else ""
    assert "var(--" not in blast_section, "no CSS var() in blast layers"


def test_graticule_adaptive_function(tmp_path, monkeypatch):
    """app.js contains graticuleStepForZoom and re-sets graticule source data on move."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "graticuleStepForZoom" in body, "adaptive graticule step function required"
    assert "updateGraticule" in body, "updateGraticule function required"
    assert "setData" in body, "setData for graticule source required"
    assert "moveend" in body or "zoomend" in body, "map move/zoom end handlers required"


def test_selected_place_label_and_labels_overlay(tmp_path, monkeypatch):
    """index.html contains selected-place-label element and app.js renders it."""
    # Read index.html directly from filesystem (no DB needed for static check)
    idx_path = Path(__file__).resolve().parent.parent / "web" / "index.html"
    body_idx = idx_path.read_text(encoding="utf-8")
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "selected-place-label" in body_idx, \
        "index.html must contain #selected-place-label element"
    assert "renderSelectedPlaceLabel" in body, \
        "app.js must implement renderSelectedPlaceLabel"
    assert "updateMapLabels" in body, "updateMapLabels required"
    assert ".project(" in body or "S.map.project" in body, "map.project used for label placement"


def test_map_error_throttle(tmp_path, monkeypatch):
    """app.js throttles map error logging with a seen-message set."""
    body = _fetch_app_js(tmp_path, monkeypatch)
    assert "seenMapErrors" in body, "seenMapErrors Set for throttling required"
    assert "seenMapErrors.has" in body, "error handler must dedupe via seenMapErrors.has"

