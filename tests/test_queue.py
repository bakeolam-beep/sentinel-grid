import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pipeline import queue

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def _make_conn(db_file):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


def _enqueue(conn, text="hello", client_id="c1"):
    _, sid = queue.enqueue(conn, source_id="report-form", source_type="report",
                           external_id=client_id, text=text)
    return sid


def test_claim_one_writes_claimed_at(tmp_path):
    db_file = tmp_path / "test.db"
    conn = _make_conn(db_file)
    try:
        sid = _enqueue(conn)
        row = queue.claim_one(conn)
        # row is sqlite3.Row (row_factory set)
        assert row is not None
        assert row["signal_id"] == sid
        r = conn.execute("SELECT status, claimed_at FROM signals WHERE signal_id=?", (sid,)).fetchone()
        # r is also sqlite3.Row
        assert r["status"] == "claimed"
        assert r["claimed_at"] is not None
    finally:
        conn.close()


def test_sweep_stale_claims_resets_old_claimed(tmp_path):
    db_file = tmp_path / "test.db"
    conn = _make_conn(db_file)
    try:
        sid = _enqueue(conn)
        stale = (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat(timespec="seconds")
        conn.execute("UPDATE signals SET status='claimed', claimed_at=? WHERE signal_id=?", (stale, sid))
        n = queue.sweep_stale_claims(conn, older_than_minutes=30)
        assert n == 1
        r = conn.execute("SELECT status, claimed_at FROM signals WHERE signal_id=?", (sid,)).fetchone()
        assert r["status"] == "pending"
        assert r["claimed_at"] == stale  # unchanged
    finally:
        conn.close()


def test_sweep_stale_claims_ignores_recent(tmp_path):
    db_file = tmp_path / "test.db"
    conn = _make_conn(db_file)
    try:
        sid = _enqueue(conn)
        queue.claim_one(conn)
        before = conn.execute("SELECT claimed_at FROM signals WHERE signal_id=?", (sid,)).fetchone()["claimed_at"]
        n = queue.sweep_stale_claims(conn, older_than_minutes=30)
        assert n == 0
        r = conn.execute("SELECT status, claimed_at FROM signals WHERE signal_id=?", (sid,)).fetchone()
        assert r["status"] == "claimed"
        assert r["claimed_at"] == before
    finally:
        conn.close()


def test_sweep_stale_claims_ignores_non_claimed(tmp_path):
    db_file = tmp_path / "test.db"
    conn = _make_conn(db_file)
    try:
        _enqueue(conn)
        n = queue.sweep_stale_claims(conn, older_than_minutes=30)
        assert n == 0
        assert conn.execute("SELECT count(*) FROM signals WHERE status='pending'").fetchone()[0] == 1
    finally:
        conn.close()
