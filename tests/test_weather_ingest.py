"""Integration tests for ingest/weather.py — mock httpx."""
import asyncio
from unittest.mock import patch
import httpx
import sqlite3

from ingest.weather import poll_zone, poll_all_once


def _fresh_conn(tmp_path):
    """Create in-memory sqlite with schema; return conn."""
    db_path = str(tmp_path / "test_weather_ingest.db")
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    schema = open('db/schema.sql').read()
    conn.executescript(schema)
    return conn


def _zone(tmp_path, name="Weather Test"):
    """Create a zone with cells so zone_centroid works. Returns (conn, zone_id)."""
    conn = _fresh_conn(tmp_path)
    polygon = {
        "type": "Polygon",
        "coordinates": [[[3.0, 6.0], [4.0, 6.0], [4.0, 7.0], [3.0, 7.0], [3.0, 6.0]]],
    }
    from pipeline import zones
    result = zones.create_zone(conn, name=name, polygon=polygon,
                               categories=["fire"], threshold=0.65)
    return conn, result["zone_id"]


def _heavy_rain_data(date="2026-12-19"):
    return {
        "hourly": {
            "time": [f"{date}T00:00", f"{date}T01:00"],
            "precipitation": [25.0, 0.0],
            "windspeed_10m": [5.0, 10.0],
            "temperature_2m": [20.0, 22.0],
            "cape": [100.0, 200.0],
        },
    }


def _no_conditions_data(date="2026-12-19"):
    return {
        "hourly": {
            "time": [f"{date}T00:00", f"{date}T01:00"],
            "precipitation": [0.0, 0.0],
            "windspeed_10m": [5.0, 10.0],
            "temperature_2m": [20.0, 22.0],
            "cape": [100.0, 200.0],
        },
    }


class MockResponse:
    def __init__(self, data, status_code=200):
        self._data = data
        self.status_code = status_code

    def json(self):
        return self._data


class MockAsyncClient:
    def __init__(self, data=None, exc=None, status_code=200):
        self._data = data
        self._exc = exc
        self._status = status_code

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, **kwargs):
        if self._exc:
            raise self._exc
        return MockResponse(self._data, status_code=self._status)


def test_poll_zone_200_enqueues_signals(tmp_path):
    conn, zone_id = _zone(tmp_path)
    mock_data = _heavy_rain_data()
    with patch("httpx.AsyncClient", return_value=MockAsyncClient(mock_data)):
        result = asyncio.run(poll_zone(conn, {"zone_id": zone_id, "name": "Weather Test"}))
    assert result["status"] == "ok"
    assert result["enqueued"] == 1
    row = conn.execute(
        "SELECT source_type FROM signals WHERE external_id LIKE 'weather-%' "
        "ORDER BY signal_id DESC LIMIT 1",
    ).fetchone()
    assert row is not None
    assert row["source_type"] == "weather"


def test_poll_zone_no_conditions_enqueues_nothing(tmp_path):
    conn, zone_id = _zone(tmp_path)
    mock_data = _no_conditions_data()
    with patch("httpx.AsyncClient", return_value=MockAsyncClient(mock_data)):
        result = asyncio.run(poll_zone(conn, {"zone_id": zone_id, "name": "Weather Test"}))
    assert result["status"] == "ok"
    assert result["enqueued"] == 0


def test_poll_zone_http_error_returns_error(tmp_path):
    conn, zone_id = _zone(tmp_path)
    with patch("httpx.AsyncClient", return_value=MockAsyncClient(status_code=500)):
        result = asyncio.run(poll_zone(conn, {"zone_id": zone_id, "name": "Weather Test"}))
    assert result["status"] == "error"
    assert result["enqueued"] == 0
    assert "http" in result["error"]


def test_poll_zone_network_error_returns_error(tmp_path):
    conn, zone_id = _zone(tmp_path)
    with patch("httpx.AsyncClient", return_value=MockAsyncClient(exc=httpx.ConnectError("connect failed"))):
        result = asyncio.run(poll_zone(conn, {"zone_id": zone_id, "name": "Weather Test"}))
    assert result["status"] == "error"
    assert result["enqueued"] == 0
    assert result["error"] is not None


def test_poll_all_once_polls_multiple_zones(tmp_path):
    conn1 = _fresh_conn(tmp_path)
    polygon = {
        "type": "Polygon",
        "coordinates": [[[3.0, 6.0], [4.0, 6.0], [4.0, 7.0], [3.0, 7.0], [3.0, 6.0]]],
    }
    from pipeline import zones
    z1 = zones.create_zone(conn1, name="Zone A", polygon=polygon,
                           categories=["fire"], threshold=0.65)
    z2 = zones.create_zone(conn1, name="Zone B", polygon=polygon,
                           categories=["fire"], threshold=0.65)
    mock_data = _heavy_rain_data()
    with patch("httpx.AsyncClient", return_value=MockAsyncClient(mock_data)):
        results = asyncio.run(poll_all_once(conn1))
    assert len(results) == 2
    assert all(r["status"] == "ok" for r in results)


def test_poll_zone_dedup_same_day(tmp_path):
    conn, zone_id = _zone(tmp_path)
    mock_data = _heavy_rain_data()
    with patch("httpx.AsyncClient", return_value=MockAsyncClient(mock_data)) as m:
        r1 = asyncio.run(poll_zone(conn, {"zone_id": zone_id, "name": "Weather Test"}))
        assert r1["enqueued"] == 1
        r2 = asyncio.run(poll_zone(conn, {"zone_id": zone_id, "name": "Weather Test"}))
        assert r2["enqueued"] == 0


def test_poll_zone_new_day_new_signal(tmp_path):
    conn, zone_id = _zone(tmp_path)
    mock1 = _heavy_rain_data("2026-12-20")
    mock2 = _heavy_rain_data("2026-12-21")
    with patch("httpx.AsyncClient", side_effect=[MockAsyncClient(mock1), MockAsyncClient(mock2)]):
        r1 = asyncio.run(poll_zone(conn, {"zone_id": zone_id, "name": "Weather Test"}))
        assert r1["enqueued"] == 1
        r2 = asyncio.run(poll_zone(conn, {"zone_id": zone_id, "name": "Weather Test"}))
        assert r2["enqueued"] == 1
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM signals WHERE external_id LIKE 'weather-%'",
        ).fetchone()["c"]
        assert count == 2
