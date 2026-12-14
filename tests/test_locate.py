import asyncio
import sqlite3
from pathlib import Path

from pipeline.locate import locate

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


def _signal(**overrides):
    signal = {
        "lat": None,
        "lon": None,
        "geo_precision": None,
        "text": "",
        "language": "en",
    }
    signal.update(overrides)
    return signal


UNLOCATED = {
    "lat": None,
    "lon": None,
    "geo_precision": "unknown",
    "h3_r7": None,
    "h3_r8": None,
    "location_source": "unknown",
    "uncertainty_radius_m": None,
}


async def fake_none(conn, query, language="en"):
    return None


def test_locate_uses_explicit_coords(monkeypatch):
    async def fake_geocode(conn, query, language="en"):
        raise AssertionError("geocoder should not be called with explicit coords")

    monkeypatch.setattr("pipeline.locate.geocoder.geocode", fake_geocode)
    conn = _conn()
    try:
        signal = _signal(lat=6.5, lon=3.4, text="anything")
        result = asyncio.run(locate(conn, signal))
        assert result["lat"] == 6.5
        assert result["lon"] == 3.4
        assert result["geo_precision"] == "exact"
        assert result["h3_r7"]
        assert result["h3_r8"]
        assert result["location_source"] == "explicit"
        assert result["uncertainty_radius_m"] == 10
    finally:
        conn.close()


def test_locate_explicit_coords_raises_are_caught(monkeypatch):
    monkeypatch.setattr("pipeline.locate.geocoder.geocode", fake_none)
    conn = _conn()
    try:
        signal = _signal(lat=91.0, lon=0.0, text="Somewhereville")
        result = asyncio.run(locate(conn, signal))
        assert result == UNLOCATED
    finally:
        conn.close()


def test_locate_falls_back_to_geocoder(monkeypatch):
    async def fake_geocode(conn, query, language="en"):
        return {
            "lat": 6.5,
            "lon": 3.4,
            "precision": "street",
            "display_name": "Main Street",
            "uncertainty_radius_m": 100,
        }

    monkeypatch.setattr("pipeline.locate.geocoder.geocode", fake_geocode)
    conn = _conn()
    try:
        signal = _signal(text="Fire on Main Street")
        result = asyncio.run(locate(conn, signal))
        assert result["lat"] == 6.5
        assert result["lon"] == 3.4
        assert result["geo_precision"] == "street"
        assert result["h3_r7"]
        assert result["h3_r8"]
        assert result["location_source"] == "geocoder"
        assert result["uncertainty_radius_m"] == 100
    finally:
        conn.close()


def test_locate_returns_unknown_when_geocoder_returns_none(monkeypatch):
    monkeypatch.setattr("pipeline.locate.geocoder.geocode", fake_none)
    conn = _conn()
    try:
        signal = _signal(text="Something random")
        result = asyncio.run(locate(conn, signal))
        assert result == UNLOCATED
    finally:
        conn.close()


def test_locate_geocoder_exception_is_caught(monkeypatch):
    async def fake_geocode(conn, query, language="en"):
        raise RuntimeError("boom")

    monkeypatch.setattr("pipeline.locate.geocoder.geocode", fake_geocode)
    conn = _conn()
    try:
        signal = _signal(text="Something random")
        result = asyncio.run(locate(conn, signal))
        assert result == UNLOCATED
    finally:
        conn.close()
