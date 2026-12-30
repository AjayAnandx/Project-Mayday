"""Mayday as Claude Code supervisor: vision -> spec + tasks (user approves) -> background build loop.

Each task: run Claude Code on its own git branch, check it (commands, diff, LLM reviewer), retry with
feedback, merge into main on pass, push to Mayday's GitHub. 3 failures or the budget -> pause and ask.
After the last task a final review against spec.md may add one extra round of tasks, then a report.
Plan: docs/plans/claude-code-supervisor-plan.md.

Deviations from the plan, on purpose:
- shortcut: a branch per task instead of a git worktree. On Windows a worktree has no node_modules
  (a fresh npm install per task) and leaves the projects folder; v1 runs tasks one at a time, so a
  branch keeps the same guarantee (main only ever gets work that passed). Revisit for parallel tasks.
- shortcut: no screenshot review. Mayday only sends images to the cloud vision model for photos the
  user uploads (backend/core/vision.py); UI tasks are judged on build checks + diff instead.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path

from backend.core import claude_worker
from backend.core.config import load_config
from backend.functions import claude_code_functions as ccf

logger = logging.getLogger(__name__)

STATE_FILE = ".mayday/supervisor.json"
MAX_TASKS = 12
_control: dict[str, str] = {}      # project dir -> "pause" | "stop", read between tasks
_threads: dict[str, threading.Thread] = {}
_lock = threading.Lock()


# ── state ────────────────────────────────────────────────────────────────────
def settings() -> dict:
    cfg = load_config().get("claude_code", {}) or {}
    return {"max_cost_usd_project": float(cfg.get("max_cost_usd_project", 10)),
            "auto_approve_plan": bool(cfg.get("auto_approve_plan", False))}


def load_state(d: Path) -> dict | None:
    p = Path(d) / STATE_FILE
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except (OSError, ValueError):
        return None


def save_state(d: Path, st: dict):
    p = Path(d) / STATE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    st["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)  # atomic: a crash never leaves half a state file


def _log(st: dict, msg: str):
    st.setdefault("log", []).append(f"{time.strftime('%H:%M')} {msg}")
    st["log"] = st["log"][-50:]


def is_running(d: Path) -> bool:
    t = _threads.get(str(Path(d).resolve()))
    return bool(t and t.is_alive())


def reset_after_restart(projects_dir: Path) -> int:
    """A 'running' build's thread died with the process: mark it paused so the user can resume."""
    n = 0
    for f in Path(projects_dir).glob(f"*/{STATE_FILE}"):
        d = f.parent.parent
        st = load_state(d)
        if st and st.get("state") == "running":
            st["state"] = "paused"
            _log(st, "Mayday restarted; build paused. Say resume to continue.")
            for t in st.get("tasks", []):
                if t.get("status") == "in_progress":
                    t["status"] = "pending"
            # leave the repo on the base branch, leftovers kept as WIP on the task branch
            if ccf._git(d, "rev-parse", "--abbrev-ref", "HEAD").startswith("mayday/task-"):
                ccf.commit(d, "WIP (interrupted by restart)")
                ccf._git(d, "checkout", "-q", _base_branch(d, st))
            save_state(d, st)
            n += 1
    return n


def _base_branch(d: Path, st: dict) -> str:
    """Branch tasks merge into. Old states lack base_branch: use HEAD, but never a task branch."""
    if st.get("base_branch"):
        return st["base_branch"]
    head = ccf._git(d, "rev-parse", "--abbrev-ref", "HEAD") or "main"
    if head.startswith("mayday/task-"):
        for b in ("main", "master"):
            if ccf._git_ok(d, "rev-parse", "--verify", "-q", f"refs/heads/{b}"):
                return b
    return head


# ── LLM helpers ──────────────────────────────────────────────────────────────
def llm_json(system: str, user: str) -> dict:
    from backend.assistant.llm_client import LLMClient
    llm = LLMClient()
    resp = llm.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                    stream=False, tools=[], temperature=0.2)
    resp.raise_for_status()
    text, _ = llm.extract_response(resp)
    return parse_json(text or "")


