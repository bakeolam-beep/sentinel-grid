"""Event clustering and confidence scoring."""
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import h3
from rapidfuzz import fuzz

from pipeline import geo
from pipeline import zones as zones_module
from pipeline import sse_bus
from ingest import geocoder

SOURCE_WEIGHTS = {"official": 0.80, "weather": 0.70, "rss": 0.60, "report": 0.25, "sensor": 0.80}
CATEGORY_SEVERITY = {"fire": "high", "security": "high", "flood": "high", "weather": "high", "accident": "medium", "protest": "medium", "utility": "medium", "health": "medium", "other": "low"}
PRECISION_ORDER = {"unknown": 0, "area": 1, "street": 2, "exact": 3}
H3_DISTANCE_MAX = 2
TIME_WINDOW_MINUTES = 60
TEXT_SIMILARITY_THRESHOLD = 75
NEAR_DUPLICATE_THRESHOLD = 95
ANONYMOUS_ORIGIN_CAP = 2
CRITICAL_CONFIDENCE = 0.85


class EventNotFoundError(Exception):
    pass


class EventNotReviewableError(Exception):
    pass


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def _signal_h3_ring(h3_r7, k=2):
    return set(h3.grid_disk(h3_r7, k))

def _h3_geojson(h3_r7) -> dict | None:
    """Build GeoJSON Polygon from an h3 r7 cell boundary."""
    if not h3_r7:
        return None
    try:
        boundary = h3.cell_to_boundary(h3_r7)
        ring = [[lon, lat] for (lat, lon) in boundary]
        ring.append(ring[0])
        return {"type": "Polygon", "coordinates": [ring]}
    except Exception:
        return None

def _h3_center(h3_r7) -> tuple | None:
    """Return (lat, lon) center of an h3 r7 cell, or None."""
    if not h3_r7:
        return None
    try:
        lat, lon = h3.cell_to_latlng(h3_r7)
        return (lat, lon)
    except Exception:
        return None

def find_candidate_events(conn, signal):
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=TIME_WINDOW_MINUTES)).isoformat(timespec="seconds")
    rows = conn.execute("SELECT * FROM event_index WHERE state='active' AND category=? AND last_updated_at >= ?", (signal["category"], cutoff)).fetchall()
    signal_ring = _signal_h3_ring(signal["h3_r7"], H3_DISTANCE_MAX)
    return [r for r in rows if r["h3_r7"] in signal_ring]

def merge_decision(conn, event_id, signal):
    event_signal_rows = conn.execute(
        "SELECT s.signal_id, s.text FROM signals s JOIN event_signals es ON s.signal_id = es.signal_id WHERE es.event_id=?",
        (event_id,),
    ).fetchall()
    for row in event_signal_rows:
        if fuzz.token_set_ratio(signal["text"] or "", row["text"] or "") >= TEXT_SIMILARITY_THRESHOLD:
            return (True, "text_similarity")
    signal_places = {p.lower() for p in geo.extract_place_candidates(signal["text"] or "")}
    if signal_places:
        for row in event_signal_rows:
            event_places = {p.lower() for p in geo.extract_place_candidates(row["text"] or "")}
            if signal_places & event_places:
                return (True, "shared_place")
    return (False, "none")

def compute_origin_group(conn, event_id, signal):
    existing = conn.execute(
        "SELECT es.origin_group, es.added_at, s.signal_id, s.text, s.source_type "
        "FROM event_signals es JOIN signals s ON es.signal_id = s.signal_id "
        "WHERE es.event_id=? ORDER BY es.added_at",
        (event_id,),
    ).fetchall()
    if signal["source_type"] == "report":
        report_groups = {}
        for row in existing:
            if row["source_type"] == "report":
                report_groups.setdefault(row["origin_group"], row["added_at"])
        if len(report_groups) >= ANONYMOUS_ORIGIN_CAP:
            return min(report_groups, key=lambda k: report_groups[k])
    for row in existing:
        if fuzz.token_set_ratio(signal["text"] or "", row["text"] or "") >= NEAR_DUPLICATE_THRESHOLD:
            return row["origin_group"]
    return signal["signal_id"]

def compute_confidence(conn, event_id):
    rows = conn.execute(
        "SELECT es.origin_group, s.source_type, es.added_at "
        "FROM event_signals es JOIN signals s ON es.signal_id = s.signal_id "
        "WHERE es.event_id=? ORDER BY es.added_at",
        (event_id,),
    ).fetchall()
    seen = {}
    for row in rows:
        if row["origin_group"] not in seen:
            seen[row["origin_group"]] = SOURCE_WEIGHTS.get(row["source_type"], 0.25)
    if not seen:
        return 0.0
    product = 1.0
    for w in seen.values():
        product *= (1.0 - w)
    return round(1.0 - product, 4)

