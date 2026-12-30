"""Mayday supervises Claude Code: hand a task to a headless run, review it, retry with feedback.

Review layers 1-2 of docs/plans/claude-code-supervisor-plan.md (acceptance commands + git diff check).
shortcut: no git worktree per task yet; a failed task leaves its edits uncommitted in the project
folder for the user to inspect. Upgrade to worktrees when the full plan -> assign loop lands.
"""
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from backend.core import claude_worker, project_github
from backend.core.project_runner import needs_approval

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_busy: set[str] = set()  # project dirs with a cc_task in progress
_busy_lock = threading.Lock()

# Never commit (and so never push) dependencies, build output or secrets.
GITIGNORE = ".mayday/\nnode_modules/\ndist/\nbuild/\n.next/\n__pycache__/\n.venv/\nvenv/\n.env\n.env.*\n*.log\n"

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


def _git_ok(d: Path, *args: str) -> bool:
    """Like _git but reports whether git succeeded (exit code 0)."""
    try:
        r = subprocess.run(["git", *args], cwd=d, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False
    return r.returncode == 0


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
    proj, d, err = _project(project)
    if err:
        return err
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


@dataclass
class Attempts:
    passed: bool
    problems: list[str]
    result: str = ""
    cost: float = 0.0
    attempts: int = 0
    refused: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    score: float | None = None
    note: str = ""


def clean_checks(checks: list[str] | None) -> tuple[list[str], list[str]]:
    """(runnable, refused): checks come from the model; only plain allowlisted commands run unasked."""
    checks = [c.strip() for c in (checks or []) if c and c.strip()]
    refused = [c for c in checks if needs_approval(c)]
    return [c for c in checks if c not in refused], refused


def commit(d: Path, message: str):
    _git(d, "add", "-A")
    _git(d, "-c", "user.name=Mayday", "-c", "user.email=mayday@local", "commit", "-qm", message[:72])


def run_attempts(name: str, d: Path, task: str, checks: list[str] | None, judge=None,
                 detached: bool = False, budget_usd: float | None = None) -> Attempts:
    """Run Claude Code on one task until the checks (and the optional judge) pass, or give up.
    Commits nothing: callers decide. judge(task, summary, diff, check_output) -> (ok, score, issues, note)."""
    checks, refused = clean_checks(checks)
    _ensure_repo(d)
    head_before = _git(d, "rev-parse", "HEAD")
    spec = " Read spec.md and CLAUDE.md first." if (d / "spec.md").exists() else ""
    check_txt = ("Acceptance checks that must pass:\n" + "\n".join(f"- {c}" for c in checks) + "\n") if checks else ""
    prompt = PROMPT.format(name=name, spec=spec, task=task, checks=check_txt)

    out = Attempts(passed=False, problems=[], refused=refused)
    session = None
    for attempt in range(1, claude_worker.settings()["max_attempts"] + 1):
        out.attempts = attempt
        left = None if budget_usd is None else budget_usd - out.cost
        if left is not None and left <= 0.01:
            out.problems = [f"Budget used up (${out.cost:.2f})."]
            return out
        run_kw = {"budget_usd": left} if left is not None else {}  # hard cap inside Claude Code itself
        res = claude_worker.run(d, prompt, session_id=session, detached=detached, **run_kw)
        out.cost += res.cost_usd
        out.result, session = res.result, res.session_id or session
        out.files = list(dict.fromkeys(out.files + res.files_touched))
        if claude_worker.was_stopped(d):
            out.problems = ["Stopped by the user (or the chat closed)."]
            return out
        if not res.ok:  # crash, timeout or budget hit: retrying only spends more
            out.problems = [res.error]
            return out
        out.problems = review(d, head_before, checks)
        if not out.problems and judge:
            _git(d, "add", "-A")  # so the judge sees new files in the diff
            diff = _git(d, "diff", "--cached", "--stat", head_before) + "\n" + _git(d, "diff", "--cached", head_before)[:12000]
            ok, score, issues, note = judge(task, res.result, diff, "")
            out.score, out.note = score, note
            if not ok:
                out.problems = [f"Reviewer score {score}/10: " + "; ".join(issues)]
        if not out.problems:
            out.passed = True
            return out
        prompt = "Review failed:\n" + "\n\n".join(out.problems) + "\nFix these, then reply with a short summary."
    return out


def _cc_task(proj: dict, d: Path, task: str, checks: list[str] | None) -> str:
    r = run_attempts(proj["name"], d, task, checks)
    _record_cost(proj, r.cost)
    lines = [f"Claude Code task on '{proj['name']}' — {r.attempts} attempt(s), cost ${r.cost:.2f}."]
    if r.refused:
        lines.append("Skipped checks that need your approval: " + "; ".join(r.refused))
    if r.passed:
        commit(d, f"claude code: {task[:60]}")
        lines.append("PASSED and committed.")
        lines.append(push_safely(d))
        lines.append(f"Summary: {r.result[:2000]}")
        if r.files:
            lines.append("Files: " + ", ".join(Path(f).name for f in r.files[:20]))
    else:
        lines.append("BLOCKED — not committed. Ask the user: retry with a hint, skip, or stop.")
        lines.append("Problems:\n" + "\n\n".join(p[:1500] for p in r.problems))
    return "\n".join(lines)


def push_safely(d: Path) -> str:
    try:
        return project_github.push(d)
    except Exception as e:  # the code is safe locally; a push problem must not fail the task
        return f"GitHub: push error: {e}"


def _project(project: str, create_with: str = "") -> tuple[dict | None, Path | None, str]:
    from backend.functions.project_functions import _project_folder, _resolve_project
    proj = _resolve_project(project)
    if not proj and create_with:
        from backend.core.project_store import get_project_store
        made = get_project_store().create_project(project, None, create_with[:500])
        if "error" in made:
            return None, None, made["error"]
        proj = _resolve_project(project)
    if not proj:
        return None, None, f"Project '{project}' not found. Call create_project first."
    try:
        return proj, claude_worker.check_project_dir(_project_folder(proj)), ""
    except PermissionError as e:
        return None, None, str(e)


def cc_start_project(project: str, vision: str) -> str:
    """Plan a whole new project from the user's vision: spec + 3-12 tasks, shown for approval."""
    from backend.core import claude_supervisor as sup
    proj, d, err = _project(project, create_with=vision)
    if err:
        return err
    if sup.is_running(d):
        return "A build is running for this project. Use cc_feedback to change it."
    try:
        st = sup.plan_project(proj, d, vision, sup.recall_prefs(vision))
    except Exception as e:
        return f"Planning failed: {e}. Try again or describe the project in more detail."
    text = sup.plan_text(st)
    if sup.settings()["auto_approve_plan"]:
        return text + "\n\n" + sup.start(d)
    return text


def cc_approve_plan(project: str) -> str:
    """User approved the plan: start the background build. Mayday notifies when done or blocked."""
    from backend.core import claude_supervisor as sup
    _, d, err = _project(project)
    return err or sup.start(d)


def cc_status(project: str) -> str:
    """Progress of a Claude Code build: tasks, attempts, reviewer scores, cost, problems."""
    from backend.core import claude_supervisor as sup
    _, d, err = _project(project)
    return err or sup.status_text(sup.load_state(d), sup.is_running(d))


def cc_pause(project: str) -> str:
    from backend.core import claude_supervisor as sup
    _, d, err = _project(project)
    return err or sup.pause(d)


def cc_resume(project: str, skip_blocked: bool = False) -> str:
    """Continue a paused or blocked build. skip_blocked=True skips the blocked task instead of retrying it."""
    from backend.core import claude_supervisor as sup
    _, d, err = _project(project)
    return err or sup.start(d, skip_blocked=skip_blocked)


def cc_feedback(project: str, feedback: str) -> str:
    """User feedback on a build: a hint for a blocked task, or new tasks. Then call cc_resume."""
    from backend.core import claude_supervisor as sup
    _, d, err = _project(project)
    if err:
        return err
    try:
        st = sup.add_feedback(d, feedback)
    except Exception as e:
        return f"Could not add the feedback: {e}"
    return sup.status_text(st, sup.is_running(d)) + "\nCall cc_resume to continue." * (not sup.is_running(d))


def cc_stop(project: str) -> str:
    """Stop a running Claude Code task or build in a project."""
    from backend.core import claude_supervisor as sup
    _, d, err = _project(project)
    if err:
        return err
    if sup.load_state(d):
        return sup.stop(d)
    return "Stopped Claude Code." if claude_worker.stop(d) else "No Claude Code task running there."


def _record_cost(proj: dict, cost: float):
    if cost:
        try:
            from backend.core.project_store import get_project_store
            get_project_store().add_token_usage(proj["id"], 0, cost)
        except Exception:
            pass
