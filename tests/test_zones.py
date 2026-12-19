import sqlite3
from pathlib import Path

import pytest

from pipeline import zones

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
LAGOS_SQUARE = {"type": "Polygon", "coordinates": [[[3.3, 6.5], [3.4, 6.5], [3.4, 6.6], [3.3, 6.6], [3.3, 6.5]]]}


def _conn(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "test.db"), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


def test_validate_polygon_rejects_unsupported_type():
    with pytest.raises(zones.ZoneInvalidError):
        zones.validate_polygon({"type": "Point", "coordinates": [0, 0]})


def test_validate_polygon_rejects_oversized_bbox():
    poly = {"type": "Polygon", "coordinates": [[[0, 0], [2.0, 0], [2.0, 2.0], [0, 2.0], [0, 0]]]}
    with pytest.raises(zones.ZoneInvalidError) as exc:
        zones.validate_polygon(poly)
    assert "too large" in str(exc.value)


def test_validate_polygon_accepts_small_polygon():
    zones.validate_polygon(LAGOS_SQUARE)


def test_validate_polygon_rejects_unclosed_ring():
    poly = {"type": "Polygon", "coordinates": [[[3.3, 6.5], [3.4, 6.5], [3.4, 6.6]]]}
    with pytest.raises(zones.ZoneInvalidError):
        zones.validate_polygon(poly)


def test_validate_polygon_rejects_bool_coordinate():
    poly = {"type": "Polygon", "coordinates": [[[True, False]] * 5]}
    with pytest.raises(zones.ZoneInvalidError):
        zones.validate_polygon(poly)


def test_create_zone_persists_and_computes_cells(tmp_path):
    conn = _conn(tmp_path)
    try:
        result = zones.create_zone(conn, name="Lagos Zone", polygon=LAGOS_SQUARE, categories=["fire"], threshold=0.70, timezone="UTC")
        assert "zone_id" in result and result["cell_count"] > 0
        count = conn.execute("SELECT count(*) FROM zone_cells WHERE zone_id=?", (result["zone_id"],)).fetchone()[0]
        assert count == result["cell_count"]
    finally:
        conn.close()


def test_create_zone_with_multipolygon(tmp_path):
    conn = _conn(tmp_path)
    try:
        poly = {"type": "MultiPolygon", "coordinates": [[[[3.3, 6.5], [3.4, 6.5], [3.4, 6.6], [3.3, 6.6], [3.3, 6.5]]], [[[3.7, 6.9], [3.8, 6.9], [3.8, 7.0], [3.7, 7.0], [3.7, 6.9]]]]}
        result = zones.create_zone(conn, name="Multi Zone", polygon=poly)
        assert result["cell_count"] > 0
        cells = {row["h3_r7"] for row in conn.execute("SELECT h3_r7 FROM zone_cells WHERE zone_id=?", (result["zone_id"],))}
        assert zones.geo.snap_to_h3(6.5244, 3.3792)[1] in cells
    finally:
        conn.close()


def test_create_zone_rejects_bad_timezone(tmp_path):
    conn = _conn(tmp_path)
    try:
        with pytest.raises(zones.ZoneInvalidError):
            zones.create_zone(conn, name="Bad TZ", polygon=LAGOS_SQUARE, timezone="Not/A/Real")
    finally:
        conn.close()


def test_create_zone_rejects_bad_threshold(tmp_path):
    conn = _conn(tmp_path)
    try:
        with pytest.raises(zones.ZoneInvalidError):
            zones.create_zone(conn, name="Zone", polygon=LAGOS_SQUARE, threshold=1.5)
        with pytest.raises(zones.ZoneInvalidError):
            zones.create_zone(conn, name="Zone", polygon=LAGOS_SQUARE, threshold=-0.1)
    finally:
        conn.close()


def test_create_zone_accepts_valid_non_utc_timezone(tmp_path):
    conn = _conn(tmp_path)
    try:
        result = zones.create_zone(conn, name="Lagos", polygon=LAGOS_SQUARE, timezone="Africa/Lagos")
        assert result["timezone"] == "Africa/Lagos"
        assert all(k in result for k in ("zone_id", "name", "cell_count", "threshold",
                                         "timezone", "created_at", "categories"))
    finally:
        conn.close()


def test_create_zone_accepts_america_new_york(tmp_path):
    conn = _conn(tmp_path)
    try:
        result = zones.create_zone(conn, name="NY Zone", polygon=LAGOS_SQUARE, timezone="America/New_York")
        assert result["timezone"] == "America/New_York"
    finally:
        conn.close()


def test_list_zones_returns_most_recent_first(tmp_path):
    conn = _conn(tmp_path)
    try:
        r1 = zones.create_zone(conn, name="Zone One", polygon=LAGOS_SQUARE)
        r2 = zones.create_zone(conn, name="Zone Two", polygon=LAGOS_SQUARE)
        zones_list = zones.list_zones(conn)
        assert len(zones_list) == 2
        assert zones_list[0]["zone_id"] == r2["zone_id"]
        assert zones_list[1]["zone_id"] == r1["zone_id"]
    finally:
        conn.close()


def test_get_zone_returns_none_for_unknown(tmp_path):
    conn = _conn(tmp_path)
    try:
        assert zones.get_zone(conn, "nonexistent") is None
    finally:
        conn.close()


def test_get_zone_returns_full_detail(tmp_path):
    conn = _conn(tmp_path)
    try:
        created = zones.create_zone(conn, name="Detail Zone", polygon=LAGOS_SQUARE, categories=["fire", "protest"], threshold=0.60)
        detail = zones.get_zone(conn, created["zone_id"])
        assert detail is not None and detail["zone_id"] == created["zone_id"]
        assert isinstance(detail["polygon_geojson"], dict)
        assert detail["polygon_geojson"]["type"] == "Polygon"
        assert detail["categories"] == ["fire", "protest"]
        assert detail["cell_count"] == created["cell_count"]
        assert detail["threshold"] == 0.60 and detail["timezone"] == "UTC"
    finally:
        conn.close()


def test_zones_containing_point_inside_zone(tmp_path):
    conn = _conn(tmp_path)
    try:
        zones.create_zone(conn, name="Lagos", polygon=LAGOS_SQUARE)
        result = zones.zones_containing_point(conn, 6.5244, 3.3792)
        assert len(result) == 1 and result[0]["name"] == "Lagos"
    finally:
        conn.close()


def test_zones_containing_point_outside_zone(tmp_path):
    conn = _conn(tmp_path)
    try:
        zones.create_zone(conn, name="Lagos", polygon=LAGOS_SQUARE)
        assert zones.zones_containing_point(conn, 0.0, 0.0) == []
    finally:
        conn.close()


def test_zones_containing_point_returns_empty_when_no_zones(tmp_path):
    conn = _conn(tmp_path)
    try:
        assert zones.zones_containing_point(conn, 6.5, 3.4) == []
    finally:
        conn.close()


def test_create_zone_default_threshold_is_0_65(tmp_path):
    conn = _conn(tmp_path)
    try:
        result = zones.create_zone(conn, name="Default Threshold Zone", polygon=LAGOS_SQUARE)
        assert result["threshold"] == 0.65
        row = conn.execute("SELECT threshold FROM watch_zones WHERE zone_id=?", (result["zone_id"],)).fetchone()
        assert row["threshold"] == 0.65
    finally:
        conn.close()
