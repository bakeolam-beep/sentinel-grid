import os
import hashlib
import pathlib
import pytest

os.environ["SENTINEL_WORKER_ENABLED"] = "0"


_REAL_DB = pathlib.Path(__file__).resolve().parent.parent / "data" / "sentinel.db"

_TABLES = [
    "users", "sessions", "signals", "events", "event_index",
    "event_signals", "watch_zones", "zone_cells", "alerts",
    "outbox", "audit_log", "geocode_cache", "worker_lock",
    "schema_version",
]


@pytest.fixture(autouse=True, scope="session")
def _clear_telegram_env():
    """Clear TELEGRAM_* env vars for the entire test session so tests
    cannot accidentally use real credentials loaded from .env.
    Runs at session start before any test runs."""
    saved = {}
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        if key in os.environ:
            saved[key] = os.environ.pop(key)
    yield
    os.environ.update(saved)


def _real_db_table_hashes():
    if not _REAL_DB.exists():
        return None
    import sqlite3
    conn = sqlite3.connect(str(_REAL_DB))
    hashes = {}
    try:
        for table in _TABLES:
            try:
                if table == "worker_lock":
                    # worker_lock heartbeat changes every ~60s while dev server
                    # runs — that's benign. Only pid changes matter (a test
                    # inserting its own row vs a live dev server).
                    rows = conn.execute(
                        "SELECT pid FROM worker_lock ORDER BY rowid"
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT * FROM {table} ORDER BY rowid"
                    ).fetchall()
            except sqlite3.OperationalError:
                # table doesn't exist; use a sentinel so missing tables are stable
                hashes[table] = None
                continue
            hashes[table] = hashlib.sha256(
                repr(rows).encode()).hexdigest()
    finally:
        conn.close()
    return hashes


@pytest.fixture(autouse=True, scope="session")
def _guard_real_db():
    """Hash every table of the real DB at session start; assert the
    hashes are identical at session end. Catches any test that
    touches data/sentinel.db by accident."""
    before = _real_db_table_hashes()
    yield
    after = _real_db_table_hashes()
    if before is None or after is None:
        return
    changed = [t for t in _TABLES if before[t] != after[t]]
    if changed:
        pytest.fail(
            f"REAL DB mutated during test session. Changed tables: "
            f"{changed}. A test is touching data/sentinel.db without "
            "setting SENTINEL_DB_PATH. Fix that test.")