"""Mayday supervises Claude Code: hand a task to a headless run, review it, retry with feedback.

Review layers 1-2 of docs/plans/claude-code-supervisor-plan.md (acceptance commands + git diff check).
shortcut: no git worktree per task yet; a failed task leaves its edits uncommitted in the project
folder for the user to inspect. Upgrade to worktrees when the full plan -> assign loop lands.
"""
import subprocess
import threading
from pathlib import Path

from backend.core import claude_worker, project_github
from backend.core.project_runner import needs_approval

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_busy: set[str] = set()  # project dirs with a cc_task in progress
_busy_lock = threading.Lock()

# Never commit (and so never push) dependencies, build output or secrets.
GITIGNORE = "node_modules/\ndist/\nbuild/\n.next/\n__pycache__/\n.venv/\nvenv/\n.env\n.env.*\n*.log\n"

PROMPT = """You are working on the project "{name}" in this folder.{spec}
Task: {task}
{checks}When done, reply with a short summary of what changed and how you verified it."""


def _git(d: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", *args], cwd=d, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return ""
    return (r.stdout or "").strip()


def _ensure_repo(d: Path):
    if not (d / ".git").exists():
        _git(d, "init", "-q")
    if not (d / ".gitignore").exists():
        (d / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
    if _git(d, "status", "--porcelain"):
        _git(d, "add", "-A")
        _git(d, "-c", "user.name=Mayday", "-c", "user.email=mayday@local", "commit", "-qm", "mayday: snapshot before Claude Code task")


def _run_check(d: Path, cmd: str, timeout: float = 600) -> tuple[bool, str]:
    proc = subprocess.Popen(cmd, shell=True, cwd=d, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                            creationflags=_NO_WINDOW)
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        claude_worker._kill_tree(proc.pid)  # shell=True: kill npm & co., not only the shell
        proc.communicate()
        return False, f"timed out after {timeout:.0f}s and was stopped"
    return proc.returncode == 0, (out or "").strip()[-3000:]


def review(d: Path, head_before: str, checks: list[str]) -> list[str]:
    """Return a list of problems; empty means the task passed."""
    problems = []
    if not _git(d, "status", "--porcelain") and _git(d, "rev-parse", "HEAD") == head_before:
        problems.append("Nothing changed in the project.")
    for cmd in checks:
        ok, out = _run_check(d, cmd)
        if not ok:
            problems.append(f"Check failed: `{cmd}`\n{out}")
    return problems


def cc_task(project: str, task: str, checks: list[str] | None = None) -> str:
    """Give Claude Code one task in a Mayday project, check it, send it back with feedback until it passes."""
    from backend.functions.project_functions import _project_folder, _resolve_project
    proj = _resolve_project(project)
    if not proj:
        return f"Project '{project}' not found. Call create_project first."
    try:
        d = claude_worker.check_project_dir(_project_folder(proj))
    except PermissionError as e:
        return str(e)
    d.mkdir(parents=True, exist_ok=True)
    with _busy_lock:
        if str(d) in _busy:
            return f"Claude Code is already working on '{proj['name']}'. Wait for it, or call cc_stop."
        _busy.add(str(d))
    try:
        return _cc_task(proj, d, task, checks)
    finally:
        with _busy_lock:
            _busy.discard(str(d))


def _cc_task(proj: dict, d: Path, task: str, checks: list[str] | None) -> str:
    # Checks come from the model; only plain allowlisted commands run unasked (same gate as sandbox tools).
    checks = [c for c in (checks or []) if c and c.strip()]
    refused = [c for c in checks if needs_approval(c)]
    checks = [c for c in checks if c not in refused]

    _ensure_repo(d)
    head_before = _git(d, "rev-parse", "HEAD")
    spec = " Read spec.md and CLAUDE.md first." if (d / "spec.md").exists() else ""
    check_txt = ("Acceptance checks that must pass:\n" + "\n".join(f"- {c}" for c in checks) + "\n") if checks else ""
    prompt = PROMPT.format(name=proj["name"], spec=spec, task=task, checks=check_txt)

    cfg = claude_worker.settings()
    session, total_cost, problems, res = None, 0.0, [], None
    for attempt in range(1, cfg["max_attempts"] + 1):
        res = claude_worker.run(d, prompt, session_id=session)
        total_cost += res.cost_usd
        session = res.session_id or session
        if claude_worker.was_stopped(d):
            problems = ["Stopped by the user (or the chat closed)."]
            break
        if not res.ok:  # crash, timeout or budget hit: retrying only spends more
            problems = [res.error]
            break
        problems = review(d, head_before, checks)
        if not problems:
            break
        prompt = "Review failed:\n" + "\n\n".join(problems) + "\nFix these, then reply with a short summary."

    _record_cost(proj, total_cost)
    lines = [f"Claude Code task on '{proj['name']}' — {attempt} attempt(s), cost ${total_cost:.2f}."]
    if refused:
        lines.append("Skipped checks that need your approval: " + "; ".join(refused))
    if not problems:
        _git(d, "add", "-A")
        _git(d, "-c", "user.name=Mayday", "-c", "user.email=mayday@local", "commit", "-qm", f"claude code: {task[:60]}")
        lines.append("PASSED and committed.")
        try:
            lines.append(project_github.push(d))
        except Exception as e:  # the code is safe locally; a push problem must not fail the task
            lines.append(f"GitHub: push error: {e}")
        lines.append(f"Summary: {res.result[:2000]}")
        if res.files_touched:
            lines.append("Files: " + ", ".join(Path(f).name for f in res.files_touched[:20]))
    else:
        lines.append("BLOCKED — not committed. Ask the user: retry with a hint, skip, or stop.")
        lines.append("Problems:\n" + "\n\n".join(p[:1500] for p in problems))
    return "\n".join(lines)


def cc_stop(project: str) -> str:
    """Stop a running Claude Code task in a project."""
    from backend.functions.project_functions import _project_folder, _resolve_project
    proj = _resolve_project(project)
    if not proj:
        return f"Project '{project}' not found."
    return "Stopped Claude Code." if claude_worker.stop(_project_folder(proj)) else "No Claude Code task running there."


def _record_cost(proj: dict, cost: float):
    if cost:
        try:
            from backend.core.project_store import get_project_store
            get_project_store().add_token_usage(proj["id"], 0, cost)
        except Exception:
            pass
