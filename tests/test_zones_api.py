import sqlite3
from pathlib import Path
from fastapi.testclient import TestClient

from app.main import app

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"

LAGOS_SQUARE = {
    "type": "Polygon",
    "coordinates": [[[3.3, 6.5], [3.4, 6.5], [3.4, 6.6], [3.3, 6.6], [3.3, 6.5]]],
}

OTHER_SQUARE = {
    "type": "Polygon",
    "coordinates": [[[10.0, 20.0], [10.1, 20.0], [10.1, 20.1], [10.0, 20.1], [10.0, 20.0]]],
}


def _admin_client(tmp_path, monkeypatch):
    import sqlite3, uuid
    from pathlib import Path
    from datetime import datetime, timezone
    from pipeline import auth
    db_file = tmp_path / "test.db"
    conn = sqlite3.connect(db_file, isolation_level=None)
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    # Ensure v3 columns on signals table
    for col, coltype in [
        ("h3_r7","TEXT"),("h3_r8","TEXT"),("category","TEXT"),
        ("category_confidence","REAL"),("claimed_at","TEXT"),
        ("processed_at","TEXT"),("processing_duration_ms","INTEGER"),
        ("locate_duration_ms","INTEGER"),("classify_duration_ms","INTEGER"),
        ("location_source","TEXT"),("uncertainty_radius_m","INTEGER"),
        ("classification_basis","TEXT"),("processor_version","TEXT"),
    ]:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(signals)")}
        if col not in cols:
            conn.execute(f"ALTER TABLE signals ADD COLUMN {col} {coltype}")
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (str(uuid.uuid4()), "admin@test.local", auth.hash_password("testpw"),
         "admin", datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.close()
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    from fastapi.testclient import TestClient
    from app.main import app
    client = TestClient(app)
    r = client.post("/v1/auth/login",
                    json={"email":"admin@test.local","password":"testpw"},
                    headers={"X-Requested-With":"XMLHttpRequest"})
    assert r.status_code == 200, f"login failed: {r.status_code} {r.text}"
    return client


def _login(client, email, password):
    return client.post("/v1/auth/login",
                       json={"email": email, "password": password},
                       headers={"X-Requested-With": "XMLHttpRequest"})


def _setup_db(db_file: Path):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        conn.close()


def _client(monkeypatch, tmp_path):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    return TestClient(app)


def test_post_zone_returns_201_with_zone_id(tmp_path, monkeypatch):
    with _admin_client(tmp_path, monkeypatch) as client:
        resp = client.post("/v1/zones", json={
            "name": "Lagos", "polygon_geojson": LAGOS_SQUARE,
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 201
        body = resp.json()
        assert body["zone_id"]
        assert body["cell_count"] > 0


def test_post_zone_rejects_oversized(tmp_path, monkeypatch):
    with _admin_client(tmp_path, monkeypatch) as client:
        big = {
            "type": "Polygon",
            "coordinates": [[[0, 0], [2.0, 0], [2.0, 2.0], [0, 2.0], [0, 0]]],
        }
        resp = client.post("/v1/zones", json={"name": "Big", "polygon_geojson": big},
                          headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 400
        assert resp.json()["code"] == "zone_too_large"


def test_post_zone_rejects_invalid_threshold(tmp_path, monkeypatch):
    with _admin_client(tmp_path, monkeypatch) as client:
        resp = client.post("/v1/zones", json={
            "name": "Lagos", "polygon_geojson": LAGOS_SQUARE, "threshold": 1.5,
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 422


def test_post_zone_rejects_nan_threshold(tmp_path, monkeypatch):
    with _admin_client(tmp_path, monkeypatch) as client:
        resp = client.post(
            "/v1/zones",
            content=b'{"name":"Lagos","polygon_geojson":{"type":"Polygon","coordinates":[[[3.3,6.5],[3.4,6.5],[3.4,6.6],[3.3,6.6],[3.3,6.5]]]},"threshold":NaN}',
            headers={"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"},
        )
        assert resp.status_code == 422


def test_post_zone_with_valid_timezone_returns_201(tmp_path, monkeypatch):
    with _admin_client(tmp_path, monkeypatch) as client:
        resp = client.post("/v1/zones", json={
            "name": "Lagos", "polygon_geojson": LAGOS_SQUARE, "timezone": "Africa/Lagos",
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 201
        assert resp.json()["timezone"] == "Africa/Lagos"


def test_get_zones_empty_returns_empty_list(tmp_path, monkeypatch):
    with _admin_client(tmp_path, monkeypatch) as client:
        resp = client.get("/v1/zones")
        assert resp.status_code == 200
        assert resp.json() == {"zones": []}


def test_get_zones_returns_created_zone(tmp_path, monkeypatch):
    with _admin_client(tmp_path, monkeypatch) as client:
        client.post("/v1/zones", json={"name": "Lagos", "polygon_geojson": LAGOS_SQUARE},
                   headers={"X-Requested-With": "XMLHttpRequest"})
        resp = client.get("/v1/zones")
        assert resp.status_code == 200
        zones = resp.json()["zones"]
        assert len(zones) == 1
        assert zones[0]["name"] == "Lagos"


def test_get_zones_with_lat_lon_returns_containing_only(tmp_path, monkeypatch):
    with _admin_client(tmp_path, monkeypatch) as client:
        client.post("/v1/zones", json={"name": "Lagos", "polygon_geojson": LAGOS_SQUARE},
                   headers={"X-Requested-With": "XMLHttpRequest"})
        client.post("/v1/zones", json={"name": "Other", "polygon_geojson": OTHER_SQUARE},
                   headers={"X-Requested-With": "XMLHttpRequest"})
        resp = client.get("/v1/zones", params={"lat": 6.5244, "lon": 3.3792})
        assert resp.status_code == 200
        zones = resp.json()["zones"]
        assert len(zones) == 1
        assert zones[0]["name"] == "Lagos"


def test_get_zones_with_only_lat_returns_400(tmp_path, monkeypatch):
    with _admin_client(tmp_path, monkeypatch) as client:
        resp = client.get("/v1/zones", params={"lat": 6.5})
        assert resp.status_code == 400
        assert resp.json()["code"] == "invalid_query"


def test_get_zone_detail_returns_200(tmp_path, monkeypatch):
    with _admin_client(tmp_path, monkeypatch) as client:
        create = client.post("/v1/zones", json={
            "name": "Lagos", "polygon_geojson": LAGOS_SQUARE,
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        zone_id = create.json()["zone_id"]
        resp = client.get(f"/v1/zones/{zone_id}")
        assert resp.status_code == 200
        body = resp.json()
        assert isinstance(body["polygon_geojson"], dict)
        assert body["name"] == "Lagos"


def test_get_zone_detail_404_for_unknown(tmp_path, monkeypatch):
    with _admin_client(tmp_path, monkeypatch) as client:
        resp = client.get("/v1/zones/nonexistent")
        assert resp.status_code == 404
        assert resp.json()["code"] == "zone_not_found"
