from pathlib import Path
p = Path('tests/test_dashboard_static.py')
s = p.read_text()

new_tests = '''

def _fetch_app_js(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    client = _make_client(db_file, monkeypatch)
    resp = client.get("/app.js")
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
    import re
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
    assert "e.has_review !== true" in body or "!e.has_review" in body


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
'''

assert s.rstrip().endswith('}')
s = s.rstrip() + '\n' + new_tests
p.write_text(s)
print('added static tests')