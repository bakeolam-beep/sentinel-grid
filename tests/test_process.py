import asyncio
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
        "SELECT lat, lon, geo_precision, h3_r7, h3_r8, category, category_confidence "
        "FROM signals WHERE signal_id=?",
        (signal_id,),
    ).fetchone()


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
                "h3_r7": "r7x", "h3_r8": "r8x",
            }

        monkeypatch.setattr("pipeline.process.locate", fake_locate)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("fire", 0.5))
        asyncio.run(process_signal(conn, row))
        row = _fetch_row(conn, sid)
        assert row["lat"] == 6.5
        assert row["lon"] == 3.4
        assert row["geo_precision"] == "exact"
        assert row["h3_r7"] == "r7x"
        assert row["h3_r8"] == "r8x"
        assert row["category"] == "fire"
        assert row["category_confidence"] == 0.5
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
            }

        monkeypatch.setattr("pipeline.process.locate", fake_locate)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("other", 0.0))
        asyncio.run(process_signal(conn, row))
        row = _fetch_row(conn, sid)
        assert row["geo_precision"] == "unknown"
        assert row["h3_r7"] is None
        assert row["category"] == "other"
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
            }

        monkeypatch.setattr("pipeline.process.locate", fake_locate)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("fire", 0.5))
        asyncio.run(process_signal(conn, row))
        row = _fetch_row(conn, sid)
        assert row["category"] == "fire"
        assert row["geo_precision"] == "unknown"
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
            return {"lat": 6.5, "lon": 3.4, "geo_precision": "exact", "h3_r7": "r7x", "h3_r8": "r8x"}

        monkeypatch.setattr("pipeline.process.locate", fake_locate)
        monkeypatch.setattr("pipeline.process.classify", lambda t, l="en": ("fire", 0.5))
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
