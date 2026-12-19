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
    "sessions",
    "geocode_cache",
    "worker_lock",
    "sources",
]


def ensure_column(conn, table, column, column_type) -> bool:
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column in cols:
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")
    return True


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main():
    try:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            ensure_column(conn, "signals", "h3_r7", "TEXT")
            ensure_column(conn, "signals", "h3_r8", "TEXT")
            ensure_column(conn, "signals", "category", "TEXT")
            ensure_column(conn, "signals", "category_confidence", "REAL")
            ensure_column(conn, "signals", "claimed_at", "TEXT")
            ensure_column(conn, "signals", "processed_at", "TEXT")
            ensure_column(conn, "signals", "processing_duration_ms", "INTEGER")
            ensure_column(conn, "signals", "locate_duration_ms", "INTEGER")
            ensure_column(conn, "signals", "classify_duration_ms", "INTEGER")
            ensure_column(conn, "signals", "location_source", "TEXT")
            ensure_column(conn, "signals", "uncertainty_radius_m", "INTEGER")
            ensure_column(conn, "signals", "classification_basis", "TEXT")
            ensure_column(conn, "signals", "processor_version", "TEXT")
            conn.execute(
                "INSERT OR IGNORE INTO schema_version (version, applied_at) VALUES (5, ?)",
                (now_iso(),),
            )
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            actual = {r[0] for r in rows}
            missing = [t for t in EXPECTED_TABLES if t not in actual]
            if missing:
                print(f"ERROR: missing tables: {missing}", file=sys.stderr)
                return 1
            row = conn.execute("SELECT version FROM schema_version ORDER BY version DESC LIMIT 1").fetchone()
            version_num = row["version"] if row else None
            print(f"OK: {DB_PATH}")
            print(f"TABLES: {len(EXPECTED_TABLES)} (15 expected)")
            print(f"VERSION: {version_num}")
            return 0
        finally:
            conn.close()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
