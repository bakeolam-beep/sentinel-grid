import asyncio
import sqlite3
import time
from datetime import datetime, timezone

import httpx

PHOTON_URL = "https://photon.komoot.io/api/"
USER_AGENT = "SentinelGrid/0.1 (+local deployment)"
MIN_INTERVAL_SECONDS = 1.0
TIMEOUT_SECONDS = 5.0

_last_request_at: float = 0.0
_lock = asyncio.Lock()

_RADIUS_BY_PRECISION = {"exact": 100, "street": 100, "area": 10000}


def _radius_from_precision(precision: str) -> int:
    return _RADIUS_BY_PRECISION.get(precision, 10000)


def _precision_from_type(osm_type: str) -> tuple[str, int]:
    if osm_type in ("house", "building", "street", "road"):
        return ("exact", 100)
    if osm_type in ("district", "suburb", "neighbourhood"):
        return ("area", 5000)
    if osm_type in ("city", "town", "village", "municipality"):
        return ("area", 10000)
    if osm_type in ("region", "state", "province"):
        return ("area", 100000)
    if osm_type == "country":
        return ("area", 1000000)
    return ("area", 10000)


async def geocode(conn: sqlite3.Connection, query: str, language: str = "en") -> dict | None:
    global _last_request_at
    if not query or not query.strip():
        return None
    key = query.strip().lower()
    try:
        row = conn.execute(
            "SELECT lat, lon, precision FROM geocode_cache WHERE query=?", (key,)
        ).fetchone()
    except Exception:
        row = None
    if row is not None:
        # radius is not stored in geocode_cache yet; derive from precision (temporary simplification)
        return {
            "lat": row[0],
            "lon": row[1],
            "precision": row[2],
            "display_name": "",
            "uncertainty_radius_m": _radius_from_precision(row[2]),
        }

    async with _lock:
        wait = MIN_INTERVAL_SECONDS - (time.monotonic() - _last_request_at)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_request_at = time.monotonic()

    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            resp = await client.get(
                PHOTON_URL,
                params={"q": query, "limit": 1, "lang": language},
                headers={"User-Agent": USER_AGENT},
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception:
        return None

    if not isinstance(data, dict):
        return None
    features = data.get("features") or []
    if not features:
        return None
    try:
        feature = features[0]
        coordinates = feature["geometry"]["coordinates"]
        lon = float(coordinates[0])
        lat = float(coordinates[1])
        properties = feature.get("properties") or {}
        osm_type = properties.get("type", "")
        display_name = ", ".join(
            str(properties[name])
            for name in ("name", "street", "city", "state", "country")
            if properties.get(name)
        )
    except Exception:
        return None

    precision, radius = _precision_from_type(osm_type if isinstance(osm_type, str) else "")
    try:
        conn.execute(
            "INSERT OR REPLACE INTO geocode_cache (query, lat, lon, precision, cached_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (key, lat, lon, precision, datetime.now(timezone.utc).isoformat(timespec="seconds")),
        )
        conn.commit()
    except Exception:
        pass
    return {
        "lat": lat,
        "lon": lon,
        "precision": precision,
        "display_name": display_name,
        "uncertainty_radius_m": radius,
    }
