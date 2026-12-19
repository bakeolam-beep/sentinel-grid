"""Open-Meteo polling adapter — one forecast fetch per zone per cycle."""
import asyncio
import json

import httpx

from pipeline import queue, weather

WEATHER_API_URL = "https://api.open-meteo.com/v1/forecast"
POLL_INTERVAL_SECONDS = 600.0
INITIAL_DELAY_SECONDS = 30.0
REQUEST_TIMEOUT_SECONDS = 10.0
USER_AGENT = "SentinelGrid/0.1 (+local deployment)"

# Hourly variables to request from Open-Meteo
HOURLY_VARS = ["precipitation", "windspeed_10m", "temperature_2m", "cape"]


async def poll_zone(conn, zone_row) -> dict:
    """Poll Open-Meteo for one zone's centroid. Derive signals,
    enqueue new ones. Return {"zone_id", "status", "enqueued", "error"}.
    Never raises."""
    zone_id = zone_row["zone_id"]
    try:
        centroid = weather.zone_centroid(conn, zone_id)
    except Exception:
        centroid = None
    if centroid is None:
        return {"zone_id": zone_id, "status": "error",
                "enqueued": 0, "error": "no_zone_cells"}
    lat, lon = centroid
    params = {
        "latitude": lat,
        "longitude": lon,
        "hourly": ",".join(HOURLY_VARS),
        "forecast_days": 1,
        "timezone": "UTC",
    }
    try:
        async with httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT_SECONDS,
            headers={"User-Agent": USER_AGENT},
        ) as client:
            resp = await client.get(WEATHER_API_URL, params=params)
        if resp.status_code != 200:
            return {"zone_id": zone_id, "status": "error",
                    "enqueued": 0,
                    "error": f"http_{resp.status_code}"}
        data = resp.json()
    except Exception as e:
        return {"zone_id": zone_id, "status": "error",
                "enqueued": 0, "error": str(e)[:200]}
    zone_dict = {
        "zone_id": zone_id,
        "name": zone_row["name"],
        "lat": lat,
        "lon": lon,
    }
    try:
        items = weather.derive_signals(data, zone_dict)
    except Exception as e:
        return {"zone_id": zone_id, "status": "error",
                "enqueued": 0, "error": str(e)[:200]}
    enqueued = 0
    for item in items:
        try:
            ok, _sid = queue.enqueue(
                conn,
                source_id=item["source_id"],
                source_type="weather",
                external_id=item["external_id"],
                text=item["text"],
                language=item.get("language"),
                lat=item.get("lat"),
                lon=item.get("lon"),
                geo_precision="exact",
                published_at=item.get("published_at"),
                raw_payload=item.get("raw_payload"),
            )
            if ok:
                enqueued += 1
        except Exception:
            pass
    return {"zone_id": zone_id, "status": "ok",
            "enqueued": enqueued, "error": None}


async def poll_all_once(conn) -> list[dict]:
    """Poll every watch_zone once. Weather polling is implicit for
    every zone; there is no separate per-zone weather source config.
    Return a list of per-zone results. Never raises."""
    results = []
    zones = conn.execute(
        "SELECT zone_id, name FROM watch_zones ORDER BY created_at"
    ).fetchall()
    for z in zones:
        try:
            r = await poll_zone(conn, z)
        except Exception as e:
            r = {"zone_id": z["zone_id"], "status": "error",
                 "enqueued": 0, "error": str(e)[:200]}
        results.append(r)
    return results


async def loop(conn, stop: asyncio.Event) -> None:
    """Poll all zones every POLL_INTERVAL_SECONDS.
    Starts after INITIAL_DELAY_SECONDS. Exits on stop event."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=INITIAL_DELAY_SECONDS)
        return
    except asyncio.TimeoutError:
        pass
    while not stop.is_set():
        try:
            await poll_all_once(conn)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_INTERVAL_SECONDS)
            break
        except asyncio.TimeoutError:
            continue
