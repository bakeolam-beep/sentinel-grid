"""Forecast → signal derivation for the Open-Meteo weather adapter."""
import json
from datetime import datetime, timezone

from pipeline import language as lang_mod

HAZARD_TYPES = ("flood", "weather")

# Thresholds — starting assumptions, tunable
PRECIP_MM_PER_HOUR_THRESHOLD = 20.0     # heavy rain → flood
WIND_KMH_THRESHOLD = 60.0               # sustained high wind → weather
TEMP_HIGH_C_THRESHOLD = 40.0            # heatwave → weather
TEMP_LOW_C_THRESHOLD = 0.0              # freeze → weather
CAPE_J_PER_KG_THRESHOLD = 2000.0        # severe storm potential → weather


def derive_signals(forecast_data: dict, zone: dict) -> list[dict]:
    """Given an Open-Meteo /v1/forecast response and a zone dict
    (with zone_id, name, centroid lat/lon), return a list of
    normalized-signal dicts (ready for queue.enqueue).
    Each signal corresponds to one hazard crossing that day.
    Never raises — returns [] on malformed data.
    """
    if not isinstance(forecast_data, dict):
        return []
    hourly = forecast_data.get("hourly")
    if not isinstance(hourly, dict):
        return []
    times = hourly.get("time")
    if not isinstance(times, list) or not times:
        return []
    date_iso = str(times[0])[:10]
    zone_id = zone.get("zone_id")
    zone_name = zone.get("name") or zone_id
    lat = zone.get("lat")
    lon = zone.get("lon")
    if lat is None or lon is None:
        return []
    published_at = _first_timestamp(times)

    def _series(key):
        values = hourly.get(key)
        return values if isinstance(values, list) else []

    precip = _series("precipitation")
    wind = _series("windspeed_10m")
    temp = _series("temperature_2m")
    cape = _series("cape")

    signals = []

    # flood: heavy precipitation
    flood_values = [v for v in precip
                    if isinstance(v, (int, float)) and v >= PRECIP_MM_PER_HOUR_THRESHOLD]
    if flood_values:
        peak = max(flood_values)
        text = (f"Flood risk forecast for {zone_name}: heavy rain up to "
                f"{peak:.0f} mm/h expected today")
        signals.append(_make_signal(
            zone_id, lat, lon, date_iso, published_at, "flood", text,
            {"precipitation": precip},
        ))

    # weather: wind / heat / cold / storm — one combined signal
    parts = []
    weather_slice = {}
    wind_values = [v for v in wind
                   if isinstance(v, (int, float)) and v >= WIND_KMH_THRESHOLD]
    if wind_values:
        peak = max(wind_values)
        parts.append(f"high wind up to {peak:.0f} km/h")
        weather_slice["windspeed_10m"] = wind
    hot_values = [v for v in temp
                  if isinstance(v, (int, float)) and v >= TEMP_HIGH_C_THRESHOLD]
    if hot_values:
        peak = max(hot_values)
        parts.append(f"extreme heat {peak:.0f}°C")
        weather_slice["temperature_2m"] = temp
    cold_values = [v for v in temp
                   if isinstance(v, (int, float)) and v <= TEMP_LOW_C_THRESHOLD]
    if cold_values:
        low = min(cold_values)
        parts.append(f"freeze {low:.0f}°C")
        weather_slice["temperature_2m"] = temp
    cape_values = [v for v in cape
                   if isinstance(v, (int, float)) and v >= CAPE_J_PER_KG_THRESHOLD]
    if cape_values:
        peak = max(cape_values)
        parts.append(f"severe storm potential (CAPE {peak:.0f} J/kg)")
        weather_slice["cape"] = cape
    if parts:
        text = (f"Severe weather forecast for {zone_name}: "
                + ", ".join(parts))
        signals.append(_make_signal(
            zone_id, lat, lon, date_iso, published_at, "weather", text,
            weather_slice,
        ))

    return signals


def _first_timestamp(times: list) -> str:
    """Convert first 'time' entry (YYYY-MM-DDTHH:MM) to ISO UTC string."""
    try:
        dt = datetime.strptime(str(times[0]), "%Y-%m-%dT%H:%M")
    except ValueError:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")
    return dt.replace(tzinfo=timezone.utc).isoformat(timespec="seconds")


def _make_signal(zone_id, lat, lon, date_iso, published_at, hazard, text, slice_):
    language = lang_mod.detect(text)
    if not language or language == "und":
        language = "en"
    return {
        "source_id": f"weather:{zone_id}",
        "source_type": "weather",
        "external_id": f"weather-{zone_id}-{hazard}-{date_iso}",
        "text": text,
        "language": language,
        "lat": lat,
        "lon": lon,
        "published_at": published_at,
        "raw_payload": json.dumps({
            "hazard": hazard,
            "forecast_date": date_iso,
            "hourly": slice_,
        }),
    }


def zone_centroid(conn, zone_id: str) -> tuple[float, float] | None:
    """Return (lat, lon) of the first zone_cell for the zone, using
    h3.cell_to_latlng. Returns None if zone has no cells.
    This point is guaranteed inside the polygon because the h3 cell
    was computed from polygon_to_cells(polygon)."""
    row = conn.execute(
        "SELECT h3_r7 FROM zone_cells WHERE zone_id = ? LIMIT 1",
        (zone_id,)).fetchone()
    if row is None:
        return None
    import h3
    lat, lon = h3.cell_to_latlng(row["h3_r7"])
    return (lat, lon)
