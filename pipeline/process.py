import sqlite3


async def process_signal(conn: sqlite3.Connection, signal: sqlite3.Row) -> None:
    text = signal["text"]
    if "FORCE_FAIL" in text:
        raise RuntimeError("stub processor reached")
    # no-op stub processor
