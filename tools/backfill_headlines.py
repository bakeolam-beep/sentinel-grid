#!/usr/bin/env python3
"""
Backfill headlines for existing events.
Reads data/sentinel.db, updates brief JSON in events table with new headline format.
"""

import json
import sqlite3
import sys
from pathlib import Path


DB_PATH = Path(__file__).resolve().parent.parent / "data" / "sentinel.db"


def format_headline(category: str, place: str | None, first_seen_at: str | None) -> tuple[str, str]:
    """Return (headline, headline_short) in new format."""
    cat_label = "Unclassified" if category == "other" else category[:1].upper() + category[1:]
    place_str = place if place else "Unresolved location"
    if len(place_str) > 60:
        place_str = place_str[:57] + "..."
    time_hm = ""
    if first_seen_at and len(first_seen_at) >= 16:
        time_hm = first_seen_at[11:16]
    if time_hm:
        headline = f"{cat_label} · {place_str} · {time_hm} UTC"
    else:
        headline = f"{cat_label} · {place_str}"
    headline_short = f"{cat_label} · {place_str}"
    return headline, headline_short


def main():
    if not DB_PATH.exists():
        print(f"Database not found: {DB_PATH}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT event_id, category, brief, first_seen_at FROM events"
        ).fetchall()

        updated = 0
        for row in rows:
            try:
                brief = json.loads(row["brief"]) if row["brief"] else {}
            except Exception:
                brief = {}

            category = row["category"]
            place = brief.get("place")
            first_seen_at = row["first_seen_at"]

            headline, headline_short = format_headline(category, place, first_seen_at)

            brief["headline"] = headline
            brief["headline_short"] = headline_short

            conn.execute(
                "UPDATE events SET brief=? WHERE event_id=?",
                (json.dumps(brief), row["event_id"]),
            )
            updated += 1

        conn.commit()
        print(f"Updated {updated} events")
        return 0
    except Exception as e:
        conn.rollback()
        print(f"Error: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())