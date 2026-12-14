"""A4: quiet surfaces (chips and the ready-for-you tray), edit-before-approve, the reminder action, the ledgered nudge."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.brain import ledger, proactive as pr, proactive_health as ph
from backend.test_brain_proactive import NOON, cand, env, kg  # noqa: F401  (env: shared autouse fixture)


def quiet(surface, **kw):
    return cand(**{"surface": surface, "text": "Plan the week?", "why": "You asked for a weekly review on Friday.", **kw})


def _channels():
    return [r["channel"] for r in kg()._store._rows("SELECT channel FROM suggestions ORDER BY ts")]


# ── gates ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("surface", ["chip", "tray"])
def test_a_quiet_surface_never_pops_up_and_records_its_channel(env, surface):
    out = pr.submit(quiet(surface), NOON)
    assert out["decision"] == "deliver" and env["sched"].sent == [] and _channels() == [surface]


def test_quiet_surfaces_ignore_focus_closed_window_quiet_hours_and_the_budget(env, monkeypatch):
    env["timing"].focus = {"category": "code", "since": datetime.now(timezone.utc) - timedelta(minutes=40)}
    monkeypatch.setattr(pr, "_ui_reachable", lambda: False)
    for i in range(8):                                                   # the balanced dial's budget is 3
        assert pr.submit(quiet("chip", text=f"Chip {i}?"), datetime(2026, 11, 20, 23, 30))["decision"] == "deliver"
    assert pr._shown_today(urgent=False) == 0                            # chips used no budget
    assert pr.submit(cand(text="A toast?", why="You asked for a weekly review on Friday."), NOON)["decision"] == "defer"


def test_chips_do_not_eat_the_toast_budget(env):
    for i in range(6):
        pr.submit(quiet("tray", text=f"Draft {i}?"), NOON)
    for i in range(3):
        assert pr.submit(cand(text=f"Toast {i}?", why="You asked for a weekly review on Friday."), NOON)["decision"] == "deliver"
    assert len(env["sched"].sent) == 3


def test_a_type_the_user_keeps_declining_stays_out_of_the_chip_bar_too(env):
    env["settings"]["min_sample"] = 1.1                                  # no sampled acceptance can reach this
    assert pr.submit(quiet("chip"), NOON)["decision"] == "digest"


def test_urgent_is_always_a_toast(env):
    out = pr.submit(quiet("chip", urgency="urgent", text="Leave now"), NOON)
    assert out["decision"] == "deliver" and len(env["sched"].sent) == 1 and _channels() == ["toast"]


# ── listing, editing, approving ──────────────────────────────────────────────

def _client():
    from backend.api import brain
    app = FastAPI()
    app.include_router(brain.router)
    return TestClient(app)


def _task_draft(**kw):
    return quiet("tray", type="email_request", text='Add "Report" to your Planner (due 2026-12-04)?',
                 action={"kind": "planner_create_task", "payload": {"title": "Report", "due_at": "2026-12-04"}}, **kw)


def test_lists_show_only_open_unexpired_items_of_their_own_channel(env):
    pr.submit(quiet("chip", text="A chip?"), NOON)
    done = pr.submit(_task_draft(), NOON)
    gone = pr.submit(quiet("tray", text="Old draft?", expires_in_min=1), NOON)
    kg()._store._conn.execute("UPDATE suggestions SET expires_at=? WHERE id=?",
                              ((datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(), gone["suggestion"]["id"]))
    c = _client()
    assert [x["text"] for x in c.get("/api/brain/chips").json()["chips"]] == ["A chip?"]
    tray = c.get("/api/brain/tray").json()["tray"]
    assert [x["id"] for x in tray] == [done["suggestion"]["id"]]
    assert tray[0]["editable"] == {"title": "Report", "due_at": "2026-12-04"} and tray[0]["has_action"] is True
    c.post(f"/api/brain/suggestions/{done['suggestion']['id']}/dismissed")
    assert c.get("/api/brain/tray").json()["tray"] == []                 # answered items leave the tray


def test_approve_runs_the_draft_as_is(env):
    out = pr.submit(_task_draft(), NOON)
    r = _client().post(f"/api/brain/suggestions/{out['suggestion']['id']}/accepted").json()
    assert r["result"]["done"] and [i["title"] for i in env["planner"].items.values()] == ["Report"]


def test_edit_then_approve_runs_the_edited_version_and_records_edited(env):
    out = pr.submit(_task_draft(), NOON)
    sid = out["suggestion"]["id"]
    r = _client().post(f"/api/brain/suggestions/{sid}/edit",
                       json={"changes": {"title": "Quarterly report", "due_at": "2026-12-05", "evil": "x"}}).json()
    assert r["result"]["done"]
    [item] = env["planner"].items.values()
    assert item["title"] == "Quarterly report" and item["due_at"] == "2026-12-05" and "evil" not in item
    assert kg()._store._rows("SELECT outcome FROM suggestions WHERE id=?", (sid,))[0]["outcome"] == "edited"


def test_nothing_to_edit_on_an_informational_chip(env):
    out = pr.submit(quiet("chip", chat_prompt="Remove it from my Planner", action=None), NOON)
    assert pr.apply_edit(out["suggestion"]["id"], {"title": "x"}) is False
    assert _client().post(f"/api/brain/suggestions/{out['suggestion']['id']}/edit", json={"changes": {"title": "x"}}).status_code == 400
    assert pr.apply_edit("g_missing", {"title": "x"}) is False


def test_seen_receipts_work_for_chips_too(env):
    out = pr.submit(quiet("chip"), NOON)
    sid = out["suggestion"]["id"]
    assert ledger.mark_seen(sid)
    kg()._store._conn.execute("UPDATE suggestions SET expires_at=? WHERE id=?",
                              ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(), sid))
    ledger.expire_suggestions()
    assert kg()._store._rows("SELECT outcome FROM suggestions WHERE id=?", (sid,))[0]["outcome"] == "ignored"


# ── the new action and the ledgered nudge ────────────────────────────────────

def test_add_reminder_action_executes_and_undoes(env):
    act = pr.execute("planner_add_reminder", {"title": "Call the bank", "due_at": "2026-11-30T10:00"},
                     mode="approved", why="w", evidence=[])
    [item] = env["planner"].items.values()
    assert item["kind"] == "reminder" and item["due_at"] == "2026-11-30T10:00"
    assert pr.undo(act["id"]) and env["planner"].items == {}


def test_auto_nudge_draft_goes_through_the_ledger(env, monkeypatch):
    from backend.core import scheduler
    calls = []

    def fake(item_id, automatic=False):
        calls.append((item_id, automatic))
        return {"drafted": True, "draft_id": "d1"}
    monkeypatch.setattr("backend.core.planner_nudge.draft_nudge", fake)
    assert scheduler._auto_draft_nudge("p1") is True and calls == [("p1", True)]
    [row] = kg()._store._rows("SELECT type, mode, evidence FROM actions")
    assert row["type"] == "planner_nudge_draft" and row["mode"] == "silent_prep" and json.loads(row["evidence"]) == ["p:p1"]


def test_auto_nudge_that_drafts_nothing_is_quiet_and_unledgered(env, monkeypatch):
    from backend.core import scheduler
    monkeypatch.setattr("backend.core.planner_nudge.draft_nudge",
                        lambda item_id, automatic=False: {"drafted": False, "reason": "recently chased"})
    assert scheduler._auto_draft_nudge("p1") is False
    assert kg()._store._rows("SELECT id FROM actions") == []


# ── health numbers ignore what never interrupts ──────────────────────────────

def test_chips_are_not_deep_focus_interruptions_or_budget_use(env):
    def row(channel, focus):
        cid = "k_" + channel
        kg()._store._insert("candidates", {"id": cid, "ts": datetime.now(timezone.utc).isoformat(), "type": "t", "source": "s",
                                           "text": "x", "why": "w", "evidence": "[]", "gates": json.dumps({"G2": {"focus": focus}}),
                                           "decision": "deliver", "reason": "", "compartment": None})
        kg()._store._insert("suggestions", {"id": "g_" + channel, "candidate_id": cid, "ts": datetime.now(timezone.utc).isoformat(),
                                            "type": "t", "mode": "nudge", "channel": channel, "text": "x", "why": "w",
                                            "expires_at": None, "outcome": None, "outcome_at": None, "latency_s": None,
                                            "compartment": None, "seen_at": None})
    row("chip", True)
    row("tray", True)
    m = {x["key"]: x for x in ph.compute(7)["metrics"]}
    assert m["deep_focus_interruptions"]["value"] == 0 and m["unprompted_per_day"]["value"] == 0
    row("toast", True)
    m = {x["key"]: x for x in ph.compute(7)["metrics"]}
    assert m["deep_focus_interruptions"]["value"] == 1 and m["unprompted_per_day"]["value"] == 1
