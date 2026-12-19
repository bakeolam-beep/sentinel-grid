#!/usr/bin/env python3
"""Pure logic: password hashing, session management, audit logging.

Depends: argon2, sqlite3, uuid, secrets, datetime, timezone.
All functions are unit-testable with a sqlite3 Connection.
"""
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
import sqlite3
import uuid
import secrets
from datetime import datetime, timedelta, timezone

_ph = PasswordHasher()
SESSION_TTL_HOURS = 24


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, hash: str) -> bool:
    try:
        _ph.verify(hash, password)
        return True
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create_session(conn: sqlite3.Connection, user_id: str) -> str:
    sid = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=SESSION_TTL_HOURS)
    conn.execute(
        "INSERT INTO sessions (session_id, user_id, created_at, expires_at) "
        "VALUES (?, ?, ?, ?)",
        (sid, user_id, now.isoformat(timespec="seconds"), expires.isoformat(timespec="seconds")),
    )
    return sid


def get_user_from_session(conn: sqlite3.Connection, session_id: str):
    row = conn.execute(
        "SELECT s.expires_at, u.user_id, u.email, u.role "
        "FROM sessions s JOIN users u ON s.user_id = u.user_id "
        "WHERE s.session_id = ?", (session_id,)
    ).fetchone()
    if row is None:
        return None
    expires = datetime.fromisoformat(row["expires_at"])
    now = datetime.now(timezone.utc)
    if now >= expires:
        conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
        return None
    conn.execute(
        "UPDATE sessions SET last_seen_at = ? WHERE session_id = ?",
        (now.isoformat(timespec="seconds"), session_id),
    )
    return {"user_id": row["user_id"], "email": row["email"], "role": row["role"]}


def delete_session(conn: sqlite3.Connection, session_id: str) -> None:
    conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))


def cleanup_expired_sessions(conn: sqlite3.Connection) -> int:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return conn.execute(
        "DELETE FROM sessions WHERE expires_at < ?", (now,)
    ).rowcount


def log_audit(conn: sqlite3.Connection, actor: str, action: str,
              target: str, detail: str | None = None) -> None:
    conn.execute(
        "INSERT INTO audit_log (actor, action, target, at, detail) "
        "VALUES (?, ?, ?, ?, ?)",
        (actor, action, target, datetime.now(timezone.utc).isoformat(timespec="seconds"), detail),
    )
