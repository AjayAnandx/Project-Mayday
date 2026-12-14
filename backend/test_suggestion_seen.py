"""Fix 1: a suggestion nobody saw is 'unseen', not 'ignored', and teaches nothing."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.brain import feedback as fb, ledger, proactive_health as ph, repair_unseen


@pytest.fixture(autouse=True)
def _sqlite(monkeypatch):
    import backend.memory.knowledge_graph as kgmod
    base = kgmod.load_config()
    cfg = {**base, "memory": {**base["memory"], "backend": "sqlite"}}
    monkeypatch.setattr(kgmod, "load_config", lambda: cfg)
    monkeypatch.setattr(kgmod, "_graph", None)


def _store():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()._store


def _row(type_="intent_prereqs", expired=True):
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat() if expired else None
    return ledger.record_suggestion(type=type_, mode="nudge", text="t", why="w", expires_at=past)


def _outcome(sid):
    return _store()._rows("SELECT outcome, seen_at FROM suggestions WHERE id=?", (sid,))[0]


def test_expired_without_receipt_is_unseen_and_teaches_nothing():
    s = _row()
    assert ledger.expire_suggestions() == 1
    assert _outcome(s["id"])["outcome"] == "unseen"
    assert fb.type_stat("intent_prereqs") is None or fb.type_stat("intent_prereqs")["ignores"] == 0
    assert fb.threshold_offset("intent_prereqs") == 0.0


def test_expired_after_receipt_is_ignored_and_learned():
    s = _row()
    assert ledger.mark_seen(s["id"]) and ledger.mark_seen(s["id"])        # idempotent
    first = _outcome(s["id"])["seen_at"]
    ledger.mark_seen(s["id"])
    assert _outcome(s["id"])["seen_at"] == first                           # the first receipt is kept
    ledger.expire_suggestions()
    assert _outcome(s["id"])["outcome"] == "ignored"
    assert fb.type_stat("intent_prereqs")["ignores"] == 1


def test_a_click_proves_it_was_seen():
    s = _row(expired=False)
    ledger.resolve_suggestion(s["id"], "dismissed")
    assert _outcome(s["id"])["seen_at"] is not None


def test_system_labels_do_not_create_a_receipt():
    s = _row()
    ledger.expire_suggestions()
    assert _outcome(s["id"])["seen_at"] is None


def test_unknown_id_is_not_seen():
    assert ledger.mark_seen("g_nope") is False


def test_seen_endpoint_and_it_is_not_a_user_outcome():
    from backend.api import brain
    app = FastAPI()
    app.include_router(brain.router)
    c = TestClient(app)
    s = _row(expired=False)
    assert c.post(f"/api/brain/suggestions/{s['id']}/seen").json() == {"ok": True}
    assert _outcome(s["id"])["seen_at"] is not None and _outcome(s["id"])["outcome"] is None
    assert c.post("/api/brain/suggestions/g_nope/seen").status_code == 404


def test_health_leaves_unseen_out_of_the_rates_and_says_so():
    now = datetime.now(timezone.utc)
    for outcome in ("accepted", "unseen", "unseen"):
        sid = "s_" + uuid.uuid4().hex[:8]
        _store()._insert("suggestions", {"id": sid, "candidate_id": None, "ts": now.isoformat(), "type": "t",
                                         "mode": "nudge", "channel": "toast", "text": "x", "why": "w",
                                         "expires_at": None, "outcome": outcome, "outcome_at": None,
                                         "latency_s": None})
    res = ph.compute(7, now)
    acc = next(m for m in res["metrics"] if m["key"] == "acceptance")
    assert acc["n"] == 1 and acc["value"] == 1.0
    assert "2 never seen" in acc["detail"]


def _legacy_ignored(type_, n, seen=False):
    ids = []
    for _ in range(n):
        s = _row(type_, expired=False)
        _store()._conn.execute("UPDATE suggestions SET outcome='ignored', seen_at=? WHERE id=?",
                               (datetime.now(timezone.utc).isoformat() if seen else None, s["id"]))
        fb.update_type(type_, "ignored")
        ids.append(s["id"])
    return ids


def test_repair_dry_run_changes_nothing_then_apply_reverses_exactly():
    legacy = _legacy_ignored("intent_prereqs", 3)
    kept = _legacy_ignored("intent_prereqs", 1, seen=True)       # a receipt exists: a genuine "ignored"
    assert fb.type_stat("intent_prereqs")["ignores"] == 4
    before = "9999"
    dry = repair_unseen.repair(_store(), apply=False, before=before)
    assert dry["rows"] == 3 and dry["applied"] is False
    assert fb.type_stat("intent_prereqs")["ignores"] == 4
    rep = repair_unseen.repair(_store(), apply=True, before=before)
    assert rep["applied"] and rep["by_type"] == {"intent_prereqs": 3}
    assert {_outcome(i)["outcome"] for i in legacy} == {"unseen"}
    assert _outcome(kept[0])["outcome"] == "ignored"
    st = fb.type_stat("intent_prereqs")
    assert st["ignores"] == 1 and st["threshold_offset"] == pytest.approx(0.02)
    assert repair_unseen.repair(_store(), apply=True, before=before)["rows"] == 0   # idempotent
