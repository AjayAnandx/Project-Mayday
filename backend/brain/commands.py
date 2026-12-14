"""Things Mayday asks the desktop to do, and the "focus mode" mute.

The backend may run as a Windows service (session 0) and cannot open windows on the user's desktop. So it queues a
command and the desktop sensor agent, which runs in the user's session, polls for it (`GET /api/brain/sensor/commands`,
token-protected) and carries it out. The agent re-checks every command; it never trusts the queue.

    enqueue_open(target)  -> opens a web page (http/https) or a document the file policy allows, by extension
    drain()               -> commands waiting for the agent (each handed out once; stale ones are dropped)
    muted_until() / set_mute(minutes) / clear_mute()   -> toasts wait (urgent ones still show) until the time passes

shortcut: the queue lives in memory, so a backend restart drops queued commands; fine for "open this now" requests.
"""
from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

TTL_S = 600
MAX_QUEUE = 20
# Documents only: never an executable or a script. (The sensor agent keeps its own copy of this list.)
OPEN_EXT = {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".csv", ".txt", ".md",
            ".png", ".jpg", ".jpeg", ".gif"}
_q: list[dict] = []
_lock = threading.Lock()
_MUTE_KEY = "focus_mute_until"


def validate_open(target: str) -> str:
    """The normalised target, or ValueError saying why it is refused."""
    t = (target or "").strip()
    if not t:
        raise ValueError("nothing to open")
    u = urlparse(t)
    if u.scheme in ("http", "https"):
        if not u.netloc:
            raise ValueError("not a web address")
        return t
    if u.scheme and len(u.scheme) > 1:        # file://, javascript:, ms-settings: ... (a drive letter is 1 char)
        raise ValueError("only web pages and documents can be opened")
    p = Path(t).expanduser()
    from backend.core import file_policy
    d = file_policy.check(str(p), "read")
    if not d.ok:
        raise ValueError(d.reason or "that path is not allowed")
    if p.suffix.lower() not in OPEN_EXT:
        raise ValueError(f"'{p.suffix or 'that'}' files are not opened automatically")
    if not p.is_file():
        raise ValueError("file not found")
    return str(p.resolve())


def enqueue_open(target: str) -> dict:
    target = validate_open(target)
    cmd = {"id": uuid.uuid4().hex[:8], "kind": "open", "target": target, "ts": time.time()}
    with _lock:
        _q.append(cmd)
        del _q[:-MAX_QUEUE]
    return cmd


def drain() -> list[dict]:
    now = time.time()
    with _lock:
        out = [c for c in _q if now - c["ts"] <= TTL_S]
        _q.clear()
    return [{k: c[k] for k in ("id", "kind", "target")} for c in out]


# ── focus mode ───────────────────────────────────────────────────────────────

def _store():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()._store


def muted_until() -> datetime | None:
    raw = _store().get_meta(_MUTE_KEY)
    try:
        t = datetime.fromisoformat(raw) if raw else None
    except ValueError:
        return None
    return t if t and t > datetime.now(timezone.utc) else None


def set_mute(minutes: int, now: datetime | None = None) -> dict:
    """Mute toasts for `minutes` (5..240). Returns {"until", "previous"} so the action can be undone."""
    previous = _store().get_meta(_MUTE_KEY) or ""
    until = (now or datetime.now(timezone.utc)) + timedelta(minutes=max(5, min(int(minutes), 240)))
    _store()._set_meta(_MUTE_KEY, until.isoformat())
    return {"until": until.isoformat(), "previous": previous}


def clear_mute(previous: str = "") -> None:
    _store()._set_meta(_MUTE_KEY, previous)
