"""Run one headless Claude Code session inside a project folder (Mayday supervises, Claude Code codes).

See docs/plans/claude-code-supervisor-plan.md, Phase 1.
"""
import json
import logging
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from backend.core.config import load_config
from backend.core.project_runner import PROJECTS_DIR

logger = logging.getLogger(__name__)

# No git push / deploy / inline code runners: only edits plus the build and test commands a project needs.
# shortcut: `npm run <script>` still runs whatever the project's package.json says, and Claude Code can
# edit that file; the run is confined by the projects-dir cwd and review, not a sandbox. Upgrade: run
# the worker in the Docker sandbox (backend/core/sandbox.py) if projects ever come from untrusted input.
ALLOWED_TOOLS = (
    "Read,Edit,Write,Glob,Grep,"
    "Bash(npm install),Bash(npm ci),Bash(npm run *),Bash(npm test),"
    "Bash(npx tsc *),Bash(npx vite build *),Bash(npx vitest *),Bash(npx eslint *),"
    "Bash(pytest *),Bash(python -m pytest *),"
    "Bash(git status),Bash(git diff *),Bash(git add *),Bash(git commit *),Bash(git log *)"
)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_live: dict[str, subprocess.Popen] = {}  # project dir -> running worker, so cc_stop can kill it
_live_lock = threading.Lock()
_detached: set[str] = set()  # background builds: survive a closed chat, only cc_stop kills them
_stopped: set[str] = set()  # dirs whose current run was stopped; cc_task must not commit/push them


def settings() -> dict:
    cfg = load_config().get("claude_code", {}) or {}
    return {
        "enabled": cfg.get("enabled", True),
        "binary": cfg.get("binary", ""),
        "model": cfg.get("model", ""),
        "run_timeout_min": float(cfg.get("run_timeout_min", 20)),
        "max_attempts": int(cfg.get("max_attempts", 3)),
        "max_cost_usd_task": float(cfg.get("max_cost_usd_task", 2)),
    }


@dataclass
class WorkerResult:
    ok: bool
    result: str = ""
    session_id: str | None = None
    cost_usd: float = 0.0
    turns: int = 0
    files_touched: list[str] = field(default_factory=list)
    error: str = ""


def find_binary(configured: str = "") -> str | None:
    if configured:
        return configured if Path(configured).exists() else None
    return shutil.which("claude") or next(
        (str(p) for p in [Path.home() / ".local" / "bin" / "claude.exe"] if p.exists()), None)


def check_project_dir(project_dir: Path) -> Path:
    """Worker cwd must sit inside the projects folder, never Mayday's own repo."""
    d = Path(project_dir).resolve()
    root = PROJECTS_DIR.resolve()
    if d == root or not d.is_relative_to(root):
        raise PermissionError(f"Claude Code may only run inside a project folder under {root}: {d}")
    return d


def build_command(binary: str, prompt: str, session_id: str | None, cfg: dict,
                  budget_usd: float | None = None) -> list[str]:
    cmd = [binary, "-p", prompt, "--output-format", "stream-json", "--verbose",
           "--permission-mode", "acceptEdits", "--allowedTools", ALLOWED_TOOLS,
           "--max-budget-usd", f"{min(cfg['max_cost_usd_task'], budget_usd if budget_usd is not None else 1e9):.2f}"]
    if cfg.get("model"):
        cmd += ["--model", cfg["model"]]
    if session_id:
        cmd += ["--resume", session_id]  # retries keep the same context
    return cmd


