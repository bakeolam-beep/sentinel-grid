import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def _setup_db(db_file: Path):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        conn.close()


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

        conn = sqlite3.connect(str(db_file))
        try:
            assert conn.execute("SELECT count(*) FROM signals").fetchone()[0] == 1
        finally:
            conn.close()

        resp = client.post("/v1/reports", json={"client_id": "abc", "text": "fire on Main Street"})
        assert resp.status_code == 202
        assert resp.json()["status"] == "duplicate"

        conn = sqlite3.connect(str(db_file))
        try:
            assert conn.execute("SELECT count(*) FROM signals").fetchone()[0] == 1
        finally:
            conn.close()

        resp = client.post("/v1/reports", json={"client_id": "xyz", "text": "different report"})
        assert resp.status_code == 202
        assert resp.json()["status"] == "queued"

        conn = sqlite3.connect(str(db_file))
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
