import contextlib
import os
import sqlite3
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from db import connection
from ingest import report as report_mod

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT / "data" / "sentinel.db"


def db_path() -> Path:
    return Path(os.environ.get("SENTINEL_DB_PATH", str(DEFAULT_DB_PATH)))


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    p = db_path()
    if not p.exists():
        raise RuntimeError(f"Database not found at {p}. Run: python db/migrate.py")
    conn = connection.connect(str(p))
    try:
        try:
            conn.execute("SELECT 1 FROM signals LIMIT 1")
        except sqlite3.OperationalError:
            raise RuntimeError(f"Database schema missing at {p}. Run: python db/migrate.py")
    finally:
        conn.close()
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/health")
def health():
    p = db_path()
    conn = connection.connect(str(p))
    try:
        conn.execute("SELECT 1 FROM signals LIMIT 1")
        return {"status": "ok", "db": str(p)}
    except sqlite3.Error as exc:
        return JSONResponse(status_code=500, content={"status": "error", "detail": str(exc)})
    finally:
        conn.close()


@app.post("/v1/reports")
def post_report(payload: dict):
    conn = connection.connect(str(db_path()))
    try:
        inserted, signal_id = report_mod.ingest(conn, payload)
    except ValueError as exc:
        conn.close()
        return JSONResponse(status_code=400, content={"code": "invalid_payload", "message": str(exc)})
    except Exception as exc:
        conn.close()
        return JSONResponse(status_code=500, content={"code": "server_error", "message": str(exc)})
    finally:
        conn.close()
    if inserted:
        return JSONResponse(status_code=202, content={"status": "queued", "signal_id": signal_id})
    return JSONResponse(status_code=202, content={"status": "duplicate", "signal_id": signal_id})
