import pytest
import sqlite3
from pathlib import Path

from app.error_handlers import _sanitize_for_json

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"

# Isolation fixture: every test in this file runs against a fresh temp DB
# so none of them can touch data/sentinel.db.


@pytest.fixture(autouse=True)
def _isolate_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        conn.close()
    monkeypatch.setenv("SENTINEL_DB_PATH", str(db_file))
    monkeypatch.setenv("SENTINEL_WORKER_ENABLED", "0")


def test_sanitize_passes_through_primitives():
    assert _sanitize_for_json("hello") == "hello"
    assert _sanitize_for_json(42) == 42
    assert _sanitize_for_json(True) == True
    assert _sanitize_for_json(None) == None


def test_sanitize_replaces_nan_with_string():
    assert _sanitize_for_json(float("nan")) == "NaN"


def test_sanitize_replaces_inf_and_neg_inf():
    assert _sanitize_for_json(float("inf")) == "Infinity"
    assert _sanitize_for_json(float("-inf")) == "-Infinity"


def test_sanitize_preserves_normal_floats():
    assert _sanitize_for_json(3.14) == 3.14
    assert _sanitize_for_json(-0.5) == -0.5


def test_sanitize_recurses_into_dict_and_list():
    d = {"a": float("nan"), "b": [1, float("inf")], "c": {"nested": float("-inf")}}
    result = _sanitize_for_json(d)
    assert result["a"] == "NaN"
    assert result["b"][1] == "Infinity"
    assert result["c"]["nested"] == "-Infinity"


def test_sanitize_converts_bytes_to_string():
    assert _sanitize_for_json(b"hello") == "hello"


def test_sanitize_falls_back_to_str_for_unknown():
    assert isinstance(_sanitize_for_json(object()), str)
    assert len(_sanitize_for_json(object())) > 0


from fastapi.testclient import TestClient

from app.main import app


def test_nan_report_returns_422_with_valid_json():
    with TestClient(app) as client:
        response = client.post(
            "/v1/reports",
            content=b'{"client_id":"nan-t","text":"fire","lat":NaN,"lon":3.4}',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 422
        body = response.json()
        assert "detail" in body
        assert any(e.get("type") == "finite_number" for e in body["detail"])


def test_inf_report_returns_422_with_valid_json():
    with TestClient(app) as client:
        response = client.post(
            "/v1/reports",
            content=b'{"client_id":"inf-t","text":"fire","lat":Infinity,"lon":3.4}',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 422
        body = response.json()
        assert "detail" in body
        assert any(e.get("type") == "finite_number" for e in body["detail"])


def test_normal_validation_errors_still_work():
    with TestClient(app) as client:
        response = client.post("/v1/reports", json={"text": "fire"})
        assert response.status_code == 422
        body = response.json()
        assert "detail" in body
        assert len(body["detail"]) > 0
