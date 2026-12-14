import asyncio
import os
import sqlite3

import psutil

from pipeline.queue import claim_one, mark_done, mark_failed, recover_on_startup, sweep_stale_claims, now_iso


async def run_once(conn: sqlite3.Connection, processor) -> bool:
    row = await asyncio.to_thread(claim_one, conn)
    if row is None:
        return False
    try:
        await processor(conn, row)
        await asyncio.to_thread(mark_done, conn, row["signal_id"])
    except Exception as e:
        await asyncio.to_thread(mark_failed, conn, row["signal_id"], str(e))
    return True


async def loop(conn: sqlite3.Connection, processor, stop: asyncio.Event,
               interval_seconds: float = 1.0) -> None:
    counter = 0
    while not stop.is_set():
        counter += 1
        if counter % 60 == 0:
            try:
                await asyncio.to_thread(sweep_stale_claims, conn)
            except Exception:
                pass
            try:
                await asyncio.to_thread(heartbeat_worker_lock, conn)
            except Exception:
                pass
        try:
            called = await run_once(conn, processor)
        except Exception:
            await asyncio.sleep(interval_seconds)
            continue
        if not called:
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                continue


def startup_recovery(conn: sqlite3.Connection) -> int:
    return recover_on_startup(conn)


def acquire_worker_lock(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT pid FROM worker_lock WHERE id=1").fetchone()
        if row is not None:
            if psutil.pid_exists(row["pid"]):
                conn.execute("COMMIT")
                return False
        conn.execute(
            "INSERT OR REPLACE INTO worker_lock (id, pid, heartbeat_at) VALUES (1, ?, ?)",
            (os.getpid(), now_iso()),
        )
        conn.execute("COMMIT")
        return True
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise


def heartbeat_worker_lock(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE worker_lock SET heartbeat_at=? WHERE id=1", (now_iso(),))


def release_worker_lock(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM worker_lock WHERE id=1")
