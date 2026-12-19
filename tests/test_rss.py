"""Tests for RSS parse_feed and poll_one. Mocks httpx.AsyncClient.get."""
import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
from ingest import rss
from pipeline import sources, queue
from pipeline.sources import _row_to_dict


def _setup_db(db_file: Path):
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        conn.close()


def _fresh_conn(tmp_path):
    db_file = tmp_path / "test.db"
    _setup_db(db_file)
    conn = sqlite3.connect(str(db_file), isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _create_rss_source(conn, url="https://example.com/feed.xml"):
    return sources.create_source(conn, source_type="rss", config={"url": url})


class _FakeResponse:
    def __init__(self, status_code, content=b"", headers=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}


def _patch_http(monkeypatch, resp_factory):
    """Monkeypatch httpx.AsyncClient in ingest.rss with a factory returning
    a context manager whose client.get returns the provided response."""
    class _FakeClient:
        def __init__(self, rf):
            self.rf = rf
        async def get(self, url, headers=None):
            result = self.rf(url, headers)
            if hasattr(result, "__await__"):
                result = await result
            return result
    class _FakeCM:
        def __init__(self, rf):
            self.rf = rf
        async def __aenter__(self):
            return _FakeClient(self.rf)
        async def __aexit__(self, *args):
            return False
    def _factory(timeout=None):
        return _FakeCM(resp_factory)
    monkeypatch.setattr("ingest.rss.httpx.AsyncClient", _factory)


# --- parse_feed tests ---

RSS_TWO_ITEMS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
<title>Test Feed</title>
<item>
<title>Item One</title>
<link>http://example.com/1</link>
<guid>1</guid>
<description>First item summary</description>
<pubDate>Mon, 01 Jan 2024 00:00:00 GMT</pubDate>
</item>
<item>
<title>Item Two</title>
<link>http://example.com/2</link>
<guid>2</guid>
<description>Second item summary</description>
<pubDate>Tue, 02 Jan 2024 00:00:00 GMT</pubDate>
</item>
</channel>
</rss>
"""


def test_parse_feed_rss_2_0(tmp_path):
    items = rss.parse_feed(RSS_TWO_ITEMS, feed_url="https://example.com/feed.xml")
    assert len(items) == 2
    for it in items:
        assert it["source_id"] == "rss:https://example.com/feed.xml"
        assert it["source_type"] == "rss"
        assert it["external_id"] in ("1", "2")
        assert "Item" in it["text"]
        assert "summary" in it["text"].lower()


def test_parse_feed_uses_link_when_no_guid(tmp_path):
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>t</title>
<item><title>No GUID</title><link>http://example.com/link-only</link><description>desc</description></item>
</channel></rss>"""
    items = rss.parse_feed(xml, feed_url="https://example.com/feed.xml")
    assert len(items) == 1
    assert items[0]["external_id"] == "http://example.com/link-only"


def test_parse_feed_skips_items_without_id_or_link(tmp_path):
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>t</title>
<item><title>Has GUID</title><guid>g1</guid><description>d</description></item>
<item><title>Has Link</title><link>http://example.com/l</link><description>d</description></item>
<item><title>No ID No Link</title><description>d</description></item>
</channel></rss>"""
    items = rss.parse_feed(xml, feed_url="https://example.com/feed.xml")
    assert len(items) == 2
    eids = {i["external_id"] for i in items}
    assert "g1" in eids
    assert "http://example.com/l" in eids


def test_parse_feed_atom(tmp_path):
    atom_xml = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<title>Atom Feed</title>
<entry>
<id>http://example.com/atom1</id>
<title>Atom Item One</title>
<summary>Atom summary one</summary>
</entry>
<entry>
<id>http://example.com/atom2</id>
<title>Atom Item Two</title>
<summary>Atom summary two</summary>
</entry>
</feed>"""
    items = rss.parse_feed(atom_xml, feed_url="https://example.com/atom.xml")
    assert len(items) == 2
    for it in items:
        assert it["source_id"] == "rss:https://example.com/atom.xml"
        assert it["source_type"] == "rss"
        assert it["external_id"].startswith("http://example.com/atom")
        assert "Atom" in it["text"]


def test_parse_feed_handles_malformed_returns_empty(tmp_path):
    items = rss.parse_feed(b"not xml at all", feed_url="https://example.com/bad.xml")
    assert items == []


# --- poll_one tests ---

def _make_source_row(conn, url):
    src = _create_rss_source(conn, url)
    row = conn.execute("SELECT * FROM sources WHERE source_id=?", (src["source_id"],)).fetchone()
    return _row_to_dict(row)


def _run_async(coro):
    return asyncio.run(coro)


def test_poll_one_200_enqueues_signals(tmp_path, monkeypatch):
    conn = _fresh_conn(tmp_path)
    try:
        source = _make_source_row(conn, "https://example.com/feed.xml")
        rss_content = RSS_TWO_ITEMS

        def resp_factory(url, headers):
            return _FakeResponse(200, rss_content, {})

        _patch_http(monkeypatch, resp_factory)
        result = _run_async(rss.poll_one(conn, source))
        assert result["status"] == "ok"
        assert result["enqueued"] == 2
        sigs = conn.execute("SELECT * FROM signals WHERE source_type='rss'").fetchall()
        assert len(sigs) == 2
        for s in sigs:
            assert s["status"] == "pending"
            assert s["source_type"] == "rss"
    finally:
        conn.close()


def test_poll_one_304_not_modified(tmp_path, monkeypatch):
    conn = _fresh_conn(tmp_path)
    try:
        source = _make_source_row(conn, "https://example.com/feed.xml")

        def resp_factory(url, headers):
            return _FakeResponse(304, b"", {"etag": "abc123"})

        _patch_http(monkeypatch, resp_factory)
        result = _run_async(rss.poll_one(conn, source))
        assert result["status"] == "not_modified"
        assert result["enqueued"] == 0
        row = conn.execute("SELECT last_success_at FROM sources WHERE source_id=?", (source["source_id"],)).fetchone()
        assert row["last_success_at"] is not None
    finally:
        conn.close()


def test_poll_one_500_marks_error(tmp_path, monkeypatch):
    conn = _fresh_conn(tmp_path)
    try:
        source = _make_source_row(conn, "https://example.com/feed.xml")

        def resp_factory(url, headers):
            return _FakeResponse(500, b"server error", {})

        _patch_http(monkeypatch, resp_factory)
        result = _run_async(rss.poll_one(conn, source))
        assert result["status"] == "error"
        assert result["enqueued"] == 0
        row = conn.execute("SELECT last_error, last_success_at FROM sources WHERE source_id=?", (source["source_id"],)).fetchone()
        assert row["last_error"] == "http_500"
    finally:
        conn.close()


def test_poll_one_network_error_marks_error(tmp_path, monkeypatch):
    conn = _fresh_conn(tmp_path)
    try:
        source = _make_source_row(conn, "https://example.com/feed.xml")

        async def raiser(url, headers):
            raise Exception("Connection refused")

        _patch_http(monkeypatch, raiser)
        result = _run_async(rss.poll_one(conn, source))
        assert result["status"] == "error"
        assert result["enqueued"] == 0
        row = conn.execute("SELECT last_error FROM sources WHERE source_id=?", (source["source_id"],)).fetchone()
        assert row["last_error"] is not None
    finally:
        conn.close()


def test_poll_one_etag_sent_on_second_poll(tmp_path, monkeypatch):
    conn = _fresh_conn(tmp_path)
    try:
        source = _make_source_row(conn, "https://example.com/feed.xml")
        rss_content_one = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>t</title>
<item><title>One</title><link>http://x/1</link><guid>1</guid><description>d</description></item>
</channel></rss>"""
        call_count = {"n": 0}

        def resp_factory(url, headers):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return _FakeResponse(200, rss_content_one, {"etag": "abc123"})
            # Re-read source from DB to get updated etag state
            source = _make_source_row(conn, "https://example.com/feed.xml")
            assert headers.get("If-None-Match") == "abc123", \
                f"expected If-None-Match abc123, got {headers}"
            return _FakeResponse(304, b"", {"etag": "abc123"})

        _patch_http(monkeypatch, resp_factory)
        r1 = _run_async(rss.poll_one(conn, source))
        assert r1["status"] == "ok"
        assert r1["enqueued"] == 1
        # Re-fetch source from DB to pick up etag state
        source = _make_source_row(conn, "https://example.com/feed.xml")
        row = conn.execute("SELECT state FROM sources WHERE source_id=?", (source["source_id"],)).fetchone()
        state = json.loads(row["state"]) if row["state"] else {}
        assert state.get("etag") == "abc123"
        r2 = _run_async(rss.poll_one(conn, source))
        assert r2["status"] == "not_modified"
        assert r2["enqueued"] == 0
        cnt = conn.execute("SELECT COUNT(*) AS c FROM signals WHERE source_id=?", (source["source_id"],)).fetchone()["c"]
        assert cnt == 1
    finally:
        conn.close()


def test_poll_one_dedup_second_poll_same_items(tmp_path, monkeypatch):
    conn = _fresh_conn(tmp_path)
    try:
        source = _make_source_row(conn, "https://example.com/feed.xml")
        rss_content = RSS_TWO_ITEMS

        def resp_factory(url, headers):
            return _FakeResponse(200, rss_content, {})

        _patch_http(monkeypatch, resp_factory)
        r1 = _run_async(rss.poll_one(conn, source))
        assert r1["status"] == "ok"
        assert r1["enqueued"] == 2
        r2 = _run_async(rss.poll_one(conn, source))
        assert r2["status"] == "ok"
        assert r2["enqueued"] == 0  # UNIQUE constraint prevents dup
        cnt = conn.execute("SELECT COUNT(*) AS c FROM signals WHERE source_id=?", (source["source_id"],)).fetchone()["c"]
        assert cnt == 2
    finally:
        conn.close()


def test_poll_all_once_polls_multiple_sources(tmp_path, monkeypatch):
    conn = _fresh_conn(tmp_path)
    try:
        src1 = _make_source_row(conn, "https://feed1.example.com/rss")
        src2 = _make_source_row(conn, "https://feed2.example.com/rss")

        rss_content_one = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>t</title>
<item><title>One</title><link>http://x/1</link><guid>1</guid><description>d</description></item>
</channel></rss>"""

        def resp_factory(url, headers):
            if "feed1" in url:
                return _FakeResponse(200, rss_content_one, {})
            elif "feed2" in url:
                return _FakeResponse(200, rss_content_one, {})
            return _FakeResponse(404, b"", {})

        _patch_http(monkeypatch, resp_factory)
        results = _run_async(rss.poll_all_once(conn))
        assert len(results) == 2
        for r in results:
            assert r["status"] == "ok"
            assert r["enqueued"] == 1
            assert r["source_id"] in (src1["source_id"], src2["source_id"])
        for s in (src1, src2):
            row = conn.execute("SELECT last_poll_at FROM sources WHERE source_id=?", (s["source_id"],)).fetchone()
            assert row["last_poll_at"] is not None
    finally:
        conn.close()


def test_one_broken_source_does_not_stop_others(tmp_path, monkeypatch):
    conn = _fresh_conn(tmp_path)
    try:
        src1 = _make_source_row(conn, "https://bad.example.com/rss")
        src2 = _make_source_row(conn, "https://good.example.com/rss")

        rss_content_one = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>t</title>
<item><title>Good</title><link>http://x/g</link><guid>g1</guid><description>d</description></item>
</channel></rss>"""

        def resp_factory(url, headers):
            if "bad" in url:
                return _FakeResponse(500, b"server error", {})
            elif "good" in url:
                return _FakeResponse(200, rss_content_one, {})
            return _FakeResponse(404, b"", {})

        _patch_http(monkeypatch, resp_factory)
        results = _run_async(rss.poll_all_once(conn))
        assert len(results) == 2
        r_bad = next(r for r in results if r["source_id"] == src1["source_id"])
        r_good = next(r for r in results if r["source_id"] == src2["source_id"])
        assert r_bad["status"] == "error"
        assert r_bad["enqueued"] == 0
        assert r_good["status"] == "ok"
        assert r_good["enqueued"] == 1
    finally:
        conn.close()