def compute_severity(category, confidence):
    base = CATEGORY_SEVERITY.get(category, "low")
    if base == "high" and confidence >= CRITICAL_CONFIDENCE:
        return "critical"
    return base

def _material_check(old_severity, old_precision, old_category,
                    old_confidence,
                    new_severity, new_precision, new_category,
                    new_confidence) -> tuple[bool, str]:
    reasons = []
    if new_severity != old_severity:
        reasons.append(f"severity: {old_severity} -> {new_severity}")
    if PRECISION_ORDER.get(new_precision, 0) > PRECISION_ORDER.get(old_precision, 0):
        reasons.append(f"precision: {old_precision} -> {new_precision}")
    if new_category != old_category:
        reasons.append(f"category: {old_category} -> {new_category}")
    if round(abs(new_confidence - old_confidence), 4) >= 0.10:
        reasons.append(
            f"confidence: {old_confidence:.2f} -> {new_confidence:.2f}")
    return (bool(reasons), "; ".join(reasons) if reasons else "none")

def _build_brief(conn, event_id, category, confidence,
                 material: bool, material_reason: str) -> str:
    """Return JSON string with complete origin audit trail.
    Queries event_signals JOIN signals for this event_id.
    Computes:
      - signal_ids: list[str] — all signals in the event, ordered by added_at
      - signal_count: int — len(signal_ids)
      - origins: list[dict] — one per distinct origin_group, ordered by first added_at
          each dict: {"origin_group": str, "weight": float,
                      "source_types": list[str], "signal_count": int}
          weight = SOURCE_WEIGHTS.get(first_signal_source_type_in_group, 0.25)
          source_types = sorted unique source_types across signals in this origin
          signal_count = signals in this origin group
      - origin_count: int — len(origins)
    headline format:
      f"{cat_label} · {place_short} · {time_hm} UTC" (or without time)
      and brief["headline_short"] = f"{cat_label} · {place_short}"
    """
    rows = conn.execute(
        "SELECT es.origin_group, s.source_type, es.added_at, s.signal_id "
        "FROM event_signals es JOIN signals s ON s.signal_id = es.signal_id "
        "WHERE es.event_id=? ORDER BY es.added_at",
        (event_id,),
    ).fetchall()
    signal_ids = [row["signal_id"] for row in rows]
    signal_count = len(signal_ids)
    # Group by origin_group, preserving order of first added_at
    origin_groups = []
    seen = set()
    for row in rows:
        og = row["origin_group"]
        if og not in seen:
            seen.add(og)
            # Collect all signals in this origin group
            group_signals = [r for r in rows if r["origin_group"] == og]
            first = group_signals[0]
            weight = SOURCE_WEIGHTS.get(first["source_type"], 0.25)
            source_types = sorted({r["source_type"] for r in group_signals})
            origin_groups.append({
                "origin_group": og,
                "weight": weight,
                "source_types": source_types,
                "signal_count": len(group_signals),
            })
    origin_count = len(origin_groups)
    # Reuse place from previous version's brief if available.
    # Filter with LIKE to skip placeholder briefs (the "{}" written
    # temporarily during create_event).
    place = None
    prev = conn.execute(
        "SELECT brief FROM events WHERE event_id = ? "
        "AND brief LIKE '%\"place\"%' ORDER BY version DESC LIMIT 1",
        (event_id,),
    ).fetchone()
    if prev is not None:
        try:
            prev_brief = json.loads(prev["brief"])
            if isinstance(prev_brief, dict):
                place = prev_brief.get("place")
        except Exception:
            place = None

    # If no previous place, compute fresh from the first signal's coords.
    if not place:
        first_sig = conn.execute(
            "SELECT s.lat, s.lon FROM event_signals es "
            "JOIN signals s ON es.signal_id = s.signal_id "
            "WHERE es.event_id = ? ORDER BY es.added_at LIMIT 1",
            (event_id,),
        ).fetchone()
        if first_sig is not None and first_sig["lat"] is not None \
                and first_sig["lon"] is not None:
            place = geocoder.reverse_geocode(
                conn, first_sig["lat"], first_sig["lon"]
            )
            if place is None:
                place = f"{first_sig['lat']:.4f}, {first_sig['lon']:.4f}"

    # Resolve first_seen_at from the latest version row for this event
    first_seen_at = None
    fs_row = conn.execute(
        "SELECT first_seen_at FROM events WHERE event_id=? ORDER BY version ASC LIMIT 1",
        (event_id,),
    ).fetchone()
    if fs_row is not None:
        first_seen_at = fs_row["first_seen_at"]

    # New headline format: "{CatLabel} · {place_short} · {time_hm} UTC"
    cat_label = "Unclassified" if category == "other" else \
        category[:1].upper() + category[1:]
    place_short = place if place else "Unresolved location"
    if len(place_short) > 60:
        place_short = place_short[:57] + "..."
    time_hm = ""
    if first_seen_at and len(first_seen_at) >= 16:
        time_hm = first_seen_at[11:16]
    if time_hm:
        headline = f"{cat_label} · {place_short} · {time_hm} UTC"
    else:
        headline = f"{cat_label} · {place_short}"
    headline_short = f"{cat_label} · {place_short}"

    return json.dumps({
        "headline": headline,
        "headline_short": headline_short,
        "signal_count": signal_count,
        "origin_count": origin_count,
        "origins": origin_groups,
        "signal_ids": signal_ids,
        "last_material_change": material,
        "material_reason": material_reason,
        "place": place,
    })

