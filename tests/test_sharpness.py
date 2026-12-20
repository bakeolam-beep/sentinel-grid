"""Sharpness tests for location, RSS HTML stripping, list_events enrichment,
classifier lexicon, and H3 polygon helpers.
"""
import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from ingest import rss
from pipeline import geo
from pipeline import classify
from pipeline import events
from pipeline import locate

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
LAGOS_H3_R7 = "87589c984ffffff"


def _fresh_conn(tmp_path):
    db_file = tmp_path / "sharpness_test.db"
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


def _insert_zone_lagos(conn):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, timezone, categories, threshold, created_at) "
        "VALUES (?, 'local', 'Lagos Zone', '{}', 'UTC', '[]', 0.65, ?)",
        ("zone-lagos", now),
    )
    conn.execute(
        "INSERT INTO zone_cells (zone_id, h3_r7) VALUES (?, ?)",
        ("zone-lagos", LAGOS_H3_R7),
    )


# ---- Test 1: RSS strips HTML from description ----


def test_rss_strips_html_from_description(tmp_path):
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>t</title>
<item><title>LASTMA reports bus crash</title><link>http://example.com/1</link><guid>1</guid>
<description><p>LASTMA says several injured</p><p>The post <a href='x'>x</a></p></description>
<pubDate>Mon, 01 Jan 2024 00:00:00 GMT</pubDate>
</item>
</channel>
</rss>
"""
    items = rss.parse_feed(xml, feed_url="https://example.com/feed.xml")
    assert len(items) == 1
    text = items[0]["text"]
    assert "<p>" not in text
    assert "LASTMA says" in text


# ---- Test 2: extract_place_candidates filters stopwords ----


def test_extract_place_candidates_filters_stopwords(tmp_path):
    result = geo.extract_place_candidates("Many injured as bus, truck crash in Lagos.")
    assert "Many" not in result
    assert "Lagos" in result


# ---- Test 3: locate prefers zone-relevant candidate ----


def test_locate_prefers_zone_relevant_candidate(tmp_path, monkeypatch):
    conn = _fresh_conn(tmp_path)
    _insert_zone_lagos(conn)

    async def fake_geocode(conn, query, language="en"):
        q = query.strip().lower()
        if q == "many":
            return {"lat": 46.2276, "lon": 2.2137, "precision": "street",
                    "display_name": "France", "uncertainty_radius_m": 100}
        if q == "lagos":
            return {"lat": 6.5223, "lon": 3.3843, "precision": "street",
                    "display_name": "Lagos", "uncertainty_radius_m": 100}
        return None

    monkeypatch.setattr("pipeline.locate.geocoder.geocode", fake_geocode)

    signal = {
        "lat": None,
        "lon": None,
        "geo_precision": None,
        "text": "Many injured as bus, truck crash in Lagos.",
        "language": "en",
    }
    result = asyncio.run(locate.locate(conn, signal))
    assert result["location_source"] == "geocoder"
    assert abs(result["lat"] - 6.5223) < 0.01, f"got lat {result['lat']}"
    assert abs(result["lon"] - 3.3843) < 0.01, f"got lon {result['lon']}"
    conn.close()


# ---- Test 4: list_events includes brief place/h3 polygon ----


def test_list_events_includes_brief_place_and_h3_polygon(tmp_path):
    conn = _fresh_conn(tmp_path)
    h3_r8, h3_r7 = geo.snap_to_h3(6.5244, 3.3792)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    brief = json.dumps({
        "headline": "fire (conf 0.75, 1 signal, 1 origin)",
        "signal_count": 1,
        "origin_count": 1,
        "origins": [],
        "signal_ids": ["sig-1"],
        "last_material_change": True,
        "material_reason": "initial",
        "place": "Lagos, Nigeria",
    })
    conn.execute(
        "INSERT INTO events (event_id, version, tenant_id, category, severity, "
        "confidence, h3_r8, h3_r7, location_precision, brief, state, "
        "first_seen_at, last_updated_at) VALUES (?,1,'local','fire','high',0.75,?,?,'street',?,'active',?,?)",
        ("evt-1", h3_r8, h3_r7, brief, now, now),
    )
    conn.execute(
        "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
        "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
        "VALUES (?,1,'local','fire','high',0.75,?,'active',?,?)",
        ("evt-1", h3_r7, now, now),
    )
    try:
        rows = events.list_events(conn, state="active", limit=50)
    finally:
        conn.close()
    assert len(rows) == 1
    item = rows[0]
    assert item["place"] == "Lagos, Nigeria"
    assert item["signal_count"] == 1
    assert item["origin_count"] == 1
    poly = item["h3_polygon"]
    assert poly["type"] == "Polygon"
    ring = poly["coordinates"][0]
    assert ring[0] == ring[-1]
    assert len(ring) >= 7
    center = item["h3_center"]
    assert center is not None
    assert abs(center[0] - 6.5223) < 0.01
    assert abs(center[1] - 3.3843) < 0.01


# ---- Test 5: classify Nigerian security terms ----


def test_classify_nigerian_security_terms():
    category, confidence, _basis = classify.classify(
        "Bandits kidnapped students in Kaduna"
    )
    assert category == "security"
    assert confidence >= 0.6

    category2, confidence2, _basis2 = classify.classify(
        "Tanker explosion gutted Lagos street"
    )
    assert category2 in ("fire", "accident")
    assert confidence2 >= 0.5


# ---- Test 6: _h3_geojson returns Polygon with closed ring ----


def test_h3_geojson_returns_polygon():
    result = events._h3_geojson(LAGOS_H3_R7)
    assert result["type"] == "Polygon"
    ring = result["coordinates"][0]
    assert ring[0] == ring[-1]
    assert len(ring) >= 7
