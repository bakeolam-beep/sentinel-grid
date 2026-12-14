import sqlite3

from ingest import geocoder
from pipeline import geo


async def locate(conn: sqlite3.Connection, signal: sqlite3.Row) -> dict:
    try:
        if signal["lat"] is not None and signal["lon"] is not None:
            try:
                h3_r8, h3_r7 = geo.snap_to_h3(signal["lat"], signal["lon"])
                return {
                    "lat": signal["lat"],
                    "lon": signal["lon"],
                    "geo_precision": signal["geo_precision"] or "exact",
                    "h3_r7": h3_r7,
                    "h3_r8": h3_r8,
                    "location_source": "explicit",
                    "uncertainty_radius_m": 10,
                }
            except ValueError:
                pass

        candidates = geo.extract_place_candidates(signal["text"] or "")
        language = signal["language"] or "en"
        for candidate in candidates:
            try:
                result = await geocoder.geocode(conn, candidate, language)
            except Exception:
                continue
            if result:
                try:
                    h3_r8, h3_r7 = geo.snap_to_h3(result["lat"], result["lon"])
                    return {
                        "lat": result["lat"],
                        "lon": result["lon"],
                        "geo_precision": result["precision"],
                        "h3_r7": h3_r7,
                        "h3_r8": h3_r8,
                        "location_source": "geocoder",
                        "uncertainty_radius_m": result["uncertainty_radius_m"],
                    }
                except ValueError:
                    continue
    except Exception:
        pass
    return {
        "lat": None,
        "lon": None,
        "geo_precision": "unknown",
        "h3_r7": None,
        "h3_r8": None,
        "location_source": "unknown",
        "uncertainty_radius_m": None,
    }
