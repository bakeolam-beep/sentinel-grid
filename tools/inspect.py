#!/usr/bin/env python3
import sys, os
_script_dir = os.path.dirname(os.path.abspath(__file__))
for p in (_script_dir, os.path.dirname(_script_dir)):
    if p in sys.path:
        sys.path.remove(p)
import argparse, json, sqlite3
from pathlib import Path
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "sentinel.db"
def connect():
    if not DB_PATH.exists():
        print(f"DB not found at {DB_PATH}. Run: python db/migrate.py", file=sys.stderr)
        sys.exit(1)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn
def dump(conn, sql, params=(), label=""):
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        print(f"{label}: 0 rows"); return
    for r in rows:
        print(tuple(r))
def cmd_event_versions(args):
    conn = connect()
    try:
        rows = conn.execute("SELECT event_id, version, category, severity, confidence, state, brief FROM events WHERE event_id LIKE ? ORDER BY version DESC", (args.arg + "%",)).fetchall()
        if not rows:
            print("event_versions: 0 rows"); return
        for r in rows:
            print((r["event_id"], r["version"], r["category"], r["severity"], r["confidence"], r["state"]))
            try:
                print(json.dumps(json.loads(r["brief"]), indent=2) if r["brief"] else r["brief"])
            except Exception:
                print(r["brief"])
    finally:
        conn.close()
def cmd_reset(args):
    conn = connect()
    try:
        if not sys.stdin.isatty():
            print("aborted"); return
        if input("Confirm reset of test data? (y/n): ").strip().lower() != "y":
            print("aborted"); return
        tables = ["alerts", "outbox", "event_signals", "events", "event_index", "watch_zones", "zone_cells", "signals", "worker_lock"]
        counts = [conn.execute(f"DELETE FROM {t}").rowcount for t in tables]
        conn.commit()
        print("reset: " + ", ".join(f"{t}={c}" for t, c in zip(tables, counts)))
    finally:
        conn.close()

def cmd_users(args):
    conn = connect()
    try:
        rows = conn.execute("SELECT user_id, email, role, created_at FROM users ORDER BY created_at").fetchall()
        if not rows:
            print("users: 0 rows"); return
        for r in rows:
            print(f"{r['user_id'][:8]}  {r['email']}  {r['role']}  {r['created_at']}")
    finally:
        conn.close()

def cmd_sessions(args):
    conn = connect()
    try:
        rows = conn.execute("SELECT session_id, user_id, created_at, expires_at, last_seen_at FROM sessions ORDER BY created_at DESC").fetchall()
        if not rows:
            print("sessions: 0 rows"); return
        for r in rows:
            print(f"{r['session_id'][:12]}  {r['user_id'][:8]}  {r['created_at']}  {r['expires_at']}  {r['last_seen_at'] or '-'}")
    finally:
        conn.close()

def cmd_audit(args):
    conn = connect()
    try:
        rows = conn.execute("SELECT id, actor, action, target, at, detail FROM audit_log ORDER BY id DESC LIMIT 30").fetchall()
        if not rows:
            print("audit: 0 rows"); return
        for r in rows:
            detail = r["detail"] or "-"
            print(f"{r['id']}  {r['actor'][:8]}  {r['action']}  {r['target'][:8]}  {r['at']}  {detail}")
    finally:
        conn.close()


def cmd_sources(args):
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT source_id, source_type, enabled, last_poll_at, last_success_at, last_error "
            "FROM sources ORDER BY source_type, source_id"
        ).fetchall()
        if not rows:
            print("sources: 0 rows"); return
        for r in rows:
            last_error = r["last_error"] or "-"
            print(f"{r['source_id'][:40]}  {r['source_type']}  {int(bool(r['enabled']))}  {r['last_poll_at'] or '-'}  {r['last_success_at'] or '-'}  {last_error}")
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Inspect sentinel-grid database tables.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in [
        ("alerts", "Print alerts ordered by created_at DESC LIMIT 20."),
        ("outbox", "Print outbox rows ordered by id DESC LIMIT 20."),
        ("worker_lock", "Print worker_lock rows."),
        ("events", "Print event_index rows ordered by last_updated_at DESC LIMIT 20."),
        ("event_versions", "Print versions of events matching a prefix."),
        ("signals_by_client", "Print signals matching a client id."),
        ("event_by_signal", "Print event info for signals matching a client id."),
        ("zones", "Print watch_zones rows."),
        ("reset_test_data", "Reset test data tables (confirm on stdin)."),
        ("users", "Print user_id[:8], email, role, created_at."),
        ("sessions", "Print session_id[:12], user_id[:8], created_at, expires_at, last_seen_at."),
        ("audit", "Print last 30 audit_log rows ordered by id DESC."),
        ("sources", "Print all sources: source_id[:40], source_type, enabled, last_poll_at, last_success_at, last_error."),
    ]:
        p = sub.add_parser(name, help=help_text)
        if name in ("event_versions", "signals_by_client", "event_by_signal"):
            p.add_argument("arg", nargs="?", help="argument for this subcommand")
    args = parser.parse_args()
    cmd = args.command
    sqls = {
        "alerts": ("SELECT alert_id, event_id, version, zone_id, channel, created_at FROM alerts ORDER BY created_at DESC LIMIT 20", "alerts"),
        "outbox": ("SELECT id, alert_id, attempts, next_attempt_at, sent_at, last_error FROM outbox ORDER BY id DESC LIMIT 20", "outbox"),
        "worker_lock": ("SELECT id, pid, heartbeat_at FROM worker_lock", "worker_lock"),
        "events": ("SELECT event_id, current_version, category, severity, confidence, state, last_updated_at FROM event_index ORDER BY last_updated_at DESC LIMIT 20", "events"),
        "zones": ("SELECT zone_id, name, threshold, timezone, categories, created_at FROM watch_zones", "zones"),
    }
    if cmd in sqls:
        sql, label = sqls[cmd]
        conn = connect()
        try:
            dump(conn, sql, label=label)
        finally:
            conn.close()
    elif cmd == "event_versions":
        cmd_event_versions(args)
    elif cmd in ("signals_by_client", "event_by_signal"):
        arg = args.arg
        if arg is None:
            parser.print_usage(sys.stderr); sys.exit(2)
        conn = connect()
        try:
            if cmd == "signals_by_client":
                dump(conn, "SELECT signal_id, external_id, status, language, category, h3_r7, processed_at, processing_duration_ms FROM signals WHERE external_id = ?", (arg,), label="signals_by_client")
            else:
                rows = conn.execute("""SELECT e.event_id, e.version, e.category, e.severity, e.confidence
                   FROM signals s JOIN event_signals es ON s.signal_id = es.signal_id
                   JOIN events e ON e.event_id = es.event_id AND e.version = (SELECT MAX(version) FROM events WHERE event_id = e.event_id)
                   WHERE s.external_id = ?""", (arg,)).fetchall()
                if not rows:
                    print("event_by_signal: 0 rows")
                else:
                    for r in rows:
                        print(tuple(r))
        finally:
            conn.close()
    elif cmd == "reset_test_data":
        cmd_reset(args)
    elif cmd == "users":
        cmd_users(args)
    elif cmd == "sessions":
        cmd_sessions(args)
    elif cmd == "audit":
        cmd_audit(args)
    elif cmd == "sources":
        cmd_sources(args)
if __name__ == "__main__":
    main()
