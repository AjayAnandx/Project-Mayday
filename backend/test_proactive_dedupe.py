"""Fix 3: one goal = one key. Rewording, or a longer cooldown, must not bring the same toast back,
and two declines (that the user actually saw) stop it for good."""
from datetime import datetime, timedelta, timezone

import pytest

from backend.brain import intents as it
from backend.brain import ledger, proactive as pr
from backend.test_brain_proactive import NOON, cand, env, kg  # noqa: F401  (env is the shared autouse fixture)


def _goal(**kw):
    return cand(type="intent_prereqs", dedupe="goal-1", cooldown_hours=72, max_declines=2, mode="framing",
                options=[{"label": "Add it", "action": None}, {"label": "Not needed", "action": None}], **kw)


@pytest.fixture
def clock(monkeypatch):
    t = {"now": datetime.now(timezone.utc)}
    monkeypatch.setattr(pr, "_now", lambda: t["now"])
    monkeypatch.setattr(ledger, "_now", lambda: t["now"].isoformat())   # rows are stamped with the same clock
    return t


def _outcome(sid, outcome, seen=True):
    if seen:
        ledger.mark_seen(sid)
    ledger.resolve_suggestion(sid, outcome)


def test_intent_key_is_the_goal_not_the_wording(monkeypatch):
    it.update([{"goal": "Pitch prep", "p": 0.9, "evidence": [], "implies": ["slide deck", "travel booked"],
                "horizon": (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d")}])
    monkeypatch.setattr("backend.core.planner_store.get_planner", lambda: type("P", (), {"all_items": lambda s: []})())
    first = it.candidates()[0]
    it.update([{"goal": "Pitch prep", "p": 0.9, "evidence": [], "implies": ["slides finished", "book the flight"],
                "horizon": (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d")}])
    second = it.candidates()[0]
    assert first["text"] != second["text"]                      # the model reworded the missing items
    assert first["dedupe"] == second["dedupe"]                  # ...but it is the same goal
    assert first["cooldown_hours"] == 72 and first["max_declines"] == 2


def test_reworded_candidate_is_a_duplicate_for_the_whole_cooldown(env, clock):
    assert pr.submit(_goal(text="Do A?"), NOON)["decision"] == "deliver"
    clock["now"] += timedelta(hours=30)
    assert pr.submit(_goal(text="Do A, reworded?"), NOON)["decision"] == "duplicate"     # old key lasted 20 h
    clock["now"] += timedelta(hours=43)                                                  # 73 h after the first
    assert pr.submit(_goal(text="Do A, again?"), NOON)["decision"] != "duplicate"


def _run_one(env, clock, outcome, seen=True):
    out = pr.submit(_goal(text=f"Goal toast {clock['now'].isoformat()}"), NOON)
    assert out["decision"] == "deliver", out
    _outcome(out["suggestion"]["id"], outcome, seen)
    clock["now"] += timedelta(hours=80)


def test_two_declines_stop_it_and_log_one_reason(env, clock):
    _run_one(env, clock, "ignored")
    _run_one(env, clock, "dismissed")
    out = pr.submit(_goal(text="third try"), NOON)
    assert out == {"decision": "thought", "reason": "stopped: declined 2 times"}
    pr.submit(_goal(text="fourth try"), NOON)                    # same cooldown: no new row per run
    rows = kg()._store._rows("SELECT reason FROM candidates WHERE decision='thought' AND reason LIKE 'stopped:%'")
    assert len(rows) == 1
    assert len(env["sched"].sent) == 2                           # nothing new was shown


def test_unseen_does_not_count_toward_the_limit(env, clock):
    _run_one(env, clock, "ignored")
    _run_one(env, clock, "unseen", seen=False)                   # nobody saw it
    _run_one(env, clock, "unseen", seen=False)
    assert pr.submit(_goal(text="try again"), NOON)["decision"] == "deliver"


def test_accepting_is_not_a_decline_and_other_goals_are_unaffected(env, clock):
    _run_one(env, clock, "ignored")                              # decline 1
    _run_one(env, clock, "accepted")                             # not a decline
    assert pr.submit(_goal(text="still allowed"), NOON)["decision"] == "deliver"   # 1 decline < limit 2
    clock["now"] += timedelta(hours=80)
    _run_one(env, clock, "ignored")                              # decline 2
    assert pr.submit(_goal(text="now stopped"), NOON)["decision"] == "thought"
    other = cand(type="intent_prereqs", dedupe="goal-2", cooldown_hours=72, max_declines=2, text="other goal")
    assert pr.submit(other, NOON)["decision"] == "deliver"       # a different goal is untouched


def test_candidates_without_the_new_fields_behave_as_before(env, clock):
    assert pr.submit(cand(text="plain"), NOON)["decision"] == "deliver"
    clock["now"] += timedelta(hours=21)
    assert pr.submit(cand(text="plain"), NOON)["decision"] != "duplicate"      # the 20 h default
