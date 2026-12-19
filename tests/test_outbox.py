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


def test_deliver_telegram_marks_failed_not_configured(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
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


def test_deliver_max_attempts_sets_never_retry(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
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


# --- Telegram delivery tests ---

def test_telegram_configured_returns_none_when_unset(tmp_path, monkeypatch):
    from pipeline import outbox
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert outbox._telegram_configured() == (None, None)


def test_telegram_configured_returns_token_when_set(tmp_path, monkeypatch):
    from pipeline import outbox
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:ABC")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    token, chat_id = outbox._telegram_configured()
    assert token == "123456:ABC"
    assert chat_id == "-1001234567890"


def test_deliver_telegram_falls_back_when_unconfigured(tmp_path, monkeypatch):
    from pipeline import outbox
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)
    _insert_alert(conn, channel="telegram")
    row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    alert_row = conn.execute("SELECT * FROM alerts WHERE alert_id=?", (row["alert_id"],)).fetchone()
    asyncio.run(outbox._deliver_telegram(conn, alert_row, row))  # type: ignore
    outbox_row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    assert outbox_row["last_error"] == "telegram_not_configured"
    assert outbox_row["attempts"] == 1


def test_deliver_telegram_success_marks_sent(tmp_path, monkeypatch):
    from pipeline import outbox
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:ABC")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)
    _insert_alert(conn, channel="telegram")
    row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    alert_row = conn.execute("SELECT * FROM alerts WHERE alert_id=?", (row["alert_id"],)).fetchone()
    # Mock _send_telegram to return success
    async def fake_send_telegram(token, chat_id, text):
        return (True, None, None)
    monkeypatch.setattr(outbox, "_send_telegram", fake_send_telegram)
    asyncio.run(outbox._deliver_telegram(conn, alert_row, row))  # type: ignore
    outbox_row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    assert outbox_row["sent_at"] is not None
    assert outbox_row["attempts"] == 1
    assert outbox_row["last_error"] is None


def test_deliver_telegram_429_schedules_retry(tmp_path, monkeypatch):
    from pipeline import outbox
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:ABC")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)
    _insert_alert(conn, channel="telegram")
    row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    alert_row = conn.execute("SELECT * FROM alerts WHERE alert_id=?", (row["alert_id"],)).fetchone()
    # Mock _send_telegram to return rate limited with retry_after=42
    async def fake_send_telegram(token, chat_id, text):
        return (False, "telegram_rate_limited", 42)
    monkeypatch.setattr(outbox, "_send_telegram", fake_send_telegram)
    asyncio.run(outbox._deliver_telegram(conn, alert_row, row))  # type: ignore
    outbox_row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    assert outbox_row["sent_at"] is None
    assert outbox_row["attempts"] == 1
    assert outbox_row["last_error"] == "telegram_rate_limited"
    # next_attempt_at should be ~42s in the future
    next_at_str = outbox_row["next_attempt_at"]
    assert next_at_str != outbox.NEVER_RETRY_ISO
    from datetime import datetime, timezone
    next_at = datetime.fromisoformat(next_at_str)
    now = datetime.now(timezone.utc)
    delta = (next_at - now).total_seconds()
    assert 30 < delta < 50, f"retry_after delta={delta}, expected ~42s"


def test_deliver_telegram_500_marks_failed(tmp_path, monkeypatch):
    from pipeline import outbox
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:ABC")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)
    _insert_alert(conn, channel="telegram")
    row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    alert_row = conn.execute("SELECT * FROM alerts WHERE alert_id=?", (row["alert_id"],)).fetchone()
    # Mock _send_telegram to return http 500 error
    async def fake_send_telegram(token, chat_id, text):
        return (False, "telegram_http_500", None)
    monkeypatch.setattr(outbox, "_send_telegram", fake_send_telegram)
    asyncio.run(outbox._deliver_telegram(conn, alert_row, row))  # type: ignore
    outbox_row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    assert outbox_row["sent_at"] is None
    assert outbox_row["attempts"] == 1
    assert outbox_row["last_error"].startswith("telegram_http_500")


def test_deliver_telegram_network_error_marks_failed(tmp_path, monkeypatch):
    from pipeline import outbox
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:ABC")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)
    _insert_alert(conn, channel="telegram")
    row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    alert_row = conn.execute("SELECT * FROM alerts WHERE alert_id=?", (row["alert_id"],)).fetchone()
    # Mock _send_telegram to raise network error
    import httpx
    async def fake_send_telegram(token, chat_id, text):
        raise httpx.ConnectError("Connection refused")
    monkeypatch.setattr(outbox, "_send_telegram", fake_send_telegram)
    asyncio.run(outbox._deliver_telegram(conn, alert_row, row))  # type: ignore
    outbox_row = conn.execute("SELECT * FROM outbox WHERE id=1").fetchone()
    assert outbox_row["sent_at"] is None
    assert outbox_row["attempts"] == 1
    assert outbox_row["last_error"].startswith("telegram_network_error")


def test_telegram_message_format_contains_essential_fields(tmp_path, monkeypatch):
    from pipeline import outbox
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:ABC")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)

    # Create an event with brief
    eid = "evt-test-format"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?, ?, 'local', 'fire', 'high', ?, "
        "'r8x', 'r7x', 'exact', '{\"headline\": \"fire on Main Street\"}', 'active', ?, ?)",
        (eid, 1, 0.8, now, now),
    )
    # Create zone
    zid = "zone-format"
    conn.execute(
        "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
        "categories, threshold, timezone, created_at) VALUES (?, 'local', 'Test Zone', "
        "?, 'fire', 0.5, 'UTC', ?)",
        (zid, json.dumps({"type": "Polygon", "coordinates": []}), now),
    )

    event = conn.execute("SELECT * FROM events WHERE event_id=?", (eid,)).fetchone()
    zone = conn.execute("SELECT * FROM watch_zones WHERE zone_id=?", (zid,)).fetchone()
    alert_row = conn.execute("SELECT * FROM alerts WHERE event_id=?", (eid,)).fetchone()
    # Pass alert row with needed fields
    alert_with_event = type('obj', (object,), {
        "event_id": eid, "version": 1, "zone_id": zid,
        "event_id": eid  # needed by _deliver_telegram
    })()

    # Pass an alert dict-like object that _deliver_telegram expects
    # Actually _deliver_telegram uses alert["event_id"] and alert["version"]
    # Let's just create a proper alert row
    alert_row = conn.execute("SELECT * FROM alerts WHERE alert_id='alert-1'").fetchone()

    text = outbox._format_telegram_message(event, zone, alert_row)
    assert "FIRE" in text, f"expected FIRE in message, got: {text}"
    assert "Test Zone" in text, f"expected Test Zone in message, got: {text}"
    # confidence should be present as a number with .2f format
    assert "0.80" in text, f"expected confidence in message, got: {text}"
    # event_id[:8] = "evt-test"
    assert "evt-test" in text, f"expected event_id short in message, got: {text}"


