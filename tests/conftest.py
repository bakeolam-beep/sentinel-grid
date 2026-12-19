import os
import hashlib
import pathlib
import pytest

os.environ["SENTINEL_WORKER_ENABLED"] = "0"


_REAL_DB = pathlib.Path(__file__).resolve().parent.parent / "data" / "sentinel.db"

_TABLES = [
    "users", "sessions", "signals", "events", "event_index",
    "event_signals", "watch_zones", "zone_cells", "alerts",
    "outbox", "audit_log", "geocode_cache",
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
    touches data/sentinel.db by accident.
    worker_lock is transient runtime state (holds a live dev server's
    PID; changes when the server starts/stops/restarts). It is NOT
    guarded — the dev server's presence would cause false failures.
    Tests that could accidentally leak worker_lock rows are already
    fixed to use temp DBs (see test_second_worker_refused)."""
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