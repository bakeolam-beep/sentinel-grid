import asyncio
import sqlite3
from pathlib import Path

import httpx
import pytest

from ingest.geocoder import _precision_from_type, geocode

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


class FakeResp:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


def test_geocode_empty_query_returns_none():
    conn = _conn()
    try:
        assert asyncio.run(geocode(conn, "")) is None
    finally:
        conn.close()


def test_geocode_whitespace_query_returns_none():
    conn = _conn()
    try:
        assert asyncio.run(geocode(conn, "   ")) is None
    finally:
        conn.close()


def test_geocode_cache_hit_skips_http(monkeypatch):
    async def fake_get(self, url, params=None, headers=None):
        raise AssertionError("http should not be called on cache hit")

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO geocode_cache (query, lat, lon, precision, cached_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("lagos", 6.5244, 3.3792, "area", "2026-01-01T00:00:00"),
        )
        conn.commit()
        result = asyncio.run(geocode(conn, "Lagos"))
        assert result == {
            "lat": 6.5244,
            "lon": 3.3792,
            "precision": "area",
            "display_name": "",
            "uncertainty_radius_m": 10000,
        }
    finally:
        conn.close()


def test_geocode_cache_miss_calls_http_and_caches(monkeypatch):
    async def fake_get(self, url, params=None, headers=None):
        return FakeResp({
            "features": [{
                "geometry": {"coordinates": [3.3792, 6.5244]},
                "properties": {
                    "type": "house",
                    "name": "Lekki Market",
                    "city": "Lagos",
                    "country": "Nigeria",
                },
            }],
        })

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    conn = _conn()
    try:
        result = asyncio.run(geocode(conn, "Lekki Market"))
        assert result["lat"] == 6.5244
        assert result["lon"] == 3.3792
        assert result["precision"] == "exact"
        assert result["display_name"] == "Lekki Market, Lagos, Nigeria"
        assert "uncertainty_radius_m" in result
        assert isinstance(result["uncertainty_radius_m"], int)
        row = conn.execute(
            "SELECT lat, lon, precision FROM geocode_cache WHERE query=?",
            ("lekki market",),
        ).fetchone()
        assert row == (6.5244, 3.3792, "exact")
    finally:
        conn.close()


def test_geocode_http_error_returns_none(monkeypatch):
    async def fake_get(self, url, params=None, headers=None):
        req = httpx.Request("GET", "https://photon.komoot.io/api/")
        raise httpx.ConnectError("boom", request=req)

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    conn = _conn()
    try:
        assert asyncio.run(geocode(conn, "Nowhere")) is None
        count = conn.execute("SELECT count(*) FROM geocode_cache").fetchone()[0]
        assert count == 0
    finally:
        conn.close()


def test_geocode_empty_features_returns_none(monkeypatch):
    async def fake_get(self, url, params=None, headers=None):
        return FakeResp({"features": []})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    conn = _conn()
    try:
        assert asyncio.run(geocode(conn, "Nowhere")) is None
    finally:
        conn.close()


@pytest.mark.parametrize(
    "osm_type,expected",
    [
        ("house", ("exact", 100)),
        ("street", ("exact", 100)),
        ("city", ("area", 10000)),
        ("state", ("area", 100000)),
        ("unknown_type", ("area", 10000)),
    ],
)
def test_geocode_precision_from_type(osm_type, expected):
    assert _precision_from_type(osm_type) == expected


# --- Reverse geocode tests ---

def test_reverse_geocode_returns_place(monkeypatch):
    from ingest import geocoder
    def fake_get(self, url, params=None, headers=None):
        return FakeResp({
            "features": [{
                "properties": {
                    "name": "Abuja",
                    "city": "Abuja",
                    "country": "Nigeria",
                },
            }],
        })
    monkeypatch.setattr(httpx.Client, "get", fake_get)
    conn = _conn()
    try:
        result = geocoder.reverse_geocode(conn, 9.05, 7.45)
        assert result == "Abuja, Nigeria"
    finally:
        conn.close()


def test_reverse_geocode_returns_none_for_none_coords():
    from ingest import geocoder
    conn = _conn()
    try:
        assert geocoder.reverse_geocode(conn, None, 7.45) is None
        assert geocoder.reverse_geocode(conn, 9.05, None) is None
    finally:
        conn.close()


def test_reverse_geocode_returns_none_on_http_error(monkeypatch):
    from ingest import geocoder
    def fake_get(self, url, params=None, headers=None):
        resp = FakeResp(None)
        def raise_status():
            req = httpx.Request("GET", url)
            raise httpx.HTTPStatusError("server error", request=req, response=resp)
        resp.raise_for_status = raise_status
        return resp
    monkeypatch.setattr(httpx.Client, "get", fake_get)
    conn = _conn()
    try:
        assert geocoder.reverse_geocode(conn, 9.05, 7.45) is None
    finally:
        conn.close()


def test_reverse_geocode_returns_none_on_network_error(monkeypatch):
    from ingest import geocoder
    def fake_get(self, url, params=None, headers=None):
        req = httpx.Request("GET", "https://photon.komoot.io/reverse")
        raise httpx.ConnectError("boom", request=req)
    monkeypatch.setattr(httpx.Client, "get", fake_get)
    conn = _conn()
    try:
        assert geocoder.reverse_geocode(conn, 9.05, 7.45) is None
    finally:
        conn.close()


