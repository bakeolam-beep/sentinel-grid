"""Outbox delivery worker: delivers SSE alerts via sse_bus, stubs Telegram."""
import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from pipeline import sse_bus

DELIVERY_INTERVAL_SECONDS = 2.0
MAX_ATTEMPTS = 10
BACKOFF_SECONDS = [5, 15, 60, 300, 900, 1800, 3600, 7200, 14400, 28800]
NEVER_RETRY_ISO = "9999-12-31T00:00:00+00:00"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _next_attempt_iso(attempts: int) -> str:
    if attempts >= len(BACKOFF_SECONDS):
        return NEVER_RETRY_ISO
    return (datetime.now(timezone.utc) +
            timedelta(seconds=BACKOFF_SECONDS[attempts])
            ).isoformat(timespec="seconds")


async def deliver_one(conn: sqlite3.Connection, outbox_row) -> None:
    alert = conn.execute("SELECT * FROM alerts WHERE alert_id=?",
                         (outbox_row["alert_id"],)).fetchone()
    if alert is None:
        conn.execute(
            "UPDATE outbox SET sent_at=?, last_error=? WHERE id=?",
            (_now_iso(), "alert_not_found", outbox_row["id"]),
        )
        return
    channel = alert["channel"]
    if channel == "sse":
        await _deliver_sse(conn, alert, outbox_row)
    elif channel == "telegram":
        _mark_failed(conn, outbox_row, "telegram_not_configured")
    else:
        _mark_failed(conn, outbox_row, f"unknown_channel:{channel}")


async def _deliver_sse(conn, alert, outbox_row):
    event = conn.execute(
        "SELECT * FROM events WHERE event_id=? AND version=?",
        (alert["event_id"], alert["version"]),
    ).fetchone()
    zone = conn.execute("SELECT * FROM watch_zones WHERE zone_id=?",
                         (alert["zone_id"],)).fetchone()
    if event is None or zone is None:
        _mark_failed(conn, outbox_row, "event_or_zone_missing")
        return
    try:
        brief = json.loads(event["brief"])
    except Exception:
        brief = {}
    payload = {
        "event_id": alert["event_id"],
        "version": alert["version"],
        "zone_id": alert["zone_id"],
        "zone_name": zone["name"],
        "category": event["category"],
        "severity": event["severity"],
        "confidence": event["confidence"],
        "h3_r7": event["h3_r7"],
        "location_precision": event["location_precision"],
        "brief": brief,
    }
    await sse_bus.publish(payload)
    conn.execute(
        "UPDATE outbox SET sent_at=?, attempts=attempts+1, last_error=NULL WHERE id=?",
        (_now_iso(), outbox_row["id"]),
    )


def _mark_failed(conn, outbox_row, error: str):
    new_attempts = outbox_row["attempts"] + 1
    if new_attempts >= MAX_ATTEMPTS:
        next_at = NEVER_RETRY_ISO
    else:
        next_at = _next_attempt_iso(new_attempts)
    conn.execute(
        "UPDATE outbox SET attempts=?, next_attempt_at=?, last_error=? WHERE id=?",
        (new_attempts, next_at, error[:500], outbox_row["id"]),
    )


async def loop(conn: sqlite3.Connection, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            now = _now_iso()
            rows = conn.execute(
                "SELECT * FROM outbox WHERE sent_at IS NULL AND next_attempt_at <= ? "
                "ORDER BY id LIMIT 20",
                (now,),
            ).fetchall()
            for row in rows:
                try:
                    await deliver_one(conn, row)
                except Exception as e:
                    _mark_failed(conn, row, f"deliver_exception:{e}")
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=DELIVERY_INTERVAL_SECONDS)
            break
        except asyncio.TimeoutError:
            continue
