#!/usr/bin/env python3
import sys
import os
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4

import argon2

ROOT = Path(__file__).resolve().parent.parent

# DB path resolution: 1) SENTINEL_DB_PATH env var (if set and non-empty),
# 2) else default: <project>/data/sentinel.db
DB_PATH = Path(os.environ.get("SENTINEL_DB_PATH",
              str(ROOT / "data" / "sentinel.db")))

HASHER = argon2.PasswordHasher()


def _hash(password: str) -> str:
    return HASHER.hash(password)


def _verify(password: str, hash: str) -> bool:
    try:
        HASHER.verify(hash, password)
        return True
    except argon2.exceptions.VerifyMismatchError:
        return False


def main():
    if len(sys.argv) != 3:
        print(r"Usage: py -3.15 db\seed_admin.py <email> <password>", file=sys.stderr)
        sys.exit(1)

    email = sys.argv[1].strip().lower()
    password = sys.argv[2]

    if not DB_PATH.exists():
        print(f"Error: DB not found at {DB_PATH}. Run: python db/migrate.py", file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(str(DB_PATH), isolation_level=None)
    try:
        user = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if user is not None:
            print(f"user already exists: {email}")
            sys.exit(0)
        conn.execute(
            "INSERT INTO users (user_id, email, password_hash, role, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (str(uuid4()), email, _hash(password), "admin",
             datetime.now(timezone.utc).isoformat(timespec="seconds")),
        )
        conn.commit()
        print(f"created admin user: {email}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
