import json
import sqlite3
from pathlib import Path
from fastapi.testclient import TestClient

from app.main import app, ReportPayload

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def _setup_db(db_file: Path):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        conn.close()


def _connect(db_file: Path):
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    return conn


def test_repeated_client_id_creates_one_signal(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))

    with TestClient(app) as client:
        resp = client.post("/v1/reports", json={"client_id": "abc", "text": "fire on Main Street"})
        assert resp.status_code == 202
        body = resp.json()
        assert body["status"] == "queued"
        assert body["signal_id"]

        conn = _connect(db_file)
        try:
            assert conn.execute("SELECT count(*) FROM signals").fetchone()[0] == 1
        finally:
            conn.close()

        resp = client.post("/v1/reports", json={"client_id": "abc", "text": "fire on Main Street"})
        assert resp.status_code == 202
        assert resp.json()["status"] == "duplicate"

        conn = _connect(db_file)
        try:
            assert conn.execute("SELECT count(*) FROM signals").fetchone()[0] == 1
        finally:
            conn.close()

        resp = client.post("/v1/reports", json={"client_id": "xyz", "text": "different report"})
        assert resp.status_code == 202
        assert resp.json()["status"] == "queued"

        conn = _connect(db_file)
        try:
            assert conn.execute("SELECT count(*) FROM signals").fetchone()[0] == 2
        finally:
            conn.close()


def test_rejects_empty_text(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))

    with TestClient(app) as client:
        resp = client.post("/v1/reports", json={"client_id": "a", "text": ""})
        assert resp.status_code == 400
        assert resp.json()["code"] == "invalid_payload"


def test_post_with_nan_rejected():
    # Test Pydantic model directly - NaN rejected with validation error
    from pydantic import ValidationError
    try:
        ReportPayload(client_id="a", text="x", lat=float("nan"))
        assert False, "Expected ValidationError"
    except ValidationError as e:
        assert "finite_number" in str(e)


def test_post_with_inf_rejected():
    from pydantic import ValidationError
    try:
        ReportPayload(client_id="a", text="x", lat=float("inf"))
        assert False, "Expected ValidationError"
    except ValidationError as e:
        assert "finite_number" in str(e)


def test_post_with_lat_only_rejected(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))

    with TestClient(app) as client:
        resp = client.post("/v1/reports", json={"client_id": "a", "text": "x", "lat": 6.5})
        assert resp.status_code == 400
        assert resp.json()["code"] == "invalid_payload"


def test_post_with_lon_only_rejected(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))

    with TestClient(app) as client:
        resp = client.post("/v1/reports", json={"client_id": "a", "text": "x", "lon": 3.4})
        assert resp.status_code == 400
        assert resp.json()["code"] == "invalid_payload"


def test_post_with_explicit_language_field(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))

    with TestClient(app) as client:
        resp = client.post("/v1/reports", json={"client_id": "a", "text": "incendio", "language": "es"})
        assert resp.status_code == 202
        body = resp.json()
        assert body["status"] == "queued"
        conn = _connect(db_file)
        try:
            row = conn.execute("SELECT language FROM signals WHERE signal_id=?", (body["signal_id"],)).fetchone()
            assert row["language"] == "es"
        finally:
            conn.close()


def test_post_without_language_detects(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))

    with TestClient(app) as client:
        resp = client.post("/v1/reports", json={"client_id": "a", "text": "Gran incendio en la calle"})
        assert resp.status_code == 202
        body = resp.json()
        assert body["status"] == "queued"
        conn = _connect(db_file)
        try:
            row = conn.execute("SELECT language FROM signals WHERE signal_id=?", (body["signal_id"],)).fetchone()
            assert row["language"] == "es"
        finally:
            conn.close()


def test_post_empty_text_still_detects_und(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))

    with TestClient(app) as client:
        resp = client.post("/v1/reports", json={"client_id": "a", "text": ""})
        assert resp.status_code == 400
        assert resp.json()["code"] == "invalid_payload"
