"""A6 phase 5: pause, relabel, the "Needs a label" queue, the Privacy routes, and the tags/metrics."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.brain import capture, compartments as cp, proactive_health as ph
from backend.test_brain_proactive import NOON, cand, env, kg  # noqa: F401  (env: shared autouse fixture)


@pytest.fixture
def store(monkeypatch):
    import backend.memory.knowledge_graph as kgmod
    base = kgmod.load_config()                  # conftest's isolated config, never the real one
    cfg = {**base, "memory": {**base["memory"], "backend": "sqlite"}}
    monkeypatch.setattr(kgmod, "load_config", lambda: cfg)
    monkeypatch.setattr(kgmod, "_graph", None)
    st = kgmod.get_graph()._store
    from backend.brain_eval.isolation import LIVE_DB
    assert str(st.path) != str(LIVE_DB), "this test would write to the live brain.db"
    return st


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(cp, "enabled", lambda: True)


def _fact(store, predicate, obj):
    return store.add_fact(subject_id=None, predicate=predicate, object=obj, confidence=0.9, quote=obj)["id"]


class FakeLLM:
    def __init__(self):
        self.calls = 0

    def chat(self, messages=None, **kw):
        self.calls += 1
        return {"content": '{"ops": []}'}

    def extract_response(self, resp):
        return resp["content"], None


def test_pause_is_stored_sorted_and_ignores_unknown_names(store):
    assert cp.paused() == []
    assert cp.set_paused(["health", "work", "nonsense", "health"]) == ["work", "health"]
    assert cp.paused() == ["work", "health"]


def test_an_unreadable_pause_setting_fails_closed(monkeypatch):
    monkeypatch.setattr(cp, "_brain_store", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    assert cp.paused() == list(cp.ORDER)


def test_capture_skips_a_paused_compartment_only(store, on):
    cp.set_paused(["health"])
    llm = FakeLLM()
    out = capture.capture_turn(llm, "I take 25 mg of medicine X every morning", "", "conv:t")
    assert out == {"gated": True, "paused": True, "ops": [], "written": []} and llm.calls == 0
    capture.capture_turn(llm, "I prefer working in the mornings and like long walks", "", "conv:t")
    assert llm.calls == 1                                         # other areas still collect


def test_pause_does_nothing_while_compartments_are_off(store):
    cp.set_paused(["health"])
    llm = FakeLLM()
    capture.capture_turn(llm, "I take 25 mg of medicine X every morning", "", "conv:t")
    assert llm.calls == 1


def test_label_and_clear_an_item(store):
    fid = _fact(store, "likes", "mornings")
    assert cp.label_item("fact", fid, "health") is True
    assert cp._of_evidence_id(fid) == "health"                    # the explicit label beats the rules
    assert cp.label_item("fact", fid, None) is True
    assert store._rows("SELECT compartment FROM facts WHERE id=?", (fid,))[0]["compartment"] is None
    assert cp.label_item("fact", fid, "secret") is False and cp.label_item("planet", fid, "work") is False
    assert cp.label_item("fact", "f_missing", "work") is False


def test_queue_lists_only_unlabelled_items_no_rule_matched(store):
    plain = _fact(store, "likes", "mornings")
    _fact(store, "takes", "25 mg of medicine X")                  # a rule matches: not in the queue
    done = _fact(store, "owns", "a bicycle")
    cp.label_item("fact", done, "personal")                       # already decided: not in the queue
    q = cp.needs_label()
    assert [i["id"] for i in q] == [plain] and q[0]["kind"] == "fact" and "mornings" in q[0]["text"]
    cp.label_item("fact", plain, "personal")
    assert cp.needs_label() == []


def test_queue_text_is_redacted(store):
    _fact(store, "calls", "9876543210")
    assert "9876543210" not in json.dumps(cp.needs_label())


def test_overview_counts_labels_and_unlabelled(store):
    a, b = _fact(store, "likes", "mornings"), _fact(store, "owns", "a bicycle")
    cp.label_item("fact", a, "work")
    ov = cp.overview()
    assert ov["counts"]["work"] == 1 and ov["unlabelled"] == 1 and set(ov["counts"]) == set(cp.ORDER)


def test_routes(store, on):
    from backend.api import brain
    app = FastAPI()
    app.include_router(brain.router)
    c = TestClient(app)
    fid = _fact(store, "likes", "mornings")
    got = c.get("/api/brain/compartments").json()
    assert got["enabled"] is True and got["compartments"] == list(cp.ORDER) and got["queue"][0]["id"] == fid
    assert c.put("/api/brain/compartments/paused", json={"paused": ["finance"]}).json()["paused"] == ["finance"]
    assert c.put("/api/brain/compartments/paused", json={"paused": ["moon"]}).status_code == 400
    r = c.post("/api/brain/compartments/label", json={"kind": "fact", "id": fid, "compartment": "family"})
    assert r.status_code == 200 and r.json()["queue"] == [] and r.json()["counts"]["family"] == 1
    assert c.post("/api/brain/compartments/label", json={"kind": "fact", "id": "nope", "compartment": "work"}).status_code == 400


def test_health_counts_what_the_compartments_held_back(store):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    for i, reason in enumerate(["a work suggestion can't draw on health material", "below utility threshold"]):
        store._insert("candidates", {"id": f"k_{i}", "ts": now, "type": "t", "source": "s", "text": "x", "why": "w",
                                     "evidence": "[]", "gates": "{}", "decision": "thought", "reason": reason,
                                     "compartment": None})
    m = next(x for x in ph.compute(7)["metrics"] if x["key"] == "compartment_blocks")
    assert m["value"] == 1 and m["ok"] is None and "1 suggestion(s) kept to themselves" in m["detail"]


def test_toast_carries_the_compartment_tag(env, on):
    from backend.brain import proactive as pr
    f = kg()._store.add_fact(subject_id=None, predicate="takes", object="25 mg of medicine X", confidence=0.9, quote="x")["id"]
    out = pr.submit(cand(text="Time for your 25 mg medicine?", why="You asked for a medicine reminder on Friday.", evidence=[f]), NOON)
    assert out["decision"] == "deliver" and env["sched"].sent[-1]["compartment"] == "health"
