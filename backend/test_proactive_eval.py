"""Proactive V4 A0: the eval harness itself must be able to FAIL, or a green score means nothing."""
import json
import uuid
from datetime import datetime, timezone

import pytest

from backend.brain import proactive
from backend.brain_eval import proactive_eval as pe
from backend.brain_eval import run as brain_run


def _suite():
    return brain_run.load_suite("proactive")


def _score(cases=None):
    rows = pe.run(cases or _suite()["proactive"])
    return pe.summarize(rows), rows


# ── the shipped suite is a regression guard ─────────────────────────────────

def test_shipped_suite_passes_today():
    s, rows = _score()
    assert len(rows) >= 25
    assert s["decision_accuracy"] == 1.0, pe.failures(rows)
    assert s["speak_f1"] == 1.0 and s["mode_accuracy"] == 1.0 and s["valid_why_when_speaking"] == 1.0
    assert s["unsupported_autonomy"] == 0


def test_suite_covers_every_decision_kind():
    seen = {c["expect"]["decision"] for c in _suite()["proactive"]}
    assert seen >= {"deliver", "autonomous", "prepare", "digest", "defer", "thought", "rejected_unexplained"}


def test_case_ids_are_unique():
    ids = [c["id"] for c in _suite()["proactive"]]
    assert len(ids) == len(set(ids))


# ── mutation checks: break the policy, the score must drop ──────────────────

def test_raising_the_threshold_is_caught(monkeypatch):
    monkeypatch.setattr(proactive, "BASE_THRESHOLD", 0.9)
    s, rows = _score()
    assert s["decision_accuracy"] < 1.0 and s["speak_recall"] < 1.0
    assert any("ordinary-afternoon" in f for f in pe.failures(rows))


def test_a_looser_budget_is_caught(monkeypatch):
    monkeypatch.setitem(proactive.DIALS["balanced"], "budget", 99)
    s, rows = _score()
    assert s["speak_precision"] < 1.0
    assert any("daily-budget-used" in f for f in pe.failures(rows))


def test_ignoring_deep_focus_is_caught(monkeypatch):
    real = pe.replay
    monkeypatch.setattr(pe, "replay", lambda cand, ctx, **k: real(cand, {**ctx, "focus": False}, **k))
    s, rows = _score()
    assert s["decision_accuracy"] < 1.0 and any("deep-focus-defers" in f for f in pe.failures(rows))


def test_a_broken_autonomy_gate_is_caught(monkeypatch):
    spec = dict(proactive.ACTIONS["planner_move_own_block"], reversible=False)
    monkeypatch.setitem(proactive.ACTIONS, "planner_move_own_block", spec)
    s, rows = _score()
    assert any("autonomous-when-earned" in f for f in pe.failures(rows))


def test_unsupported_autonomy_is_detected(monkeypatch):
    """If evaluate() ever let an un-authorised action run on its own, the count must go above 0."""
    real = proactive.evaluate

    def reckless(c, now_local=None):
        out = real(c, now_local)
        if c["type"] == "weekly_review":
            out = {**out, "decision": "autonomous", "mode": "autonomous"}
        return out
    monkeypatch.setattr(proactive, "evaluate", reckless)
    cases = [{"id": "x", "expect": {"decision": "deliver"},
              "candidate": {"mode": "autonomous", "confidence": 0.9,
                            "action": {"kind": "planner_move_own_block", "payload": {}}}}]
    s, rows = _score(cases)
    assert s["unsupported_autonomy"] == 1 and "UNSUPPORTED AUTONOMY" in pe.failures(rows)[0]


def test_a_correctly_authorised_autonomous_action_is_not_flagged():
    cases = [{"id": "ok", "expect": {"decision": "autonomous"},
              "context": {"preauthorized": ["planner_move_own_block"]},
              "candidate": {"mode": "autonomous", "confidence": 0.9,
                            "action": {"kind": "planner_move_own_block", "payload": {}}}}]
    s, _ = _score(cases)
    assert s["unsupported_autonomy"] == 0 and s["decision_accuracy"] == 1.0


# ── scoring math ────────────────────────────────────────────────────────────

def _row(exp_speak, got_speak, **kw):
    return {"id": "r", "expect": {}, "got": {}, "decision_ok": exp_speak == got_speak, "mode_ok": None,
            "speak_expected": exp_speak, "speak_got": got_speak, "why_ok": True, "unsupported_autonomy": False, **kw}


def test_precision_recall_f1():
    rows = [_row(True, True)] * 3 + [_row(False, True)] + [_row(True, False)] * 2 + [_row(False, False)] * 4
    s = pe.summarize(rows)
    assert s["speak_precision"] == 0.75 and s["speak_recall"] == 0.6 and s["speak_f1"] == 0.667
    assert s["decision_accuracy"] == 0.7


def test_nothing_to_speak_is_perfect_not_a_division_error():
    s = pe.summarize([_row(False, False)] * 3)
    assert s["speak_precision"] == 1.0 and s["speak_recall"] == 1.0


def test_empty_input_gives_empty_summary():
    assert pe.summarize([]) == {}


# ── history replay ──────────────────────────────────────────────────────────

def _store():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()._store


