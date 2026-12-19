"""Real processor: locate, classify, write back."""
import asyncio
import json
import sqlite3
import time
from datetime import datetime, timezone

from pipeline.locate import locate
from pipeline.classify import classify
from pipeline import events


async def process_signal(conn: sqlite3.Connection, signal: sqlite3.Row) -> None:
    existing = conn.execute(
        "SELECT processed_at FROM signals WHERE signal_id=?", (signal["signal_id"],)
    ).fetchone()
    if existing and existing["processed_at"]:
        return

    t0 = time.monotonic()
    location = await locate(conn, signal)
    t1 = time.monotonic()
    category, confidence, basis = classify(
        signal["text"] or "", signal["language"] or "en"
    )
    t2 = time.monotonic()
    extras = {
        "processed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "processing_duration_ms": int((t2 - t0) * 1000),
        "locate_duration_ms": int((t1 - t0) * 1000),
        "classify_duration_ms": int((t2 - t1) * 1000),
        "classification_basis": json.dumps(basis, separators=(",", ":")),
        "processor_version": "process-v1",
    }
    await asyncio.to_thread(
        _write_back, conn, signal["signal_id"], location, category, confidence, extras
    )
    updated = conn.execute(
        "SELECT * FROM signals WHERE signal_id=?", (signal["signal_id"],)
    ).fetchone()
    event_result = await asyncio.to_thread(events.assign_to_event, conn, updated)
    await asyncio.to_thread(events.maybe_create_alerts, conn, signal["signal_id"], event_result)


def _write_back(conn, signal_id, location, category, confidence, extras):
    conn.execute(
        "UPDATE signals SET lat=?, lon=?, geo_precision=?, "
        "h3_r7=?, h3_r8=?, category=?, category_confidence=?, "
        "location_source=?, uncertainty_radius_m=?, classification_basis=?, "
        "processor_version=?, processed_at=?, processing_duration_ms=?, "
        "locate_duration_ms=?, classify_duration_ms=? "
        "WHERE signal_id=?",
        (
            location["lat"],
            location["lon"],
            location["geo_precision"],
            location["h3_r7"],
            location["h3_r8"],
            category,
            confidence,
            location["location_source"],
            location["uncertainty_radius_m"],
            extras["classification_basis"],
            extras["processor_version"],
            extras["processed_at"],
            extras["processing_duration_ms"],
            extras["locate_duration_ms"],
            extras["classify_duration_ms"],
            signal_id,
        ),
    )
