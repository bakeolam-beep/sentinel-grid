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
    with _client(monkeypatch, tmp_path) as client:
        resp = client.post("/v1/zones", json={
            "name": "Lagos", "polygon_geojson": LAGOS_SQUARE,
        })
        assert resp.status_code == 201
        body = resp.json()
        assert body["zone_id"]
        assert body["cell_count"] > 0


def test_post_zone_rejects_oversized(tmp_path, monkeypatch):
    with _client(monkeypatch, tmp_path) as client:
        big = {
            "type": "Polygon",
            "coordinates": [[[0, 0], [2.0, 0], [2.0, 2.0], [0, 2.0], [0, 0]]],
        }
        resp = client.post("/v1/zones", json={"name": "Big", "polygon_geojson": big})
        assert resp.status_code == 400
        assert resp.json()["code"] == "zone_too_large"


def test_post_zone_rejects_invalid_threshold(tmp_path, monkeypatch):
    with _client(monkeypatch, tmp_path) as client:
        resp = client.post("/v1/zones", json={
            "name": "Lagos", "polygon_geojson": LAGOS_SQUARE, "threshold": 1.5,
        })
        assert resp.status_code == 422


def test_post_zone_rejects_nan_threshold(tmp_path, monkeypatch):
    with _client(monkeypatch, tmp_path) as client:
        resp = client.post(
            "/v1/zones",
            content=b'{"name":"Lagos","polygon_geojson":{"type":"Polygon","coordinates":[[[3.3,6.5],[3.4,6.5],[3.4,6.6],[3.3,6.6],[3.3,6.5]]]},"threshold":NaN}',
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 422


def test_post_zone_with_valid_timezone_returns_201(tmp_path, monkeypatch):
    with _client(monkeypatch, tmp_path) as client:
        resp = client.post("/v1/zones", json={
            "name": "Lagos", "polygon_geojson": LAGOS_SQUARE, "timezone": "Africa/Lagos",
        })
        assert resp.status_code == 201
        assert resp.json()["timezone"] == "Africa/Lagos"


def test_get_zones_empty_returns_empty_list(tmp_path, monkeypatch):
    with _client(monkeypatch, tmp_path) as client:
        resp = client.get("/v1/zones")
        assert resp.status_code == 200
        assert resp.json() == {"zones": []}


def test_get_zones_returns_created_zone(tmp_path, monkeypatch):
    with _client(monkeypatch, tmp_path) as client:
        client.post("/v1/zones", json={"name": "Lagos", "polygon_geojson": LAGOS_SQUARE})
        resp = client.get("/v1/zones")
        assert resp.status_code == 200
        zones = resp.json()["zones"]
        assert len(zones) == 1
        assert zones[0]["name"] == "Lagos"


def test_get_zones_with_lat_lon_returns_containing_only(tmp_path, monkeypatch):
    with _client(monkeypatch, tmp_path) as client:
        client.post("/v1/zones", json={"name": "Lagos", "polygon_geojson": LAGOS_SQUARE})
        client.post("/v1/zones", json={"name": "Other", "polygon_geojson": OTHER_SQUARE})
        resp = client.get("/v1/zones", params={"lat": 6.5244, "lon": 3.3792})
        assert resp.status_code == 200
        zones = resp.json()["zones"]
        assert len(zones) == 1
        assert zones[0]["name"] == "Lagos"


def test_get_zones_with_only_lat_returns_400(tmp_path, monkeypatch):
    with _client(monkeypatch, tmp_path) as client:
        resp = client.get("/v1/zones", params={"lat": 6.5})
        assert resp.status_code == 400
        assert resp.json()["code"] == "invalid_query"


def test_get_zone_detail_returns_200(tmp_path, monkeypatch):
    with _client(monkeypatch, tmp_path) as client:
        create = client.post("/v1/zones", json={
            "name": "Lagos", "polygon_geojson": LAGOS_SQUARE,
        })
        zone_id = create.json()["zone_id"]
        resp = client.get(f"/v1/zones/{zone_id}")
        assert resp.status_code == 200
        body = resp.json()
        assert isinstance(body["polygon_geojson"], dict)
        assert body["name"] == "Lagos"


def test_get_zone_detail_404_for_unknown(tmp_path, monkeypatch):
    with _client(monkeypatch, tmp_path) as client:
        resp = client.get("/v1/zones/nonexistent")
        assert resp.status_code == 404
        assert resp.json()["code"] == "zone_not_found"
