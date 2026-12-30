import logging
import os
import asyncio
import ipaddress
import re
import sys

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from backend.api import todos, events, conversations, chat, memory, screenshots, search, notifications, location, projects, dashboard, documents, data_import, music, gmail
from backend.api import awareness
from backend.api import brain as brain_api
from backend.api import planner as planner_api
from backend.api.research import router as research_router
from backend.voice import router as voice_router
from backend.voice.router import realtime_router
from backend.core.config import load_config as _load_config

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


_instance_lock_fd = None


def acquire_instance_lock(path):
    """Exclusive OS lock held for process life; returns the fd, or None if another process holds it."""
    global _instance_lock_fd
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    _instance_lock_fd = fd
    return fd


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Two backends on one data folder clobber each other's stores and double-run scheduler/Telegram.
    # Skipped under pytest: tests import the app while the real service may hold the lock.
    if "pytest" not in sys.modules and os.environ.get("MAYDAY_ALLOW_SECOND_INSTANCE") != "1":
        from backend.db.database import DB_DIR
        if acquire_instance_lock(DB_DIR / "mayday.instance.lock") is None:
            raise SystemExit(f"Another Mayday backend already holds {DB_DIR / 'mayday.instance.lock'}; "
                             "stop it or set MAYDAY_ALLOW_SECOND_INSTANCE=1")

    from backend.core.data_store import get_store
    get_store()
    logger.info("Data store initialized")
    try:  # a build that was running when Mayday stopped has no thread any more
        from backend.core.claude_supervisor import reset_after_restart
        from backend.core.project_runner import PROJECTS_DIR as _pdir
        if (n := reset_after_restart(_pdir)):
            logger.info("Paused %d Claude Code build(s) interrupted by restart", n)
    except Exception as _e:
        logger.warning("Claude Code build reset failed: %s", _e)
    try:  # self-model: capability snapshot (first one is the baseline), off the startup path
        import threading
        from backend.brain.selfmodel.capabilities import snapshot as _self_snapshot
        threading.Thread(target=_self_snapshot, daemon=True, name="self-snapshot").start()
    except Exception as _e:
        logger.debug("self snapshot: %s", _e)
    # Person <-> conversation links: new people get linked to their past chats in the
    # background; people that existed before get a one-time link-up (meta flag).
    try:
        from backend.memory import person_links
        person_links.register()
        person_links.backfill_once_async()
    except Exception as _e:
        logger.warning("person_links setup failed: %s", _e)
    # Music stack version probe (log-only, never blocks startup)
    try:
        import subprocess as _sp
        _v = await asyncio.to_thread(
            _sp.run,
            ["python", "-m", "yt_dlp", "--version"],
            capture_output=True, text=True, timeout=5,
            creationflags=_sp.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if _v.returncode == 0 and _v.stdout.strip():
            logger.info("yt-dlp %s", _v.stdout.strip())
        else:
            logger.info("yt-dlp version check: %s", (_v.stderr or _v.stdout or "unknown").strip()[:200])
    except FileNotFoundError:
        logger.info("yt-dlp not installed (pip install yt-dlp)")
    except Exception as _e:
        logger.warning("yt-dlp version probe failed: %s", _e)
    try:
        import ytmusicapi as _ytm
        logger.info("ytmusicapi %s", getattr(_ytm, "__version__", "unknown"))
    except ImportError:
        logger.info("ytmusicapi not installed (pip install ytmusicapi)")
    except Exception as _e:
        logger.warning("ytmusicapi version probe failed: %s", _e)

    from backend.core.scheduler import get_scheduler
    scheduler = get_scheduler()
    task = asyncio.create_task(scheduler.run())
    logger.info("Scheduler started")

    # Telegram poller — runs inside backend process (covered by NSSM auto-restart)
    telegram_task = None
    try:
        _tg_cfg = _load_config().get("telegram", {}) or {}
        if _tg_cfg.get("enabled") and (_tg_cfg.get("token") or "").strip():
            from backend.telegram.bot import start_telegram_poller
            telegram_task = asyncio.create_task(start_telegram_poller())
            logger.info("Telegram poller started")
        else:
            logger.info("Telegram poller disabled (telegram.enabled=false or token empty)")
    except Exception as _e:
        logger.warning("Telegram poller failed to start: %s", _e)

    try:
        yield
    finally:
        if telegram_task:
            telegram_task.cancel()
            try:
                await telegram_task
            except asyncio.CancelledError:  # NOSONAR: awaiting our own just-cancelled task
                pass
            except Exception as _e:
                logger.warning("Telegram poller stop error: %s", _e)
            logger.info("Telegram poller stopped")
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:  # NOSONAR: awaiting our own just-cancelled task
            pass
        logger.info("Scheduler stopped")
        from backend.core.project_runner import ProjectRunner
        orphan_count = ProjectRunner.cleanup_orphans()
        if orphan_count:
            logger.info("Cleaned up %d orphaned process(es)", orphan_count)


app = FastAPI(title="Mayday Backend", version="1.0.0", lifespan=lifespan)

ALLOWED_ORIGINS = ["http://localhost:5173", "http://localhost:5174", "http://localhost:8771",
                   "http://localhost:8772", "file://"]
# Only this user's own tailnet (server.tailnet in config.yaml), never any *.ts.net name.
_TAILNET = re.escape(str((_load_config().get("server") or {}).get("tailnet") or "").strip(".")) or "no-tailnet.invalid"
# 100.x limited to Tailscale CGNAT 100.64.0.0/10 (not the whole public 100.0.0.0/8).
ALLOWED_ORIGIN_RE = rf"http://(100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+:\d+|[a-z0-9-]+\.{_TAILNET}(?::\d+)?)"
# The service listens on 0.0.0.0 for Tailscale; only this PC and the tailnet may call it.
_TRUSTED_NETS = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128", "100.64.0.0/10", "fd7a:115c:a1e0::/48")]  # NOSONAR: Tailscale CGNAT ranges


def client_allowed(host: str | None) -> bool:
    """Refuse other machines on the LAN/Wi-Fi: there is no login, so network position is the gate."""
    if host in (None, "testclient"):  # in-process callers / FastAPI TestClient
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip in n for n in _TRUSTED_NETS)


