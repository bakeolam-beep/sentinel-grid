import sqlite3
from pathlib import Path
from fastapi.testclient import TestClient

import pytest

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
from pipeline import auth


def _setup_db(db_file: Path):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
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
    conn.close()


def _fresh_db(tmp_path):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    import uuid
    from datetime import datetime, timezone
    conn = sqlite3.connect(db_file, isolation_level=None)
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (str(uuid.uuid4()), "admin@test.local", auth.hash_password("testpw"),
         "admin", datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.close()
    return db_file


def _make_user(conn, email: str, password: str, role: str) -> str:
    """Create a user with given role, return user_id."""
    import uuid
    from datetime import datetime, timezone
    user_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (user_id, email, auth.hash_password(password), role,
         datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.commit()
    return user_id


def _login(client, email, password):
    return client.post("/v1/auth/login",
                       json={"email": email, "password": password},
                       headers={"X-Requested-With": "XMLHttpRequest"})


def _make_client(db_file, monkeypatch):
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    from app.main import app
    return TestClient(app)


def test_hash_and_verify_password():
    h = auth.hash_password("secret123")
    assert auth.verify_password("secret123", h)
    assert not auth.verify_password("wrong", h)


def test_seed_admin_creates_user(tmp_path, monkeypatch):
    import sys
    import os
    db_file = tmp_path / "seed.db"
    import sqlite3
    conn = sqlite3.connect(str(db_file))
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.close()
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setattr(sys, 'argv', ['seed_admin.py', 'admin@test.local', 'secret'])
    from db.seed_admin import main as seed_main  # import after setting env so DB_PATH uses temp DB
    seed_main()


def test_login_valid_credentials_sets_cookie(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    with _make_client(db_file, monkeypatch) as client:
        resp = _login(client, "admin@test.local", "testpw")
        assert resp.status_code == 200
        data = resp.json()
        assert data["email"] == "admin@test.local"
        assert data["role"] == "admin"
        assert "session" in client.cookies


def test_login_wrong_password_returns_401(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    with _make_client(db_file, monkeypatch) as client:
        resp = _login(client, "admin@test.local", "wrong")
        assert resp.status_code == 401
        assert resp.json()["code"] == "invalid_credentials"
        assert "session" not in client.cookies


def test_login_unknown_email_returns_401(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    with _make_client(db_file, monkeypatch) as client:
        resp = _login(client, "unknown@test.local", "testpw")
        assert resp.status_code == 401
        assert resp.json()["code"] == "invalid_credentials"


def test_login_missing_csrf_returns_403(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    with _make_client(db_file, monkeypatch) as client:
        resp = client.post("/v1/auth/login",
                           json={"email": "admin@test.local", "password": "testpw"})
        assert resp.status_code == 403
        assert resp.json()["code"] == "csrf_missing"


def test_me_authenticated_returns_user(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    with _make_client(db_file, monkeypatch) as client:
        _login(client, "admin@test.local", "testpw")
        resp = client.get("/v1/auth/me")
        assert resp.status_code == 200
        data = resp.json()
        assert data["email"] == "admin@test.local"
        assert data["role"] == "admin"


def test_me_unauthenticated_returns_401(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    with _make_client(db_file, monkeypatch) as client:
        resp = client.get("/v1/auth/me")
        assert resp.status_code == 401
        assert resp.json()["code"] == "not_authenticated"


def test_logout_clears_session_then_me_401(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    with _make_client(db_file, monkeypatch) as client:
        _login(client, "admin@test.local", "testpw")
        resp = client.post("/v1/auth/logout",
                           headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 200
        assert "session" not in client.cookies
        resp2 = client.get("/v1/auth/me")
        assert resp2.status_code == 401


def test_protected_zone_requires_auth_401(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    with _make_client(db_file, monkeypatch) as client:
        resp = client.get("/v1/zones")
        assert resp.status_code == 401
        assert resp.json()["code"] == "not_authenticated"


def test_protected_zone_requires_admin_403(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    import uuid
    from datetime import datetime, timezone
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
        (str(uuid.uuid4()), "viewer@test.local", auth.hash_password("testpw"),
         "viewer", datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.close()
    with _make_client(db_file, monkeypatch) as client:
        _login(client, "viewer@test.local", "testpw")
        resp = client.get("/v1/zones")
        assert resp.status_code == 403
        assert resp.json()["code"] == "forbidden"


def test_expired_session_returns_401(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    with _make_client(db_file, monkeypatch) as client:
        _login(client, "admin@test.local", "testpw")
        sid = client.cookies.get("session")
        conn = sqlite3.connect(str(db_file), isolation_level=None)
        conn.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00' WHERE session_id = ?", (sid,))
        conn.close()
        resp = client.get("/v1/auth/me")
        assert resp.status_code == 401
        assert resp.json()["code"] == "invalid_session"


def test_audit_log_on_login(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    with _make_client(db_file, monkeypatch) as client:
        _login(client, "admin@test.local", "testpw")
        conn = sqlite3.connect(str(db_file), isolation_level=None)
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT actor, action, target FROM audit_log ORDER BY id DESC LIMIT 1").fetchall()
        assert len(rows) == 1
        assert rows[0]["actor"] != "anonymous"
        assert rows[0]["action"] == "auth.login"
        conn.close()


def test_audit_log_on_zone_create(tmp_path, monkeypatch):
    db_file = _fresh_db(tmp_path)
    with _make_client(db_file, monkeypatch) as client:
        _login(client, "admin@test.local", "testpw")
        resp = client.post("/v1/zones", json={
            "name": "Lagos",
            "polygon_geojson": {"type": "Polygon", "coordinates": [[[3.3, 6.5], [3.4, 6.5], [3.4, 6.6], [3.3, 6.6], [3.3, 6.5]]]}
        }, headers={"X-Requested-With": "XMLHttpRequest"})
        assert resp.status_code == 201
        zone_id = resp.json()["zone_id"]
        conn = sqlite3.connect(str(db_file), isolation_level=None)
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT actor, action, target FROM audit_log ORDER BY id DESC LIMIT 1").fetchall()
        assert len(rows) == 1
        assert rows[0]["action"] == "zone.create"
        assert rows[0]["target"] == zone_id
        conn.close()