def create_event(conn, signal) -> dict:
    event_id = str(uuid.uuid4())
    now = _now_iso()
    confidence = SOURCE_WEIGHTS.get(signal["source_type"], 0.25)
    severity = compute_severity(signal["category"], confidence)
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO events (event_id, version, tenant_id, category, severity, "
            "confidence, h3_r8, h3_r7, location_precision, brief, state, "
            "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (event_id, 1, "local", signal["category"], severity, confidence,
             signal["h3_r8"], signal["h3_r7"], signal["geo_precision"] or "unknown",
             "{}", "active", signal["ingested_at"], now),
        )
        conn.execute(
            "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
            "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (event_id, 1, "local", signal["category"], severity, confidence,
             signal["h3_r7"], "active", signal["ingested_at"], now),
        )
        conn.execute("INSERT INTO event_signals (signal_id, event_id, origin_group, added_at) VALUES (?,?,?,?)",
                     (signal["signal_id"], event_id, signal["signal_id"], now))
        brief = _build_brief(conn, event_id, signal["category"], confidence, True, "initial")
        conn.execute(
            "UPDATE events SET brief=? WHERE event_id=? AND version=1",
            (brief, event_id),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"event_id": event_id, "version": 1, "is_new": True}

def add_signal_to_event(conn, event_id: str, signal) -> dict:
    prev = conn.execute(
        "SELECT version, severity, location_precision, category, confidence "
        "FROM events WHERE event_id=? ORDER BY version DESC LIMIT 1",
        (event_id,),
    ).fetchone()
    prev_version = prev["version"]
    origin_group = compute_origin_group(conn, event_id, signal)
    now = _now_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("INSERT INTO event_signals (signal_id, event_id, origin_group, added_at) VALUES (?,?,?,?)",
                     (signal["signal_id"], event_id, origin_group, now))
        new_confidence = compute_confidence(conn, event_id)
        new_severity = compute_severity(signal["category"], new_confidence)
        old_precision = prev["location_precision"]
        new_precision = signal["geo_precision"] or "unknown"
        precision_to_store = new_precision if PRECISION_ORDER.get(new_precision, 0) > PRECISION_ORDER.get(old_precision, 0) else old_precision
        material, reason = _material_check(
            prev["severity"], prev["location_precision"], prev["category"],
            prev["confidence"],
            new_severity, precision_to_store, signal["category"],
            new_confidence,
        )
        new_version = prev_version + 1
        brief = _build_brief(conn, event_id, signal["category"], new_confidence, material, reason)
        conn.execute(
            "INSERT INTO events (event_id, version, tenant_id, category, severity, "
            "confidence, h3_r8, h3_r7, location_precision, brief, state, "
            "first_seen_at, last_updated_at) "
            "SELECT event_id, ?, tenant_id, ?, ?, ?, h3_r8, h3_r7, ?, ?, state, "
            "first_seen_at, ? FROM events WHERE event_id=? AND version=?",
            (new_version, signal["category"], new_severity, new_confidence,
             precision_to_store, brief, now, event_id, prev_version),
        )
        conn.execute(
            "UPDATE event_index SET current_version=?, severity=?, confidence=?, "
            "last_updated_at=? WHERE event_id=?",
            (new_version, new_severity, new_confidence, now, event_id),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"event_id": event_id, "version": new_version, "is_new": False, "material": material}

