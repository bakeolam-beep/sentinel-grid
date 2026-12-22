"""Pattern-of-Life anomaly detection.

Computes per h3_r7 cell: baseline_avg = total_count_prev_24h / 24
(excluding last 6h), current = count_last_1h.
Anomaly if baseline_avg >= 5 and current < 0.3 * baseline_avg.
"""

import sqlite3
from datetime import datetime, timedelta, timezone


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _h3_center(h3_r7: str):
    """Return (lat, lon) center of an h3_r7 cell using h3.cell_to_boundary."""
    try:
        import h3
        boundary = h3.cell_to_boundary(h3_r7)
        if not boundary:
            return None
        lats = [p[0] for p in boundary]
        lons = [p[1] for p in boundary]
        return (sum(lats) / len(lats), sum(lons) / len(lons))
    except Exception:
        return None


def _h3_polygon(h3_r7: str):
    """Return GeoJSON Polygon for an h3_r7 cell."""
    try:
        import h3
        boundary = h3.cell_to_boundary(h3_r7)
        if not boundary:
            return None
        ring = [[lon, lat] for lat, lon in boundary]
        ring.append(ring[0])
        return {"type": "Polygon", "coordinates": [ring]}
    except Exception:
        return None


def detect_anomalies(conn: sqlite3.Connection) -> list[dict]:
    """Detect spatial silence anomalies per h3_r7 cell.

    For each h3_r7 cell with signals in the past:
      baseline_avg = total signals in (now-24h, now-6h] / 24
      current_hourly = count of signals in (now-1h, now]
      Anomaly if baseline_avg >= 5 and current < 0.3 * baseline_avg.

    Returns list of anomaly dicts, max 50.
    """
    now = datetime.now(timezone.utc)

    now_minus_24 = (now - timedelta(hours=24)).isoformat(timespec="seconds")
    now_minus_6 = (now - timedelta(hours=6)).isoformat(timespec="seconds")
    now_minus_1 = (now - timedelta(hours=1)).isoformat(timespec="seconds")

    # baseline: signals in (now-24h, now-6h]
    baseline_rows = conn.execute(
        """
        SELECT h3_r7, COUNT(*) AS cnt
        FROM signals
        WHERE h3_r7 IS NOT NULL
          AND ingested_at > ?
          AND ingested_at <= ?
        GROUP BY h3_r7
        """,
        (now_minus_24, now_minus_6),
    ).fetchall()

    # current: signals in (now-1h, now]
    current_rows = conn.execute(
        """
        SELECT h3_r7, COUNT(*) AS cnt
        FROM signals
        WHERE h3_r7 IS NOT NULL
          AND ingested_at > ?
        GROUP BY h3_r7
        """,
        (now_minus_1,),
    ).fetchall()

    current_map = {r["h3_r7"]: r["cnt"] for r in current_rows}

    results = []
    for r in baseline_rows:
        h3_r7 = r["h3_r7"]
        total_prev_24h = r["cnt"]
        baseline_avg = total_prev_24h / 24.0
        current_hourly = current_map.get(h3_r7, 0)
        if baseline_avg < 5:
            continue
        if current_hourly >= 0.3 * baseline_avg:
            continue
        drop_ratio = round(current_hourly / baseline_avg if baseline_avg > 0 else 0.0, 4)
        center = _h3_center(h3_r7)
        polygon = _h3_polygon(h3_r7)
        anomaly = {
            "h3_r7": h3_r7,
            "baseline_hourly": round(baseline_avg, 4),
            "current_hourly": current_hourly,
            "drop_ratio": drop_ratio,
        }
        if center:
            anomaly["center"] = {"lat": center[0], "lon": center[1]}
        if polygon:
            anomaly["h3_polygon"] = polygon
        results.append(anomaly)

    results.sort(key=lambda a: a["drop_ratio"])
    return results[:50]
