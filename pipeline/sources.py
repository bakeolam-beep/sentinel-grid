"""Source registry CRUD + state helpers.

Pure logic: all functions take a sqlite3 Connection. No classes.
"""
import json
import sqlite3
from datetime import datetime, timezone


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


VALID_SOURCE_TYPES = ("rss", "weather")


def source_id_for_rss(url: str) -> str:
    """Return the stable source_id for an RSS source."""
    return f"rss:{url.strip()}"


def _row_to_dict(row) -> dict:
    # SQLite Row objects need explicit mapping; dict(row) fails with many columns
    result = {key: row[key] for key in row.keys()}
    for key in ("config", "state"):
        if result.get(key) is not None:
            try:
                result[key] = json.loads(result[key])
            except Exception:
                pass
    if isinstance(result.get("enabled"), int):
        result["enabled"] = bool(result["enabled"])
    return result


def create_source(conn: sqlite3.Connection, *,
                  source_type: str,
                  config: dict,
                  source_id: str | None = None) -> dict:
    """Insert a source. Idempotent — if source_id already exists,
    returns the existing row without modifying it.
    For source_type=='rss', source_id derived via source_id_for_rss(config['url'])
    if source_id is None."""
    if source_type not in VALID_SOURCE_TYPES:
        raise ValueError(f"source_type must be one of {VALID_SOURCE_TYPES}")
    if source_type == "rss":
        url = config.get("url")
        if not isinstance(url, str) or not url.strip():
            raise ValueError("config['url'] is required for rss sources")
        if source_id is None:
            source_id = source_id_for_rss(url)
    elif source_id is None:
        raise ValueError("source_id is required for weather sources")

    created_at = now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO sources (source_id, source_type, config, enabled, "
        "last_poll_at, last_success_at, last_error, state, created_at) "
        "VALUES (?, ?, ?, ?, NULL, NULL, NULL, NULL, ?)",
        (source_id, source_type, json.dumps(config, separators=(",", ":")), 1,
         created_at),
    )
    return get_source(conn, source_id)


def list_sources(conn: sqlite3.Connection) -> list[dict]:
    """Return all sources as dicts (config and state parsed from JSON)."""
    rows = conn.execute(
        "SELECT * FROM sources ORDER BY created_at DESC"
    ).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_source(conn: sqlite3.Connection, source_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM sources WHERE source_id=?", (source_id,)
    ).fetchone()
    if row is None:
        return None
    return _row_to_dict(row)


def delete_source(conn: sqlite3.Connection, source_id: str) -> bool:
    """Returns True if a row was deleted, False if not found."""
    cur = conn.execute(
        "DELETE FROM sources WHERE source_id=?", (source_id,)
    )
    return cur.rowcount > 0


def set_enabled(conn: sqlite3.Connection, source_id: str, enabled: bool) -> bool:
    """Enable/disable a source. Returns True if row existed."""
    cur = conn.execute(
        "UPDATE sources SET enabled=? WHERE source_id=?",
        (1 if enabled else 0, source_id),
    )
    return cur.rowcount > 0


def update_source_poll_result(conn: sqlite3.Connection, source_id: str, *,
                              success: bool,
                              last_error: str | None = None,
                              state_update: dict | None = None) -> None:
    """Update after a poll attempt:
    - last_poll_at = now
    - if success: last_success_at = now, last_error = None
    - else: last_error = last_error[:500] (do NOT change last_success_at)
    - if state_update: merge into state JSON (e.g. {'etag': ..., 'last_modified': ...})
    """
    now = now_iso()

    # Merge state_update into existing state
    state = None
    if state_update is not None:
        row = conn.execute(
            "SELECT state FROM sources WHERE source_id=?", (source_id,)
        ).fetchone()
        if row is not None:
            existing = None
            try:
                existing = json.loads(row["state"]) if row["state"] else {}
            except Exception:
                existing = {}
            if not isinstance(existing, dict):
                existing = {}
            existing.update(state_update)
            state = json.dumps(existing, separators=(",", ":"))

    if success:
        if state is not None:
            conn.execute(
                "UPDATE sources SET last_poll_at=?, last_success_at=?, "
                "last_error=NULL, state=? WHERE source_id=?",
                (now, now, state, source_id),
            )
        else:
            conn.execute(
                "UPDATE sources SET last_poll_at=?, last_success_at=?, "
                "last_error=NULL WHERE source_id=?",
                (now, now, source_id),
            )
    else:
        err = None
        if last_error is not None:
            err = str(last_error)[:500]
        if state is not None:
            conn.execute(
                "UPDATE sources SET last_poll_at=?, last_error=?, state=? WHERE source_id=?",
                (now, err, state, source_id),
            )
        else:
            conn.execute(
                "UPDATE sources SET last_poll_at=?, last_error=? WHERE source_id=?",
                (now, err, source_id),
            )


def get_enabled_sources(conn: sqlite3.Connection,
                        source_type: str) -> list[dict]:
    """Return enabled sources of the given type as dicts."""
    rows = conn.execute(
        "SELECT * FROM sources WHERE source_type=? AND enabled=1 "
        "ORDER BY created_at DESC",
        (source_type,),
    ).fetchall()
    return [_row_to_dict(r) for r in rows]