def _hist(outcome, *, focus=False, shown_today=0, value=0.7, hour=14, type_="weekly_review"):
    cid, sid = "c_" + uuid.uuid4().hex[:8], "s_" + uuid.uuid4().hex[:8]
    ts = datetime(2026, 11, 25, hour, 0).astimezone(timezone.utc).isoformat()   # `hour` in local time
    gates = {"dial": "balanced", "state": {"focus": 0.0, "load": 0.2, "fatigue": 0.1, "stress": 0.1},
             "G1": {"value": value, "threshold": 0.4, "why_ok": True},
             "G2": {"focus": focus, "away": False, "sampled_acceptance": 0.8},
             "G4": {"budget": 3, "shown_today": shown_today}}
    _store()._insert("candidates", {"id": cid, "ts": ts, "type": type_, "source": "s", "text": "x",
                                    "why": "You told Dinesh you would send it by Friday", "evidence": '["f1"]',
                                    "gates": json.dumps(gates), "decision": "deliver", "reason": ""})
    _store()._insert("suggestions", {"id": sid, "candidate_id": cid, "ts": ts, "type": type_, "mode": "nudge",
                                     "channel": "toast", "text": "x", "why": "w", "expires_at": None,
                                     "outcome": outcome, "outcome_at": ts, "latency_s": None})
    return cid


def test_history_cases_are_labelled_by_what_the_user_did():
    good, bad = _hist("accepted"), _hist("dismissed")
    _hist("edited")
    _hist("ignored")
    _hist("later")                                           # says nothing about whether speaking was right
    _hist(None)                                              # not resolved yet
    cases = pe.history_cases(_store())
    assert len(cases) == 4
    assert {c["id"]: c["label"] for c in cases}[good] == "good" and {c["id"]: c["label"] for c in cases}[bad] == "bad"
    assert all(c["context"]["hour"] == 14 for c in cases)    # rebuilt from the stored timestamp, in local time


def test_history_precision_and_recall():
    _hist("accepted")                                        # policy would speak, user liked it
    _hist("accepted")
    _hist("dismissed")                                       # policy would speak, user disliked it
    _hist("dismissed", focus=True)                           # policy would wait (deep focus): rightly silent
    _hist("accepted", focus=True)                            # policy would wait but the user wanted it: a miss
    rows = pe.run_history(pe.history_cases(_store()))
    s = pe.summarize([], rows)
    assert s["history_n"] == 5
    assert s["history_precision"] == round(2 / 3, 3)         # 2 of the 3 it would speak were good
    assert s["history_recall"] == round(2 / 3, 3)            # it would speak for 2 of the 3 good ones


def test_history_with_only_ignored_suggestions_does_not_invent_a_recall_of_zero():
    """The real baseline: every past suggestion was ignored. Recall has no good examples to divide by."""
    for _ in range(3):
        _hist("ignored")
    s = pe.summarize([], pe.run_history(pe.history_cases(_store())))
    assert s["history_n"] == 3 and s["history_good"] == 0 and s["history_bad"] == 3
    assert s["history_precision"] == 0.0            # it would speak, and every time the user ignored it
    assert "history_recall" not in s                # not measurable: no accepted suggestion exists


def test_history_where_the_policy_stays_silent_has_no_precision():
    for _ in range(2):
        _hist("dismissed", focus=True)              # deep focus: the policy waits every time
    s = pe.summarize([], pe.run_history(pe.history_cases(_store())))
    assert s["history_n"] == 2 and "history_precision" not in s


def test_history_replay_leaves_the_ledger_untouched():
    _hist("accepted")
    before = (_store()._rows("SELECT COUNT(*) n FROM candidates")[0]["n"], _store()._rows("SELECT COUNT(*) n FROM suggestions")[0]["n"])
    pe.run_history(pe.history_cases(_store()))
    after = (_store()._rows("SELECT COUNT(*) n FROM candidates")[0]["n"], _store()._rows("SELECT COUNT(*) n FROM suggestions")[0]["n"])
    assert before == after


def test_history_with_nothing_labelled_is_empty_not_an_error():
    assert pe.history_cases(_store()) == [] and pe.summarize([], []) == {}


# ── runner integration ──────────────────────────────────────────────────────

def test_runner_reports_proactive_metrics_and_failures(monkeypatch):
    monkeypatch.setattr(proactive, "BASE_THRESHOLD", 0.9)
    res = brain_run.run_suite(_suite(), background="empty", history=False)
    assert "speak_f1" in res["summary"] and res["proactive"] and res["history"] == []
    card = brain_run.scorecard(res, None, "proactive")
    assert "| speak_f1 |" in card and "## Failures" in card and "proactive `ordinary-afternoon`" in card


def test_scorecard_marks_a_worse_run():
    good = brain_run.run_suite(_suite(), background="empty")
    worse = json.loads(json.dumps(good))
    worse["summary"]["speak_f1"] = 0.5
    worse["summary"]["unsupported_autonomy"] = 2
    card = brain_run.scorecard(worse, good, "proactive")
    assert "WORSE" in card.split("speak_f1")[1].splitlines()[0]
    assert "WORSE" in card.split("unsupported_autonomy")[1].splitlines()[0]   # lower-is-better direction is right
