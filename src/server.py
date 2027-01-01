"""DinkIQ — FastAPI server: app wiring, auth, SPA pages and health.

The API routes live in api/ (uploads, sessions, trash, insights, exports);
housekeeping in api/maintenance.py. This module owns what is app-wide: the
auth middleware, startup recovery, error handling, and serving the frontend.
"""

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

import auth
import jobs
import logsetup
import pipeline
import webutil
from api import analysis, exports, insights, maintenance, practice, rallies, sessions, trash, uploads
from api.common import MIN_FREE_BYTES, dir_bytes, free_bytes
from jsonio import sanitize
from pipeline import SESSIONS
from tracking import MODEL_NAME as POSE_MODEL

ROOT = Path(__file__).resolve().parent.parent


STATIC = ROOT / "static"


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (KEY=VALUE per line, '#' comments) so secrets like
    DINKIQ_PASSWORD survive a server restart without depending on whatever
    shell/launcher started the process. Doesn't override an already-set
    real env var. No new dependency -- this is the only var that needs it."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        os.environ.setdefault(key.strip(), val.strip())


_load_dotenv(ROOT / ".env")
auth.configure()


class SafeJSONResponse(JSONResponse):
    """Starlette's default refuses NaN/Inf (-> a 500 for the whole endpoint) and
    other JSON writers emit bare `NaN`, which iOS Safari hard-fails on. Map them
    to null once, here, for every response."""

    def render(self, content) -> bytes:
        return json.dumps(sanitize(content), ensure_ascii=False, allow_nan=False,
                          indent=None, separators=(",", ":")).encode("utf-8")


log = logging.getLogger("dinkiq")


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # The job queue is in memory only: repair whatever a restart/crash stranded
    # before serving. Must never stop the server from coming up.
    try:
        recovered = jobs.recover_interrupted()
        if any(recovered.values()):
            log.warning("startup recovery: %s", recovered)
    except Exception:
        log.exception("startup recovery failed (continuing)")
    try:
        maintenance.maintenance_once()
    except Exception:
        log.exception("startup maintenance failed (continuing)")
    task = asyncio.create_task(maintenance.maintenance_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="DinkIQ", default_response_class=SafeJSONResponse, lifespan=_lifespan)

app.include_router(uploads.router)
app.include_router(sessions.router)
app.include_router(trash.router)
app.include_router(insights.router)
app.include_router(exports.router)
app.include_router(analysis.router)
app.include_router(practice.router)
app.include_router(rallies.router)
app.add_middleware(webutil.TextGZip)
app.mount("/static", webutil.VersionedStatic(directory=STATIC), name="static")


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    # FastAPI's built-in handler uses the plain JSONResponse, and the error body
    # echoes the offending `input` -- so a NaN in a request turned a clean 422
    # into a 500. Same body shape, routed through the NaN-safe response.
    return SafeJSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})


DEFAULT_HOST = "127.0.0.1"  # Caddy proxies to 127.0.0.1:8100; nothing else needs the port


HOST = os.environ.get("DINKIQ_HOST", "").strip() or DEFAULT_HOST


# ── Login (see auth.py for the rules) ──
def _login_page() -> HTMLResponse:
    """The login screen, dressed in the launch splash's own icons, launch images and styles so opening
    the app logged out looks like the same app. 401, because that is what it is (and what the watchdog
    checks for)."""
    dash = (STATIC / "dashboard.html").read_text()
    head = dash[dash.index('<link rel="manifest"'):dash.index("</style>") + len("</style>")]
    head = re.sub(r'<link rel="preload"[^>]*>\n', "", head)
    logo = re.search(r'<svg class="splogo".*?</svg>', dash, re.S).group(0)
    html = (STATIC / "login.html").read_text().replace("{{HEAD}}", head).replace("{{LOGO}}", logo)
    return HTMLResponse(html, status_code=401, headers={"Cache-Control": "no-store"})


@app.middleware("http")
async def _require_login(request, call_next):
    allowed, renew = auth.authorize(request)
    if not allowed:
        if auth.wants_page(request):
            return _login_page()
        return JSONResponse({"detail": "Please log in again"}, status_code=401, headers={"Cache-Control": "no-store"})
    response = await call_next(request)
    if renew and auth.wants_page(request):
        auth.set_session_cookie(request, response)
    return response