def assign_to_event(conn, signal):
    if signal["h3_r7"] is None:
        return {"event_id": None, "reason": "unlocated"}
    existing = conn.execute("SELECT event_id FROM event_signals WHERE signal_id=?", (signal["signal_id"],)).fetchone()
    if existing:
        return {"event_id": existing["event_id"], "already_assigned": True}
    candidates = find_candidate_events(conn, signal)
    for candidate in candidates:
        merged, _reason = merge_decision(conn, candidate["event_id"], signal)
        if merged:
            return add_signal_to_event(conn, candidate["event_id"], signal)
    return create_event(conn, signal)


def maybe_create_alerts(conn, signal_id: str, event_result: dict) -> int:
    """Create alert + outbox rows for qualifying zones. Returns count created."""
    if event_result is None or not event_result.get("event_id"):
        return 0
    if not (event_result.get("is_new") or event_result.get("material")):
        return 0
    event_id = event_result["event_id"]
    event = conn.execute(
        "SELECT * FROM events WHERE event_id=? ORDER BY version DESC LIMIT 1",
        (event_id,),
    ).fetchone()
    if event is None:
        return 0
    signal_row = conn.execute(
        "SELECT s.lat, s.lon FROM signals s "
        "JOIN event_signals es ON es.signal_id = s.signal_id "
        "WHERE es.event_id=? ORDER BY es.added_at LIMIT 1",
        (event_id,),
    ).fetchone()
    if signal_row is None or signal_row["lat"] is None or signal_row["lon"] is None:
        return 0
    lat = signal_row["lat"]
    lon = signal_row["lon"]
    zones = zones_module.zones_containing_point(conn, lat, lon)
    now = _now_iso()
    count = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        for zone in zones:
            # zones_containing_point does not return categories; fetch from watch_zones
            zone_row = conn.execute(
                "SELECT categories FROM watch_zones WHERE zone_id=?",
                (zone["zone_id"],),
            ).fetchone()
            zone_categories = json.loads(zone_row["categories"] or "[]") if zone_row else []
            if zone_categories and event["category"] not in zone_categories:
                continue
            # Inclusive boundary: confidence >= threshold triggers alert.
            # 0.60 < 0.65 (single RSS) → skip. 0.70 >= 0.65 (RSS+report) → alert.
            if event["confidence"] < zone["threshold"]:
                continue
            for channel in ("sse", "telegram"):
                cur = conn.execute(
                    "INSERT OR IGNORE INTO alerts (alert_id, event_id, version, zone_id, channel, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (str(uuid.uuid4()), event_id, event["version"], zone["zone_id"], channel, now),
                )
                if cur.rowcount > 0:
                    alert_id = conn.execute(
                        "SELECT alert_id FROM alerts WHERE event_id=? AND version=? AND zone_id=? AND channel=?",
                        (event_id, event["version"], zone["zone_id"], channel),
                    ).fetchone()["alert_id"]
                    conn.execute(
                        "INSERT INTO outbox (alert_id, attempts, next_attempt_at) VALUES (?, 0, ?)",
                        (alert_id, now),
                    )
                    count += 1
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return 0
    return count


def review_event(conn, event_id: str, reviewer_id: str,
                 action: str, note: str | None = None) -> dict:
    """Apply a review action to the event's latest version.
    action must be 'confirm' | 'reject' | 'resolve'.
    Returns {"event_id", "version", "action", "state"}.
    Raises EventNotFoundError if event doesn't exist.
    Raises EventNotReviewableError if event.state == 'merged'.
    Wrapped in BEGIN IMMEDIATE / COMMIT / ROLLBACK."""
    if action not in ("confirm", "reject", "resolve"):
        raise ValueError(f"invalid action: {action}")
    latest = conn.execute(
        "SELECT version, state FROM events WHERE event_id = ? "
        "ORDER BY version DESC LIMIT 1", (event_id,)
    ).fetchone()
    if latest is None:
        raise EventNotFoundError(f"event not found: {event_id}")
    if latest["state"] == "merged":
        raise EventNotReviewableError(
            "cannot review a merged event")
    new_state = {"confirm": "active",
                 "reject": "rejected",
                 "resolve": "resolved"}[action]
    now = _now_iso()
    detail_json = json.dumps({"version": latest["version"], "note": note or ""})
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "UPDATE events SET state = ?, last_updated_at = ? "
            "WHERE event_id = ? AND version = ?",
            (new_state, now, event_id, latest["version"]),
        )
        conn.execute(
            "UPDATE event_index SET state = ?, last_updated_at = ? "
            "WHERE event_id = ?",
            (new_state, now, event_id),
        )
        conn.execute(
            "INSERT INTO audit_log (actor, action, target, at, detail) "
            "VALUES (?,?,?,?,?)",
            (reviewer_id, f"event.review.{action}", event_id, now, detail_json),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"event_id": event_id, "version": latest["version"],
            "action": action, "state": new_state}