def parse_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?", "", text.strip()).removesuffix("```").strip()
    m = re.search(r"\{.*\}", text, re.S)
    data = json.loads(m.group(0) if m else text)
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


PLAN_SYSTEM = """You plan software projects that a coding agent (Claude Code) will build task by task.
Reply with ONE JSON object only:
{"spec": "<markdown spec: goal, users, features with acceptance criteria, stack, definition of done>",
 "rules": "<short markdown rules for the coding agent: stack, style, conventions, 'run the checks before finishing'>",
 "tasks": [{"title": "...", "description": "<complete instruction>", "checks": ["<shell command that must pass>"]}]}
3 to 12 ordered tasks, each small enough for one focused session and each leaving the project working.
Checks are plain commands such as "npm install", "npm run build", "npx tsc --noEmit", "python -m pytest -q".
No pipes, no &&, no inline code. Never deploy or push."""


def make_plan(name: str, vision: str, prefs: str = "") -> dict:
    user = f"Project: {name}\nVision from the user:\n{vision}\n"
    if prefs:
        user += f"\nWhat Mayday knows about the user's preferences (use where relevant):\n{prefs}\n"
    data = llm_json(PLAN_SYSTEM, user)
    tasks = [t for t in (data.get("tasks") or []) if isinstance(t, dict) and t.get("title")][:MAX_TASKS]
    if not tasks:
        raise ValueError("the plan had no tasks")
    return {"spec": str(data.get("spec") or vision), "rules": str(data.get("rules") or ""),
            "tasks": [{"title": str(t["title"])[:120], "description": str(t.get("description") or t["title"]),
                       "checks": [str(c) for c in (t.get("checks") or []) if c]} for t in tasks]}


JUDGE_SYSTEM = """You review one finished coding task. Reply with ONE JSON object only:
{"verdict": "pass" | "fail", "score": 0-10, "issues": ["<concrete problem>"]}
Fail only for real problems: the task is not done, tests were deleted or skipped, unrelated files changed,
obvious bugs. Automated checks already passed."""


def judge(task: str, summary: str, diff: str, check_output: str = ""):
    """-> (ok, score, issues, note). Reviewer trouble never blocks a task whose checks passed."""
    try:
        v = llm_json(JUDGE_SYSTEM, f"Task:\n{task}\n\nAgent summary:\n{summary[:3000]}\n\nDiff:\n{diff[:14000]}")
        score = float(v.get("score", 0))
        ok = str(v.get("verdict", "")).lower() == "pass"
        return ok, score, [str(i) for i in (v.get("issues") or [])][:8], ""
    except Exception as e:
        logger.warning("judge unavailable: %s", e)
        return True, None, [], f"reviewer unavailable ({e.__class__.__name__}); checks passed"


FINAL_SYSTEM = """You check whether a finished project meets its spec. Reply with ONE JSON object only:
{"meets_spec": true|false, "gaps": [{"title": "...", "description": "<complete instruction>", "checks": ["..."]}],
 "report": "<3-6 sentences for the user: what was built, how to run it, open issues>"}
At most 4 gaps, only for features the spec requires that are missing or broken."""


# ── user-facing steps ────────────────────────────────────────────────────────
def _new_task(n: int, t: dict) -> dict:
    checks, refused = ccf.clean_checks(t.get("checks"))
    return {"n": n, "title": t["title"], "description": t["description"], "checks": checks,
            "refused_checks": refused, "status": "pending", "attempts": 0, "cost": 0.0,
            "score": None, "summary": "", "problems": [], "store_task_id": None}


def plan_project(proj: dict, d: Path, vision: str, prefs: str = "", planner=make_plan) -> dict:
    plan = planner(proj["name"], vision, prefs)
    d.mkdir(parents=True, exist_ok=True)
    ccf._ensure_repo(d)
    (d / "spec.md").write_text(plan["spec"], encoding="utf-8")
    (d / "CLAUDE.md").write_text(f"# {proj['name']}\n\nRead spec.md for the full spec.\n\n{plan['rules']}\n"
                                 "\n- Run the acceptance checks before you finish.\n- Never deploy or push.\n",
                                 encoding="utf-8")
    ccf.commit(d, "mayday: spec and rules")
    st = {"project_id": proj.get("id"), "name": proj["name"], "vision": vision, "state": "awaiting_approval",
          "tasks": [_new_task(i + 1, t) for i, t in enumerate(plan["tasks"])],
          "cost": 0.0, "extra_round_used": False, "report": "", "log": [],
          "base_branch": ccf._git(d, "rev-parse", "--abbrev-ref", "HEAD") or "main"}
    _log(st, f"Planned {len(st['tasks'])} tasks; waiting for approval.")
    _mirror_new_tasks(st)
    save_state(d, st)
    return st


def plan_text(st: dict) -> str:
    lines = [f"**Build plan for {st['name']}** ({len(st['tasks'])} tasks, budget "
             f"${settings()['max_cost_usd_project']:.0f}). Spec saved as spec.md."]
    for t in st["tasks"]:
        checks = ", ".join(f"`{c}`" for c in t["checks"]) or "none"
        lines.append(f"{t['n']}. **{t['title']}**: {t['description'][:200]} (checks: {checks})")
        if t.get("refused_checks"):
            lines.append(f"   needs your approval, so skipped: {', '.join(t['refused_checks'])}")
    lines.append("Nothing runs until the user approves (cc_approve_plan). Changes: cc_feedback.")
    return "\n".join(lines)


def start(d: Path, skip_blocked: bool = False) -> str:
    """Start (or resume) the build loop in the background. One build at a time."""
    d = Path(d).resolve()
    with _lock:
        if any(t.is_alive() for t in _threads.values()):
            return "Another build is already running. Pause or stop it first."
        if str(d) in ccf._busy:
            return "A Claude Code task is running in this project. Wait for it first."
        st = load_state(d)
        if not st:
            return "No plan for this project. Call cc_start_project first."
        if st["state"] in ("running", "done"):
            return f"Build is already {st['state']}."
        for t in st["tasks"]:
            if t["status"] == "blocked":
                t["status"] = "skipped" if skip_blocked else "pending"
        st["state"] = "running"
        _control.pop(str(d), None)
        _log(st, "Build started.")
        save_state(d, st)
        th = threading.Thread(target=_loop_safe, args=(d,), daemon=True, name=f"cc-build-{d.name}")
        _threads[str(d)] = th
        th.start()
    return f"Build started for {st['name']}: {sum(t['status'] != 'completed' for t in st['tasks'])} task(s) to go."


def pause(d: Path) -> str:
    _control[str(Path(d).resolve())] = "pause"
    return "Pausing after the current task finishes."


def stop(d: Path) -> str:
    d = Path(d).resolve()
    _control[str(d)] = "stop"
    killed = claude_worker.stop(d)
    st = load_state(d)
    if st and not is_running(d) and st["state"] not in ("done",):
        st["state"] = "stopped"
        _log(st, "Stopped by the user.")
        save_state(d, st)
    return "Stopped." if killed or st else "Nothing to stop."


def add_feedback(d: Path, text: str, planner=make_plan) -> dict:
    """User feedback. A blocked task gets it as a hint and is retried; otherwise it becomes new tasks
    (pending ones are kept). Re-opens a finished build."""
    st = load_state(d)
    if not st:
        raise ValueError("no plan for this project")
    blocked = [t for t in st["tasks"] if t["status"] == "blocked"]
    if blocked:
        for t in blocked:
            t["status"] = "pending"
            t["description"] += f"\nHint from the user: {text}"
        st["state"] = "paused"
        _log(st, f"Hint added to blocked task(s): {text[:80]}")
        save_state(d, st)
        _learn(st, text)
        return st
    done = [t["title"] for t in st["tasks"] if t["status"] == "completed"]
    vision = (f"{st['vision']}\n\nAlready built: {', '.join(done) or 'nothing yet'}.\n"
              f"User feedback to address now (plan ONLY the new work for this): {text}")
    new = planner(st["name"], vision, "")["tasks"][:6]
    st = load_state(d) or st  # the build loop may have saved progress during the slow planner call
    start_n = len(st["tasks"])
    st["tasks"] += [_new_task(start_n + i + 1, t) for i, t in enumerate(new)]
    if st["state"] in ("done", "stopped", "blocked"):
        st["state"] = "paused"
    _log(st, f"Feedback added {len(new)} task(s): {text[:80]}")
    _mirror_new_tasks(st)
    save_state(d, st)
    _learn(st, text)
    return st


def status_text(st: dict | None, running: bool = False) -> str:
    if not st:
        return "No Claude Code build for this project."
    done = sum(t["status"] == "completed" for t in st["tasks"])
    lines = [f"**{st['name']}**: {st['state']}{' (working now)' if running else ''}, "
             f"{done}/{len(st['tasks'])} tasks done, cost ${st['cost']:.2f}."]
    for t in st["tasks"]:
        extra = f", score {t['score']:.0f}/10" if t.get("score") is not None else ""
        lines.append(f"{t['n']}. [{t['status']}] {t['title']} ({t['attempts']} attempt(s){extra})")
        if t["status"] == "blocked" and t.get("problems"):
            lines.append("   problems: " + " | ".join(p[:300] for p in t["problems"]))
    if st.get("report"):
        lines.append(f"Report: {st['report']}")
    return "\n".join(lines)


# ── the loop ─────────────────────────────────────────────────────────────────
def _loop_safe(d: Path):
    with ccf._busy_lock:
        ccf._busy.add(str(d))  # cc_task must not touch the repo while a build runs
    try:
        _run_tasks(d)
    except Exception as e:
        logger.exception("build loop crashed")
        st = load_state(d) or {}
        if st:
            st["state"] = "paused"
            _log(st, f"Build crashed: {e}")
            save_state(d, st)
        _notify(st.get("name", d.name), f"Build paused after an error: {e}")
    finally:
        with ccf._busy_lock:
            ccf._busy.discard(str(d))


def _run_tasks(d: Path):
    budget = settings()["max_cost_usd_project"]
    main = _base_branch(d, load_state(d))
    while True:
        st = load_state(d)
        todo = [t for t in st["tasks"] if t["status"] in ("pending", "in_progress")]
        if not todo:
            if _final_pass(d, st):
                continue  # gaps were added as new tasks
            return
        flag = _control.pop(str(d), None)
        if flag:
            st["state"] = "paused" if flag == "pause" else "stopped"
            _log(st, f"Build {st['state']} by the user.")
            save_state(d, st)
            return
        if st["cost"] >= budget:
            _block(d, st, None, f"Project budget of ${budget:.2f} reached (spent ${st['cost']:.2f}).")
            return
        t = todo[0]
        t["status"] = "in_progress"
        _log(st, f"Task {t['n']}: {t['title']}")
        save_state(d, st)
        _mirror_status(st, t, "in_progress")

        branch = f"mayday/task-{t['n']}"
        ccf._git(d, "checkout", "-q", "-B", branch)
        task_text = f"Task {t['n']}/{len(st['tasks'])}: {t['title']}\n{t['description']}"
        r = ccf.run_attempts(st["name"], d, task_text, t["checks"], judge=judge, detached=True,
                             budget_usd=budget - st["cost"])

        st = load_state(d)  # re-read: feedback may have added tasks meanwhile
        t = next(x for x in st["tasks"] if x["n"] == t["n"])
        t.update(attempts=t["attempts"] + r.attempts, cost=round(t["cost"] + r.cost, 4), score=r.score,
                 summary=r.result[:2000], problems=r.problems[:5])
        st["cost"] = round(st["cost"] + r.cost, 4)
        ccf._record_cost({"id": st.get("project_id")}, r.cost)

        if r.passed:
            ccf.commit(d, f"task {t['n']}: {t['title']}")
            if not (ccf._git_ok(d, "checkout", "-q", main) and ccf._git_ok(d, "merge", "-q", "--ff-only", branch)):
                ccf._git(d, "checkout", "-q", main)
                _block(d, st, t, f"task passed but merging {branch} into {main} failed; the work is kept on {branch}")
                return
            ccf._git(d, "branch", "-q", "-D", branch)
            t["status"] = "completed"
            _log(st, f"Task {t['n']} passed" + (f" (score {r.score:.0f}/10)" if r.score is not None else "")
                 + (f"; {r.note}" if r.note else "") + ". " + ccf.push_safely(d))
            save_state(d, st)
            _mirror_status(st, t, "completed", r.result[:500])
            continue
        # failed or stopped: keep the attempt on its branch for inspection, main stays clean
        ccf.commit(d, f"WIP (not passed) task {t['n']}: {t['title']}")
        ccf._git(d, "checkout", "-q", main)
        if claude_worker.was_stopped(d) or _control.pop(str(d), None) == "stop":
            t["status"] = "pending"
            st["state"] = "stopped"
            _log(st, "Stopped by the user; the unfinished attempt is on branch " + branch)
            save_state(d, st)
            return
        _block(d, st, t, "; ".join(p[:300] for p in r.problems) or "task failed")
        return


def _block(d: Path, st: dict, t: dict | None, why: str):
    if t:
        t["status"] = "blocked"
        _mirror_status(st, t, "blocked", why[:500])
    st["state"] = "blocked"
    _log(st, f"Blocked: {why[:300]}")
    save_state(d, st)
    _notify(st["name"], f"Build needs you: {why[:180]}. Options: retry with a hint (cc_feedback), skip, or stop.")


def _final_pass(d: Path, st: dict) -> bool:
    """All tasks done: re-run every check on main, review against the spec. True if gap tasks were added."""
    checks = list(dict.fromkeys(c for t in st["tasks"] for c in t["checks"]))
    failed = [c for c in checks if not ccf._run_check(d, c)[0]]
    try:
        files = ccf._git(d, "ls-files")[:6000]
        spec = (d / "spec.md").read_text(encoding="utf-8")[:8000] if (d / "spec.md").exists() else st["vision"]
        v = llm_json(FINAL_SYSTEM, f"Spec:\n{spec}\n\nFiles:\n{files}\n\nFailing checks: {failed or 'none'}\n"
                                   f"Task summaries:\n" + "\n".join(f"- {t['title']}: {t['summary'][:300]}"
                                                                     for t in st["tasks"]))
    except Exception as e:
        v = {"meets_spec": not failed, "gaps": [], "report": f"All {len(st['tasks'])} tasks passed. "
                                                             f"(Final review unavailable: {e.__class__.__name__}.)"}
    gaps = [g for g in (v.get("gaps") or []) if isinstance(g, dict) and g.get("title")][:4]
    if failed and not gaps:
        gaps = [{"title": "Fix failing checks", "description": "These checks fail on main: " + ", ".join(failed),
                 "checks": failed}]
    if gaps and not st.get("extra_round_used"):
        st["extra_round_used"] = True
        n = len(st["tasks"])
        st["tasks"] += [_new_task(n + i + 1, {"title": str(g["title"]), "description": str(g.get("description") or g["title"]),
                                              "checks": g.get("checks") or []}) for i, g in enumerate(gaps)]
        _log(st, f"Final review found {len(gaps)} gap(s); one extra round added.")
        _mirror_new_tasks(st)
        save_state(d, st)
        return True
    st["state"] = "done"
    st["report"] = str(v.get("report") or "")
    if failed:
        st["report"] += f" Still failing: {', '.join(failed)}."
    _log(st, "Build finished.")
    save_state(d, st)
    _notify(st["name"], f"Build finished (${st['cost']:.2f}). {st['report'][:160]}")
    _learn(st, None)
    return False


# ── side channels (best-effort) ──────────────────────────────────────────────
def _notify(name: str, body: str):
    try:
        from backend.core.scheduler import get_scheduler
        get_scheduler().fire_notification(title=f"Claude Code: {name}", body=body, category="event_reminder")
    except Exception:
        logger.debug("notify failed", exc_info=True)


def _learn(st: dict, feedback: str | None):
    """Brain: remember what the user asked for and accepted, so the next spec fits better."""
    try:
        from backend.memory.memory_tools import remember
        if feedback:
            remember("user", "gave build feedback", f"{st['name']}: {feedback[:300]}", context="claude code build")
        else:
            remember("user", "accepted build", f"{st['name']}: {st['vision'][:300]}", context="claude code build")
    except Exception:
        logger.debug("brain learn failed", exc_info=True)


def recall_prefs(vision: str) -> str:
    try:
        from backend.memory.memory_tools import recall
        return str(recall(f"preferences stack design style {vision[:200]}"))[:2000]
    except Exception:
        return ""


def _mirror_new_tasks(st: dict):
    try:
        from backend.core.project_store import get_project_store
        store = get_project_store()
        for t in st["tasks"]:
            if not t.get("store_task_id") and st.get("project_id"):
                made = store.add_task(st["project_id"], t["title"], type="build", description=t["description"],
                                      force=True, owner="mayday", confirmed=True)
                t["store_task_id"] = (made or {}).get("id")
    except Exception:
        logger.debug("task mirror failed", exc_info=True)


def _mirror_status(st: dict, t: dict, status: str, result: str = ""):
    try:
        from backend.core.project_store import get_project_store
        if st.get("project_id") and t.get("store_task_id"):
            get_project_store().update_task_status(st["project_id"], t["store_task_id"], status, result)
    except Exception:
        logger.debug("status mirror failed", exc_info=True)
