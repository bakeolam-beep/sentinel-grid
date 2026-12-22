import sqlite3, json, uuid, os
from datetime import datetime, timezone
from pathlib import Path

os.environ["SENTINEL_DB_PATH"] = "/tmp/test_alerts.db"
os.environ["SENTINEL_WORKER_ENABLED"] = "0"

SCHEMA_PATH = Path('C:/Projects/sentinel-grid/db/schema.sql').resolve()

db_file = Path('/tmp/test_alerts.db')
if db_file.exists(): db_file.unlink()

conn = sqlite3.connect(str(db_file), isolation_level=None)
conn.row_factory = sqlite3.Row
conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
now = datetime.now(timezone.utc).isoformat(timespec="seconds")

# Zone
zone_id = str(uuid.uuid4())
conn.execute(
    "INSERT INTO watch_zones (zone_id, tenant_id, name, polygon_geojson, "
    "timezone, categories, threshold, created_at) VALUES (?, 'local', ?, ?, ?, ?, ?, ?)",
    (zone_id, "Zone A",
     '{"type":"Polygon","coordinates":[[[0,0],[1,0],[1,1],[0,1],[0,0]]]}',
     "UTC", '["fire"]', 0.5, now))

# Event
event_id = str(uuid.uuid4())
brief = json.dumps({"headline": "Test headline", "signal_count": 1,
                    "origins": [], "signal_ids": [],
                    "last_material_change": True, "material_reason": "initial",
                    "place": None})
conn.execute(
    "INSERT INTO events (event_id, version, tenant_id, category, severity, "
    "confidence, h3_r8, h3_r7, location_precision, brief, state, "
    "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
    (event_id, 1, "local", "fire", "high", 0.8,
     "88589c9847fffff", "87589c984ffffff", "exact", brief, "active",
     now, now))
conn.execute(
    "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
    "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
    "VALUES (?,?,?,?,?,?,?,?,?,?)",
    (event_id, 1, "local", "fire", "high", 0.8, "87589c984ffffff",
     "active", now, now))

# Alert 1
alert_id_1 = str(uuid.uuid4())
conn.execute(
    "INSERT INTO alerts (alert_id, event_id, version, zone_id, channel, created_at) "
    "VALUES (?,?,1,?,'sse',?)",
    (alert_id_1, event_id, zone_id, now))
conn.execute(
    "INSERT INTO outbox (alert_id, attempts, next_attempt_at, sent_at, last_error) "
    "VALUES (?,1,'2027-01-01',?,NULL)",
    (alert_id_1, now))

# Alert 2  
alert_id_2 = str(uuid.uuid4())
conn.execute(
    "INSERT INTO alerts (alert_id, event_id, version, zone_id, channel, created_at) "
    "VALUES (?,?,2,?,'telegram',?)",
    (alert_id_2, event_id, zone_id, now))
conn.execute(
    "INSERT INTO outbox (alert_id, attempts, next_attempt_at, sent_at, last_error) "
    "VALUES (?,0,'2027-01-01',NULL,'rate limit')",
    (alert_id_2,))

conn.commit()

# Now query alerts API
from app.main import app
from fastapi.testclient import TestClient
client = TestClient(app)
resp = client.get("/v1/alerts")
print(f"Status: {resp.status_code}")
data = resp.json()
print(f"Alerts count: {len(data.get('alerts', []))}")
if data.get('alerts'):
    for a in data['alerts'][:3]:
        print(f"  Alert: event_id={a.get('event_id')}, channels={a.get('channels')}")
else:
    print("No alerts returned!")
    # Debug: try raw query
    raw = conn.execute("SELECT * FROM alerts").fetchall()
    print(f"Raw alerts: {len(raw)}")
    for r in raw:
        print(f"  {dict(r)}")
        
conn.close()