def test_telegram_message_escapes_html(tmp_path, monkeypatch):
    from pipeline import outbox
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:ABC")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    conn = _fresh_conn(tmp_path)
    _insert_event_and_zone(conn)

    # Create event
    eid = "evt-escape"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?, ?, 'local', 'fire', 'high', ?, "
        "'r8x', 'r7x', 'exact', '{\"headline\": \"test\"}', 'active', ?, ?)",
        (eid, 1, 0.8, now, now),
    )

    # Create zone with HTML in name
    zid = "zone-escape"
    conn.execute(
        "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
        "categories, threshold, timezone, created_at) VALUES (?, 'local', '<script>evil</script>', "
        "?, 'fire', 0.5, 'UTC', ?)",
        (zid, json.dumps({"type": "Polygon", "coordinates": []}), now),
    )

    event = conn.execute("SELECT * FROM events WHERE event_id=?", (eid,)).fetchone()
    zone = conn.execute("SELECT * FROM watch_zones WHERE zone_id=?", (zid,)).fetchone()
    alert_row = conn.execute("SELECT * FROM alerts WHERE event_id=?", (eid,)).fetchone()

    text = outbox._format_telegram_message(event, zone, alert_row)
    assert "&lt;script&gt;" in text, f"expected escaped script in message, got: {text}"
    assert "<script>" not in text, f"unexpected unescaped script in message: {text}"

