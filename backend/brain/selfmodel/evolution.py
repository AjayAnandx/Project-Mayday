"""How Mayday's own code changed: git commits and status-log milestones become self events.
Read-only on the repo: fixed-argument git calls, no shell, 20 s timeout."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from backend.brain.selfmodel import _cfg, _store
from backend.brain.selfmodel import events as ev

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parents[3]
AREAS: list[tuple[str, str]] = [
    ("backend/brain/", "my memory"), ("backend/api/chat.py", "how I chat"), ("backend/functions/", "my tools"),
    ("backend/assistant/", "my tools"), ("backend/core/", "my core services"), ("frontend/", "my interface"),
    ("docs/", "my documentation"), ("config.yaml", "my settings")]
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_warned = False


def area_for(path: str) -> str:
    p = path.replace("\\", "/").lstrip("./")
    return next((name for prefix, name in AREAS if p.startswith(prefix)), "other parts of me")


def parse_git_log(text: str) -> list[dict]:
    out = []
    for rec in (text or "").split("\x1e"):
        rec = rec.strip("\n")
        if not rec.strip():
            continue
        head, _, files = rec.partition("\n")
        parts = head.split("\x1f")
        if len(parts) < 3:
            continue
        areas = sorted({area_for(f) for f in files.splitlines() if f.strip()})
        out.append({"sha": parts[0], "ts": parts[1], "subject": parts[2], "areas": areas})
    return out


def _repo(repo: str | None) -> Path:
    p = Path(repo or _cfg()["repo_path"])
    return p if p.is_absolute() else (_ROOT / p).resolve()


def _git(repo: Path, *args: str) -> str | None:
    global _warned
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=20, creationflags=_NO_WINDOW)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as e:
        r = None
        err = str(e)
    else:
        err = r.stderr
    if r is None or r.returncode != 0:
        if not _warned:
            logger.info("self-model: git history unavailable (%s)", (err or "").strip()[:120])
            _warned = True
        return None
    return r.stdout


def ingest_git(repo: str | None = None) -> int:
    st = _store()
    if st is None or not _cfg()["enabled"]:
        return 0
    path = _repo(repo)
    key = f"self_git_cursor:{path}"
    cursor = st.get_meta(key)
    args = ["log", "--reverse", "--name-only", "--format=%x1e%H%x1f%aI%x1f%s"]
    if cursor:
        args.append(f"--since={cursor}")
    out = _git(path, *args)
    if out is None:
        return 0
    n = 0
    for c in parse_git_log(out):
        summary = c["subject"] + (f" — changed {', '.join(c['areas'])}" if c["areas"] else "")
        ts = datetime.fromisoformat(c["ts"]).astimezone(timezone.utc).isoformat()
        n += ev.record("code_change", summary, f"git:{c['sha']}", ts=ts)
        cursor = max(cursor or "", c["ts"])
    if cursor:
        st.set_meta(key, cursor)
    return n


_DONE = re.compile(r"^\s*- \[x\] (.+)$")


def _git_date_of(path: Path):
    def date_of(line: str) -> str | None:
        out = _git(_repo(None), "log", "-S", line[:60], "--format=%aI", "-1", "--", str(path))
        return out.strip() or None if out else None
    return date_of


def ingest_status_log(path: str | None = None, date_of=None) -> int:
    st = _store()
    if st is None or not _cfg()["enabled"]:
        return 0
    p = Path(path) if path else _repo(None) / _cfg()["status_log"]
    if not p.exists():
        return 0
    try:
        cache = json.loads(st.get_meta("statuslog_dates") or "{}")
    except ValueError:
        cache = {}
    date_of = date_of or _git_date_of(p)
    mtime = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()
    n = 0
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        m = _DONE.match(line)
        if not m:
            continue
        key = hashlib.sha1(line.encode("utf-8")).hexdigest()[:12]
        if key not in cache:
            cache[key] = date_of(line) or mtime
        text = re.sub(r"\*\*", "", m.group(1)).strip()
        n += ev.record("milestone", f"I gained: {text}"[:500], f"statuslog:{key}", ts=cache[key])
    st.set_meta("statuslog_dates", json.dumps(cache))
    return n
