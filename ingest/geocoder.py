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


def _precision_from_type(osm_type: str) -> str:
    if osm_type in ("house", "building", "street", "road"):
        return "exact"
    return "area"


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
        return {"lat": row[0], "lon": row[1], "precision": row[2], "display_name": ""}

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

    precision = _precision_from_type(osm_type if isinstance(osm_type, str) else "")
    try:
        conn.execute(
            "INSERT OR REPLACE INTO geocode_cache (query, lat, lon, precision, cached_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (key, lat, lon, precision, datetime.now(timezone.utc).isoformat(timespec="seconds")),
        )
        conn.commit()
    except Exception:
        pass
    return {"lat": lat, "lon": lon, "precision": precision, "display_name": display_name}