def parse_events(lines) -> WorkerResult:
    """Fold Claude Code stream-json lines into one result."""
    res = WorkerResult(ok=False)
    touched: list[str] = []
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("session_id"):
            res.session_id = ev["session_id"]
        if ev.get("type") == "assistant":
            for block in (ev.get("message") or {}).get("content") or []:
                if block.get("type") == "tool_use" and block.get("name") in ("Edit", "Write"):
                    p = (block.get("input") or {}).get("file_path")
                    if p and p not in touched:
                        touched.append(p)
        elif ev.get("type") == "result":
            res.result = ev.get("result") or ""
            res.cost_usd = float(ev.get("total_cost_usd") or 0.0)
            res.turns = int(ev.get("num_turns") or 0)
            res.ok = not ev.get("is_error") and ev.get("subtype", "success") == "success"
            if not res.ok:
                res.error = res.result or ev.get("subtype", "error")
    res.files_touched = touched
    if not res.ok and not res.error:
        res.error = "Claude Code ended without a result."
    return res


def _kill_tree(pid: int):
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=10)


def stop(project_dir: Path) -> bool:
    key = str(Path(project_dir).resolve())
    with _live_lock:
        proc = _live.pop(key, None)
        if proc:
            _stopped.add(key)
    if proc and proc.poll() is None:
        _kill_tree(proc.pid)
        return True
    return False


def stop_all() -> int:
    """Kill every running worker (chat closed / server shutting down).
    shortcut: single user, so closing any chat stops all runs; track the owning session if that changes."""
    with _live_lock:
        keys = [k for k in _live if k not in _detached]
    return sum(stop(Path(k)) for k in keys)


def was_stopped(project_dir: Path) -> bool:
    with _live_lock:
        return str(Path(project_dir).resolve()) in _stopped


def run(project_dir: Path, prompt: str, session_id: str | None = None,
        binary: str | None = None, timeout_s: float | None = None, detached: bool = False,
        budget_usd: float | None = None) -> WorkerResult:
    cfg = settings()
    if not cfg["enabled"]:
        return WorkerResult(ok=False, error="Claude Code is disabled (claude_code.enabled in config.yaml).")
    d = check_project_dir(project_dir)
    d.mkdir(parents=True, exist_ok=True)
    binary = binary or find_binary(cfg["binary"])
    if not binary:
        return WorkerResult(ok=False, error="Claude Code CLI not found. Install it or set claude_code.binary in config.yaml.")
    timeout_s = timeout_s or cfg["run_timeout_min"] * 60

    proc = subprocess.Popen(  # ANTHROPIC_API_KEY, if used, arrives via .env -> os.environ
        build_command(binary, prompt, session_id, cfg, budget_usd), cwd=d,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
    )
    with _live_lock:
        _live[str(d)] = proc
        _stopped.discard(str(d))
        (_detached.add if detached else _detached.discard)(str(d))
    _register_pid(d, proc.pid)

    lines: list[str] = []
    reader = threading.Thread(target=lambda: lines.extend(proc.stdout), daemon=True)
    reader.start()
    reader.join(timeout_s)
    timed_out = reader.is_alive()
    if timed_out:
        _kill_tree(proc.pid)
        reader.join(5)
    try:
        proc.wait(10)
    except Exception:
        pass
    stderr = "".join(l for l in lines if not l.lstrip().startswith("{"))[-2000:]
    with _live_lock:
        if _live.get(str(d)) is proc:
            _live.pop(str(d))
    _register_pid(d, proc.pid, remove=True)

    res = parse_events(lines)
    if timed_out:
        res.ok, res.error = False, f"Claude Code timed out after {timeout_s / 60:.0f} min and was stopped."
    elif not res.ok and stderr.strip() and res.error.startswith("Claude Code ended"):
        res.error += f"\n{stderr.strip()}"
    return res


def _register_pid(d: Path, pid: int, remove: bool = False):
    """Best-effort: show the run on the project so the existing Stop button can kill it."""
    try:
        from backend.core.project_store import get_project_store
        store = get_project_store()
        for proj in store.list_projects():
            if proj.get("folder") == d.name:
                (store.unregister_process if remove else store.register_process)(proj["id"], pid)
                break
    except Exception:
        logger.debug("pid register failed", exc_info=True)
