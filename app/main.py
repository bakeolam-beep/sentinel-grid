import asyncio
import contextlib
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
load_dotenv()

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
import psutil

from db import connection
from ingest import report as report_mod
from ingest import rss
from ingest import weather as weather_mod
from pipeline import auth
from pipeline import zones
from pipeline import sse_bus
from pipeline import outbox
from pipeline import events
from pipeline import alerts_api
from pipeline import sources
from pipeline import anomalies
from pipeline.worker import loop, startup_recovery, acquire_worker_lock, release_worker_lock
from pipeline.process import process_signal
from app.error_handlers import request_validation_exception_handler, sentinel_http_exception_handler, SentinelHTTPException


def _clear_stale_worker_lock(conn) -> None:
    """Remove a stale lock left by a dead process. No-op if lock is held by a live process."""
    row = conn.execute("SELECT pid FROM worker_lock WHERE id=1").fetchone()
    if row is None:
        return
    if not psutil.pid_exists(row["pid"]):
        conn.execute("DELETE FROM worker_lock WHERE id=1")

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT / "data" / "sentinel.db"


def db_path() -> Path:
    return Path(os.environ.get("SENTINEL_DB_PATH", str(DEFAULT_DB_PATH)))


def _require_csrf(request: Request):
    if request.headers.get("X-Requested-With") != "XMLHttpRequest":
        raise SentinelHTTPException(status_code=403, code="csrf_missing",
            message="X-Requested-With header required")


def _get_current_user(request: Request) -> dict:
    sid = request.cookies.get("session")
    if not sid:
        raise SentinelHTTPException(status_code=401, code="not_authenticated",
            message="missing session cookie")
    conn = connection.connect(str(db_path()))
    try:
        user = auth.get_user_from_session(conn, sid)
    finally:
        conn.close()
    if user is None:
        raise SentinelHTTPException(status_code=401, code="invalid_session",
            message="session not found or expired")
    return user


def _require_role(*roles: str):
    def dep(user: dict = Depends(_get_current_user)) -> dict:
        if user["role"] not in roles:
            raise SentinelHTTPException(status_code=403, code="forbidden",
                message=f"requires role: {'|'.join(roles)}")
        return user
    return dep


class LoginPayload(BaseModel):
    email: str
    password: str


class ReportPayload(BaseModel):
    client_id: str
    text: str
    language: Optional[str] = None
    lat: Optional[float] = Field(default=None, allow_inf_nan=False)
    lon: Optional[float] = Field(default=None, allow_inf_nan=False)


class ZonePayload(BaseModel):
    name: str
    polygon_geojson: dict
    categories: Optional[list[str]] = None
    threshold: Optional[float] = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    timezone: Optional[str] = None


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
    if os.environ.get("SENTINEL_WORKER_ENABLED", "1") == "1":
        worker_conn = connection.connect(str(db_path()))
        _clear_stale_worker_lock(worker_conn)
        if not acquire_worker_lock(worker_conn):
            raise RuntimeError("Another worker is running (check worker_lock table). "
                               "Stop the other instance, then restart.")
        recovered = startup_recovery(worker_conn)
        print(f"worker: recovered {recovered} claimed signals to pending")
        if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"):
            print("telegram: configured, deliveries enabled")
        else:
            print("telegram: not configured, telegram channel will be stubbed")
        stop = asyncio.Event()
        worker_task = asyncio.create_task(loop(worker_conn, process_signal, stop))
        outbox_stop = asyncio.Event()
        outbox_conn = connection.connect(str(db_path()))
        outbox_task = asyncio.create_task(outbox.loop(outbox_conn, outbox_stop))
        rss_stop = asyncio.Event()
        rss_conn = connection.connect(str(db_path()))
        rss_task = asyncio.create_task(rss.loop(rss_conn, rss_stop))
        weather_stop = asyncio.Event()
        weather_conn = connection.connect(str(db_path()))
        weather_task = asyncio.create_task(weather_mod.loop(weather_conn, weather_stop))
    else:
        worker_conn = None
        worker_task = None
        outbox_conn = None
        outbox_task = None
        stop = None
        outbox_stop = None
        rss_conn = None
        rss_task = None
        weather_conn = None
        weather_task = None
        weather_stop = None
    yield
    if rss_task is not None:
        rss_stop.set()
        try:
            await asyncio.wait_for(rss_task, timeout=5.0)
        except asyncio.TimeoutError:
            rss_task.cancel()
        rss_conn.close()
    if outbox_task is not None:
        outbox_stop.set()
        try:
            await asyncio.wait_for(outbox_task, timeout=5.0)
        except asyncio.TimeoutError:
            outbox_task.cancel()
    if stop is not None:
        stop.set()
    if worker_task is not None:
        try:
            await asyncio.wait_for(worker_task, timeout=5.0)
        except asyncio.TimeoutError:
            worker_task.cancel()
    if weather_task is not None:
        weather_stop.set()
        try:
            await asyncio.wait_for(weather_task, timeout=5.0)
        except asyncio.TimeoutError:
            weather_task.cancel()
        weather_conn.close()
    if worker_conn is not None:
        try:
            release_worker_lock(worker_conn)
        except Exception:
            pass
        worker_conn.close()
    if outbox_conn is not None:
        outbox_conn.close()


