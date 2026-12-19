import os
import pytest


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