def list_events(conn, *, state: str = "active",
                category: str | None = None,
                zone_id: str | None = None,
                limit: int = 50,
                since: str | None = None,
                until: str | None = None) -> list[dict]:
    """List event_index rows with filters. Returns lightweight dicts.
    state: 'active' | 'rejected' | 'resolved' | 'merged' | 'all'
    If zone_id: filter to events whose h3_r7 is in zone_cells for that zone.
    since/until: ISO timestamps compared against first_seen_at."""
    query = (
        "SELECT e.event_id, e.current_version, e.category, e.severity, "
        "e.confidence, e.h3_r7, e.state, e.first_seen_at, e.last_updated_at, "
        "ev.brief, ev.location_precision, ev.h3_r8, ev.first_seen_at AS ev_first_seen, "
        "EXISTS (SELECT 1 FROM audit_log a WHERE a.target = e.event_id AND a.action LIKE 'event.review.%') AS has_review "
        "FROM event_index e "
        "LEFT JOIN events ev ON ev.event_id = e.event_id AND ev.version = e.current_version"
    )
    params = []
    where = []
    if state != "all":
        where.append("e.state = ?")
        params.append(state)
    if category:
        where.append("e.category = ?")
        params.append(category)
    if zone_id:
        where.append(
            "e.h3_r7 IN (SELECT h3_r7 FROM zone_cells WHERE zone_id = ?)")
        params.append(zone_id)
    if since:
        where.append("e.first_seen_at >= ?")
        params.append(since)
    if until:
        where.append("e.first_seen_at <= ?")
        params.append(until)
    if where:
        query += " WHERE " + " AND ".join(where)
    query += " ORDER BY e.last_updated_at DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(query, params).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        try:
            brief = json.loads(d.get("brief") or "{}")
        except Exception:
            brief = {}
        if not isinstance(brief, dict):
            brief = {}
        d["brief"] = brief
        d["place"] = brief.get("place")
        d["signal_count"] = brief.get("signal_count", 0)
        d["origin_count"] = brief.get("origin_count", 0)
        d["h3_center"] = _h3_center(d.get("h3_r7"))
        d["h3_polygon"] = _h3_geojson(d.get("h3_r7"))
        result.append(d)
    return result


def get_event_detail(conn, event_id: str) -> dict | None:
    """Return event detail: latest version, all versions, contributing
    signals, review history. Returns None if event doesn't exist."""
    latest = conn.execute(
        "SELECT * FROM events WHERE event_id = ? "
        "ORDER BY version DESC LIMIT 1", (event_id,)
    ).fetchone()
    if latest is None:
        return None
    versions = conn.execute(
        "SELECT * FROM events WHERE event_id = ? "
        "ORDER BY version DESC", (event_id,)
    ).fetchall()
    signals = conn.execute(
        "SELECT s.signal_id, s.source_id, s.source_type, s.external_id, "
        "s.text, s.language, s.lat, s.lon, s.geo_precision, s.h3_r7, "
        "s.category, s.category_confidence, s.processed_at, "
        "es.origin_group, es.added_at "
        "FROM event_signals es JOIN signals s ON es.signal_id = s.signal_id "
        "WHERE es.event_id = ? ORDER BY es.added_at", (event_id,)
    ).fetchall()
    reviews = conn.execute(
        "SELECT id, actor, action, at, detail FROM audit_log "
        "WHERE target = ? AND action LIKE 'event.review.%' "
        "ORDER BY id DESC LIMIT 50", (event_id,)
    ).fetchall()

    def _parse_event(row):
        d = dict(row)
        try: d["brief"] = json.loads(d["brief"])
        except Exception: pass
        d["h3_center"] = _h3_center(d.get("h3_r7"))
        d["h3_polygon"] = _h3_geojson(d.get("h3_r7"))
        return d

    return {
        "event": _parse_event(latest),
        "versions": [_parse_event(r) for r in versions],
        "signals": [dict(r) for r in signals],
        "reviews": [dict(r) for r in reviews],
    }
