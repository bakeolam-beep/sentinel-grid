"""Alert delivery API: list_alerts and overview_counts for the dashboard."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone


def _now_minus_24h_iso() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")


def list_alerts(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    """Return recent alert delivery rows joined with events, zones, outbox.

    Each row:
        alert_id, event_id, version, zone_id, zone_name,
        channel ('sse'|'telegram'), created_at,
        category, severity, confidence, h3_r7,
        brief (parsed dict), attempts, sent_at, next_attempt_at, last_error,
        delivery_status: 'delivered' if sent_at else
                         ('pending' if attempts == 0 else 'failed')
    """
    rows = conn.execute(
        """
        SELECT a.alert_id, a.event_id, a.version, a.zone_id, a.channel,
               a.created_at,
               e.category, e.severity, e.confidence, e.h3_r7, e.brief,
               o.attempts, o.sent_at, o.next_attempt_at, o.last_error,
               z.name AS zone_name
        FROM alerts a
        JOIN events e ON e.event_id = a.event_id AND e.version = a.version
        JOIN watch_zones z ON z.zone_id = a.zone_id
        LEFT JOIN outbox o ON o.alert_id = a.alert_id
        ORDER BY a.created_at DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()

    result = []
    for r in rows:
        brief_dict = {}
        try:
            brief_dict = json.loads(r["brief"])
        except Exception:
            brief_dict = {}
        if not isinstance(brief_dict, dict):
            brief_dict = {}

        attempts = r["attempts"] if r["attempts"] is not None else 0
        if r["sent_at"] is not None:
            delivery_status = "delivered"
        elif attempts == 0:
            delivery_status = "pending"
        else:
            delivery_status = "failed"

        result.append(
            {
                "alert_id": r["alert_id"],
                "event_id": r["event_id"],
                "version": r["version"],
                "zone_id": r["zone_id"],
                "zone_name": r["zone_name"],
                "channel": r["channel"],
                "created_at": r["created_at"],
                "category": r["category"],
                "severity": r["severity"],
                "confidence": r["confidence"],
                "h3_r7": r["h3_r7"],
                "brief": brief_dict,
                "attempts": attempts,
                "sent_at": r["sent_at"],
                "next_attempt_at": r["next_attempt_at"],
                "last_error": r["last_error"],
                "delivery_status": delivery_status,
            }
        )
    return result


def overview_counts(conn: sqlite3.Connection) -> dict:
    """Return KPI strip counts for the dashboard:
        alerts_24h, telegram_sent_24h, telegram_failed_24h,
        review_pending, zones_active.
    """
    now_minus_24 = _now_minus_24h_iso()

    alerts_24h = conn.execute(
        "SELECT COUNT(*) FROM alerts WHERE created_at >= ?",
        (now_minus_24,),
    ).fetchone()[0]

    telegram_sent_24h = conn.execute(
        """
        SELECT COUNT(*) FROM outbox o
        JOIN alerts a ON a.alert_id = o.alert_id
        WHERE a.channel = 'telegram' AND o.sent_at IS NOT NULL
          AND o.sent_at >= ?
        """,
        (now_minus_24,),
    ).fetchone()[0]

    telegram_failed_24h = conn.execute(
        """
        SELECT COUNT(*) FROM outbox o
        JOIN alerts a ON a.alert_id = o.alert_id
        WHERE a.channel = 'telegram'
          AND o.last_error IS NOT NULL
          AND a.created_at >= ?
        """,
        (now_minus_24,),
    ).fetchone()[0]

    review_pending = conn.execute(
        """
        SELECT COUNT(*) FROM event_index
        WHERE state = 'active'
          AND confidence >= 0.40
          AND confidence < 0.65
        """,
    ).fetchone()[0]

    zones_active = conn.execute(
        "SELECT COUNT(*) FROM watch_zones"
    ).fetchone()[0]

    return {
        "alerts_24h": alerts_24h,
        "telegram_sent_24h": telegram_sent_24h,
        "telegram_failed_24h": telegram_failed_24h,
        "review_pending": review_pending,
        "zones_active": zones_active,
    }
