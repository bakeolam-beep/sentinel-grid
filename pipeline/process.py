"""Real processor: locate, classify, write back."""
import asyncio
import sqlite3
from pipeline.locate import locate
from pipeline.classify import classify


async def process_signal(conn: sqlite3.Connection, signal: sqlite3.Row) -> None:
    location = await locate(conn, signal)
    category, confidence = classify(
        signal["text"] or "", signal["language"] or "en"
    )
    await asyncio.to_thread(
        _write_back, conn, signal["signal_id"], location, category, confidence
    )


def _write_back(conn, signal_id, location, category, confidence):
    conn.execute(
        "UPDATE signals SET lat=?, lon=?, geo_precision=?, "
        "h3_r7=?, h3_r8=?, category=?, category_confidence=? "
        "WHERE signal_id=?",
        (
            location["lat"],
            location["lon"],
            location["geo_precision"],
            location["h3_r7"],
            location["h3_r8"],
            category,
            confidence,
            signal_id,
        ),
    )
