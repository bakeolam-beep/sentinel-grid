import datetime, json, uuid

import h3
from zoneinfo import ZoneInfo
from pipeline import geo
MAX_CELLS = 5000
MAX_SPAN_DEGREES = 1.0

class ZoneInvalidError(ValueError): pass
class ZoneTooLargeError(ZoneInvalidError): pass

def _is_num(v): return isinstance(v, (int, float)) and not isinstance(v, bool)


def bbox_of_polygon(polygon):
    if not isinstance(polygon, dict) or polygon.get("type") not in ("Polygon", "MultiPolygon"):
        raise ZoneInvalidError("polygon must be a Polygon or MultiPolygon object")
    coords = polygon.get("coordinates")
    if not coords or not isinstance(coords, list):
        raise ZoneInvalidError("coordinates are empty or not a list")
    rings = coords if polygon["type"] == "Polygon" else [p[0] for p in coords if p]
    lats = [lat for ring in rings if ring for lon, lat in ring]
    lons = [lon for ring in rings if ring for lon, lat in ring]
    if not lats: raise ZoneInvalidError("coordinates contain no positions")
    return (min(lats), max(lats), min(lons), max(lons))


def validate_polygon(polygon):
    if not isinstance(polygon, dict) or polygon.get("type") not in ("Polygon", "MultiPolygon"):
        raise ZoneInvalidError("polygon type must be Polygon or MultiPolygon")
    coords = polygon.get("coordinates")
    if not coords or not isinstance(coords, list):
        raise ZoneInvalidError("coordinates are empty or not a list")
    min_lat, max_lat, min_lon, max_lon = bbox_of_polygon(polygon)
    if (max_lat - min_lat) > MAX_SPAN_DEGREES or (max_lon - min_lon) > MAX_SPAN_DEGREES:
        raise ZoneTooLargeError("zone too large: exceeds 1 degree bounding box")

    def check_ring(ring):
        if not isinstance(ring, list) or len(ring) < 4:
            raise ZoneInvalidError("outer ring must have at least 4 positions")
        for c in ring:
            if not isinstance(c, list) or len(c) != 2:
                raise ZoneInvalidError("coordinate must be a 2-element list")
            if not _is_num(c[0]) or not _is_num(c[1]):
                raise ZoneInvalidError("coordinate must be numbers, not bools")

    if polygon["type"] == "Polygon": check_ring(coords[0])
    else:
        for pc in coords: check_ring(pc[0])


def compute_cells(polygon):
    try:
        gtype = polygon.get("type"); coords = polygon.get("coordinates")
        if gtype == "Polygon":
            outer = [(lat, lon) for lon, lat in coords[0]]
            holes = [[(lat, lon) for lon, lat in r] for r in coords[1:]]
            shape = h3.LatLngPoly(outer, *holes)
        else:
            polys = []
            for pc in coords:
                outer = [(lat, lon) for lon, lat in pc[0]]
                holes = [[(lat, lon) for lon, lat in r] for r in pc[1:]]
                polys.append(h3.LatLngPoly(outer, *holes))
            shape = h3.LatLngMultiPoly(*polys)
        cells = h3.polygon_to_cells(shape, res=7)
    except Exception as e: raise ZoneInvalidError(str(e))
    if len(cells) == 0: raise ZoneInvalidError("zone covers no cells")
    if len(cells) > MAX_CELLS:
        raise ZoneTooLargeError(f"zone covers {len(cells)} cells, max {MAX_CELLS}")
    return sorted(list(cells))


def create_zone(conn, *, name, polygon, categories=None, threshold=0.65, timezone="UTC"):
    if not isinstance(name, str) or not name.strip(): raise ZoneInvalidError("name is required")
    validate_polygon(polygon)
    # Default 0.65 policy: single RSS signal (0.60) is stored but
    # does not push an alert. Corroboration crossing the threshold
    # (RSS+report=0.70, +official=0.94) fires alerts.
    # Inclusive boundary: confidence == threshold triggers alert
    # (verified in events.maybe_create_alerts — the skip condition
    # is `confidence < threshold`).
    # Operators can pass threshold=0.60 at zone creation for fast
    # alerting in high-urgency categories.
    try: threshold = float(threshold)
    except (TypeError, ValueError): raise ZoneInvalidError("threshold must be a number")
    if not (0.0 <= threshold <= 1.0): raise ZoneInvalidError("threshold must be between 0.0 and 1.0")
    if categories is None: categories = []
    elif not isinstance(categories, list) or not all(isinstance(c, str) for c in categories):
        raise ZoneInvalidError("categories must be a list of strings")
    try:
        if timezone != "UTC": ZoneInfo(timezone)
    except KeyError: raise ZoneInvalidError(f"unknown timezone: {timezone}")
    cells = compute_cells(polygon)
    zone_id = str(uuid.uuid4()); now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, timezone, categories, threshold, created_at) VALUES (?, 'local', ?, ?, ?, ?, ?, ?)",
            (zone_id, name.strip(), json.dumps(polygon), timezone, json.dumps(categories), threshold, now),
        )
        conn.executemany("INSERT INTO zone_cells (zone_id, h3_r7) VALUES (?, ?)", [(zone_id, c) for c in cells])
        conn.execute("COMMIT")
    except Exception:
        try: conn.execute("ROLLBACK")
        except Exception: pass
        raise
    return {"zone_id": zone_id, "name": name.strip(), "cell_count": len(cells), "threshold": threshold, "timezone": timezone, "created_at": now, "categories": categories}


def list_zones(conn):
    rows = conn.execute(
        "SELECT z.zone_id, z.name, z.threshold, z.timezone, z.created_at, "
        "(SELECT COUNT(*) FROM zone_cells WHERE zone_id = z.zone_id) AS cell_count "
        "FROM watch_zones z ORDER BY created_at DESC, name DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def get_zone(conn, zone_id):
    row = conn.execute("SELECT * FROM watch_zones WHERE zone_id=?", (zone_id,)).fetchone()
    if row is None: return None
    cnt = conn.execute("SELECT COUNT(*) FROM zone_cells WHERE zone_id=?", (zone_id,)).fetchone()[0]
    return {"zone_id": row["zone_id"], "name": row["name"], "polygon_geojson": json.loads(row["polygon_geojson"]), "categories": json.loads(row["categories"]), "threshold": row["threshold"], "timezone": row["timezone"], "cell_count": cnt, "created_at": row["created_at"]}


def zones_containing_point(conn, lat, lon):
    r7 = geo.snap_to_h3(lat, lon)[1]
    rows = conn.execute(
        "SELECT z.* FROM watch_zones z JOIN zone_cells zc ON z.zone_id = zc.zone_id WHERE zc.h3_r7 = ?", (r7,),
    ).fetchall()
    result = []
    for row in rows:
        if geo.point_in_geometry(lon, lat, json.loads(row["polygon_geojson"])):
            cnt = conn.execute("SELECT COUNT(*) FROM zone_cells WHERE zone_id=?", (row["zone_id"],)).fetchone()[0]
            result.append({"zone_id": row["zone_id"], "name": row["name"], "cell_count": cnt, "threshold": row["threshold"], "timezone": row["timezone"], "created_at": row["created_at"]})
    return result