def origin_allowed(origin: str | None) -> bool:
    """No Origin = not a browser page (curl, Electron main, Telegram worker): allowed.
    A browser always sends Origin on WebSocket upgrades and on POST/PUT/DELETE, so this
    blocks other websites (CSRF, DNS rebinding) from driving the local API."""
    return not origin or origin in ALLOWED_ORIGINS or bool(re.fullmatch(ALLOWED_ORIGIN_RE, origin))


def host_allowed(host: str | None) -> bool:
    """DNS rebinding: a foreign name resolving to us must not reach the API, even without Origin."""
    if not host:
        return True  # HTTP/1.0 / in-process callers send no Host
    h = host.strip().lower()
    h = h[1:h.index("]")] if h.startswith("[") and "]" in h else h.rsplit(":", 1)[0] if h.count(":") == 1 else h
    if h in ("localhost", "127.0.0.1", "::1", "testserver"):
        return True
    if "." not in h and ":" not in h:  # bare MagicDNS short name
        return True
    if _TAILNET != "no-tailnet.invalid" and h.endswith("." + _TAILNET.replace("\\", "")):
        return True
    try:
        return ipaddress.ip_address(h) in ipaddress.ip_network("100.64.0.0/10")
    except ValueError:
        return False


_SANDBOXED_PREFIXES = ("/projects/", "/research/", "/uploads/")