# --- Telegram message place tests ---

def _make_event_with_place(conn, *, brief_extra=None):
    """Insert an event row with a brief (optionally with a place key)."""
    import json as _json
    from datetime import datetime, timezone
    eid = "evt-place"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    brief = {"headline": "fire on Main Street"}
    if brief_extra:
        brief.update(brief_extra)
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?, 1, 'local', 'fire', 'high', 0.8, "
        "'r8x', 'r7x', 'exact', ?, 'active', ?, ?)",
        (eid, _json.dumps(brief), now, now),
    )
    zid = "zone-place"
    conn.execute(
        "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
        "categories, threshold, timezone, created_at) VALUES (?, 'local', 'Fresh Telegram Test', "
        "?, 'fire', 0.5, 'UTC', ?)",
        (zid, _json.dumps({"type": "Polygon", "coordinates": []}), now),
    )
    return eid, zid


def test_telegram_message_includes_place(tmp_path):
    from pipeline import outbox
    conn = _fresh_conn(tmp_path)
    try:
        eid, zid = _make_event_with_place(conn, brief_extra={"place": "Abuja, Nigeria"})
        event = conn.execute("SELECT * FROM events WHERE event_id=?", (eid,)).fetchone()
        zone = conn.execute("SELECT * FROM watch_zones WHERE zone_id=?", (zid,)).fetchone()
        alert = {"event_id": eid, "version": 1, "zone_id": zid}
        text = outbox._format_telegram_message(event, zone, alert)
        assert "📍 Abuja, Nigeria · Fresh Telegram Test" in text, f"expected place+zone in message, got: {text}"
    finally:
        conn.close()


def test_telegram_message_place_absent_uses_zone_only(tmp_path):
    from pipeline import outbox
    conn = _fresh_conn(tmp_path)
    try:
        eid, zid = _make_event_with_place(conn, brief_extra=None)
        event = conn.execute("SELECT * FROM events WHERE event_id=?", (eid,)).fetchone()
        zone = conn.execute("SELECT * FROM watch_zones WHERE zone_id=?", (zid,)).fetchone()
        alert = {"event_id": eid, "version": 1, "zone_id": zid}
        text = outbox._format_telegram_message(event, zone, alert)
        assert "📍 Fresh Telegram Test\n" in text, f"expected zone-only location line, got: {text}"
        # No "·" separator after zone name when place absent
        import re
        m = re.search(r"📍 [^\n]*", text)
        assert "·" not in m.group(0), f"no separator expected, got: {m.group(0)}"
    finally:
        conn.close()


def test_telegram_message_place_escaped_for_html(tmp_path):
    from pipeline import outbox
    conn = _fresh_conn(tmp_path)
    try:
        eid, zid = _make_event_with_place(conn, brief_extra={"place": "<script>evil</script>"})
        event = conn.execute("SELECT * FROM events WHERE event_id=?", (eid,)).fetchone()
        zone = conn.execute("SELECT * FROM watch_zones WHERE zone_id=?", (zid,)).fetchone()
        alert = {"event_id": eid, "version": 1, "zone_id": zid}
        text = outbox._format_telegram_message(event, zone, alert)
        assert "&lt;script&gt;evil&lt;/script&gt;" in text, f"expected escaped script in message, got: {text}"
        assert "<script>" not in text, f"unexpected unescaped script in message: {text}"
    finally:
        conn.close()

