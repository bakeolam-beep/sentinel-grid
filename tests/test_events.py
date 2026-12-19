import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pipeline import events
from pipeline import geo
from pipeline import queue

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
LAGOS = (6.5244, 3.3792)
NYC = (40.7128, -74.0060)

def _fresh_conn(tmp_path):
    db_file = tmp_path / "events_test.db"
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn

def _make_signal(conn, *, text, source_type="report", category="fire",
                 lat=LAGOS[0], lon=LAGOS[1], ingested_offset_min=0,
                 geo_precision="exact"):
    inserted, sid = queue.enqueue(
        conn, source_id="test-src", source_type=source_type,
        external_id=f"ext-{uuid.uuid4()}", text=text,
        lat=lat, lon=lon, geo_precision=geo_precision,
    )
    h3_r8, h3_r7 = geo.snap_to_h3(lat, lon) if lat is not None else (None, None)
    ts = (datetime.now(timezone.utc) - timedelta(minutes=ingested_offset_min)
          ).isoformat(timespec="seconds")
    conn.execute(
        "UPDATE signals SET h3_r7=?, h3_r8=?, category=?, category_confidence=?, "
        "ingested_at=?, status='done', geo_precision=? WHERE signal_id=?",
        (h3_r7, h3_r8, category, 0.5, ts, geo_precision, sid),
    )
    return conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()

def _event_count(conn):
    return conn.execute("SELECT COUNT(DISTINCT event_id) AS c FROM events").fetchone()["c"]

def _signal_count(conn, event_id):
    return conn.execute(
        "SELECT COUNT(*) AS c FROM event_signals WHERE event_id=?", (event_id,)
    ).fetchone()["c"]

