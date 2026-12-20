"""RSS adapter: parse + poll + async loop.

Uses feedparser and httpx. All functions are pure/side-effect free where
possible; async parts use httpx.AsyncClient and sqlite3 Connection.
"""
import asyncio
import html
import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx
import feedparser

from pipeline import sources, queue, language as lang_mod

POLL_INTERVAL_SECONDS = 60.0
INITIAL_DELAY_SECONDS = 5.0
FEED_TIMEOUT_SECONDS = 10.0
USER_AGENT = "SentinelGrid/0.1 (+local deployment)"


def _normalize_published(entry) -> str:
    """Return ISO 8601 UTC string from an RSS/Atom entry."""
    try:
        parsed = entry.get("published_parsed")
        if parsed is None:
            parsed = entry.get("updated_parsed")
        if parsed is not None:
            dt = datetime(*parsed[:6], tzinfo=timezone.utc)
            return dt.isoformat(timespec="seconds")
    except Exception:
        pass
    for key in ("published", "updated"):
        val = entry.get(key)
        if isinstance(val, str):
            try:
                dt = parsedate_to_datetime(val)
                return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
            except Exception:
                pass
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _strip_html(s: str) -> str:
    """Strip HTML tags from s, unescape entities, collapse whitespace."""
    try:
        s = html.unescape(s)
        s = re.sub(r"<[^>]+>", " ", s)
        s = re.sub(r"\s+", " ", s)
        return s.strip()
    except Exception:
        return s


def parse_feed(content_bytes: bytes, *, feed_url: str) -> list[dict]:
    """Parse RSS/Atom content, return list of normalized-signal dicts.

    Skips entries without a usable external_id (no id and no link).
    Caps text at 2000 chars (defensive).
    Never raises — feedparser handles malformed feeds.
    """
    try:
        feed = feedparser.parse(content_bytes)
    except Exception:
        return []

    items = []
    for entry in getattr(feed, "entries", []):
        try:
            eid = entry.get("id") or entry.get("link")
            if not eid:
                continue
            title = _strip_html(entry.get("title", "") or "")
            summary = _strip_html(entry.get("summary") or entry.get("description") or "")
            text = f"{title}. {summary}"
            if len(text) > 2000:
                text = text[:2000]
            language = lang_mod.detect(text)
            published = _normalize_published(entry)
            raw = dict(entry) if isinstance(entry, dict) else {}
            items.append({
                "source_id": sources.source_id_for_rss(feed_url),
                "source_type": "rss",
                "external_id": str(eid),
                "text": text,
                "language": language,
                "published_at": published,
                "raw_payload": raw,
            })
        except Exception:
            continue
    return items


async def poll_one(conn: sqlite3.Connection, source: dict) -> dict:
    """Poll a single RSS source. Returns {status, enqueued, error}."""
    status = "error"
    enqueued = 0
    error = None
    url = source["config"]["url"]
    state = source.get("state") or {}
    try:
        headers = {"User-Agent": USER_AGENT}
        if state.get("etag"):
            headers["If-None-Match"] = state["etag"]
        if state.get("last_modified"):
            headers["If-Modified-Since"] = state["last_modified"]
        async with httpx.AsyncClient(timeout=FEED_TIMEOUT_SECONDS) as client:
            resp = await client.get(url, headers=headers)
    except Exception as e:
        error = str(e)[:500]
        sources.update_source_poll_result(
            conn, source["source_id"], success=False, last_error=error
        )
        return {"status": "error", "enqueued": 0, "error": error}

    if resp.status_code == 304:
        sources.update_source_poll_result(
            conn, source["source_id"], success=True
        )
        return {"status": "not_modified", "enqueued": 0, "error": None}

    if resp.status_code >= 400:
        err = f"http_{resp.status_code}"
        sources.update_source_poll_result(
            conn, source["source_id"], success=False, last_error=err
        )
        return {"status": "error", "enqueued": 0, "error": err}

    items = parse_feed(resp.content, feed_url=url)
    enqueued = 0
    for item in items:
        raw_payload = item["raw_payload"]
        if not isinstance(raw_payload, str):
            try:
                raw_payload = json.dumps(raw_payload, separators=(",", ":"))
            except Exception:
                raw_payload = None
        new, signal_id = queue.enqueue(
            conn,
            source_id=item["source_id"],
            source_type="rss",
            external_id=item["external_id"],
            text=item["text"],
            language=item["language"],
            published_at=item["published_at"],
            raw_payload=raw_payload,
        )
        if new:
            enqueued += 1

    new_state = {}
    if resp.headers.get("etag"):
        new_state["etag"] = resp.headers.get("etag")
    if resp.headers.get("last-modified"):
        new_state["last_modified"] = resp.headers.get("last-modified")

    sources.update_source_poll_result(
        conn, source["source_id"], success=True, state_update=new_state
    )

    status = "ok"
    return {"status": "ok", "enqueued": enqueued, "error": None}


async def poll_all_once(conn: sqlite3.Connection) -> list[dict]:
    """Poll all enabled RSS sources sequentially."""
    results = []
    for s in sources.get_enabled_sources(conn, "rss"):
        result = await poll_one(conn, s)
        result["source_id"] = s["source_id"]
        results.append(result)
    return results


async def loop(conn: sqlite3.Connection, stop: asyncio.Event) -> None:
    """Poll all enabled RSS sources every POLL_INTERVAL_SECONDS.
    Starts with INITIAL_DELAY_SECONDS delay on the first iteration.
    Exits cleanly when stop is set."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=INITIAL_DELAY_SECONDS)
        return  # stop was set during initial delay
    except asyncio.TimeoutError:
        pass
    while not stop.is_set():
        try:
            await poll_all_once(conn)
        except Exception:
            pass  # never kill the loop
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_INTERVAL_SECONDS)
            break
        except asyncio.TimeoutError:
            continue
