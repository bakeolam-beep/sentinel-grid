import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

from db import connection
from pipeline.process import process_signal

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def _setup_db(db_file: Path):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        conn.close()


def _enqueue(conn, text: str, lat=None, lon=None):
    from pipeline import queue
    inserted, sid = queue.enqueue(
        conn,
        source_id="report-form",
        source_type="report",
        external_id="c1",
        text=text,
        lat=lat,
        lon=lon,
    )
    return sid


def _fetch_row(conn, signal_id):
    return conn.execute(
        "SELECT lat, lon, geo_precision, h3_r7, h3_r8, category, category_confidence, "
        "processed_at, processing_duration_ms, locate_duration_ms, classify_duration_ms, "
        "location_source, uncertainty_radius_m, classification_basis, processor_version "
        "FROM signals WHERE signal_id=?",
        (signal_id,),
    ).fetchone()


def _assert_timing(row):
    assert row["processed_at"] is not None
    assert row["processing_duration_ms"] is not None and row["processing_duration_ms"] >= 0
    assert row["locate_duration_ms"] is not None and row["locate_duration_ms"] >= 0
    assert row["classify_duration_ms"] is not None and row["classify_duration_ms"] >= 0
    assert row["processor_version"] == "process-v1"
    basis = json.loads(row["classification_basis"])
    assert isinstance(basis, dict)
    assert "winner" in basis


def test_process_writes_location_and_category(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = connection.connect(str(db_file))
    try:
        sid = _enqueue(conn, "fire on Main Street", 6.5, 3.4)
        row = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()

        async def fake_locate(c, signal):
            return {
                "lat": 6.5, "lon": 3.4, "geo_precision": "exact",
                "h3_r7": "87589c980ffffff", "h3_r8": "88589c9807fffff",
                "location_source": "explicit", "uncertainty_radius_m": 10,
            }

        monkeypatch.setattr("pipeline.process.locate", fake_locate)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("fire", 0.5, {"winner": "fire"}))
        asyncio.run(process_signal(conn, row))
        row = _fetch_row(conn, sid)
        assert row["lat"] == 6.5
        assert row["lon"] == 3.4
        assert row["geo_precision"] == "exact"
        assert row["h3_r7"] == "87589c980ffffff"
        assert row["h3_r8"] == "88589c9807fffff"
        assert row["category"] == "fire"
        assert row["category_confidence"] == 0.5
        assert row["location_source"] == "explicit"
        assert row["uncertainty_radius_m"] == 10
        _assert_timing(row)
    finally:
        conn.close()


def test_process_unlocated_writes_unknown(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = connection.connect(str(db_file))
    try:
        sid = _enqueue(conn, "something random")
        row = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()

        async def fake_locate(c, signal):
            return {
                "lat": None, "lon": None, "geo_precision": "unknown",
                "h3_r7": None, "h3_r8": None,
                "location_source": "unknown", "uncertainty_radius_m": None,
            }

        monkeypatch.setattr("pipeline.process.locate", fake_locate)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("other", 0.0, {"winner": "other"}))
        asyncio.run(process_signal(conn, row))
        row = _fetch_row(conn, sid)
        assert row["geo_precision"] == "unknown"
        assert row["h3_r7"] is None
        assert row["category"] == "other"
        _assert_timing(row)
    finally:
        conn.close()


def test_process_writes_category_even_when_unlocated(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = connection.connect(str(db_file))
    try:
        sid = _enqueue(conn, "something random")
        row = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()

        async def fake_locate(c, signal):
            return {
                "lat": None, "lon": None, "geo_precision": "unknown",
                "h3_r7": None, "h3_r8": None,
                "location_source": "unknown", "uncertainty_radius_m": None,
            }

        monkeypatch.setattr("pipeline.process.locate", fake_locate)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("fire", 0.5, {"winner": "fire"}))
        asyncio.run(process_signal(conn, row))
        row = _fetch_row(conn, sid)
        assert row["category"] == "fire"
        assert row["geo_precision"] == "unknown"
        _assert_timing(row)
    finally:
        conn.close()