def test_create_event_from_single_signal_report(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        signal = _make_signal(conn, text="fire on Main Street", source_type="report")
        result = events.assign_to_event(conn, signal)
        assert result["is_new"] is True
        assert result["version"] == 1
        assert result["event_id"] is not None
        assert _event_count(conn) == 1
        assert _signal_count(conn, result["event_id"]) == 1
        row = conn.execute(
            "SELECT * FROM event_signals WHERE signal_id=?", (signal["signal_id"],)
        ).fetchone()
        assert row["origin_group"] == signal["signal_id"]
    finally:
        conn.close()

def test_create_event_weights_by_source_type(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        text_by_type = {
            "official": "alpha bravo", "weather": "xray yankee",
            "rss": "mike lima", "report": "tango sierra",
            "sensor": "november oscar",
        }
        for source_type, weight in events.SOURCE_WEIGHTS.items():
            signal = _make_signal(
                conn,
                text=text_by_type[source_type],
                source_type=source_type,
                category="other",
            )
            result = events.assign_to_event(conn, signal)
            assert result["is_new"] is True, f"{source_type} unexpectedly merged"
            ev = conn.execute(
                "SELECT confidence FROM events WHERE event_id=? AND version=1",
                (result["event_id"],),
            ).fetchone()
            assert abs(ev["confidence"] - weight) < 1e-9
    finally:
        conn.close()

def test_merge_similar_text_bumps_version(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire on Main Street near park")
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="fire on Main Street by the park")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is False
        assert r2["version"] == 2
        assert _event_count(conn) == 1
        assert _signal_count(conn, r1["event_id"]) == 2
        ei = conn.execute(
            "SELECT current_version FROM event_index WHERE event_id=?",
            (r1["event_id"],),
        ).fetchone()
        assert ei["current_version"] == 2
    finally:
        conn.close()

def test_merge_shared_place_creates_new_origin(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire near Lagos market")
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="fire at Lagos plaza")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is False
        row = conn.execute(
            "SELECT origin_group FROM event_signals WHERE signal_id=?",
            (s2["signal_id"],),
        ).fetchone()
        assert row["origin_group"] == s2["signal_id"]
    finally:
        conn.close()

def test_no_merge_different_category(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire on Main Street", category="fire")
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="fire on Main Street", category="security")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is True
        assert _event_count(conn) == 2
    finally:
        conn.close()

def test_no_merge_distant_h3(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire on Main Street", lat=LAGOS[0], lon=LAGOS[1])
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="fire on Main Street", lat=NYC[0], lon=NYC[1])
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is True
        assert _event_count(conn) == 2
    finally:
        conn.close()

def test_no_merge_time_gap_exceeds_window(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        old = (datetime.now(timezone.utc) - timedelta(minutes=120)
               ).isoformat(timespec="seconds")
        s1 = _make_signal(conn, text="fire on Main Street")
        r1 = events.assign_to_event(conn, s1)
        conn.execute(
            "UPDATE event_index SET last_updated_at=? WHERE event_id=?",
            (old, r1["event_id"]),
        )
        conn.execute(
            "UPDATE events SET last_updated_at=? WHERE event_id=? AND version=1",
            (old, r1["event_id"]),
        )
        s2 = _make_signal(conn, text="fire on Main Street")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is True
        assert _event_count(conn) == 2
    finally:
        conn.close()

def test_no_merge_no_similarity_no_shared_place(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire on Main Street")
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="unrelated completely different words here")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is True
        assert _event_count(conn) == 2
    finally:
        conn.close()

def test_anonymous_origin_cap_two(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        sA = _make_signal(conn, text="fire near Lagos park", source_type="report")
        r = events.assign_to_event(conn, sA)
        event_id = r["event_id"]
        now = events._now_iso()
        sB = _make_signal(conn, text="fire near Lagos square", source_type="report")
        conn.execute(
            "INSERT INTO event_signals (signal_id, event_id, origin_group, added_at) "
            "VALUES (?,?,?,?)",
            (sB["signal_id"], event_id, sB["signal_id"],
             (datetime.now(timezone.utc) + timedelta(minutes=1))
             .isoformat(timespec="seconds")),
        )
        sC = _make_signal(conn, text="fire near Lagos garden", source_type="report")
        group = events.compute_origin_group(conn, event_id, sC)
        assert group == sA["signal_id"]
    finally:
        conn.close()

def test_confidence_noisy_or_mixed_sources(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s_official = _make_signal(conn, text="fire near Lagos park", source_type="official")
        s_report = _make_signal(conn, text="fire near Lagos square", source_type="report")
        r1 = events.assign_to_event(conn, s_official)
        r2 = events.assign_to_event(conn, s_report)
        assert r2["version"] == 2
        ev = conn.execute(
            "SELECT confidence FROM events WHERE event_id=? AND version=2",
            (r1["event_id"],),
        ).fetchone()
        w_official = events.SOURCE_WEIGHTS["official"]
        w_report = events.SOURCE_WEIGHTS["report"]
        expected = round(1.0 - (1.0 - w_official) * (1.0 - w_report), 4)
        assert abs(ev["confidence"] - expected) < 1e-9
    finally:
        conn.close()

def test_severity_critical_upgrade(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire on Main Street near park", source_type="official")
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="fire on Main Street by the park", source_type="sensor")
        r2 = events.assign_to_event(conn, s2)
        assert r2["version"] == 2
        ev = conn.execute(
            "SELECT severity FROM events WHERE event_id=? AND version=2",
            (r1["event_id"],),
        ).fetchone()
        assert ev["severity"] == "critical"
    finally:
        conn.close()

def test_severity_medium_no_upgrade(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        signal = _make_signal(conn, text="accident on Main Street", category="accident")
        result = events.assign_to_event(conn, signal)
        ev = conn.execute(
            "SELECT severity FROM events WHERE event_id=? AND version=1",
            (result["event_id"],),
        ).fetchone()
        assert ev["severity"] == "medium"
    finally:
        conn.close()

def test_material_change_severity_upgrade(tmp_path):
    """Same category fire; first signal official (conf 0.8 → severity high),
    second signal report merges (sim 90.5) → conf 0.85 → critical → severity changes."""
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire on Main Street near park", source_type="official")
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="fire on Main Street by the park", source_type="report")
        r2 = events.assign_to_event(conn, s2)
        assert r2["version"] == 2
        assert r2["material"] is True
        brief = json.loads(conn.execute(
            "SELECT brief FROM events WHERE event_id=? AND version=2",
            (r1["event_id"],),
        ).fetchone()["brief"])
        assert brief["material_reason"].startswith("severity:")
    finally:
        conn.close()

def test_material_change_precision_upgrade(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire on Main Street", geo_precision="area")
        # override geo_precision to area after _make_signal set exact
        sid = s1["signal_id"]
        conn.execute(
            "UPDATE signals SET geo_precision='area' WHERE signal_id=?", (sid,)
        )
        s1 = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="fire on Main Street", geo_precision="exact")
        r2 = events.assign_to_event(conn, s2)
        assert r2["version"] == 2
        assert r2["material"] is True
        brief = json.loads(conn.execute(
            "SELECT brief FROM events WHERE event_id=? AND version=2",
            (r1["event_id"],),
        ).fetchone()["brief"])
        assert brief["material_reason"].startswith("precision:")
    finally:
        conn.close()

def test_no_material_change_no_severity_change(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire on Main Street", category="fire")
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="fire on Main Street", category="fire")
        r2 = events.assign_to_event(conn, s2)
        assert r2["version"] == 2
        assert r2["material"] is False
    finally:
        conn.close()


def test_material_check_confidence_delta_fires(tmp_path):
    """Confidence upgrade 0.60 → 0.70 triggers material=True
    (round(0.70-0.60,4)=0.10 >= 0.10)."""
    from pipeline.events import _material_check
    conn = _fresh_conn(tmp_path)
    try:
        ok, reason = _material_check(
            "high", "exact", "fire", 0.60,
            "high", "exact", "fire", 0.70,
        )
        assert ok is True
        assert reason == "confidence: 0.60 -> 0.70"
    finally:
        conn.close()


def test_material_check_confidence_delta_below_threshold_not_fires(tmp_path):
    """Delta 0.075 < 0.10 → material=False."""
    from pipeline.events import _material_check
    conn = _fresh_conn(tmp_path)
    try:
        ok, reason = _material_check(
            "high", "exact", "fire", 0.70,
            "high", "exact", "fire", 0.775,
        )
        assert ok is False
        assert reason == "none"
    finally:
        conn.close()


def test_material_check_confidence_delta_exact_threshold_fires(tmp_path):
    """Delta exactly 0.10 → material=True."""
    from pipeline.events import _material_check
    conn = _fresh_conn(tmp_path)
    try:
        ok, reason = _material_check(
            "high", "exact", "fire", 0.70,
            "high", "exact", "fire", 0.80,
        )
        assert ok is True
        assert reason == "confidence: 0.70 -> 0.80"
    finally:
        conn.close()


def test_idempotent_same_signal_twice(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        signal = _make_signal(conn, text="fire on Main Street")
        r1 = events.assign_to_event(conn, signal)
        r2 = events.assign_to_event(conn, signal)
        assert r2["already_assigned"] is True
        assert r2["event_id"] == r1["event_id"]
        assert _signal_count(conn, r1["event_id"]) == 1
    finally:
        conn.close()

def test_unlocated_signal_no_event(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        signal = _make_signal(
            conn, text="something random", lat=None, lon=None,
        )
        conn.execute(
            "UPDATE signals SET h3_r7=NULL, h3_r8=NULL WHERE signal_id=?",
            (signal["signal_id"],),
        )
        signal = conn.execute("SELECT * FROM signals WHERE signal_id=?",
                              (signal["signal_id"],)).fetchone()
        result = events.assign_to_event(conn, signal)
        assert result == {"event_id": None, "reason": "unlocated"}
        assert _event_count(conn) == 0
    finally:
        conn.close()

def test_event_index_synced_with_events(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire on Main Street")
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="fire on Main Street")
        r2 = events.assign_to_event(conn, s2)
        latest = conn.execute(
            "SELECT MAX(version) AS v FROM events WHERE event_id=?",
            (r1["event_id"],),
        ).fetchone()["v"]
        ei = conn.execute(
            "SELECT current_version FROM event_index WHERE event_id=?",
            (r1["event_id"],),
        ).fetchone()
        assert ei["current_version"] == latest == 2
    finally:
        conn.close()



# ---- NEW: alert creation tests ----
def _make_zone(conn, name="Test Zone", categories=None, threshold=0.20):
    """Create a zone that contains the test point (6.5244, 3.3792).
    Uses a rectangle polygon that covers lat 6-7, lon 3-4, which contains
    the test point and covers its h3_r7 cell."""
    import uuid
    from pipeline import zones as zones_module
    polygon = {
        "type": "Polygon",
        "coordinates": [[[3.0, 6.0], [4.0, 6.0], [4.0, 7.0], [3.0, 7.0], [3.0, 6.0]]]
    }
    return zones_module.create_zone(
        conn,
        name=name,
        polygon=polygon,
        categories=categories if categories is not None else ["fire"],
        threshold=threshold,
    )

def _make_signal_with_event(conn, category="fire"):
    """Create a signal (report source), locate it, and create an event.
    Returns (signal, event_result)."""
    import uuid
    _, sid = queue.enqueue(
        conn, source_id="t", source_type="report",
        external_id=f"e-{uuid.uuid4()}", text="test fire",
        lat=6.5244, lon=3.3792, geo_precision="exact",
    )
    h3_r8, h3_r7 = geo.snap_to_h3(6.5244, 3.3792)
    conn.execute(
        "UPDATE signals SET h3_r7=?, h3_r8=?, category=?, ingested_at=?, status='done' WHERE signal_id=?",
        (h3_r7, h3_r8, category, datetime.now(timezone.utc).isoformat(timespec="seconds"), sid),
    )
    signal = conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()
    event_result = events.assign_to_event(conn, signal)
    return signal, event_result

def test_maybe_create_alerts_no_event(tmp_path):
    """event_result with None event_id -> 0 alerts."""
    from pipeline.events import maybe_create_alerts
    conn = _fresh_conn(tmp_path)
    try:
        signal, event_result = _make_signal_with_event(conn)
        result = {"event_id": None}
        count = maybe_create_alerts(conn, signal["signal_id"], result)
        assert count == 0, f"expected 0, got {count}"
    finally:
        conn.close()


def test_maybe_create_alerts_no_material(tmp_path):
    """event_result with is_new=False and material=False -> 0 alerts."""
    from pipeline.events import maybe_create_alerts
    conn = _fresh_conn(tmp_path)
    try:
        signal, event_result = _make_signal_with_event(conn)
        result = {"event_id": event_result["event_id"], "is_new": False, "material": False}
        count = maybe_create_alerts(conn, signal["signal_id"], result)
        assert count == 0, f"expected 0, got {count}"
    finally:
        conn.close()


def test_maybe_create_alerts_creates_for_new_event(tmp_path):
    """New event with zone -> 2 alerts (sse+telegram) + 2 outbox rows."""
    from pipeline.events import maybe_create_alerts
    conn = _fresh_conn(tmp_path)
    try:
        signal, event_result = _make_signal_with_event(conn)
        # Create a zone containing the test point
        _make_zone(conn)
        result = {"event_id": event_result["event_id"], "is_new": True, "material": True}
        count = maybe_create_alerts(conn, signal["signal_id"], result)
        # Should have 2 alerts (sse+telegram) x 1 zone = 2
        assert count == 2, f"expected 2 alerts, got {count}"
        # Verify outbox rows
        outbox_count = conn.execute(
            "SELECT COUNT(*) AS c FROM outbox").fetchone()["c"]
        assert outbox_count == 2, f"expected 2 outbox rows, got {outbox_count}"
    finally:
        conn.close()


def test_maybe_create_alerts_respects_threshold(tmp_path):
    """Zone threshold 0.9, event confidence 0.25 -> 0 alerts (conf too low)."""
    from pipeline.events import maybe_create_alerts
    conn = _fresh_conn(tmp_path)
    try:
        signal, event_result = _make_signal_with_event(conn)
        # Event confidence is report weight = 0.25
        # Create a zone with threshold 0.9
        _make_zone(conn, threshold=0.90)
        result = {"event_id": event_result["event_id"], "is_new": True, "material": True}
        count = maybe_create_alerts(conn, signal["signal_id"], result)
        assert count == 0, f"expected 0 (threshold too high), got {count}"
    finally:
        conn.close()


def test_maybe_create_alerts_respects_categories(tmp_path):
    """Zone categories ['accident'], event category fire -> 0 alerts."""
    from pipeline.events import maybe_create_alerts
    conn = _fresh_conn(tmp_path)
    try:
        signal, event_result = _make_signal_with_event(conn)
        # Create a zone with wrong categories
        _make_zone(conn, categories=["accident"])
        result = {"event_id": event_result["event_id"], "is_new": True, "material": True}
        count = maybe_create_alerts(conn, signal["signal_id"], result)
        assert count == 0, f"expected 0 (wrong category), got {count}"
    finally:
        conn.close()


def test_maybe_create_alerts_idempotent(tmp_path):
    """Call maybe_create_alerts twice with same event -> still 2 alerts total."""
    from pipeline.events import maybe_create_alerts
    conn = _fresh_conn(tmp_path)
    try:
        signal, event_result = _make_signal_with_event(conn)
        # Create a zone containing the test point
        _make_zone(conn)
        result = {"event_id": event_result["event_id"], "is_new": True, "material": True}
        count1 = maybe_create_alerts(conn, signal["signal_id"], result)
        count2 = maybe_create_alerts(conn, signal["signal_id"], result)
        # INSERT OR IGNORE on unique (event_id, version, zone_id, channel) ensures no dupes
        # count2 should be 0 (all alerts already exist)
        assert count1 == 2, f"expected 2 on first call, got {count1}"
        assert count2 == 0, f"expected 0 on second call, got {count2}"
        # Verify total alerts
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM alerts").fetchone()["c"]
        assert total == 2, f"expected 2 alerts total, got {total}"
        # Verify outbox rows (only for inserted alerts)
        outbox_count = conn.execute(
            "SELECT COUNT(*) AS c FROM outbox").fetchone()["c"]
        assert outbox_count == 2, f"expected 2 outbox rows, got {outbox_count}"
    finally:
        conn.close()


def test_brief_signal_ids_populated(tmp_path):
    """Event from one signal: signal_ids populated, signal_count=1, origin_count=1."""
    conn = _fresh_conn(tmp_path)
    try:
        signal = _make_signal(conn, text="fire on Main Street")
        result = events.assign_to_event(conn, signal)
        assert result["is_new"] is True
        brief = json.loads(conn.execute(
            "SELECT brief FROM events WHERE event_id=? AND version=1",
            (result["event_id"],),
        ).fetchone()["brief"])
        assert brief["signal_ids"] == [signal["signal_id"]]
        assert brief["signal_count"] == 1
        assert brief["origin_count"] == 1
        assert len(brief["origins"]) == 1
    finally:
        conn.close()


def test_brief_origin_count_distinct_when_text_different(tmp_path):
    """Two signals with different text merge via shared place but have different origins."""
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire near Lagos market", source_type="report")
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="fire at Lagos plaza", source_type="report")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is False
        assert r2["version"] == 2
        brief = json.loads(conn.execute(
            "SELECT brief FROM events WHERE event_id=? AND version=2",
            (r1["event_id"],),
        ).fetchone()["brief"])
        assert brief["signal_count"] == 2
        assert brief["origin_count"] == 2
        assert len(brief["origins"]) == 2
        for orig in brief["origins"]:
            assert orig["weight"] == 0.25
    finally:
        conn.close()


def test_brief_origin_count_collapsed_when_near_duplicate(tmp_path):
    """Two signals with identical text near-dup (>=95 similarity) merge into one origin."""
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="fire on Main Street")
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="fire on Main Street")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is False
        assert r2["version"] == 2
        brief = json.loads(conn.execute(
            "SELECT brief FROM events WHERE event_id=? AND version=2",
            (r1["event_id"],),
        ).fetchone()["brief"])
        assert brief["signal_count"] == 2
        assert brief["origin_count"] == 1
        assert len(brief["origins"]) == 1
        assert brief["origins"][0]["signal_count"] == 2
    finally:
        conn.close()


def test_brief_mixed_source_types_two_origins(tmp_path):
    """Three signals: two reports with different text and one rss, all merged same event via shared place."""
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _make_signal(conn, text="Lagos fire on Main Street", source_type="report")
        r1 = events.assign_to_event(conn, s1)
        s2 = _make_signal(conn, text="Lagos explosion at Central Station", source_type="report")
        r2 = events.assign_to_event(conn, s2)
        s3 = _make_signal(conn, text="Lagos flood in Downtown", source_type="rss")
        r3 = events.assign_to_event(conn, s3)
        assert r3["version"] == 3
        brief = json.loads(conn.execute(
            "SELECT brief FROM events WHERE event_id=? AND version=3",
            (r1["event_id"],),
        ).fetchone()["brief"])
        assert brief["origin_count"] == 3
        assert len(brief["origins"]) == 3
        weights = sorted([o["weight"] for o in brief["origins"]])
        assert 0.25 in weights
        assert 0.6 in weights
        conf_row = conn.execute(
            "SELECT confidence FROM events WHERE event_id=? AND version=3",
            (r1["event_id"],),
        ).fetchone()
        expected_conf = events.compute_confidence(conn, r1["event_id"])
        assert abs(conf_row["confidence"] - expected_conf) < 1e-9
    finally:
        conn.close()


def test_brief_includes_place_from_reverse_geocode(tmp_path, monkeypatch):
    from ingest import geocoder
    monkeypatch.setattr(geocoder, "reverse_geocode", lambda conn, lat, lon: "Abuja, Nigeria")
    conn = _fresh_conn(tmp_path)
    try:
        signal = _make_signal(conn, text="fire on Main Street", lat=9.05, lon=7.45)
        result = events.assign_to_event(conn, signal)
        assert result["is_new"] is True
        brief = json.loads(conn.execute(
            "SELECT brief FROM events WHERE event_id=? AND version=1",
            (result["event_id"],),
        ).fetchone()["brief"])
        assert brief["place"] == "Abuja, Nigeria"
    finally:
        conn.close()


def test_brief_place_falls_back_to_coords(tmp_path, monkeypatch):
    from ingest import geocoder
    monkeypatch.setattr(geocoder, "reverse_geocode", lambda conn, lat, lon: None)
    conn = _fresh_conn(tmp_path)
    try:
        signal = _make_signal(conn, text="fire on Main Street", lat=9.05, lon=7.45)
        result = events.assign_to_event(conn, signal)
        assert result["is_new"] is True
        brief = json.loads(conn.execute(
            "SELECT brief FROM events WHERE event_id=? AND version=1",
            (result["event_id"],),
        ).fetchone()["brief"])
        assert brief["place"] == "9.0500, 7.4500"
    finally:
        conn.close()


def test_brief_place_reused_from_previous_version(tmp_path, monkeypatch):
    from ingest import geocoder
    # v1: success
    monkeypatch.setattr(geocoder, "reverse_geocode", lambda conn, lat, lon: "Abuja, Nigeria")
    conn = _fresh_conn(tmp_path)
    try:
        signal1 = _make_signal(conn, text="fire on Main Street", lat=9.05, lon=7.45)
        r1 = events.assign_to_event(conn, signal1)
        assert r1["version"] == 1

        # v2: 2nd reverse_geocode call should return None (simulate no coords)
        call_count = {"n": 0}
        original = geocoder.reverse_geocode

        def counting_reverse(conn, lat, lon):
            call_count["n"] += 1
            if call_count["n"] >= 2:
                return None
            return "Abuja, Nigeria"
        geocoder.reverse_geocode = counting_reverse

        signal2 = _make_signal(conn, text="fire on Main Street", lat=9.05, lon=7.45)
        r2 = events.assign_to_event(conn, signal2)
        assert r2["version"] == 2

        brief = json.loads(conn.execute(
            "SELECT brief FROM events WHERE event_id=? AND version=2",
            (r1["event_id"],),
        ).fetchone()["brief"])
        assert brief["place"] == "Abuja, Nigeria", f"expected reused, got {brief.get('place')}"
        assert call_count["n"] == 0, f"expected 0 reverse_geocode calls (reused), got {call_count['n']}"
    finally:
        conn.close()
        geocoder.reverse_geocode = original


def test_brief_place_none_when_unlocated(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        # unlocated signal has h3_r7=None, assign_to_event returns early
        signal = _make_signal(conn, text="fire on Main Street", lat=None, lon=None)
        result = events.assign_to_event(conn, signal)
        # unlocated returns {"event_id": None, "reason": "unlocated"}
        assert result["event_id"] is None
        # No event created, so no brief
        assert _event_count(conn) == 0
    finally:
        conn.close()


def _insert_alert_test_event(conn, *, signal_id, event_id, confidence):
    """Insert a signal (at Lagos point) linked to an event with given
    confidence. Returns nothing. Signal has lat/lon for zone lookup."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    h3_r8, h3_r7 = geo.snap_to_h3(6.5244, 3.3792)
    conn.execute(
        "INSERT INTO signals (signal_id, tenant_id, source_id, source_type, "
        "external_id, text, language, lat, lon, geo_precision, published_at, "
        "ingested_at, status, h3_r7, h3_r8, category, category_confidence) "
        "VALUES (?, 'local', 't', 'report', ?, 'test fire', 'und', ?, ?, 'exact', ?, ?, 'done', ?, ?, 'fire', 0.5)",
        (signal_id, signal_id, 6.5244, 3.3792, now, now, h3_r7, h3_r8),
    )
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, first_seen_at, last_updated_at) "
        "VALUES (?, 1, 'local', 'fire', 'high', ?, ?, ?, 'exact', ?, 'active', ?, ?)",
        (event_id, confidence, h3_r8, h3_r7, "{}", now, now),
    )
    conn.execute(
        "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
        "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
        "VALUES (?, 1, 'local', 'fire', 'high', ?, ?, 'active', ?, ?)",
        (event_id, confidence, h3_r7, now, now),
    )
    conn.execute(
        "INSERT INTO event_signals (signal_id, event_id, origin_group, added_at) "
        "VALUES (?, ?, ?, ?)",
        (signal_id, event_id, signal_id, now),
    )


def test_alert_boundary_is_inclusive(tmp_path):
    """confidence == threshold (0.65) fires alerts (inclusive boundary);
    0.64 < 0.65 skips. Zone threshold=0.65, categories=['fire']."""
    from pipeline.events import maybe_create_alerts
    conn = _fresh_conn(tmp_path)
    try:
        # Zone at Lagos with threshold=0.65, categories=['fire']
        _make_zone(conn, name="Lagos Zone", threshold=0.65)

        # Event v1 with confidence exactly 0.65 (== threshold) -> 2 alerts
        sig_v1 = str(uuid.uuid4())
        ev_v1 = str(uuid.uuid4())
        _insert_alert_test_event(conn, signal_id=sig_v1, event_id=ev_v1, confidence=0.65)
        conn.commit()
        result1 = {"event_id": ev_v1, "is_new": True, "material": True}
        count1 = maybe_create_alerts(conn, sig_v1, result1)
        assert count1 == 2, f"expected 2 alerts (0.65 == 0.65 inclusive), got {count1}"

        # Event v2 with confidence 0.64 (just below threshold) -> 0 alerts
        sig_v2 = str(uuid.uuid4())
        ev_v2 = str(uuid.uuid4())
        _insert_alert_test_event(conn, signal_id=sig_v2, event_id=ev_v2, confidence=0.64)
        conn.commit()
        result2 = {"event_id": ev_v2, "is_new": True, "material": True}
        count2 = maybe_create_alerts(conn, sig_v2, result2)
        assert count2 == 0, f"expected 0 alerts (0.64 < 0.65), got {count2}"
    finally:
        conn.close()
