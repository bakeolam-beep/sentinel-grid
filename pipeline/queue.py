import sqlite3
import uuid
from datetime import datetime, timedelta, timezone


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def enqueue(conn, *, source_id, source_type, external_id, text,
            language="und", lat=None, lon=None, geo_precision=None,
            published_at=None, raw_payload=None) -> tuple[bool, str]:
    signal_id = str(uuid.uuid4())
    if published_at is None:
        published_at = now_iso()
    try:
        conn.execute(
            "INSERT INTO signals (signal_id, source_id, source_type, external_id, text, "
            "language, lat, lon, geo_precision, published_at, ingested_at, status, "
            "attempts, last_error, raw_payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (signal_id, source_id, source_type, external_id, text, language, lat, lon,
             geo_precision, published_at, now_iso(), "pending", 0, None, raw_payload),
        )
        return True, signal_id
    except sqlite3.IntegrityError:
        row = conn.execute(
            "SELECT signal_id FROM signals WHERE source_id = ? AND external_id = ?",
            (source_id, external_id),
        ).fetchone()
        return False, row["signal_id"] if row else signal_id


def claim_one(conn) -> sqlite3.Row | None:
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM signals WHERE status IN ('pending','failed') "
            "AND attempts < 5 ORDER BY ingested_at LIMIT 1"
        ).fetchone()
        if row is not None:
            conn.execute("UPDATE signals SET status='claimed', claimed_at=? WHERE signal_id=?",
                         (now_iso(), row["signal_id"]))
        conn.execute("COMMIT")
        return row
    except Exception:
        conn.execute("ROLLBACK")
        raise


def mark_done(conn, signal_id) -> None:
    conn.execute("UPDATE signals SET status='done' WHERE signal_id=?", (signal_id,))


def mark_failed(conn, signal_id, err: str) -> None:
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT attempts FROM signals WHERE signal_id=?", (signal_id,)).fetchone()
        attempts = (row["attempts"] if row else 0) + 1
        status = "dead" if attempts >= 5 else "failed"
        conn.execute(
            "UPDATE signals SET attempts=?, status=?, last_error=? WHERE signal_id=?",
            (attempts, status, err[:500], signal_id),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def recover_on_startup(conn) -> int:
    return conn.execute("UPDATE signals SET status='pending' WHERE status='claimed'").rowcount


def count_by_status(conn) -> dict[str, int]:
    return {row["status"]: row["count(*)"] for row in conn.execute(
        "SELECT status, count(*) FROM signals GROUP BY status"
    ).fetchall()}


def sweep_stale_claims(conn, older_than_minutes: int = 30) -> int:
    conn.execute("BEGIN IMMEDIATE")
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=older_than_minutes)).isoformat(timespec="seconds")
    cur = conn.execute(
        "UPDATE signals SET status='pending' "
        "WHERE status='claimed' AND claimed_at < ?",
        (cutoff,),
    )
    conn.execute("COMMIT")
    return cur.rowcount
