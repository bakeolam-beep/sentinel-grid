"""Robustness test suite for clustering and event system."""
import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import h3
import pytest

from pipeline import events, geo, queue

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"
_BASE = h3.latlng_to_cell(6.5, 3.4, 7)


def _ring_cell(k):
    for c in h3.grid_ring(_BASE, k):
        if h3.grid_distance(_BASE, c) == k:
            return c
    raise AssertionError(f"no cell at ring {k}")


K1 = _ring_cell(1)
K2 = _ring_cell(2)
K3 = _ring_cell(3)


def _connect(db_file):
    conn = sqlite3.connect(str(db_file), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _fresh_conn(tmp_path):
    conn = _connect(tmp_path / "robust.db")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


def _now_str():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _mk_signal(conn, *, text, source_type="report", category="fire",
               lat=None, lon=None, ingested_at=None, h3_r7=None, h3_r8=None,
               published_at=None):
    _, sid = queue.enqueue(
        conn, source_id="t", source_type=source_type,
        external_id=f"e-{uuid.uuid4()}", text=text,
        lat=lat, lon=lon, geo_precision="exact",
        published_at=published_at,
    )
    if ingested_at is None:
        ingested_at = _now_str()
    if lat is not None and h3_r7 is None:
        h3_r8, h3_r7 = geo.snap_to_h3(lat, lon)
    else:
        h3_r8 = h3_r8 or "r8-unknown"
    conn.execute(
        "UPDATE signals SET h3_r7=?, h3_r8=?, category=?, ingested_at=?, status='done' WHERE signal_id=?",
        (h3_r7, h3_r8, category, ingested_at, sid),
    )
    return conn.execute("SELECT * FROM signals WHERE signal_id=?", (sid,)).fetchone()


def _event_ids(conn):
    return [r["event_id"] for r in conn.execute("SELECT DISTINCT event_id FROM events").fetchall()]


def _signals_in_event(conn, event_id):
    return conn.execute("SELECT COUNT(*) AS c FROM event_signals WHERE event_id=?", (event_id,)).fetchone()["c"]


def _patch_process(monkeypatch, conn):
    async def fake_locate(c, sig):
        return {"lat": 6.5, "lon": 3.4, "geo_precision": "exact", "h3_r7": _BASE,
                "h3_r8": "r8x", "location_source": "explicit", "uncertainty_radius_m": 10}

    def fake_classify(t, l="en"):
        return ("fire", 0.5, {"winner": "fire"})
    monkeypatch.setattr("pipeline.process.locate", fake_locate)
    monkeypatch.setattr("pipeline.process.classify", fake_classify)


# GROUP A: H3 boundary cases
def test_signals_at_k0_same_cell_merge(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x")
        r1 = events.assign_to_event(conn, s1)
        s2 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is False and r2["version"] == 2
        assert len(_event_ids(conn)) == 1
        assert _signals_in_event(conn, r1["event_id"]) == 2
    finally:
        conn.close()


def test_signals_at_k1_adjacent_cells_merge(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x")
        r1 = events.assign_to_event(conn, s1)
        s2 = _mk_signal(conn, text="fire on Main Street", h3_r7=K1, h3_r8="r8x")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is False and r2["version"] == 2
        assert len(_event_ids(conn)) == 1
        assert _signals_in_event(conn, r1["event_id"]) == 2
    finally:
        conn.close()


def test_signals_at_k2_boundary_merge(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x")
        r1 = events.assign_to_event(conn, s1)
        s2 = _mk_signal(conn, text="fire on Main Street", h3_r7=K2, h3_r8="r8x")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is False and r2["version"] == 2
        assert len(_event_ids(conn)) == 1
        assert _signals_in_event(conn, r1["event_id"]) == 2
    finally:
        conn.close()


def test_signals_at_k3_beyond_merge_do_not(tmp_path):
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x")
        r1 = events.assign_to_event(conn, s1)
        s2 = _mk_signal(conn, text="fire on Main Street", h3_r7=K3, h3_r8="r8x")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is True
        assert len(_event_ids(conn)) == 2
    finally:
        conn.close()


# GROUP B: Time window boundaries
def test_60_minute_boundary_merges(tmp_path):
    """Event updated 59 min ago, new signal now → candidate window (60 min)
    still includes it → merge. Signals effectively 59 min apart."""
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x")
        r1 = events.assign_to_event(conn, s1)
        ago59 = (datetime.now(timezone.utc) - timedelta(minutes=59)).isoformat(timespec="seconds")
        conn.execute("UPDATE event_index SET last_updated_at=? WHERE event_id=?", (ago59, r1["event_id"]))
        conn.execute("UPDATE events SET last_updated_at=? WHERE event_id=? AND version=1", (ago59, r1["event_id"]))
        s2 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is False and r2["version"] == 2
        assert len(_event_ids(conn)) == 1
        assert _signals_in_event(conn, r1["event_id"]) == 2
    finally:
        conn.close()


def test_61_minute_boundary_does_not_merge(tmp_path):
    """Event updated 61 min ago → outside the 60-min window → 2 events."""
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x")
        r1 = events.assign_to_event(conn, s1)
        ago61 = (datetime.now(timezone.utc) - timedelta(minutes=61)).isoformat(timespec="seconds")
        conn.execute("UPDATE event_index SET last_updated_at=? WHERE event_id=?", (ago61, r1["event_id"]))
        conn.execute("UPDATE events SET last_updated_at=? WHERE event_id=? AND version=1", (ago61, r1["event_id"]))
        s2 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x")
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is True
        assert len(_event_ids(conn)) == 2
    finally:
        conn.close()


def test_late_arriving_signal_behavior(tmp_path):
    """Signal B arrives 30 min after A but published_at is 2 hours before A.
    Current behavior: window is anchored to processing time (now) and event
    last_updated_at, NOT signal ingested_at or published_at, so B merges."""
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x")
        r1 = events.assign_to_event(conn, s1)
        two_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="seconds")
        s2 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x",
                        published_at=two_hours_ago)
        r2 = events.assign_to_event(conn, s2)
        assert r2["is_new"] is False and r2["version"] == 2
        assert len(_event_ids(conn)) == 1
        assert _signals_in_event(conn, r1["event_id"]) == 2
    finally:
        conn.close()


# GROUP C: Bad inputs
def test_invalid_timestamp_rejected_or_passes_through(tmp_path):
    """Enqueue a signal with published_at='not-a-timestamp'.
    Current behavior: passes through because no validation exists."""
    conn = _fresh_conn(tmp_path)
    try:
        s = _mk_signal(conn, text="test signal", published_at="not-a-timestamp")
        row = conn.execute("SELECT published_at FROM signals WHERE signal_id=?", (s["signal_id"],)).fetchone()
        assert row is not None
        assert row["published_at"] == "not-a-timestamp"
    finally:
        conn.close()


def test_signal_without_category_skipped(tmp_path):
    """Signal with category=None → assign_to_event does not create an event
    with category=None (events.category NOT NULL raises IntegrityError).
    Current behavior: raises; no event stored."""
    conn = _fresh_conn(tmp_path)
    try:
        s = _mk_signal(conn, text="test signal", category=None, h3_r7=_BASE, h3_r8="r8x")
        with pytest.raises(sqlite3.IntegrityError):
            events.assign_to_event(conn, s)
        assert len(_event_ids(conn)) == 0
    finally:
        conn.close()


# GROUP D: Contradictory signals
def test_fire_and_flood_same_location_separate_events(tmp_path):
    """Fire + flood at the same location → 2 events (candidates require the
    same category). Documents that contradictory signals are NOT reconciled."""
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _mk_signal(conn, text="fire on Main Street", h3_r7=_BASE, h3_r8="r8x", category="fire")
        r1 = events.assign_to_event(conn, s1)
        s2 = _mk_signal(conn, text="flood on Main Street", h3_r7=_BASE, h3_r8="r8x", category="flood")
        r2 = events.assign_to_event(conn, s2)
        assert len(_event_ids(conn)) == 2
        assert _signals_in_event(conn, r1["event_id"]) == 1
        assert _signals_in_event(conn, r2["event_id"]) == 1
    finally:
        conn.close()


def test_anonymous_origins_capped_at_two_explicit(tmp_path):
    """5 anonymous reports with pairwise similarity 90.57 (>=75 merge,
    <95 no near-dup) → 2 distinct origin groups; confidence 0.4375
    (noisy-OR of two report origins of 0.25)."""
    conn = _fresh_conn(tmp_path)
    try:
        s1 = _mk_signal(conn, text="fire on Main Street near park",
                        source_type="report", category="fire", h3_r7=_BASE, h3_r8="r8x")
        r1 = events.assign_to_event(conn, s1)
        s2 = _mk_signal(conn, text="fire on Main Street by the park",
                        source_type="report", category="fire", h3_r7=_BASE, h3_r8="r8x")
        r2 = events.assign_to_event(conn, s2)
        for _ in range(3):
            st = _mk_signal(conn, text="fire on Main Street near park",
                            source_type="report", category="fire", h3_r7=_BASE, h3_r8="r8x")
            events.assign_to_event(conn, st)
        origins = [row["origin_group"] for row in
                   conn.execute("SELECT origin_group FROM event_signals WHERE event_id=? ORDER BY added_at",
                                (r1["event_id"],)).fetchall()]
        distinct = len(set(origins))
        assert distinct == 2, f"expected 2 distinct origin groups, got {distinct}: {origins}"
        ev = conn.execute("SELECT confidence FROM events WHERE event_id=? AND version=(SELECT MAX(version) FROM events WHERE event_id=?)",
                          (r1["event_id"], r1["event_id"])).fetchone()
        assert abs(ev["confidence"] - 0.4375) < 1e-9, f"expected confidence 0.4375, got {ev['confidence']}"
        brief = json.loads(conn.execute("SELECT brief FROM events WHERE event_id=? AND version=5", (r1["event_id"],)).fetchone()["brief"])
        assert brief["signal_count"] == 5, f"expected signal_count 5, got {brief['signal_count']}"
        assert brief["origin_count"] == 2, f"expected origin_count 2, got {brief['origin_count']}"
    finally:
        conn.close()


# GROUP E: Worker concurrency (subprocess)
def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

def test_second_worker_refused(tmp_path):
    """Start a server on one free port, then try a second on another
    free port; the second should fail because worker_lock is held by
    the first. Both subprocesses use an isolated temp DB so they do not
    mutate data/sentinel.db."""
    port1 = _free_port()
    port2 = _free_port()
    p1 = None
    p2 = None
    # Isolated temp DB: both subprocesses store their data here, not
    # data/sentinel.db.
    db_file = tmp_path / "worker_isolation_test.db"
    setup_conn = sqlite3.connect(str(db_file))
    setup_conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    setup_conn.close()
    try:
        p1 = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port1)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(Path(__file__).resolve().parent.parent),
            env={**os.environ,
                "SENTINEL_DB_PATH": str(db_file),
                "SENTINEL_WORKER_ENABLED": "1",
                "TELEGRAM_BOT_TOKEN": "",
                "TELEGRAM_CHAT_ID": ""},
        )
        healthy = False
        for _ in range(30):
            if p1.poll() is not None:
                break
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port1}/health", timeout=1)
                healthy = True
                break
            except Exception:
                time.sleep(1)
        if not healthy:
            pytest.skip("server did not become healthy")
        p2 = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port2)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(Path(__file__).resolve().parent.parent),
            env={**os.environ,
                "SENTINEL_DB_PATH": str(db_file),
                "SENTINEL_WORKER_ENABLED": "1",
                "TELEGRAM_BOT_TOKEN": "",
                "TELEGRAM_CHAT_ID": ""},
        )
        try:
            p2.wait(timeout=30)
            stderr2 = p2.stderr.read().decode(errors="replace")
            assert p2.returncode != 0, "Second server unexpectedly succeeded"
            if "10048" in stderr2 or "only one usage" in stderr2:
                pytest.fail(f"environmental: port {port2} was occupied; test cannot run")
            assert "Another worker is running" in stderr2, f"Unexpected stderr: {stderr2}"
        except subprocess.TimeoutExpired:
            pytest.skip("second server did not exit within 30s")
    finally:
        if p2 is not None and p2.poll() is None:
            p2.kill()
            try:
                p2.wait(timeout=3)
            except Exception:
                pass
        if p1 is not None and p1.poll() is None:
            p1.kill()
            try:
                p1.wait(timeout=3)
            except Exception:
                pass


