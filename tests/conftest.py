import os
import pytest

os.environ["SENTINEL_WORKER_ENABLED"] = "0"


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


@pytest.fixture(autouse=True)
def _clean_worker_lock():
    """Clean stale worker lock before each test that uses the default DB."""
    import sqlite3
    from pathlib import Path
    db_path = Path(__file__).resolve().parent.parent / "data" / "sentinel.db"
    if db_path.exists():
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        try:
            conn.execute("DELETE FROM worker_lock WHERE id=1")
        except sqlite3.OperationalError:
            pass
        finally:
            conn.close()


@pytest.fixture(autouse=True, scope="session")
def _clean_default_db_users():
    """Remove admin@test.local from default DB to prevent test_seed_admin_creates_user failure."""
    import sqlite3
    from pathlib import Path
    db_path = Path(__file__).resolve().parent.parent / "data" / "sentinel.db"
    if db_path.exists():
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        try:
            conn.execute("DELETE FROM users WHERE email = 'admin@test.local'")
        except sqlite3.OperationalError:
            pass
        finally:
            conn.close()
