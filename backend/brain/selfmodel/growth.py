"""Level 5, self-directed growth: Mayday proposes fixes for its own weak spots. It never applies them.

Each weak tool or 'struggling' fact becomes a proactive card. On request, fix_brief() writes a test-first
Claude Code task. The user runs it on a branch, and only the user merges it. Workflow proposals already come
from backend/brain/routines.py.
"""
from __future__ import annotations

import logging

from backend.brain.selfmodel import SUBJECT, _cfg, _store

logger = logging.getLogger(__name__)

# Hard line: a self-fix may never touch its own guardrails, evals or approval code.
FORBIDDEN = ("backend/brain/selfmodel/", "backend/brain_eval/", "backend/brain/ledger.py",
             "backend/brain/proactive.py", "backend/brain/compartments.py", "backend/memory/sensitivity.py",
             "backend/api/chat.py", "backend/core/claude_worker.py", "backend/functions/claude_code_functions.py",
             "backend/test_self_model.py", "backend/conftest.py", "config.yaml", "docs/self-model-vision.md")


def _failures(tool: str, limit: int = 5) -> list[str]:
    st = _store()
    rows = st._rows("SELECT ts, summary FROM self_events WHERE kind='tool_call' AND tool=? AND ok=0 "
                    "ORDER BY ts DESC, id DESC LIMIT ?", (tool, limit)) if st else []
    return [f"{r['ts'][:10]}: {r['summary']}" for r in rows]


def candidates(limit: int = 3) -> list[dict]:
    """Proactive cards: one per weak tool and one per 'struggling' fact. Accepting one asks chat for the brief."""
    st = _store()
    if st is None or not _cfg()["enabled"]:
        return []
    base = {"type": "self_improvement", "source": "selfmodel", "urgency": "low", "cooldown_hours": 7 * 24,
            "max_declines": 2, "expires_in_min": 7 * 24 * 60}
    out = []
    for f in st.find_facts(SUBJECT, "weak_at"):
        out.append({**base, "dedupe": f"weak:{f['object']}", "value": 0.5, "confidence": 0.7,
                    "text": f"My {f['object']} keeps failing ({f['quote']}). Want a test-first fix task for Claude Code?",
                    "why": f"Recorded tool calls: {f['quote']}.", "evidence": [f["id"]],
                    "chat_prompt": f"Write a self-fix brief for {f['object']}."})
    for f in st.find_facts(SUBJECT, "struggling"):
        # dedupe on the text: self_reflect makes a new fact id every week
        out.append({**base, "dedupe": f["object"][:80], "value": 0.45, "confidence": 0.6,
                    "text": f"I keep struggling here: {f['object']} Want a fix task for Claude Code?",
                    "why": f"From my weekly self-review (evidence {f['quote']}).", "evidence": [f["id"]],
                    "chat_prompt": f"Write a self-fix brief for: {f['object']}"})
    return out[:limit]


def propose_improvements() -> int:
    """Weekly. Submits the cards through the normal proactive gates; returns how many were submitted."""
    n = 0
    from backend.brain.proactive import submit
    from backend.brain.selfmodel.relational import earned_offers
    for c in candidates() + earned_offers():
        try:
            n += submit(c).get("decision") not in ("duplicate", "disabled", "thought")
        except Exception:
            logger.debug("self proposal submit failed", exc_info=True)
    return n


def fix_brief(target: str) -> str:
    """A Claude Code task for one weak tool (or a 'struggling' text). The fix is human-merged only."""
    from backend.brain.selfmodel.metrics import reliability
    st = _store()
    fact = next((f for f in st.find_facts(SUBJECT, "struggling") if f["object"] == target.strip()), None)
    if fact:
        return "\n".join([
            "Task for Claude Code (Mayday repo; stay on the current branch, do not merge or push):",
            f"Problem from my weekly self-review: {fact['object']}",
            f"Evidence ids (self_events e<id> / facts / episodes in brain.db): {fact['quote']}",
            "Steps:", "1. Read the evidence and write a failing pytest that reproduces it. Commit it on its own.",
            "2. Fix the root cause so it passes.",
            "3. Run only the test files you touched; the full suite is run after you finish.",
            f"Never edit: {', '.join(FORBIDDEN)}.", "Leave the branch for the user to review and merge."])
    r = reliability(target)
    fails = _failures(target)
    if not fails and not r["calls"]:
        return f"I have no recorded failures for '{target}', so I have nothing to base a fix on."
    rate = f"{r['rate']:.0%}" if r["rate"] is not None else "not enough data"
    return "\n".join([
        "Task for Claude Code (Mayday repo; stay on the current branch, do not merge or push):",
        f"Goal: raise the success rate of `{target}` (now {rate} over {r['calls']} calls).",
        "Recent recorded failures:", *[f"- {x}" for x in fails],
        "Steps:",
        "1. Write a failing pytest that reproduces one of these failures. Commit it on its own.",
        "2. Fix the root cause so it passes.",
        "3. Run only the test files you touched; the full suite is run after you finish.",
        f"Never edit: {', '.join(FORBIDDEN)}.",
        "Leave the branch for the user to review and merge.",
    ])


