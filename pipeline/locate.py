import sqlite3

import h3

from ingest import geocoder
from pipeline import geo


async def locate(conn: sqlite3.Connection, signal: sqlite3.Row) -> dict:
    try:
        if signal["lat"] is not None and signal["lon"] is not None:
            try:
                h8, h7 = geo.snap_to_h3(signal["lat"], signal["lon"])
                return {
                    "lat": signal["lat"],
                    "lon": signal["lon"],
                    "geo_precision": signal["geo_precision"] or "exact",
                    "h3_r7": h7,
                    "h3_r8": h8,
                    "location_source": "explicit",
                    "uncertainty_radius_m": 10,
                }
            except ValueError:
                pass

        text = signal["text"] or ""
        candidates = geo.extract_place_candidates(text, max_candidates=4)
        language = signal["language"] or "en"

        # Collect zone h3 cells once for scoring.
        zone_h3_cells = []
        try:
            zone_h3_cells = [r[0] for r in conn.execute(
                "SELECT h3_r7 FROM zone_cells"
            ).fetchall()]
        except Exception:
            zone_h3_cells = []
        zone_cell_set = set(zone_h3_cells)

        best = None
        best_score = None

        for idx, candidate in enumerate(candidates):
            try:
                result = await geocoder.geocode(conn, candidate, language)
            except Exception:
                continue
            if not result:
                continue

            try:
                h8, h7 = geo.snap_to_h3(result["lat"], result["lon"])
            except (ValueError, KeyError, TypeError):
                continue

            score = 0

            # Zone relevance: h3_r7 match with any zone_cells row, OR
            # h3.grid_distance <= 3 to any zone h3_r7.
            if h7 in zone_cell_set:
                score += 50
            else:
                for zc in zone_h3_cells:
                    try:
                        if h3.grid_distance(h7, zc) <= 3:
                            score += 50
                            break
                    except Exception:
                        continue

            # Precision: exact/street -> +10, area -> +3.
            prec = result.get("precision", "unknown")
            if prec in ("exact", "street"):
                score += 10
            elif prec == "area":
                score += 3

            # Position in text: first word -> -5; later -> +2.
            pos = text.find(candidate)
            if pos == 0:
                score -= 5
            elif pos > 0:
                score += 2

            # Tie-break: prefer later in text.
            if best_score is None or score >= best_score:
                best = result
                best_score = score

        if best is not None:
            try:
                h8, h7 = geo.snap_to_h3(best["lat"], best["lon"])
                return {
                    "lat": best["lat"],
                    "lon": best["lon"],
                    "geo_precision": best["precision"],
                    "h3_r7": h7,
                    "h3_r8": h8,
                    "location_source": "geocoder",
                    "uncertainty_radius_m": best["uncertainty_radius_m"],
                }
            except (ValueError, KeyError, TypeError):
                pass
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