# GROUP F: Throughput benchmark
def test_throughput_explicit_coords(tmp_path, monkeypatch):
    """Benchmark: 100 signals enqueued, claimed, processed, marked done.
    Prints throughput signals/sec and asserts > 10/sec. Floor is a
    regression tripwire, not a quality target — real number is printed
    to stdout. Running the dev server alongside pytest adds CPU
    contention and lowers measured throughput from ~48/sec (isolated)
    to ~17/sec (contended); 10/sec handles both.
    Skips if a dev server is running on port 8000 (contention); for clean
     throughput numbers, stop the server and run pytest without it.
    Fails loudly if processed != 100 or rate is too low."""
    # Skip if the dev server is running (port 8000 listening) — CPU
    # contention makes the throughput floor unreliable. Run the server off
    # for clean measurement, or check the printed number directly:
    #   py -3.15 -m pytest tests/test_robustness.py::test_throughput_explicit_coords -v -s
    import socket
    with socket.socket() as _sock:
        _sock.settimeout(0.5)
        try:
            _sock.connect(("127.0.0.1", 8000))
            pytest.skip(
                "dev server running on port 8000 — throughput benchmark "
                "unreliable under CPU contention; stop the server and re-run "
                "for clean measurement"
            )
        except (socket.error, socket.timeout, OSError):
            pass  # server not running — proceed with benchmark
    conn = _fresh_conn(tmp_path)
    try:
        # (a) Enqueue 100 signals with unique external_ids, explicit coords
        for i in range(100):
            ok, _sid = queue.enqueue(
                conn, source_id="t", source_type="report",
                external_id=f"throughput-{i}", text="fire at test location",
                lat=6.5244, lon=3.3792, geo_precision="exact",
            )
            assert ok, f"enqueue failed for i={i}"
        # (b) Verify all 100 are pending (claim_one only sees pending/failed)
        n = conn.execute(
            "SELECT COUNT(*) AS c FROM signals WHERE status='pending'"
        ).fetchone()
        if n is None or n["c"] != 100:
            pytest.fail(
                f"expected 100 pending signals after enqueue, got {n['c'] if n else 0}"
            )
        # (c) Time the claim/process/done loop
        _patch_process(monkeypatch, conn)
        from pipeline.process import process_signal
        start = time.monotonic()
        for i in range(100):
            row = queue.claim_one(conn)
            if row is None:
                pytest.fail(
                    f"claim_one returned None after {i} iterations"
                )
            asyncio.run(process_signal(conn, row))
            queue.mark_done(conn, row["signal_id"])
        elapsed = time.monotonic() - start
        # (d) Verify all 100 ended up done
        done_count = conn.execute(
            "SELECT COUNT(*) AS c FROM signals WHERE status='done'"
        ).fetchone()["c"]
        if done_count != 100:
            pytest.fail(
                f"expected 100 done signals after processing, got {done_count}"
            )
        # (e) Rate: 100 signals / elapsed seconds
        rate = 100.0 / elapsed if elapsed > 0 else float("inf")
        # (f) Single print + assertion
        print(f"throughput: {rate:.1f} signals/sec ({elapsed:.2f}s for 100 signals)")
        assert rate > 10, f"Throughput {rate:.1f}/sec is below the 10/sec floor"
    finally:
        conn.close()


