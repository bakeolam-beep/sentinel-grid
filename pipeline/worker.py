import asyncio

from pipeline.queue import claim_one, mark_done, mark_failed, recover_on_startup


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
    while not stop.is_set():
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
