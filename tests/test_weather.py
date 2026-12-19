"""Unit tests for pipeline/weather.py forecast→signal derivation."""
import json
import sqlite3
from pathlib import Path

import h3
import pytest

from pipeline import weather

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def _fresh_conn(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "weather_test.db"), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


def _forecast(**overrides):
    base = {
        "hourly": {
            "time": ["2026-12-19T00:00", "2026-12-19T01:00", "2026-12-19T02:00"],
            "precipitation": [0, 0, 0],
            "windspeed_10m": [5, 5, 5],
            "temperature_2m": [20, 20, 20],
            "cape": [100, 100, 100],
        }
    }
    for k, v in overrides.items():
        base["hourly"][k] = v
    return base


def _zone(zone_id="z-test", name="Test Zone"):
    return {
        "zone_id": zone_id,
        "name": name,
        "lat": 6.5,
        "lon": 3.4,
    }


def test_derive_signals_heavy_rain_creates_flood():
    f = _forecast(precipitation=[0, 0, 25])
    signals = weather.derive_signals(f, _zone())
    assert len(signals) == 1
    assert "flood" in signals[0]["text"].lower()
    assert "flood" in signals[0]["external_id"]
    assert signals[0]["source_type"] == "weather"


def test_derive_signals_high_wind_creates_weather():
    f = _forecast(windspeed_10m=[10, 65, 40])
    signals = weather.derive_signals(f, _zone())
    assert len(signals) == 1
    assert "wind" in signals[0]["text"].lower()
    assert "weather" in signals[0]["external_id"]


def test_derive_signals_high_temp_creates_weather():
    f = _forecast(temperature_2m=[30, 42, 35])
    signals = weather.derive_signals(f, _zone())
    assert len(signals) == 1
    assert "heat" in signals[0]["text"].lower()
    assert "weather" in signals[0]["external_id"]


def test_derive_signals_low_temp_creates_weather():
    f = _forecast(temperature_2m=[10, -5, 5])
    signals = weather.derive_signals(f, _zone())
    assert len(signals) == 1
    assert "freeze" in signals[0]["text"].lower()
    assert "weather" in signals[0]["external_id"]


def test_derive_signals_high_cape_creates_weather():
    f = _forecast(cape=[100, 2500, 800])
    signals = weather.derive_signals(f, _zone())
    assert len(signals) == 1
    assert "storm" in signals[0]["text"].lower()
    assert "weather" in signals[0]["external_id"]


def test_derive_signals_multiple_conditions_single_weather_signal():
    f = _forecast(windspeed_10m=[10, 65, 40], temperature_2m=[30, 42, 35])
    signals = weather.derive_signals(f, _zone())
    weather_signals = [s for s in signals if "weather" in s["external_id"]]
    assert len(weather_signals) == 1
    text = weather_signals[0]["text"].lower()
    assert "wind" in text
    assert "heat" in text


def test_derive_signals_flood_and_weather_separate():
    f = _forecast(precipitation=[0, 0, 25], windspeed_10m=[10, 65, 40])
    signals = weather.derive_signals(f, _zone())
    assert len(signals) == 2
    # One has flood in text, other has wind
    flood_sig = next(s for s in signals if "flood risk" in s["text"].lower())
    weather_sig = next(s for s in signals if "high wind" in s["text"].lower())
    assert flood_sig is not None
    assert weather_sig is not None
    assert flood_sig["external_id"].endswith("-flood-2026-12-19")
    assert weather_sig["external_id"].endswith("-weather-2026-12-19")


def test_derive_signals_no_conditions_returns_empty():
    f = _forecast()
    signals = weather.derive_signals(f, _zone())
    assert signals == []


def test_derive_signals_malformed_data_returns_empty():
    assert weather.derive_signals({}, _zone()) == []
    assert weather.derive_signals({"hourly": {}}, _zone()) == []
    assert weather.derive_signals({"hourly": {"time": []}}, _zone()) == []
    assert weather.derive_signals(None, _zone()) == []


def test_derive_signals_external_id_includes_date():
    f1 = _forecast(precipitation=[0, 0, 25])
    f1["hourly"]["time"] = ["2026-12-19T00:00"]
    s1 = weather.derive_signals(f1, _zone())
    f2 = _forecast(precipitation=[0, 0, 25])
    f2["hourly"]["time"] = ["2026-12-20T00:00"]
    s2 = weather.derive_signals(f2, _zone())
    assert s1[0]["external_id"] != s2[0]["external_id"]
    assert "2026-12-19" in s1[0]["external_id"]
    # same date, same hazard → same external_id
    f3 = _forecast(precipitation=[0, 0, 30])
    f3["hourly"]["time"] = ["2026-12-19T00:00"]
    s3 = weather.derive_signals(f3, _zone())
    assert s1[0]["external_id"] == s3[0]["external_id"]


def test_derive_signals_signal_fields_present():
    f = _forecast(precipitation=[0, 0, 25])
    signals = weather.derive_signals(f, _zone("z-abc"))
    s = signals[0]
    assert s["source_id"] == "weather:z-abc"
    assert s["source_type"] == "weather"
    assert s["lat"] == 6.5
    assert s["lon"] == 3.4
    assert s["language"] == "en"
    assert s["published_at"]
    assert s["raw_payload"]
    payload = json.loads(s["raw_payload"])
    assert payload["hazard"] == "flood"


def test_zone_centroid_returns_latlng_of_first_cell(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        import uuid
        zid = str(uuid.uuid4())
        # rectangle covering lat 6-7 lon 3-4
        polygon = {
            "type": "Polygon",
            "coordinates": [[
                [3.0, 6.0], [4.0, 6.0], [4.0, 7.0], [3.0, 7.0], [3.0, 6.0]
            ]],
        }
        from pipeline import zones
        result = zones.create_zone(conn, name="W Test", polygon=polygon,
                                   categories=["fire"])
        zid = result["zone_id"]
        centroid = weather.zone_centroid(conn, zid)
        assert centroid is not None
        lat, lon = centroid
        assert isinstance(lat, float)
        assert isinstance(lon, float)
        cell = h3.latlng_to_cell(lat, lon, 7)
        rows = conn.execute(
            "SELECT h3_r7 FROM zone_cells WHERE zone_id=?", (zid,)).fetchall()
        cells = {r["h3_r7"] for r in rows}
        assert cell in cells
    finally:
        conn.close()


def test_zone_centroid_none_when_no_cells(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        import uuid
        zid = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO watch_zones (zone_id, name, polygon_geojson, threshold, "
            "categories, timezone, created_at) VALUES (?,?,?,?,?,?,?)",
            (zid, "Empty Zone", "{}", 0.65, "[]", "UTC",
             "2026-12-19T00:00:00+00:00"))
        centroid = weather.zone_centroid(conn, zid)
        assert centroid is None
    finally:
        conn.close()