@app.post("/login", include_in_schema=False)
async def login(request: Request):
    wait = auth.retry_after()
    if wait:
        return JSONResponse({"detail": f"Too many wrong passwords. Try again in {wait // 60 + 1} min."},
                            status_code=429, headers={"Retry-After": str(wait)})
    is_json = "json" in request.headers.get("content-type", "")
    if not auth.check_password(await auth.password_from_body(request) or b""):
        return JSONResponse({"detail": "Wrong password"}, status_code=401) if is_json else _login_page()
    response = Response(status_code=204) if is_json else RedirectResponse("./", status_code=303)
    auth.set_session_cookie(request, response)
    return response


def _mount_prefix(request: Request) -> str:
    """Path prefix this app is mounted under, from the reverse proxy.

    Served directly (localhost, LAN) this is "" and every URL stays
    root-absolute as before. Behind the vantage Caddy hub the app lives at
    /app/dinkiq/ with the prefix stripped before it reaches us, so the
    server never sees it in request.url — without echoing the proxy's
    X-Forwarded-Prefix back to the page, the frontend's root-absolute
    fetch('/api/...') calls resolve against the hub origin instead of this
    app and every one of them 404s.
    """
    return (request.headers.get("x-forwarded-prefix") or "").rstrip("/")


def _spa(path: Path, request: Request) -> HTMLResponse:
    """Serve an SPA page with window.__BASE__ set to the mount prefix."""
    html = path.read_text().replace("{{V}}", webutil.asset_version(STATIC))
    prefix = _mount_prefix(request)
    if prefix:
        tag = f"<script>window.__BASE__={json.dumps(prefix)};</script>"
        html = html.replace("<head>", "<head>" + tag, 1)
    return HTMLResponse(html)


@app.get("/")
def index(request: Request):
    return _spa(STATIC / "dashboard.html", request)


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    # never cached: a stale worker cannot be fixed from the outside once a phone has it
    return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/offline")
def offline_page():
    return FileResponse(STATIC / "offline.html")


@app.get("/backyard")
def backyard(request: Request):
    # self-contained page, no API calls of its own — no prefix needed, and it
    # rebuilds <head> at runtime anyway (see its own mobile-fix comment)
    return FileResponse(STATIC / "backyard.html")


STARTED_AT = time.time()


def _weights_present() -> bool:
    return (pipeline.MODELS / POSE_MODEL).exists()


def _data_dir_writable() -> bool:
    try:
        SESSIONS.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=SESSIONS.parent):
            return True
    except OSError:
        return False


def _tool_check(name: str) -> dict:
    found = shutil.which(name)
    return {"ok": bool(found),
            "detail": found or f"{name} not found on PATH — analysis would fail (launchd's PATH excludes Homebrew)"}


@app.get("/api/health")
def health():
    """Is this server able to do its job? 200 only when every check passes, so a
    watchdog can alert on the status code alone. The old failure mode was a server
    that answered requests perfectly while every analysis died on a missing tool."""
    free = free_bytes()
    worker = jobs.worker_status()
    writable = _data_dir_writable()
    weights = _weights_present()
    checks = {
        "ffmpeg": _tool_check("ffmpeg"),
        "ffprobe": _tool_check("ffprobe"),
        "disk": {"ok": free >= MIN_FREE_BYTES, "detail": f"{free / (1 << 30):.1f} GB free"},
        "data_dir": {"ok": writable, "detail": "writable" if writable else "not writable"},
        "weights": {"ok": weights, "detail": f"{POSE_MODEL} {'present' if weights else 'MISSING'}"},
        "worker": {"ok": worker["alive"] is not False,
                   "detail": "not started yet" if not worker["started"] else
                   ("running" if worker["alive"] else "DEAD — restart the service")},
    }
    ok = all(c["ok"] for c in checks.values())
    sessions_bytes = sum(dir_bytes(d) for d in SESSIONS.iterdir()
                         if d.is_dir() and not d.name.startswith(".")) if SESSIONS.exists() else 0
    return SafeJSONResponse(status_code=200 if ok else 503, content={
        "ok": ok, "checks": checks, "uptime_s": round(time.time() - STARTED_AT),
        "sessions_bytes": sessions_bytes,
        "queue": {"queued": worker["queued"], "running": worker["running"]}})


if __name__ == "__main__":
    if auth.PASSWORD and not os.environ.get("DINKIQ_SESSION_SECRET", "").strip():
        print("warning: DINKIQ_PASSWORD is set but DINKIQ_SESSION_SECRET is not -- "
              "every restart will log all devices out")
    logsetup.configure_logging()
    uvicorn.run(app, host=HOST, port=8100,
                log_config=logsetup.uvicorn_log_config() or uvicorn.config.LOGGING_CONFIG)
