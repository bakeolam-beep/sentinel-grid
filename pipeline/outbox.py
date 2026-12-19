"""Outbox delivery worker: delivers SSE alerts via sse_bus, real Telegram POST."""
import asyncio
import html
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx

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
        await _deliver_telegram(conn, alert, outbox_row)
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


async def _deliver_telegram(conn, alert, outbox_row) -> None:
    """Attempt real Telegram delivery. Falls back to stub when unconfigured."""
    token, chat_id = _telegram_configured()
    if not token or not chat_id:
        _mark_failed(conn, outbox_row, "telegram_not_configured")
        return
    event = conn.execute(
        "SELECT * FROM events WHERE event_id=? AND version=?",
        (alert["event_id"], alert["version"]),
    ).fetchone()
    zone = conn.execute(
        "SELECT * FROM watch_zones WHERE zone_id=?",
        (alert["zone_id"],),
    ).fetchone()
    if event is None or zone is None:
        _mark_failed(conn, outbox_row, "event_or_zone_missing")
        return
    text = _format_telegram_message(event, zone, alert)
    try:
        ok, err, retry_after = await _send_telegram(token, chat_id, text)
    except Exception as e:
        ok = False
        err = f"telegram_network_error:{str(e)[:60]}"
        retry_after = None
    if ok:
        conn.execute(
            "UPDATE outbox SET sent_at=?, attempts=attempts+1, last_error=NULL WHERE id=?",
            (_now_iso(), outbox_row["id"]),
        )
    elif retry_after is not None:
        new_attempts = outbox_row["attempts"] + 1
        next_at = (datetime.now(timezone.utc) +
                   timedelta(seconds=retry_after)
                   ).isoformat(timespec="seconds")
        conn.execute(
            "UPDATE outbox SET attempts=?, next_attempt_at=?, last_error=? WHERE id=?",
            (new_attempts, next_at, err or "telegram_rate_limited", outbox_row["id"]),
        )
    else:
        _mark_failed(conn, outbox_row, err or "telegram_delivery_failed")


def _telegram_configured() -> tuple[str | None, str | None]:
    """Returns (token, chat_id) if both are set and non-empty, else (None, None)."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return (None, None)
    return (token, chat_id)


def _format_telegram_message(event, zone, alert) -> str:
    """Build the message text for an alert. Returns HTML-safe string.
    Uses HTML parse_mode tags: <b>, <code>. All user-controllable content
    (zone name, brief headline) is HTML-escaped to prevent parse errors."""
    try:
        brief = json.loads(event["brief"])
    except Exception:
        brief = {}
    headline = brief.get("headline", f"{event['category']} event")
    category = (event["category"] or "unknown").upper()
    severity = (event["severity"] or "unknown").upper()
    emoji = {
        "fire": "🔥", "accident": "🚗", "security": "🚨", "protest": "✊",
        "utility": "🔌", "flood": "🌊", "weather": "⛈", "health": "⚕",
    }.get(event["category"], "⚠️")
    # Escape dynamic values for HTML parse mode
    headline_esc = html.escape(headline, quote=False)
    zone_esc = html.escape(zone["name"], quote=False)
    category_esc = html.escape(category, quote=False)
    severity_esc = html.escape(severity, quote=False)
    event_id_short = html.escape(event["event_id"][:8], quote=False)
    first_seen = html.escape(str(event["first_seen_at"]), quote=False)
    # Place from brief
    place = brief.get("place")
    if place:
        place_esc = html.escape(str(place), quote=False)
        location_line = f"📍 {place_esc} · {zone_esc}"
    else:
        location_line = f"📍 {zone_esc}"
    text = (
        f"{emoji} <b>{category_esc}</b> · {severity_esc}\n"
        f"{location_line}\n"
        f"📊 Confidence {event['confidence']:.2f}\n"
        f"🕐 {first_seen}\n\n"
        f"{headline_esc}\n"
        f"Event <code>{event_id_short}</code>"
    )
    # Telegram limit is 4096 chars; truncate defensively
    if len(text) > 4000:
        text = text[:4000] + "…"
    return text


async def _send_telegram(token: str, chat_id: str, text: str
                         ) -> tuple[bool, str | None, int | None]:
    """POST to Telegram sendMessage. Returns (success, error_message, retry_after_seconds).
    - Success: response is HTTP 200 and JSON body has {"ok": true} → (True, None, None)
    - Rate limit: response is HTTP 429 → (False, short_error, retry_after_from_body or 60)
      body may include {"parameters": {"retry_after": N}} — use N if present, else default 60
    - Other HTTP error: (False, "http_<status>_<short_desc>", None)
    - Network/JSON error: (False, "network_error_<short>", None)
    Never raises."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json=payload)
        if resp.status_code == 200:
            try:
                body = resp.json()
                if body.get("ok"):
                    return (True, None, None)
                return (False, f"telegram_not_ok:{body.get('description', 'unknown')[:80]}", None)
            except Exception as e:
                return (False, f"telegram_bad_json:{str(e)[:60]}", None)
        if resp.status_code == 429:
            try:
                body = resp.json()
                retry_after = int(body.get("parameters", {}).get("retry_after", 60))
            except Exception:
                retry_after = 60
            return (False, "telegram_rate_limited", retry_after)
        return (False, f"telegram_http_{resp.status_code}", None)
    except Exception as e:
        return (False, f"telegram_network_error:{str(e)[:60]}", None)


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
