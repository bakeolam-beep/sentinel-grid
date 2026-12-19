import os
import pathlib
import pytest

os.environ["SENTINEL_WORKER_ENABLED"] = "0"


_REAL_DB = pathlib.Path(__file__).resolve().parent.parent / "data" / "sentinel.db"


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


@pytest.fixture(autouse=True, scope="session")
def _guard_real_db():
    """Snapshot the real DB's user count at session start; assert
    unchanged at session end. Catches any test that touches the real
    DB by accident."""
    if not _REAL_DB.exists():
        yield
        return
    import sqlite3
    before = sqlite3.connect(str(_REAL_DB)).execute(
        "SELECT COUNT(*) FROM users").fetchone()[0]
    yield
    after = sqlite3.connect(str(_REAL_DB)).execute(
        "SELECT COUNT(*) FROM users").fetchone()[0]
    if before != after:
        pytest.fail(
            f"REAL DB users table changed during test session "
            f"({before} -> {after}). A test is touching data/sentinel.db "
            f"without setting SENTINEL_DB_PATH. Fix that test.")