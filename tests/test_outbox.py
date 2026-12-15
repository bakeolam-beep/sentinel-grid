"""Tests for the outbox delivery worker."""
import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pipeline import outbox, sse_bus

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def _fresh_conn(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "outbox_test.db"), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _insert_event_and_zone(conn, *, category="fire", confidence=0.8,
                           categories=["fire"], threshold=0.50):
    eid = "evt-1"
    now = _now_iso()
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?, ?, 'local', ?, 'high', ?, "
        "'r8x', 'r7x', 'exact', ?, 'active', ?, ?)",
        (eid, 1, category, confidence,
         json.dumps({"headline": "test", "source_count": 1}), now, now),
    )
    zid = "zone-1"
    conn.execute(
        "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
        "categories, threshold, timezone, created_at) VALUES (?, 'local', ?, "
        "?, ?, ?, 'UTC', ?)",
        (zid, "Test Zone", json.dumps({"type": "Polygon", "coordinates": []}),
         json.dumps(categories), threshold, now),
    )
    return eid, zid


def _insert_alert(conn, *, alert_id="alert-1", event_id="evt-1", version=1,
                  zone_id="zone-1", channel="sse"):
    now = _now_iso()
    conn.execute(
        "INSERT INTO alerts (alert_id, event_id, version, zone_id, channel, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (alert_id, event_id, version, zone_id, channel, now),
    )
    conn.execute(
        "INSERT INTO outbox (alert_id, attempts, next_attempt_at, sent_at, last_error) "
        "VALUES (?, 0, ?, NULL, NULL)",
        (alert_id, now),
    )


def test_deliver_sse_publishes_and_marks_sent(tmp_path, monkeypatch):
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)
    _insert_alert(conn, channel="sse")
    row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    published = []

    async def fake_publish(msg):
        published.append(msg)
        return 1

    monkeypatch.setattr(sse_bus, "publish", fake_publish)
    # monkeypatch outbox.sse_bus.publish since outbox imports sse_bus module
    monkeypatch.setattr(outbox.sse_bus, "publish", fake_publish, raising=False)
    asyncio.run(outbox.deliver_one(conn, row))
    outbox_row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    assert outbox_row["sent_at"] is not None
    assert outbox_row["last_error"] is None
    assert outbox_row["attempts"] == 1
    assert len(published) == 1
    assert published[0]["event_id"] == "evt-1"


def test_deliver_telegram_marks_failed_not_configured(tmp_path):
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)
    _insert_alert(conn, channel="telegram")
    row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    asyncio.run(outbox.deliver_one(conn, row))
    outbox_row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    assert outbox_row["sent_at"] is None
    assert outbox_row["last_error"] == "telegram_not_configured"
    assert outbox_row["attempts"] == 1
    assert outbox_row["next_attempt_at"] != outbox.NEVER_RETRY_ISO


def test_deliver_max_attempts_sets_never_retry(tmp_path):
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)
    _insert_alert(conn, channel="telegram")
    conn.execute("UPDATE outbox SET attempts=9 WHERE id=1")
    row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    asyncio.run(outbox.deliver_one(conn, row))
    outbox_row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    assert outbox_row["attempts"] == 10
    assert outbox_row["next_attempt_at"] == outbox.NEVER_RETRY_ISO


def test_deliver_missing_alert_marks_sent_with_error(tmp_path):
    conn = _fresh_conn(tmp_path)
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute(
        "INSERT INTO outbox (alert_id, attempts, next_attempt_at, sent_at, last_error) "
        "VALUES ('no-such-alert', 0, ?, NULL, NULL)",
        (_now_iso(),),
    )
    row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    asyncio.run(outbox.deliver_one(conn, row))
    outbox_row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    assert outbox_row["sent_at"] is not None
    assert outbox_row["last_error"] == "alert_not_found"


def test_loop_processes_due_rows(tmp_path, monkeypatch):
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)
    _insert_alert(conn, channel="sse")
    stop = asyncio.Event()
    published = []

    async def fake_publish(msg):
        published.append(msg)
        return 1

    monkeypatch.setattr(outbox.sse_bus, "publish", fake_publish, raising=False)
    async def _run():
        task = asyncio.create_task(outbox.loop(conn, stop))
        await asyncio.sleep(0.3)
        stop.set()
        await asyncio.wait_for(task, timeout=3.0)
    asyncio.run(_run())
    done_rows = conn.execute(
        "SELECT COUNT(*) AS c FROM outbox WHERE sent_at IS NOT NULL").fetchone()["c"]
    assert done_rows == 1, f"expected 1 sent row, got {done_rows}"


def test_loop_skips_future_rows(tmp_path):
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)
    _insert_alert(conn, channel="sse")
    far_future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="seconds")
    conn.execute("UPDATE outbox SET next_attempt_at=? WHERE id=1", (far_future,))
    stop = asyncio.Event()
    async def _run():
        task = asyncio.create_task(outbox.loop(conn, stop))
        await asyncio.sleep(0.3)
        stop.set()
        await asyncio.wait_for(task, timeout=3.0)
    asyncio.run(_run())
    sent_rows = conn.execute(
        "SELECT COUNT(*) AS c FROM outbox WHERE sent_at IS NOT NULL").fetchone()["c"]
    assert sent_rows == 0, f"expected 0 sent rows, got {sent_rows}"
