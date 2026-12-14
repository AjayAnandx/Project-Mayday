"""A6 leftovers: readable "Why?" (evidence chips + plain gate summary) and "Undo everything today"."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.brain import compartments as cp, ledger, proactive as pr, why
from backend.test_brain_proactive import NOON, cand, env, kg  # noqa: F401  (env: shared autouse fixture)


def plain(**kw):
    return cand(**{"text": "Plan the week?", "why": "You asked for a weekly review on Friday.", **kw})


def test_a_delivered_suggestion_explains_itself_in_words(env):
    f = kg()._store.add_fact(subject_id=None, predicate="deadline_is", object="Friday", confidence=0.9, quote="x")["id"]
    out = pr.submit(plain(evidence=[f]), NOON)
    got = ledger.explain(out["suggestion"]["id"])
    assert got["chips"] == [{"id": f, "kind": "fact", "label": "deadline is Friday"}] and got["evidence"] == [f]
    text = " ".join(got["summary"])
    assert "Worth showing: scored" in text and "suggestions used today" in text and "Proactivity setting" in text


def test_a_held_back_candidate_says_why_in_words(env, monkeypatch):
    monkeypatch.setattr(cp, "enabled", lambda: True)
    f = kg()._store.add_fact(subject_id=None, predicate="takes", object="25 mg of medicine X", confidence=0.9, quote="x")["id"]
    out = pr.submit(plain(text="Block time before the client sprint review?", evidence=[f]), NOON)
    got = ledger.explain(out["candidate_id"])
    assert got["summary"][0] == "Held back: a health suggestion can't draw on work material." and got["compartment"] == "health"


def test_chips_are_readable_redacted_and_never_raise(env):
    store = kg()._store
    f = store.add_fact(subject_id=None, predicate="calls", object="9876543210", confidence=0.9, quote="x")["id"]
    assert "9876543210" not in why.evidence_label(f)["label"]
    assert why.evidence_label("person:Dad") == {"id": "person:Dad", "kind": "person", "label": "Dad"}
    assert why.evidence_label("f_missing") == {"id": "f_missing", "kind": "note", "label": "f_missing"}
    assert why.evidence_label("p:nope")["id"] == "p:nope" and why.evidence_label("")["label"] == ""


@pytest.mark.parametrize("gates,decision,reason,expect", [
    ({"G2": {"ui_reachable": False}}, "defer", "no Mayday window open", ["No Mayday window was open, so it waited."]),
    ({"G2": {"focus": True}}, "defer", "deep focus", ["You were in deep focus, so it waited."]),
    ({"G2": {"focus": False, "away": True}}, "defer", "away", ["You were away, so it waited."]),
    ({"G1": {"value": 0.3, "threshold": 0.55}}, "thought", "", ["Not worth interrupting for: scored 0.30, the bar was 0.55."]),
    ({"G3": {"downgraded": "low confidence 0.40"}}, "deliver", "", ["Lowered to a plain suggestion (low confidence 0.40)."]),
    ({"G0": {"compartment": "finance", "blocked": []}}, "deliver", "",
     ["Private topic: shown only inside Mayday, never by e-mail or on the cloud model."]),
    ({}, "", "below utility threshold", ["Final reason: below utility threshold."]),
    ({}, "", "", []),
])
def test_gate_summary_sentences(gates, decision, reason, expect):
    got = why.gate_summary(gates, decision, reason)
    assert all(e in got for e in expect) and (expect or got == [])


def test_gate_summary_ignores_garbage_values():
    assert why.gate_summary({"G1": {"value": "x", "threshold": None}, "G4": {"budget": True}}) == []


def _action(env, title):
    return pr.execute("planner_create_task", {"title": title}, mode="autonomous", why="w", evidence=[])


def test_undo_today_reverses_todays_actions_only(env):
    a, b = _action(env, "one"), _action(env, "two")
    old = ledger.record_action(mode="autonomous", type="planner_create_task", payload={}, why="w", evidence=[],
                               undo_payload={})
    kg()._store._conn.execute("UPDATE actions SET ts=? WHERE id=?",
                              ((datetime.now(timezone.utc) - timedelta(days=2)).isoformat(), old["id"]))
    assert len(env["planner"].items) == 2
    res = pr.undo_today()
    assert res == {"total": 2, "undone": 2, "failed": []} and env["planner"].items == {}
    rows = {r["id"]: r["undone_at"] for r in kg()._store._rows("SELECT id, undone_at FROM actions")}
    assert rows[a["id"]] and rows[b["id"]] and rows[old["id"]] is None          # yesterday's is left alone
    assert pr.undo_today() == {"total": 0, "undone": 0, "failed": []}           # nothing left: idempotent


def test_one_failing_undo_does_not_stop_the_rest(env, monkeypatch):
    first = ledger.record_action(mode="autonomous", type="x", payload={}, why="w", evidence=[], undo_payload={})
    second = ledger.record_action(mode="autonomous", type="x", payload={}, why="w", evidence=[], undo_payload={})
    done = []

    def flaky(aid):
        if aid == first["id"]:
            raise RuntimeError("planner is gone")
        done.append(aid)
        return True
    monkeypatch.setattr(pr, "undo", flaky)
    res = pr.undo_today()
    assert res["undone"] == 1 and done == [second["id"]]
    assert res["failed"] == [{"id": first["id"], "type": "x", "error": "planner is gone"}]


def test_routes(env):
    from backend.api import brain
    app = FastAPI()
    app.include_router(brain.router)
    c = TestClient(app)
    out = pr.submit(plain(), NOON)
    assert c.get(f"/api/brain/why/{out['suggestion']['id']}").json()["summary"]
    _action(env, "three")
    assert c.post("/api/brain/actions/undo-today").json() == {"total": 1, "undone": 1, "failed": []}