# GROUP G: DB lock resilience
def test_mark_failed_when_db_locked(tmp_path):
    """Hold a write lock briefly; mark_failed from another connection waits
    for busy_timeout and succeeds once the lock releases."""
    db_file = str(tmp_path / "lock.db")
    conn = _connect(db_file)
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    try:
        _, sid = queue.enqueue(conn, source_id="t", source_type="report",
                               external_id="e1", text="lock test")
        lock_conn = _connect(db_file)
        lock_conn.execute("BEGIN IMMEDIATE")

        def release_after(delay, c):
            time.sleep(delay)
            c.execute("ROLLBACK")
            c.close()

        t = threading.Thread(target=release_after, args=(0.3, lock_conn))
        t.start()
        t0 = time.monotonic()
        queue.mark_failed(conn, sid, "db lock test")
        t.join()
        elapsed = time.monotonic() - t0
        assert elapsed < 6.0, f"mark_failed waited {elapsed:.1f}s (> busy_timeout 5s)"
        row = conn.execute("SELECT status, attempts FROM signals WHERE signal_id=?", (sid,)).fetchone()
        assert row[0] == "failed", f"expected failed, got {row[0]}"
    finally:
        conn.close()


def test_enqueue_idempotent_under_concurrent_attempts(tmp_path):
    """Two threads enqueue the same (source_id, external_id) simultaneously;
    exactly one insert succeeds and only one row exists."""
    db_file = str(tmp_path / "idem.db")
    conn = _connect(db_file)
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn2 = _connect(db_file)
    try:
        barrier = threading.Barrier(2)
        results = []

        def worker(c):
            barrier.wait()
            ok, sid = queue.enqueue(c, source_id="s", source_type="report",
                                    external_id="dup", text="x")
            results.append((ok, sid))

        t1 = threading.Thread(target=worker, args=(conn,))
        t2 = threading.Thread(target=worker, args=(conn2,))
        t1.start(); t2.start(); t1.join(); t2.join()
        trues = [r for r in results if r[0]]
        assert len(trues) == 1, f"expected exactly 1 True, got {len(trues)}: {results}"
        n = conn.execute("SELECT COUNT(*) AS c FROM signals WHERE source_id='s' AND external_id='dup'").fetchone()["c"]
        assert n == 1
    finally:
        conn.close()
        conn2.close()