class OriginGuard:
    """CORS only hides responses and never covers WebSockets; this refuses the request itself."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            origin = dict(scope.get("headers") or []).get(b"origin")
            client = (scope.get("client") or (None,))[0]
            host = dict(scope.get("headers") or []).get(b"host")
            if (not client_allowed(client) or not host_allowed(host.decode("latin-1") if host else None)
                    or not origin_allowed(origin.decode("latin-1") if origin else None)):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await send({"type": "http.response.start", "status": 403,
                                "headers": [(b"content-type", b"text/plain")]})
                    await send({"type": "http.response.body", "body": b"Forbidden origin"})
                return
            if scope["type"] == "http" and scope.get("path", "").startswith(_SANDBOXED_PREFIXES):
                # user/LLM-generated HTML is served same-origin; sandbox it away from the API
                async def send_sandboxed(msg, _send=send):
                    if msg["type"] == "http.response.start":
                        msg["headers"] = [*msg.get("headers", []), (b"content-security-policy", b"sandbox allow-scripts")]
                    await _send(msg)
                await self.app(scope, receive, send_sandboxed)
                return
        await self.app(scope, receive, send)


app.add_middleware(  # NOSONAR: OriginGuard is deliberately outermost so forbidden origins never reach CORS
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=ALLOWED_ORIGIN_RE,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(OriginGuard)  # added last = runs first

app.include_router(planner_api.router)
app.include_router(todos.router)
app.include_router(events.router)
app.include_router(conversations.router)
app.include_router(chat.router)
app.include_router(memory.router)
app.include_router(screenshots.router)
app.include_router(search.router)
app.include_router(notifications.router)
app.include_router(location.router)
app.include_router(projects.router)
app.include_router(dashboard.router)
app.include_router(documents.router)
app.include_router(data_import.router)
app.include_router(research_router)
app.include_router(voice_router)
app.include_router(realtime_router)
app.include_router(awareness.router)
app.include_router(brain_api.router)
app.include_router(music.router)
app.include_router(gmail.router)

SCREENSHOTS_DIR = os.path.join(os.path.dirname(__file__), "..", "screenshots")
os.makedirs(SCREENSHOTS_DIR, exist_ok=True)
app.mount("/screenshots", StaticFiles(directory=SCREENSHOTS_DIR), name="screenshots")

PDFS_DIR = os.path.join(os.path.dirname(__file__), "..", "pdfs")
os.makedirs(PDFS_DIR, exist_ok=True)
app.mount("/pdfs", StaticFiles(directory=PDFS_DIR), name="pdfs")

RESEARCH_OUTPUTS_DIR = _load_config().get("data", {}).get("research_outputs_dir", "")
if RESEARCH_OUTPUTS_DIR and os.path.isdir(RESEARCH_OUTPUTS_DIR):
    app.mount("/research", StaticFiles(directory=RESEARCH_OUTPUTS_DIR), name="research")

PROJECTS_DIR = _load_config().get("data", {}).get("projects_dir", "")
if PROJECTS_DIR and os.path.isdir(PROJECTS_DIR):
    app.mount("/projects", StaticFiles(directory=PROJECTS_DIR), name="projects")

UPLOADS_DIR = _load_config().get("data", {}).get("uploads_dir", "uploads")
if not os.path.isabs(UPLOADS_DIR):
    UPLOADS_DIR = os.path.join(os.path.dirname(__file__), "..", UPLOADS_DIR)
if os.path.isdir(UPLOADS_DIR):
    app.mount("/uploads", StaticFiles(directory=UPLOADS_DIR), name="uploads")


@app.get("/api/health")
def health():
    return {"status": "ok"}


FRONTEND_DIST = os.path.join(os.path.dirname(__file__), "..", "frontend", "dist")
if os.path.isdir(FRONTEND_DIST):
    assets_dir = os.path.join(FRONTEND_DIST, "assets")
    if os.path.isdir(assets_dir):
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/{full_path:path}")
    async def serve_frontend(full_path: str):
        if full_path.startswith("api/") or full_path.startswith("ws"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        index_path = os.path.join(FRONTEND_DIST, "index.html")
        if os.path.isfile(index_path):
            return FileResponse(index_path)
        return JSONResponse({"detail": "Frontend not built — run `npm run build` in frontend/"}, status_code=500)
