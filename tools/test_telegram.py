#!/usr/bin/env python3
"""One-command Telegram delivery test tool.

- Loads .env (no secrets printed)
- Checks TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID lengths (non-zero)
- Sends a test message: "SENTINEL GRID TEST // UTC <now> // Channel verification OK"
- Prints HTTP status + ok/false + description (no token echo)
- Exit 0 on success, 1 on failure.
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone


def _load_env(path: str = None) -> dict:
    env = {}
    if path is None:
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return env


def _send_telegram_sync(token: str, chat_id: str, text: str) -> tuple:
    """POST to Telegram sendMessage using stdlib. Returns (ok, err, status)."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            status = resp.getcode()
            body = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
                if parsed.get("ok"):
                    return (True, None, status)
                return (False, f"telegram_not_ok:{str(parsed.get('description', 'unknown'))[:80]}", status)
            except Exception:
                return (True, None, status)
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            body = e.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
                desc = parsed.get("description", body[:80])
            except Exception:
                desc = body[:80]
        except Exception:
            desc = ""
        return (False, f"http_{status}_{desc[:80]}", status)
    except Exception as e:
        return (False, f"network_error:{str(e)[:60]}", None)


def main() -> int:
    env = _load_env()
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = env.get("TELEGRAM_CHAT_ID", "").strip()

    if not token:
        print("FAIL: TELEGRAM_BOT_TOKEN not found in .env")
        return 1
    if not chat_id:
        print("FAIL: TELEGRAM_CHAT_ID not found in .env")
        return 1

    # Send test message
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    text = f"SENTINEL GRID TEST // UTC {now_iso} // Channel verification OK"
    ok, err, status = _send_telegram_sync(token, chat_id, text)

    if ok:
        print(f"OK: Message sent successfully to Telegram (status {status})")
        print(f"  Text preview: {text[:80]}...")
        return 0
    else:
        print(f"FAIL: Telegram delivery failed (status {status})")
        print(f"  Error: {err}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