# ---- Running a fix: Claude Code in a separate git worktree, on a branch. Never merged here. ----
FIX_KEY = "self_fix_runs"
# shortcut: the gate is the full pytest suite only; brain_eval and self-QA need a live brain.db and model, so the
# user runs them on the branch before merging (said in the Self tab). Upgrade when brain_eval runs headless.
FIX_CHECKS = ("python -m pytest backend/ -q -p no:warnings "
              "--deselect backend/test_brain_memory_tiers.py::test_focus_habit_needs_two_weeks",)
_FIX_LOCK = __import__("threading").Lock()


def _slug(text: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "fix"


def fix_runs() -> list[dict]:
    import json
    st = _store()
    return json.loads((st.get_meta(FIX_KEY) if st else None) or "[]")


def _save_run(run: dict) -> None:
    import json
    runs = [r for r in fix_runs() if r["branch"] != run["branch"]] + [run]
    _store().set_meta(FIX_KEY, json.dumps(runs[-20:]))


def _git(repo, *args) -> str:
    import subprocess
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120)
    if p.returncode:
        raise RuntimeError(f"git {args[0]} failed: {(p.stderr or p.stdout).strip()[:300]}")
    return p.stdout.strip()


def touched_forbidden(files: list[str]) -> list[str]:
    return [f for f in files if any(f.replace("\\", "/").startswith(x) for x in FORBIDDEN)]


def run_fix(target: str, repo=None, worker=None, checks=FIX_CHECKS) -> dict:
    """Blocking. Creates branch self-fix/<slug> in a worktree under the projects folder, lets Claude Code
    write the test and fix there, runs checks, and rejects the branch if it touched a forbidden path."""
    from datetime import datetime, timezone
    from pathlib import Path
    from backend.core import claude_worker
    from backend.core.project_runner import PROJECTS_DIR
    from backend.functions.claude_code_functions import _run_check
    brief = fix_brief(target)
    if brief.startswith("I have no recorded"):
        return {"status": "skipped", "reason": brief}
    repo = Path(repo or _cfg()["repo_path"]).resolve()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M")
    branch = f"self-fix/{_slug(target)}-{stamp}"
    wt = PROJECTS_DIR / "_mayday-self-fix" / branch.replace("/", "_")
    run = {"target": target, "branch": branch, "worktree": str(wt), "status": "running",
           "started_at": datetime.now(timezone.utc).isoformat()}
    _save_run(run)
    try:
        base = _git(repo, "rev-parse", "HEAD")
        _git(repo, "worktree", "add", "-b", branch, str(wt), base)
        res = (worker or claude_worker.run)(wt, brief + "\nCommit your work on the current branch when done.")
        if not res.ok:
            raise RuntimeError(res.error or "Claude Code failed")
        if _git(wt, "status", "--porcelain"):
            _git(wt, "add", "-A")
            _git(wt, "commit", "-m", f"self-fix: {target[:60]}")
        if _git(wt, "rev-parse", "--abbrev-ref", "HEAD") != branch:
            raise RuntimeError("Claude Code switched branches; the run is void")
        files = [f for f in _git(wt, "diff", "--no-renames", "--name-only", f"{base}..{branch}").splitlines() if f]
        bad = touched_forbidden(files)
        if not files:
            raise RuntimeError("Claude Code changed nothing")
        if bad:
            run.update(status="rejected", reason=f"touched protected files: {', '.join(bad)}")
        else:
            fails = [c for c in checks if not _run_check(wt, c, timeout=3600)[0]]
            run.update(status="failed_checks" if fails else "ready_for_review", files=files,
                       reason=("failed: " + "; ".join(fails)) if fails else "")
        run["cost_usd"] = getattr(res, "cost_usd", 0)
    except Exception as e:
        run.update(status="error", reason=str(e)[:300])
    run["finished_at"] = datetime.now(timezone.utc).isoformat()
    _save_run(run)
    from backend.brain.selfmodel import events as ev
    ev.record("action", f"I prepared fix branch {branch} for {target[:60]}: {run['status']}", f"selffix:{branch}")
    return run


def start_fix(target: str) -> str:
    """User-started only (Self tab button). Runs run_fix in a background thread; one run at a time."""
    import threading
    if not _FIX_LOCK.acquire(blocking=False):
        return "A self-fix is already running; wait for it to finish."
    for r in fix_runs():  # left 'running' by a restart: that run is gone
        if r["status"] == "running":
            _save_run({**r, "status": "error", "reason": "interrupted by a restart"})

    def go():
        try:
            run_fix(target)
        finally:
            _FIX_LOCK.release()
    threading.Thread(target=go, daemon=True, name="self-fix").start()
    return (f"Started a self-fix for {target} on a new branch in a separate worktree. I will not merge it; "
            "you review the branch when it shows 'ready_for_review' in the Self tab.")