def test_process_is_idempotent(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = connection.connect(str(db_file))
    try:
        sid = _enqueue(conn, "fire on Main Street", 6.5, 3.4)
        row = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()

        async def fake_locate(c, signal):
            return {"lat": 6.5, "lon": 3.4, "geo_precision": "exact", "h3_r7": "87589c980ffffff", "h3_r8": "88589c9807fffff", "location_source": "explicit", "uncertainty_radius_m": 10}

        monkeypatch.setattr("pipeline.process.locate", fake_locate)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("fire", 0.5, {"winner": "fire"}))
        asyncio.run(process_signal(conn, row))
        first = _fetch_row(conn, sid)
        asyncio.run(process_signal(conn, row))
        second = _fetch_row(conn, sid)
        assert tuple(first) == tuple(second)
    finally:
        conn.close()


def test_process_propagates_processor_error(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = connection.connect(str(db_file))
    try:
        sid = _enqueue(conn, "fire on Main Street", 6.5, 3.4)
        row = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()

        async def boom_locate(c, signal):
            raise RuntimeError("locate broke")

        monkeypatch.setattr("pipeline.process.locate", boom_locate)
        with pytest.raises(RuntimeError, match="locate broke"):
            asyncio.run(process_signal(conn, row))
    finally:
        conn.close()


def _count_events(conn):
    return conn.execute("SELECT COUNT(DISTINCT event_id) AS c FROM events").fetchone()["c"]


async def _fake_locate_ok(c, signal):
    return {"lat": 6.5, "lon": 3.4, "geo_precision": "exact", "h3_r7": "87589c980ffffff", "h3_r8": "88589c9807fffff", "location_source": "explicit", "uncertainty_radius_m": 10}


async def _fake_locate_none(c, signal):
    return {"lat": None, "lon": None, "geo_precision": "unknown", "h3_r7": None, "h3_r8": None, "location_source": "unknown", "uncertainty_radius_m": None}


def test_process_signal_creates_event(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = connection.connect(str(db_file))
    try:
        sid = _enqueue(conn, "fire on Main Street", 6.5, 3.4)
        row = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()
        monkeypatch.setattr("pipeline.process.locate", _fake_locate_ok)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("fire", 0.5, {"winner": "fire"}))
        asyncio.run(process_signal(conn, row))
        assert _count_events(conn) == 1
        n = conn.execute("SELECT COUNT(*) AS c FROM event_signals").fetchone()["c"]
        assert n == 1
    finally:
        conn.close()


def test_process_signal_idempotent_no_double_event(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = connection.connect(str(db_file))
    try:
        sid = _enqueue(conn, "fire on Main Street", 6.5, 3.4)
        row = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()
        monkeypatch.setattr("pipeline.process.locate", _fake_locate_ok)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("fire", 0.5, {"winner": "fire"}))
        asyncio.run(process_signal(conn, row))
        asyncio.run(process_signal(conn, row))
        assert _count_events(conn) == 1
        n = conn.execute("SELECT COUNT(*) AS c FROM event_signals").fetchone()["c"]
        assert n == 1
    finally:
        conn.close()


def test_process_signal_unlocated_no_event(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = connection.connect(str(db_file))
    try:
        sid = _enqueue(conn, "something random")
        row = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()
        monkeypatch.setattr("pipeline.process.locate", _fake_locate_none)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("other", 0.0, {"winner": "other"}))
        asyncio.run(process_signal(conn, row))
        assert _count_events(conn) == 0
    finally:
        conn.close()


def test_process_signal_recovers_from_partial_processing(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = connection.connect(str(db_file))
    try:
        sid = _enqueue(conn, "fire on Main Street", 6.5, 3.4)
        row = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()
        # Mark as partially processed: set processed_at but no event_signals row
        from datetime import datetime, timezone
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn.execute(
            "UPDATE signals SET processed_at=? WHERE signal_id=?",
            (now_iso, sid),
        )
        conn.commit()

        monkeypatch.setattr("pipeline.process.locate", _fake_locate_ok)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("fire", 0.5, {"winner": "fire"}))
        asyncio.run(process_signal(conn, row))

        # Event creation should have completed despite prior processed_at
        event_row = conn.execute("SELECT event_id FROM events ORDER BY event_id DESC LIMIT 1").fetchone()
        assert event_row is not None
        es_row = conn.execute("SELECT 1 FROM event_signals WHERE signal_id=?", (sid,)).fetchone()
        assert es_row is not None
    finally:
        conn.close()