def test_reverse_geocode_returns_none_for_empty_features(monkeypatch):
    from ingest import geocoder
    def fake_get(self, url, params=None, headers=None):
        return FakeResp({"features": []})
    monkeypatch.setattr(httpx.Client, "get", fake_get)
    conn = _conn()
    try:
        assert geocoder.reverse_geocode(conn, 9.05, 7.45) is None
    finally:
        conn.close()


def test_reverse_geocode_deduplicates_name_and_city(monkeypatch):
    from ingest import geocoder
    def fake_get(self, url, params=None, headers=None):
        return FakeResp({
            "features": [{
                "properties": {
                    "name": "Abuja",
                    "city": "Abuja",
                    "state": "FCT",
                    "country": "Nigeria",
                },
            }],
        })
    monkeypatch.setattr(httpx.Client, "get", fake_get)
    conn = _conn()
    try:
        result = geocoder.reverse_geocode(conn, 9.05, 7.45)
        assert result == "Abuja, FCT, Nigeria"
    finally:
        conn.close()


def test_reverse_geocode_retries_once_on_timeout(monkeypatch):
    from ingest import geocoder

    calls = []

    def fake_get(self, url, params=None, headers=None):
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ReadTimeout("timeout")
        return FakeResp({
            "features": [{
                "properties": {
                    "name": "Lagos",
                    "city": "Lagos",
                    "country": "Nigeria",
                },
            }],
        })

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    monkeypatch.setattr("time.sleep", lambda s: None)
    conn = _conn()
    try:
        result = geocoder.reverse_geocode(conn, 6.55, 3.35)
        assert result == "Lagos, Nigeria"
        assert len(calls) == 2
    finally:
        conn.close()


def test_reverse_geocode_returns_none_after_two_timeouts(monkeypatch):
    from ingest import geocoder

    def fake_get(self, url, params=None, headers=None):
        raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    monkeypatch.setattr("time.sleep", lambda s: None)
    conn = _conn()
    try:
        result = geocoder.reverse_geocode(conn, 6.55, 3.35)
        assert result is None
    finally:
        conn.close()


def test_reverse_geocode_extracts_district_and_street(monkeypatch):
    from ingest import geocoder

    def fake_get(self, url, params=None, headers=None):
        return FakeResp({
            "features": [{
                "properties": {
                    "name": "Federal Medical Centre",
                    "street": "Agege Motor Road",
                    "district": "Jibowu",
                    "state": "Lagos",
                    "country": "Nigeria",
                },
            }],
        })

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    conn = _conn()
    try:
        result = geocoder.reverse_geocode(conn, 6.5, 3.4)
        assert result == "Federal Medical Centre, Agege Motor Road, Jibowu"
    finally:
        conn.close()


def test_reverse_geocode_uses_radius_20(monkeypatch):
    from ingest import geocoder

    captured = {}

    def fake_get(self, url, params=None, headers=None):
        captured["params"] = params
        return FakeResp({
            "features": [{
                "properties": {
                    "state": "Ogun",
                    "country": "Nigeria",
                },
            }],
        })

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    conn = _conn()
    try:
        result = geocoder.reverse_geocode(conn, 6.7438, 3.3647)
        assert captured["params"].get("radius") == 20
        assert result == "Ogun, Nigeria"
    finally:
        conn.close()


def test_reverse_geocode_abuja_poi_structure(monkeypatch):
    """Regression: mirror the exact response structure Photon returns for
    (9.06, 7.44) — the live call that intermittently surfaced None via
    httpx.ReadError (WinError 10054). Extraction must succeed."""
    from ingest import geocoder

    def fake_get(self, url, params=None, headers=None):
        return FakeResp({
            "features": [{
                "geometry": {"coordinates": [7.44, 9.06]},
                "properties": {
                    "osm_id": 2593029140,
                    "osm_type": "N",
                    "name": "G.Obreiel Apartments",
                    "street": "Reuben Okoya Crescent",
                    "district": "Wuye District",
                    "city": "Abuja",
                    "state": "FCT",
                    "country": "Nigeria",
                    "postcode": "",
                },
            }],
        })

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    conn = _conn()
    try:
        result = geocoder.reverse_geocode(conn, 9.06, 7.44)
        assert result == "G.Obreiel Apartments, Reuben Okoya Crescent, Wuye District"
    finally:
        conn.close()


def test_reverse_geocode_succeeds_after_two_read_errors(monkeypatch):
    """Regression for the diagnosed bug: intermittent httpx.ReadError
    (connection forcibly closed by remote host). With retry count 3 the
    third attempt must still succeed instead of returning None."""
    from ingest import geocoder

    calls = {"n": 0}

    def fake_get(self, url, params=None, headers=None):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise httpx.ReadError("[WinError 10054] connection forcibly closed")
        return FakeResp({
            "features": [{
                "properties": {
                    "name": "G.Obreiel Apartments",
                    "city": "Abuja",
                    "country": "Nigeria",
                },
            }],
        })

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    monkeypatch.setattr("time.sleep", lambda s: None)
    conn = _conn()
    try:
        result = geocoder.reverse_geocode(conn, 9.06, 7.44)
        assert result == "G.Obreiel Apartments, Abuja, Nigeria"
        assert calls["n"] == 3
    finally:
        conn.close()
