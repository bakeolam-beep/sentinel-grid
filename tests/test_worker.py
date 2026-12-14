import asyncio
import sqlite3
from pathlib import Path

from db import connection
from pipeline.worker import run_once, startup_recovery
from pipeline import queue

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def _setup_db(db_file: Path):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        conn.close()


def _enqueue(db_file: Path, client_id: str, text: str):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    try:
        _, sid = queue.enqueue(conn, source_id="report-form", source_type="report", external_id=client_id, text=text)
        return sid
    finally:
        conn.close()


async def stub(conn, signal):
    return None


async def _raising(conn, signal):
    raise RuntimeError("intentional test failure")


def test_run_once_marks_signal_done(tmp_path):
    db_file = tmp_path / "test.db"; _setup_db(db_file); c = connection.connect(str(db_file))
    try:
        sid = _enqueue(db_file, "abc", "hello")
        assert asyncio.run(run_once(c, stub)) is True
        assert c.execute("SELECT status FROM signals WHERE signal_id=?", (sid,)).fetchone()[0] == "done"
    finally:
        c.close()


def test_run_once_returns_false_when_empty(tmp_path):
    db_file = tmp_path / "test.db"; _setup_db(db_file); c = connection.connect(str(db_file))
    try:
        assert asyncio.run(run_once(c, stub)) is False
    finally:
        c.close()


def test_run_once_marks_failed_on_processor_exception(tmp_path):
    db_file = tmp_path / "test.db"; _setup_db(db_file); c = connection.connect(str(db_file))
    try:
        sid = _enqueue(db_file, "abc", "hello")
        assert asyncio.run(run_once(c, _raising)) is True
        row = c.execute("SELECT status, attempts, last_error FROM signals WHERE signal_id=?", (sid,)).fetchone()
        assert row[0] == "failed" and row[1] == 1 and row[2] is not None
    finally:
        c.close()


def test_run_once_returns_false_when_only_claimed_rows(tmp_path):
    db_file = tmp_path / "test.db"; _setup_db(db_file); c = connection.connect(str(db_file))
    try:
        sid = _enqueue(db_file, "abc", "hello")
        c.execute("UPDATE signals SET status='claimed' WHERE signal_id=?", (sid,))
        assert asyncio.run(run_once(c, stub)) is False
        assert c.execute("SELECT status FROM signals WHERE signal_id=?", (sid,)).fetchone()[0] == "claimed"
    finally:
        c.close()


def test_startup_recovery_resets_claimed_to_pending(tmp_path):
    db_file = tmp_path / "test.db"; _setup_db(db_file); c = connection.connect(str(db_file))
    try:
        [_enqueue(db_file, f"c{i}", f"t{i}") for i in range(3)]
        c.execute("UPDATE signals SET status='claimed'")
        assert startup_recovery(c) == 3
        assert c.execute("SELECT count(*) FROM signals WHERE status='pending'").fetchone()[0] == 3
    finally:
        c.close()


def test_exhausted_retries_become_dead(tmp_path):
    db_file = tmp_path / "test.db"; _setup_db(db_file); c = connection.connect(str(db_file))
    try:
        sid = _enqueue(db_file, "abc", "hello")
        for _ in range(5):
            queue.mark_failed(c, sid, "err")
        row = c.execute("SELECT status, attempts FROM signals WHERE signal_id=?", (sid,)).fetchone()
        assert row[0] == "dead" and row[1] == 5
    finally:
        c.close()