app = FastAPI(lifespan=lifespan)

app.add_exception_handler(
    RequestValidationError,
    request_validation_exception_handler,
)


app.add_exception_handler(
    SentinelHTTPException,
    sentinel_http_exception_handler,
)


@app.get("/health")
def health():
    p = db_path()
    conn = connection.connect(str(p))
    try:
        conn.execute("SELECT 1 FROM signals LIMIT 1")
        rows = conn.execute(
            "SELECT source_type, COUNT(*) AS cnt, "
            "MAX(last_success_at) AS latest_success, "
            "MAX(last_poll_at) AS latest_poll "
            "FROM sources WHERE enabled=1 GROUP BY source_type"
        ).fetchall()
        sources_summary = {}
        for r in rows:
            sources_summary[r["source_type"]] = {
                "enabled_count": r["cnt"],
                "latest_success": r["latest_success"],
                "latest_poll": r["latest_poll"],
            }
        return {"status": "ok", "db": str(p), "sources": sources_summary}
    except sqlite3.Error as exc:
        return JSONResponse(status_code=500, content={"status": "error", "detail": str(exc)})
    finally:
        conn.close()


@app.post("/v1/auth/login")
def post_login(payload: LoginPayload, request: Request, _csrf=Depends(_require_csrf)):
    email = payload.email.strip().lower()
    conn = connection.connect(str(db_path()))
    try:
        user = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        ok = user is not None and auth.verify_password(payload.password, user["password_hash"])
        if not ok:
            auth.log_audit(conn, "anonymous", "auth.login_failed", email)
            return JSONResponse(status_code=401,
                content={"code": "invalid_credentials",
                         "message": "invalid email or password"})
        sid = auth.create_session(conn, user["user_id"])
        auth.log_audit(conn, user["user_id"], "auth.login", user["user_id"])
    finally:
        conn.close()
    resp = JSONResponse(status_code=200, content={
        "user_id": user["user_id"], "email": user["email"], "role": user["role"]})
    resp.set_cookie(key="session", value=sid, httponly=True, samesite="strict",
                    max_age=auth.SESSION_TTL_HOURS * 3600, path="/")
    return resp


@app.post("/v1/auth/logout")
def post_logout(request: Request, user=Depends(_get_current_user),
                _csrf=Depends(_require_csrf)):
    sid = request.cookies.get("session")
    conn = connection.connect(str(db_path()))
    try:
        if sid: auth.delete_session(conn, sid)
        auth.log_audit(conn, user["user_id"], "auth.logout", user["user_id"])
    finally:
        conn.close()
    resp = JSONResponse(status_code=200, content={"status": "logged_out"})
    resp.delete_cookie("session")
    return resp


@app.get("/v1/auth/me")
def get_me(user=Depends(_get_current_user)):
    return JSONResponse(status_code=200, content=user)


@app.post("/v1/reports")
def post_report(payload: ReportPayload):
    if (payload.lat is not None) != (payload.lon is not None):
        return JSONResponse(status_code=400, content={"code": "invalid_payload",
                          "message": "lat and lon must both be provided or both be null"})
    try:
        conn = connection.connect(str(db_path()))
        try:
            inserted, signal_id = report_mod.ingest(conn, payload.model_dump(), language=payload.language)
        finally:
            conn.close()
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"code": "invalid_payload", "message": str(exc)})
    except Exception as exc:
        return JSONResponse(status_code=500, content={"code": "server_error", "message": str(exc)})
    if inserted:
        return JSONResponse(status_code=202, content={"status": "queued", "signal_id": signal_id})
    return JSONResponse(status_code=202, content={"status": "duplicate", "signal_id": signal_id})


