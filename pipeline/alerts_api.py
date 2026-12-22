"""Alert delivery API: list_alerts and overview_counts for the dashboard."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone


def _now_minus_24h_iso() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")


def _parse_iso_seconds(s: str | None) -> float | None:
    """Parse an ISO-8601 timestamp string and return a Python datetime."""
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def list_alerts(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    """Return alerts grouped per EVENT (one row per event_id, aggregating
    all zones and channels for that event's latest alerted version).

    Ordered by latest alert creation time DESC.

    Each row:
        event_id, version,
        category, severity, confidence, h3_r7,
        brief (parsed dict — place, headline, signal_count, origin_count, origins),
        zones: [{"zone_id", "name"}, ...],
        channels: [
          {"channel": "sse"|"telegram",
           "sent_count": int, "failed_count": int, "pending_count": int,
           "first_sent_at": iso|null, "last_error": str|null}
        ],
        first_signal_at: iso (MIN(s.ingested_at) for signals in this event),
        first_alert_at: iso (MIN(a.created_at)),
        time_to_detect_seconds: float (first_alert_at - first_signal_at in sec),
        delivery_status: 'delivered' if all alerts sent,
                         'partial' if some sent some failed,
                         'failed' if all failed,
                         'pending' if none attempted yet
    """
    # 1. Latest (event_id, version) per event, ordered by latest alert time DESC
    events = conn.execute(
        """
        SELECT event_id, MAX(version) AS version, MAX(created_at) AS last_at
        FROM alerts
        GROUP BY event_id
        ORDER BY last_at DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()

    if not events:
        return []

    event_ids = [r["event_id"] for r in events]
    versions = {r["event_id"]: r["version"] for r in events}

    # 2. Fetch alerts for those events/versions, joined with event brief
    ph = ",".join("?" * len(event_ids))
    alert_rows = conn.execute(
        f"""
        SELECT a.alert_id, a.event_id, a.version, a.zone_id, a.channel, a.created_at,
               e.category, e.severity, e.confidence, e.h3_r7, e.brief,
               s.lat, s.lon
        FROM alerts a
        JOIN events e ON e.event_id = a.event_id AND e.version = a.version
        LEFT JOIN signals s ON s.signal_id = (
            SELECT es.signal_id FROM event_signals es
            WHERE es.event_id = a.event_id ORDER BY es.added_at LIMIT 1
        )
        WHERE a.event_id IN ({ph})
        """,
        event_ids,
    ).fetchall()

    # Keep only rows matching the selected version
    alert_rows = [r for r in alert_rows if r["version"] == versions.get(r["event_id"])]

    # 3. Outbox state per alert (sent / pending / failed)
    alert_ids = [r["alert_id"] for r in alert_rows]
    outbox = {}
    if alert_ids:
        ph2 = ",".join("?" * len(alert_ids))
        for o in conn.execute(
            f"SELECT alert_id, attempts, sent_at, last_error FROM outbox WHERE alert_id IN ({ph2})",
            alert_ids,
        ).fetchall():
            outbox[o["alert_id"]] = {
                "attempts": o["attempts"] if o["attempts"] is not None else 0,
                "sent_at": o["sent_at"],
                "last_error": o["last_error"],
            }

    # 4. Zone names
    zone_ids = sorted({r["zone_id"] for r in alert_rows if r["zone_id"]})
    zone_names = {}
    if zone_ids:
        ph3 = ",".join("?" * len(zone_ids))
        for z in conn.execute(
            f"SELECT zone_id, name FROM watch_zones WHERE zone_id IN ({ph3})",
            zone_ids,
        ).fetchall():
            zone_names[z["zone_id"]] = z["name"]

    # 5. First signal time per event (MIN ingested_at)
    first_signal = {}
    if event_ids:
        ph4 = ",".join("?" * len(event_ids))
        for row in conn.execute(
            f"""
            SELECT es.event_id, MIN(s.ingested_at) AS first_at
            FROM event_signals es
            JOIN signals s ON s.signal_id = es.signal_id
            WHERE es.event_id IN ({ph4})
            GROUP BY es.event_id
            """,
            event_ids,
        ).fetchall():
            first_signal[row["event_id"]] = row["first_at"]

    # 6. Total alerts per event (from fetched rows)
    from collections import defaultdict
    total_alerts = defaultdict(int)
    for r in alert_rows:
        total_alerts[r["event_id"]] += 1

    # 7. Process each event group
    result = []
    # Group alerts by (event_id, version)
    groups = defaultdict(list)
    for r in alert_rows:
        groups[(r["event_id"], r["version"])].append(r)

    # Also get per-alert outbox info keyed by alert_id for quick lookup
    # (already in 'outbox' dict)

    for (event_id, version), ev_alerts in groups.items():
        # ---- zones (distinct zone_ids with names, first-seen order) ----
        zones_list = []
        seen_zones = set()
        for a in ev_alerts:
            zid = a["zone_id"]
            if zid and zid not in seen_zones:
                seen_zones.add(zid)
                zones_list.append({"zone_id": zid, "name": zone_names.get(zid, "")})

        # ---- channels aggregation ----
        ch_map = defaultdict(lambda: {
            "sent": 0, "failed": 0, "pending": 0,
            "first_sent_at": None, "last_error": None,
        })
        for a in ev_alerts:
            oid = a["alert_id"]
            o = outbox.get(oid, {"attempts": 0, "sent_at": None, "last_error": None})
            ch = a["channel"]
            c = ch_map[ch]
            if o["sent_at"] is not None:
                c["sent"] += 1
                if c["first_sent_at"] is None:
                    c["first_sent_at"] = o["sent_at"]
                if c["last_error"] is None:
                    c["last_error"] = o["last_error"]
            elif o["attempts"] == 0:
                c["pending"] += 1
            else:
                c["failed"] += 1
                if c["last_error"] is None:
                    c["last_error"] = o["last_error"]

        # ---- delivery status ----
        all_sent = all(c["sent"] == total_alerts[event_id] for c in ch_map.values())
        all_pending = all(c["pending"] == total_alerts[event_id] for c in ch_map.values())
        all_failed = all(c["failed"] == total_alerts[event_id] for c in ch_map.values())

        if all_sent:
            delivery_status = "delivered"
        elif all_pending:
            delivery_status = "pending"
        elif all_failed:
            delivery_status = "failed"
        else:
            delivery_status = "partial"

        # ---- brief dict (from events.brief or fallback) ----
        brief_dict = {}
        try:
            brief_dict = json.loads(ev_alerts[0]["brief"]) if ev_alerts and ev_alerts[0]["brief"] else {}
        except Exception:
            brief_dict = {}

        # ---- first signal / first alert times ----
        first_signal_at = first_signal.get(event_id)
        first_alert_at = min([a["created_at"] for a in ev_alerts]) if ev_alerts else None

        # ---- time_to_detect_seconds ----
        ttd = None
        fs = _parse_iso_seconds(first_signal_at)
        fa = _parse_iso_seconds(first_alert_at)
        if fs is not None and fa is not None:
            ttd = round(max(0, (fa - fs).total_seconds()), 2)

        # ---- origins/headline from brief ----
        brief_data = brief_dict if isinstance(brief_dict, dict) else {}
        origins = brief_data.get("origins", [])
        headline = brief_data.get("headline")
        signal_count = brief_data.get("signal_count", 0)
        origin_count = brief_data.get("origin_count", 0)
        place = brief_data.get("place")

        brief_out = {
            "place": place,
            "headline": headline,
            "signal_count": signal_count,
            "origin_count": origin_count,
            "origins": origins,
        }

        # ---- channel summaries ----
        channels = []
        for ch, c in ch_map.items():
            channels.append({
                "channel": ch,
                "sent_count": c["sent"],
                "failed_count": c["failed"],
                "pending_count": c["pending"],
                "first_sent_at": c["first_sent_at"],
                "last_error": c["last_error"],
            })

        # ---- time_to_detect_seconds formatting ----
        ttd_str = ttd if ttd is not None else None

        result.append({
            "event_id": event_id,
            "version": version,
            "category": ev_alerts[0]["category"] if ev_alerts else "",
            "severity": ev_alerts[0]["severity"] if ev_alerts else "",
            "confidence": ev_alerts[0]["confidence"] if ev_alerts else 0.0,
            "h3_r7": ev_alerts[0]["h3_r7"] if ev_alerts else "",
            "brief": brief_out,
            "zones": zones_list,
            "channels": channels,
            "first_signal_at": first_signal_at,
            "first_alert_at": first_alert_at,
            "time_to_detect_seconds": ttd_str,
            "delivery_status": delivery_status,
        })

    return result


def overview_counts(conn: sqlite3.Connection) -> dict:
    """Return KPI strip counts for the dashboard:
        alerts_24h, telegram_sent_24h, telegram_failed_24h,
        review_pending, zones_active, events_active, sources_enabled.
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
        SELECT COUNT(*) FROM event_index e
        WHERE e.state = 'active'
          AND e.category != 'other'
          AND e.confidence >= 0.40
          AND e.confidence < 0.65
          AND NOT EXISTS (
            SELECT 1 FROM audit_log a
            WHERE a.target = e.event_id AND a.action LIKE 'event.review.%'
          )
        """,
    ).fetchone()[0]

    zones_active = conn.execute(
        "SELECT COUNT(*) FROM watch_zones"
    ).fetchone()[0]

    events_active = conn.execute(
        "SELECT COUNT(*) FROM event_index WHERE state = 'active'"
    ).fetchone()[0]

    sources_enabled = conn.execute(
        "SELECT COUNT(*) FROM sources WHERE enabled = 1"
    ).fetchone()[0]

    telegram_pending_24h = conn.execute(
        """
        SELECT COUNT(*) FROM outbox o
        JOIN alerts a ON a.alert_id = o.alert_id
        WHERE a.channel = 'telegram'
          AND o.sent_at IS NULL
          AND o.attempts == 0
          AND a.created_at >= ?
        """,
        (now_minus_24,),
    ).fetchone()[0]

    return {
        "alerts_24h": alerts_24h,
        "telegram_sent_24h": telegram_sent_24h,
        "telegram_failed_24h": telegram_failed_24h,
        "telegram_pending_24h": telegram_pending_24h,
        "review_pending": review_pending,
        "zones_active": zones_active,
        "events_active": events_active,
        "sources_enabled": sources_enabled,
    }