import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DB_PATH = ROOT / "data" / "sentinel.db"
SCHEMA_PATH = HERE / "schema.sql"

EXPECTED_TABLES = [
    "schema_version",
    "users",
    "signals",
    "events",
    "event_index",
    "event_signals",
    "watch_zones",
    "zone_cells",
    "alerts",
    "outbox",
    "audit_log",
]


def main():
    try:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, isolation_level=None)
        try:
            conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            conn.execute(
                "INSERT OR IGNORE INTO schema_version (version, applied_at) VALUES (1, ?)",
                (datetime.now(timezone.utc).isoformat(timespec="seconds"),),
            )
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            actual = {r[0] for r in rows}
            missing = [t for t in EXPECTED_TABLES if t not in actual]
            if missing:
                print(f"ERROR: missing tables: {missing}", file=sys.stderr)
                return 1
            version = conn.execute("SELECT version FROM schema_version").fetchone()
            version_num = version[0] if version else None
            print(f"OK: {DB_PATH}")
            print(f"TABLES: {len(EXPECTED_TABLES)} (11 expected)")
            print(f"VERSION: {version_num}")
            return 0
        finally:
            conn.close()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