@app.post("/v1/zones")
def post_zone(payload: ZonePayload, user=Depends(_require_role("admin")),
              _csrf=Depends(_require_csrf)):
    conn = connection.connect(str(db_path()))
    try:
        try:
            result = zones.create_zone(
                conn,
                name=payload.name,
                polygon=payload.polygon_geojson,
                categories=payload.categories or [],
                threshold=payload.threshold if payload.threshold is not None else 0.65,
                timezone=payload.timezone or "UTC",
            )
        except zones.ZoneTooLargeError as exc:
            return JSONResponse(status_code=400,
                content={"code": "zone_too_large", "message": str(exc)})
        except zones.ZoneInvalidError as exc:
            return JSONResponse(status_code=400,
                content={"code": "zone_invalid", "message": str(exc)})
        auth.log_audit(conn, user["user_id"], "zone.create", result["zone_id"])
    finally:
        conn.close()
    return JSONResponse(status_code=201, content=result)


@app.get("/v1/zones")
def get_zones(lat: Optional[float] = None, lon: Optional[float] = None,
              user=Depends(_require_role("admin"))):
    if (lat is None) != (lon is None):
        return JSONResponse(status_code=400,
            content={"code": "invalid_query",
                     "message": "lat and lon must both be provided or both be null"})
    conn = connection.connect(str(db_path()))
    try:
        if lat is not None:
            result = zones.zones_containing_point(conn, lat, lon)
        else:
            result = zones.list_zones(conn)
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={"zones": result})


@app.get("/v1/zones/{zone_id}")
def get_zone_detail(zone_id: str, user=Depends(_require_role("admin"))):
    conn = connection.connect(str(db_path()))
    try:
        result = zones.get_zone(conn, zone_id)
    finally:
        conn.close()
    if result is None:
        return JSONResponse(status_code=404,
            content={"code": "zone_not_found", "message": "zone not found"})
    return JSONResponse(status_code=200, content=result)


class ReviewPayload(BaseModel):
    action: str
    note: Optional[str] = None


@app.post("/v1/events/{event_id}/review")
def post_event_review(event_id: str, payload: ReviewPayload,
                      user=Depends(_require_role("analyst", "admin")),
                      _csrf=Depends(_require_csrf)):
    if payload.action not in ("confirm", "reject", "resolve"):
        return JSONResponse(status_code=400,
            content={"code": "invalid_action",
                     "message": "action must be confirm, reject, or resolve"})
    conn = connection.connect(str(db_path()))
    try:
        try:
            result = events.review_event(conn, event_id, user["user_id"],
                                          payload.action, payload.note)
        except events.EventNotFoundError:
            return JSONResponse(status_code=404,
                content={"code": "event_not_found",
                         "message": "event not found"})
        except events.EventNotReviewableError as exc:
            return JSONResponse(status_code=400,
                content={"code": "event_not_reviewable", "message": str(exc)})
    finally:
        conn.close()
    return JSONResponse(status_code=200, content=result)


@app.get("/v1/events")
def get_events(state: str = "active",
               category: Optional[str] = None,
               zone_id: Optional[str] = None,
               limit: int = 50,
               since: Optional[str] = None,
               until: Optional[str] = None,
               user=Depends(_require_role("viewer", "analyst", "admin"))):
    if state not in ("active", "rejected", "resolved", "merged", "all"):
        return JSONResponse(status_code=400,
            content={"code": "invalid_state",
                     "message": "state must be active|rejected|resolved|merged|all"})
    if limit < 1 or limit > 1000:
        return JSONResponse(status_code=400,
            content={"code": "invalid_limit",
                     "message": "limit must be 1..1000"})
    conn = connection.connect(str(db_path()))
    try:
        result = events.list_events(conn, state=state, category=category,
                                     zone_id=zone_id, limit=limit,
                                     since=since, until=until)
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={"events": result})


@app.get("/v1/events/{event_id}")
def get_event(event_id: str,
              user=Depends(_require_role("viewer", "analyst", "admin"))):
    conn = connection.connect(str(db_path()))
    try:
        result = events.get_event_detail(conn, event_id)
    finally:
        conn.close()
    if result is None:
        return JSONResponse(status_code=404,
            content={"code": "event_not_found", "message": "event not found"})
    return JSONResponse(status_code=200, content=result)


class CreateSourcePayload(BaseModel):
    source_type: str
    config: dict


class PatchSourcePayload(BaseModel):
    enabled: Optional[bool] = None


@app.post("/v1/sources")
def post_source(payload: CreateSourcePayload,
                user=Depends(_require_role("admin")),
                _csrf=Depends(_require_csrf)):
    if payload.source_type not in ("rss", "weather"):
        return JSONResponse(status_code=400,
            content={"code": "invalid_source_type",
                     "message": "source_type must be rss|weather"})
    conn = connection.connect(str(db_path()))
    try:
        try:
            result = sources.create_source(
                conn, source_type=payload.source_type, config=payload.config)
        except ValueError as e:
            return JSONResponse(status_code=400,
                content={"code": "invalid_config", "message": str(e)})
    finally:
        conn.close()
    return JSONResponse(status_code=201, content=result)


