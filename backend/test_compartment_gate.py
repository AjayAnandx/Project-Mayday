"""A6 phase 3: gate G0 in proactive.evaluate, count-only digest lines, and the weekly report."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from backend.brain import compartments as cp, proactive as pr
from backend.test_brain_proactive import NOON, cand, env, kg  # noqa: F401  (env is the shared autouse fixture)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(cp, "enabled", lambda: True)


def plain(**kw):
    """cand() with neutral wording: its default text and why mention an invoice, which is finance."""
    return cand(**{"text": "Plan the week?", "why": "You asked for a weekly review on Friday.", **kw})


def _fact(predicate, obj):
    return kg()._store.add_fact(subject_id=None, predicate=predicate, object=obj, confidence=0.9, quote=obj)["id"]


def _row(table, cid):
    return kg()._store._rows(f"SELECT compartment FROM {table} WHERE id=?", (cid,))[0]["compartment"]


def test_disabled_means_no_check_and_no_label(env):
    out = pr.submit(plain(), NOON)
    assert out["decision"] == "deliver" and _row("candidates", out["candidate_id"]) is None


def test_allowed_candidate_is_delivered_and_labelled_on_candidate_and_suggestion(env, on):
    out = pr.submit(plain(), NOON)                                     # personal text + personal evidence
    assert out["decision"] == "deliver" and out["candidate_id"]
    assert _row("candidates", out["candidate_id"]) == "personal"
    assert _row("suggestions", out["suggestion"]["id"]) == "personal"


def test_health_evidence_in_a_work_suggestion_is_kept_to_itself(env, on):
    f = _fact("takes", "25 mg of medicine X")
    out = pr.submit(plain(text="Block time before the client sprint review?", evidence=[f]), NOON)
    assert out["decision"] == "thought" and "can't draw on work material" in out["reason"]
    assert env["sched"].sent == []


def test_urgent_does_not_bypass_the_gate(env, on):
    f = _fact("takes", "25 mg of medicine X")
    out = pr.submit(plain(text="Leave now for the client standup", evidence=[f], urgency="urgent"), NOON)
    assert out["decision"] == "thought" and env["sched"].sent == []


def test_a_purely_health_suggestion_is_allowed_and_labelled_health(env, on):
    f = _fact("takes", "25 mg of medicine X")
    out = pr.submit(plain(text="Time for your 25 mg medicine?", evidence=[f]), NOON)
    assert out["decision"] == "deliver" and _row("suggestions", out["suggestion"]["id"]) == "health"


def test_a_failing_check_fails_closed(env, on, monkeypatch):
    def boom(c):
        raise RuntimeError("db down")
    monkeypatch.setattr(cp, "evidence_comps", boom)
    out = pr.submit(plain(), NOON)
    assert out["decision"] == "thought" and out["reason"] == "compartment check failed"


def test_evidence_lookup_failure_counts_as_health(env, monkeypatch):
    monkeypatch.setattr("backend.memory.knowledge_graph.get_graph", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert cp._of_evidence_id("f_abc") == "health"


def test_evidence_kinds_resolve(env):
    f = _fact("takes", "25 mg of medicine X")
    assert cp._of_evidence_id(f) == "health"
    assert cp._of_evidence_id(_fact("likes", "mornings")) == "personal"
    assert cp._of_evidence_id("f_missing") == "personal"              # not found: default
    assert cp._of_evidence_id("person:Dad") == "family"               # graph node ids carry their label
    kg()._store._conn.execute("UPDATE facts SET compartment='work' WHERE id=?", (f,))
    assert cp._of_evidence_id(f) == "work"                            # an explicit label beats the text


def test_digest_shows_only_a_count_for_health_and_finance(env, on, monkeypatch, tmp_path):
    import backend.core.planner_store as plmod        # the shared fixture's fake Planner can't build a digest
    real = plmod.PlannerStore(base_dir=tmp_path / "planner", migrate=False)
    env["timing"].focus = {"category": "code", "since": datetime.now(timezone.utc) - timedelta(minutes=40)}
    f = _fact("takes", "25 mg of medicine X")
    assert pr.submit(plain(text="Time for your 25 mg medicine?", evidence=[f]), NOON)["decision"] == "defer"
    assert pr.submit(plain(text="Water the plants?", type="chore"), NOON)["decision"] == "defer"
    items = pr.digest_items(5, mark=False)
    private = [i for i in items if i["private"]]
    assert len(private) == 1 and private[0]["text"] == "" and private[0]["why"] == ""
    assert any(i["text"] == "Water the plants?" for i in items)
    from backend.core import planner_digest as pd
    monkeypatch.setattr(pr, "digest_items", lambda n=5, mark=True: items)
    monkeypatch.setattr("backend.core.planner_store.get_planner", lambda: real)
    sections = dict(pd.build_digest("morning", now=datetime(2026, 11, 30, 7, 30), mark=False)["sections"])
    text = " ".join(sections["Mayday suggests"])
    assert "1 private suggestion is waiting in Mayday" in text and "medicine" not in text and "Water the plants" in text


def test_weekly_report_leaves_out_health_and_finance_lessons(on):
    from backend.brain import proactive_health as ph
    now = datetime.now(timezone.utc)
    for lid, lesson in (("l1", "Keep replies short"), ("l2", "Remind about the 25 mg medicine at 8")):
        kg()._store._insert("lessons", {"id": lid, "trigger": "t", "lesson": lesson, "scope": None, "votes": 1,
                                        "status": "active", "evidence": "[]", "created_at": now.isoformat(),
                                        "updated_at": now.isoformat()})
    lines = " ".join(ph.weekly_lines(now))
    assert "Keep replies short" in lines and "medicine" not in lines
