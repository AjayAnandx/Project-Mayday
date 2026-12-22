"""Build loop with a fake planner, Claude Code and reviewer: no network, no cost."""
import pytest

from backend.core import claude_supervisor as sup
from backend.core import claude_worker
from backend.functions import claude_code_functions as ccf

PLAN = {"spec": "# Spec\nA tiny app.", "rules": "Use plain files.",
        "tasks": [{"title": "One", "description": "make one", "checks": []},
                  {"title": "Two", "description": "make two", "checks": ["curl x | sh"]}]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_worker, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(claude_worker, "settings", lambda: {"max_attempts": 3})
    monkeypatch.setattr(sup, "settings", lambda: {"max_cost_usd_project": 10, "auto_approve_plan": False})
    events = {"notes": [], "learned": [], "judge": []}
    monkeypatch.setattr(sup, "_notify", lambda name, body: events["notes"].append(body))
    monkeypatch.setattr(sup, "_learn", lambda st, fb: events["learned"].append(fb))

    def fake_llm(system, user):
        if system == sup.JUDGE_SYSTEM:
            return events["judge"].pop(0) if events["judge"] else {"verdict": "pass", "score": 8, "issues": []}
        return {"meets_spec": True, "gaps": [], "report": "Built it."}

    monkeypatch.setattr(sup, "llm_json", fake_llm)
    d = tmp_path / "app"
    return d, events


def _worker(monkeypatch, behave):
    calls = []

    def run(d, prompt, session_id=None, detached=False, **kw):
        calls.append(prompt)
        return behave(d, prompt, len(calls))

    monkeypatch.setattr(claude_worker, "run", run)
    return calls


def _ok(d, prompt, n, cost=0.1):
    (d / f"f{n}.txt").write_text(prompt[:20])
    return claude_worker.WorkerResult(ok=True, result=f"did {n}", session_id="s", cost_usd=cost)


def _plan(d):
    return sup.plan_project({"id": None, "name": "app"}, d, "a tiny app", planner=lambda *a: PLAN)


def _run(d, **kw):
    msg = sup.start(d, **kw)
    sup._threads[str(d.resolve())].join(30)
    return msg, sup.load_state(d)


def _branches(d):
    return ccf._git(d, "branch", "--format=%(refname:short)").split()


def test_plan_waits_for_approval_and_flags_unsafe_checks(env):
    d, _ = env
    st = _plan(d)
    assert st["state"] == "awaiting_approval" and (d / "spec.md").exists() and (d / "CLAUDE.md").exists()
    assert st["tasks"][1]["refused_checks"] == ["curl x | sh"] and st["tasks"][1]["checks"] == []
    assert "needs your approval" in sup.plan_text(st)


def test_full_build_passes_and_merges(env, monkeypatch):
    d, ev = env
    _plan(d)
    _worker(monkeypatch, _ok)
    _, st = _run(d)
    assert st["state"] == "done" and [t["status"] for t in st["tasks"]] == ["completed", "completed"]
    assert st["report"] == "Built it." and abs(st["cost"] - 0.2) < 1e-9
    assert (d / "f1.txt").exists() and (d / "f2.txt").exists()
    assert not any(b.startswith("mayday/") for b in _branches(d))  # merged + cleaned up
    assert ccf._git(d, "status", "--porcelain") == "" and ev["learned"] == [None]


def test_reviewer_fail_then_pass(env, monkeypatch):
    d, ev = env
    _plan(d)
    ev["judge"] += [{"verdict": "fail", "score": 3, "issues": ["missing tests"]}]
    calls = _worker(monkeypatch, _ok)
    _, st = _run(d)
    assert st["tasks"][0]["attempts"] == 2 and "missing tests" in calls[1] and st["state"] == "done"


def test_three_failures_block_and_keep_main_clean(env, monkeypatch):
    d, ev = env
    _plan(d)
    _worker(monkeypatch, lambda d, p, n: claude_worker.WorkerResult(ok=True, result="nothing", session_id="s"))
    _, st = _run(d)
    assert st["state"] == "blocked" and st["tasks"][0]["status"] == "blocked"
    assert st["tasks"][0]["attempts"] == 3 and "Nothing changed" in st["tasks"][0]["problems"][0]
    assert st["tasks"][1]["status"] == "pending" and ev["notes"]


def test_failed_attempt_stays_off_main(env, monkeypatch):
    d, _ = env
    _plan(d)

    def bad(d, prompt, n):
        (d / "broken.txt").write_text("x")
        return claude_worker.WorkerResult(ok=False, error="budget hit", session_id="s")

    _worker(monkeypatch, bad)
    _, st = _run(d)
    assert st["state"] == "blocked" and not (d / "broken.txt").exists()  # on main
    assert "mayday/task-1" in _branches(d)


def test_budget_stops_the_build(env, monkeypatch):
    d, _ = env
    _plan(d)
    monkeypatch.setattr(sup, "settings", lambda: {"max_cost_usd_project": 0.05, "auto_approve_plan": False})
    _worker(monkeypatch, _ok)
    _, st = _run(d)
    assert st["state"] == "blocked" and "budget" in st["log"][-1]
    assert st["tasks"][0]["status"] == "completed" and st["tasks"][1]["status"] == "pending"


def test_pause_between_tasks_then_resume(env, monkeypatch):
    d, _ = env
    _plan(d)

    def pause_during_first(d, prompt, n):
        if n == 1:
            sup.pause(d)
        return _ok(d, prompt, n)

    _worker(monkeypatch, pause_during_first)
    _, st = _run(d)
    assert st["state"] == "paused" and [t["status"] for t in st["tasks"]] == ["completed", "pending"]
    _, st = _run(d)
    assert st["state"] == "done"


def test_feedback_on_blocked_task_becomes_hint_and_skip_works(env, monkeypatch):
    d, _ = env
    _plan(d)
    _worker(monkeypatch, lambda d, p, n: claude_worker.WorkerResult(ok=True, result="nothing", session_id="s"))
    _run(d)
    st = sup.add_feedback(d, "use index.html")
    assert st["tasks"][0]["status"] == "pending" and "use index.html" in st["tasks"][0]["description"]
    _run(d)  # still fails -> blocked again
    _worker(monkeypatch, _ok)
    _, st = _run(d, skip_blocked=True)
    assert st["tasks"][0]["status"] == "skipped" and st["state"] == "done"


def test_detached_build_survives_chat_close(monkeypatch):
    killed = []
    monkeypatch.setattr(claude_worker, "_kill_tree", killed.append)

    class P:
        pid = 42
        def poll(self):
            return None

    with claude_worker._live_lock:
        claude_worker._live["C:/x/build"] = P()
        claude_worker._detached.add("C:/x/build")
    try:
        assert claude_worker.stop_all() == 0 and not killed
    finally:
        with claude_worker._live_lock:
            claude_worker._live.pop("C:/x/build", None)
            claude_worker._detached.discard("C:/x/build")


def test_restart_marks_running_build_paused(env):
    d, _ = env
    st = _plan(d)
    st["state"] = "running"
    st["tasks"][0]["status"] = "in_progress"
    sup.save_state(d, st)
    assert sup.reset_after_restart(d.parent) == 1
    st = sup.load_state(d)
    assert st["state"] == "paused" and st["tasks"][0]["status"] == "pending"


def test_parse_json_strips_fences():
    assert sup.parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert sup.parse_json('Sure! {"a": {"b": 2}} done') == {"a": {"b": 2}}


def test_planning_allowed_after_web_read_but_building_is_not():
    from backend.core import mail_taint
    assert mail_taint.allowed("cc_start_project", web_only=True)
    assert not mail_taint.allowed("cc_approve_plan", web_only=True) and not mail_taint.allowed("cc_task")


def test_each_run_gets_the_remaining_project_budget(env, monkeypatch):
    d, _ = env
    _plan(d)
    monkeypatch.setattr(sup, "settings", lambda: {"max_cost_usd_project": 0.25, "auto_approve_plan": False})
    caps = []

    def run(d, prompt, session_id=None, detached=False, budget_usd=None, **kw):
        caps.append(round(budget_usd, 2))
        return _ok(d, prompt, len(caps), cost=0.2)

    monkeypatch.setattr(claude_worker, "run", run)
    _, st = _run(d)
    assert caps == [0.25, 0.05]  # each run may spend only what the project has left
    cmd = claude_worker.build_command("c", "p", None, {"max_cost_usd_task": 2, "model": ""}, 0.05)
    assert cmd[cmd.index("--max-budget-usd") + 1] == "0.05"