@app.get("/v1/sources")
def get_sources(user=Depends(_require_role("viewer", "analyst", "admin"))):
    conn = connection.connect(str(db_path()))
    try:
        result = sources.list_sources(conn)
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={"sources": result})


@app.delete("/v1/sources/{source_id:path}")
def delete_source_route(source_id: str,
                        user=Depends(_require_role("admin")),
                        _csrf=Depends(_require_csrf)):
    conn = connection.connect(str(db_path()))
    try:
        deleted = sources.delete_source(conn, source_id)
    finally:
        conn.close()
    if not deleted:
        return JSONResponse(status_code=404,
            content={"code": "source_not_found", "message": "source not found"})
    return JSONResponse(status_code=200, content={"deleted": source_id})


@app.patch("/v1/sources/{source_id:path}")
def patch_source_route(source_id: str, payload: PatchSourcePayload,
                       user=Depends(_require_role("admin")),
                       _csrf=Depends(_require_csrf)):
    if payload.enabled is None:
        return JSONResponse(status_code=400,
            content={"code": "invalid_patch",
                     "message": "must provide enabled field"})
    conn = connection.connect(str(db_path()))
    try:
        updated = sources.set_enabled(conn, source_id, payload.enabled)
    finally:
        conn.close()
    if not updated:
        return JSONResponse(status_code=404,
            content={"code": "source_not_found", "message": "source not found"})
    return JSONResponse(status_code=200, content={"source_id": source_id,
                                                  "enabled": payload.enabled})


@app.get("/v1/stream")
async def stream_alerts(request: Request,
                       user=Depends(_require_role("viewer", "analyst", "admin"))):
    import json as _json

    async def event_generator():
        q = await sse_bus.subscribe()
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=30.0)
                    yield f"data: {_json.dumps(msg)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            await sse_bus.unsubscribe(q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

@app.get("/v1/alerts")
def get_alerts(limit: int = 100,
              user=Depends(_require_role("viewer", "analyst", "admin"))):
    if limit < 1 or limit > 1000:
        return JSONResponse(status_code=400,
            content={"code": "invalid_limit", "message": "limit must be 1..1000"})
    conn = connection.connect(str(db_path()))
    try:
        rows = alerts_api.list_alerts(conn, limit=limit)
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={"alerts": rows})


@app.get("/v1/overview")
def get_overview(user=Depends(_require_role("viewer", "analyst", "admin"))):
    conn = connection.connect(str(db_path()))
    try:
        counts = alerts_api.overview_counts(conn)
    finally:
        conn.close()
    return JSONResponse(status_code=200, content=counts)


@app.get("/v1/anomalies")
def get_anomalies(user=Depends(_require_role("viewer", "analyst", "admin"))):
    conn = connection.connect(str(db_path()))
    try:
        result = anomalies.detect_anomalies(conn)
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={"anomalies": result})


@app.post("/v1/telegram/test")
async def post_telegram_test(user=Depends(_require_role("admin")),
                             _csrf=Depends(_require_csrf)):
    """Send a test message to the configured Telegram chat. Admin-only."""
    import json as _json
    import urllib.request as _urlreq
    import urllib.error as _urlerr
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return JSONResponse(status_code=400,
            content={"ok": False, "status": 400,
                     "description": "telegram_not_configured"})
    text = ("SENTINEL GRID TEST // UTC "
            + datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            + " // Channel verification OK")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text,
               "parse_mode": "HTML", "disable_web_page_preview": True}
    data = _json.dumps(payload).encode("utf-8")
    req = _urlreq.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _urlreq.urlopen(req, timeout=10.0) as resp:
            status = resp.getcode()
            body = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = _json.loads(body)
                if parsed.get("ok"):
                    return JSONResponse(status_code=200,
                        content={"ok": True, "status": 200,
                                 "description": None})
                return JSONResponse(status_code=status,
                    content={"ok": False, "status": status,
                             "description": str(parsed.get("description", ""))[:200]})
            except Exception:
                return JSONResponse(status_code=status,
                    content={"ok": True, "status": status, "description": None})
    except _urlerr.HTTPError as e:
        status = e.code
        desc = ""
        try:
            body = e.read().decode("utf-8", errors="replace")
            try:
                parsed = _json.loads(body)
                desc = str(parsed.get("description", body[:80]))[:200]
            except Exception:
                desc = body[:80]
        except Exception:
            pass
        return JSONResponse(status_code=status,
            content={"ok": False, "status": status, "description": desc})
    except Exception as exc:
        return JSONResponse(status_code=502,
            content={"ok": False, "status": 502,
                     "description": f"network_error:{str(exc)[:120]}"})


# Mount static web dashboard
from fastapi.staticfiles import StaticFiles
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")