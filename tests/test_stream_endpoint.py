"""Tests for the /v1/stream SSE endpoint."""
from pathlib import Path

from app.main import app

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def test_stream_route_exists():
    """Verify /v1/stream route is registered (full streaming test deferred to manual verification)."""
    path_strs = [getattr(r, "path", "") for r in app.routes if hasattr(r, "path")]
    assert "/v1/stream" in path_strs