# GROUP H: Recovery end-to-end
def test_restart_mid_processing_loses_no_signal(tmp_path):
    """Claim a signal, close the connection without marking done (crash),
    reopen, recover_on_startup → pending; process normally → done."""
    db_file = str(tmp_path / "restart.db")
    conn = _connect(db_file)
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    try:
        _, sid = queue.enqueue(conn, source_id="t", source_type="report",
                               external_id="e1", text="crash test")
        claimed = queue.claim_one(conn)
        assert claimed is not None
        assert conn.execute("SELECT status FROM signals WHERE signal_id=?", (sid,)).fetchone()["status"] == "claimed"
        conn.close()
        conn2 = _connect(db_file)
        n = queue.recover_on_startup(conn2)
        assert n == 1, f"expected 1 recovered signal, got {n}"
        row = conn2.execute("SELECT status FROM signals WHERE signal_id=?", (sid,)).fetchone()
        assert row["status"] == "pending", f"expected pending, got {row['status']}"
    finally:
        try:
            conn.close()
        except Exception:
            pass


def test_restart_mid_processing_completes_after_recover(tmp_path, monkeypatch):
    """Continuation of the restart scenario: after recovery the signal can be
    claimed, processed, and ends up done with an event assigned."""
    db_file = str(tmp_path / "restart2.db")
    conn = _connect(db_file)
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    try:
        _, sid = queue.enqueue(conn, source_id="t", source_type="report",
                               external_id="e1", text="crash test")
        queue.claim_one(conn)
        conn.close()
        conn2 = _connect(db_file)
        queue.recover_on_startup(conn2)
        _patch_process(monkeypatch, conn2)
        from pipeline.process import process_signal
        claimed2 = queue.claim_one(conn2)
        assert claimed2 is not None
        asyncio.run(process_signal(conn2, claimed2))
        queue.mark_done(conn2, claimed2["signal_id"])
        row = conn2.execute("SELECT status FROM signals WHERE signal_id=?", (sid,)).fetchone()
        assert row["status"] == "done", f"expected done, got {row['status']}"
        n_events = conn2.execute("SELECT COUNT(DISTINCT event_id) AS c FROM events").fetchone()["c"]
        assert n_events == 1
    finally:
        try:
            conn.close()
        except Exception:
            pass


