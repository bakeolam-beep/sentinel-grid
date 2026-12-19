"""Tests for the 4 source management endpoints."""
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from fastapi.testclient import TestClient

import pytest

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
from pipeline import auth

CSRF = {"X-Requested-With": "XMLHttpRequest"}


def _setup_db(db_file: Path):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        conn.close()


def _make_client(db_file, monkeypatch):
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    from app.main import app
    return TestClient(app)


def _login(client, email, password):
    return client.post("/v1/auth/login",
                       json={"email": email, "password": password},
                       headers=CSRF)


def _admin_client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (str(uuid.uuid4()), "admin@test.local", auth.hash_password("testpw"),
         "admin", datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.close()
    client = _make_client(db_file, monkeypatch)
    _login(client, "admin@test.local", "testpw")
    return client


def _viewer_client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (str(uuid.uuid4()), "viewer@test.local", auth.hash_password("testpw"),
         "viewer", datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.close()
    client = _make_client(db_file, monkeypatch)
    _login(client, "viewer@test.local", "testpw")
    return client


def test_post_source_requires_admin_403(tmp_path, monkeypatch):
    client = _viewer_client(tmp_path, monkeypatch)
    resp = client.post("/v1/sources",
                       json={"source_type": "rss", "config": {"url": "https://example.com/feed.xml"}},
                       headers=CSRF)
    assert resp.status_code == 403
    assert resp.json()["code"] == "forbidden"


def test_post_source_admin_creates_rss_source(tmp_path, monkeypatch):
    client = _admin_client(tmp_path, monkeypatch)
    resp = client.post("/v1/sources",
                       json={"source_type": "rss", "config": {"url": "https://example.com/feed.xml", "name": "Ex"}},
                       headers=CSRF)
    assert resp.status_code == 201
    body = resp.json()
    source_id = body.get("source_id", "")
    assert source_id == "rss:https://example.com/feed.xml", f"expected rss: URL, got {source_id}"
    assert body.get("source_type") == "rss"
    assert body.get("enabled") is True
    assert isinstance(body.get("config"), dict)


def test_post_source_same_url_is_idempotent(tmp_path, monkeypatch):
    db_file = tmp_path / "test2.db"
    _setup_db(db_file)
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (str(uuid.uuid4()), "admin@test.local", auth.hash_password("testpw"),
         "admin", datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.close()
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    from app.main import app
    client = TestClient(app)
    _login(client, "admin@test.local", "testpw")
    # First POST
    r1 = client.post("/v1/sources",
                     json={"source_type": "rss", "config": {"url": "https://example.com/feed.xml"}},
                     headers=CSRF)
    assert r1.status_code == 201
    sid = r1.json()["source_id"]
    # Second POST same URL
    r2 = client.post("/v1/sources",
                     json={"source_type": "rss", "config": {"url": "https://example.com/feed.xml"}},
                     headers=CSRF)
    assert r2.status_code == 201
    assert r2.json()["source_id"] == sid
    # Verify only 1 row in DB
    conn2 = sqlite3.connect(str(db_file), isolation_level=None)
    conn2.row_factory = sqlite3.Row
    c = conn2.execute("SELECT COUNT(*) AS c FROM sources WHERE source_id=?", (sid,)).fetchone()["c"]
    conn2.close()
    assert c == 1, f"expected 1 source row, got {c}"


def test_post_source_invalid_type_400(tmp_path, monkeypatch):
    client = _admin_client(tmp_path, monkeypatch)
    resp = client.post("/v1/sources",
                       json={"source_type": "bogus", "config": {"url": "https://example.com/feed.xml"}},
                       headers=CSRF)
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_source_type"


def test_post_source_missing_url_400(tmp_path, monkeypatch):
    client = _admin_client(tmp_path, monkeypatch)
    resp = client.post("/v1/sources",
                       json={"source_type": "rss", "config": {}},
                       headers=CSRF)
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_config"


def test_get_sources_requires_auth_401(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    from app.main import app
    client = TestClient(app)
    resp = client.get("/v1/sources")
    assert resp.status_code == 401
    assert resp.json()["code"] == "not_authenticated"


def test_get_sources_viewer_can_list(tmp_path, monkeypatch):
    client = _viewer_client(tmp_path, monkeypatch)
    resp = client.get("/v1/sources")
    assert resp.status_code == 200
    assert "sources" in resp.json()


def test_delete_source_admin_200(tmp_path, monkeypatch):
    client = _admin_client(tmp_path, monkeypatch)
    client.post("/v1/sources",
                json={"source_type": "rss", "config": {"url": "https://example.com/todelete.xml"}},
                headers=CSRF)
    resp = client.delete("/v1/sources/rss:https://example.com/todelete.xml", headers=CSRF)
    assert resp.status_code == 200
    assert resp.json()["deleted"] == "rss:https://example.com/todelete.xml"


def test_delete_source_unknown_404(tmp_path, monkeypatch):
    client = _admin_client(tmp_path, monkeypatch)
    resp = client.delete("/v1/sources/rss://nonexistent", headers=CSRF)
    assert resp.status_code == 404
    assert resp.json()["code"] == "source_not_found"


def test_patch_source_disable(tmp_path, monkeypatch):
    client = _admin_client(tmp_path, monkeypatch)
    client.post("/v1/sources",
                json={"source_type": "rss", "config": {"url": "https://example.com/disable.xml"}},
                headers=CSRF)
    resp = client.patch("/v1/sources/rss:https://example.com/disable.xml",
                        json={"enabled": False}, headers=CSRF)
    assert resp.status_code == 200
    assert resp.json()["enabled"] is False
    resp2 = client.get("/v1/sources")
    sources = resp2.json()["sources"]
    found = [s for s in sources if s["source_id"] == "rss:https://example.com/disable.xml"]
    assert len(found) == 1
    assert found[0]["enabled"] is False


def test_patch_source_enable(tmp_path, monkeypatch):
    client = _admin_client(tmp_path, monkeypatch)
    client.post("/v1/sources",
                json={"source_type": "rss", "config": {"url": "https://example.com/enable.xml"}},
                headers=CSRF)
    resp = client.patch("/v1/sources/rss:https://example.com/enable.xml",
                        json={"enabled": False}, headers=CSRF)
    assert resp.status_code == 200
    assert resp.json()["enabled"] is False
    resp2 = client.patch("/v1/sources/rss:https://example.com/enable.xml",
                         json={"enabled": True}, headers=CSRF)
    assert resp2.status_code == 200
    assert resp2.json()["enabled"] is True


def test_health_includes_sources_summary(tmp_path, monkeypatch):
    """Add 2 rss sources via API, then GET /health (public) → 200 with sources summary."""
    db_file = tmp_path / "test3.db"
    _setup_db(db_file)
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (str(uuid.uuid4()), "admin@test.local", auth.hash_password("testpw"),
         "admin", datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.close()
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    client = _admin_client(tmp_path, monkeypatch)
    # Create 2 RSS sources
    client.post("/v1/sources",
                json={"source_type": "rss", "config": {"url": "https://feed1.example.com/rss"}},
                headers=CSRF)
    client.post("/v1/sources",
                json={"source_type": "rss", "config": {"url": "https://feed2.example.com/rss"}},
                headers=CSRF)
    # GET /health - public endpoint
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert "sources" in body
    assert body["sources"].get("rss", {}).get("enabled_count") == 2