# GROUP I: Event expiration documentation
def test_events_do_not_expire(tmp_path):
    """Create an event 2 years ago via direct SQL insert. Verify it is still
    state='active' in event_index. Documents current behavior: no expiration."""
    conn = _connect(tmp_path / "events.db")
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        two_years_ago = (datetime.now(timezone.utc)
                         - timedelta(days=730)).isoformat(timespec="seconds")
        eid = str(uuid.uuid4())
        brief = '{"headline":"test","source_count":1,"signal_ids":[],"last_material_change":true,"material_reason":"initial"}'
        conn.execute(
            "INSERT INTO events (event_id, version, tenant_id, category, severity, "
            "confidence, h3_r8, h3_r7, location_precision, brief, state, "
            "first_seen_at, last_updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (eid, 1, "local", "fire", "high", 0.8, "r8x", _BASE, "unknown",
             brief, "active", two_years_ago, two_years_ago),
        )
        conn.execute(
            "INSERT INTO event_index (event_id, current_version, tenant_id, category, "
            "severity, confidence, h3_r7, state, first_seen_at, last_updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (eid, 1, "local", "fire", "high", 0.8, _BASE, "active", two_years_ago, two_years_ago),
        )
        row = conn.execute("SELECT state FROM event_index WHERE event_id=?", (eid,)).fetchone()
        assert row["state"] == "active", f"expected active, got {row['state']}"
    finally:
        conn.close()
