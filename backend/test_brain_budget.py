"""Proactive V4 A0: the daily ceiling on background worker-model calls."""
import json
from datetime import datetime

import pytest

from backend.brain import budget
from backend.brain import capture as cap
from backend.brain import followup_dialog as fd
from backend.brain import followups as fu


_REAL_CEILING = budget.ceiling  # captured before the autouse fixture replaces it


class FakeLLM:
    def __init__(self, reply='{"ops": []}'):
        self.reply, self.calls = reply, 0

    def chat(self, messages, **kw):
        self.calls += 1
        return {"content": self.reply}

    def extract_response(self, resp):
        return resp["content"], None


@pytest.fixture(autouse=True)
def _cap(monkeypatch):
    monkeypatch.setattr(budget, "ceiling", lambda: 3)
    budget._warned.clear()


@pytest.fixture
def fake(monkeypatch):
    llm = FakeLLM()
    import backend.assistant.llm_client as lc
    monkeypatch.setattr(lc, "get_worker_client", lambda: llm)
    return llm


def test_every_chat_is_counted_per_purpose(fake):
    w, x = budget.worker("capture"), budget.worker("prep")
    w.chat([{"role": "user", "content": "a"}])
    w.chat([{"role": "user", "content": "b"}])
    x.chat([{"role": "user", "content": "c"}])
    snap = budget.snapshot()
    assert snap["used"] == 3 and snap["by_purpose"] == {"capture": 2, "prep": 1} and fake.calls == 3
    assert snap["ceiling"] == 3 and snap["remaining"] == 0 and snap["denied"] == 0


def test_proxy_passes_everything_else_through(fake):
    w = budget.worker("capture")
    resp = w.chat([{"role": "user", "content": "a"}], stream=False, tools=[], temperature=0)
    assert w.extract_response(resp) == ('{"ops": []}', None)


def test_calls_over_the_ceiling_raise_and_are_not_sent(fake):
    w = budget.worker("capture")
    for _ in range(3):
        w.chat([])
    with pytest.raises(budget.BudgetExceeded, match="ceiling \\(3\\)"):
        w.chat([])
    with pytest.raises(budget.BudgetExceeded):
        budget.worker("lessons").chat([])          # the ceiling is shared across purposes
    assert fake.calls == 3                          # nothing past the ceiling reached the model
    snap = budget.snapshot()
    assert snap["used"] == 3 and snap["denied"] == 2


def test_nightly_reflection_is_counted_but_never_blocked(fake):
    for _ in range(3):
        budget.worker("capture").chat([])
    refl = budget.worker("reflection")
    refl.chat([])
    refl.chat([])
    assert fake.calls == 5 and budget.snapshot()["by_purpose"]["reflection"] == 2
    with pytest.raises(budget.BudgetExceeded):
        budget.worker("capture").chat([])           # but everyone else is still blocked


def test_zero_means_unlimited_and_still_counts(fake, monkeypatch):
    monkeypatch.setattr(budget, "ceiling", lambda: 0)
    for _ in range(10):
        budget.worker("capture").chat([])
    snap = budget.snapshot()
    assert snap["used"] == 10 and snap["remaining"] is None and snap["denied"] == 0


def test_counts_are_per_day(fake, monkeypatch):
    monkeypatch.setattr(budget, "_today", lambda: "2026-11-24")
    for _ in range(3):
        budget.worker("capture").chat([])
    monkeypatch.setattr(budget, "_today", lambda: "2026-11-25")
    budget.worker("capture").chat([])                # a new day starts from zero
    assert budget.snapshot("2026-11-25")["used"] == 1 and budget.snapshot("2026-11-24")["used"] == 3


def test_ceiling_comes_from_config(monkeypatch):
    monkeypatch.setattr(budget, "ceiling", _REAL_CEILING)   # only the autouse fixed value is dropped
    import backend.core.config as cfgmod
    real = cfgmod.load_config()
    assert real["brain"]["proactive"]["worker_calls_per_day"] == 250
    assert budget.ceiling() == 250
    monkeypatch.setattr(cfgmod, "load_config", lambda: {"brain": {"proactive": {"worker_calls_per_day": 0}}})
    assert budget.ceiling() == 0
    monkeypatch.setattr(cfgmod, "load_config", lambda: {})
    assert budget.ceiling() == budget.DEFAULT_CEILING


# ── hitting the ceiling degrades quietly: no crash anywhere ─────────────────

def _exhaust(fake):
    for _ in range(3):
        budget.worker("capture").chat([])


def test_capture_survives_the_ceiling(fake):
    _exhaust(fake)
    assert cap.reflect(budget.worker("capture"), "I'm allergic to peanuts") == []   # reflect() swallows model errors


def test_followup_reading_falls_back_to_heuristics_at_the_ceiling(fake):
    _exhaust(fake)
    now = datetime(2026, 11, 25, 10, 0)
    t = fu.ensure_thread(fu.detect("my physics exam starts today", now), "x", now=now)
    row = fu.get(t["id"])
    before = fake.calls
    out = fd.analyse_reply(row, "well it was a really strange paper to be honest with you", budget.worker("followups"))
    assert out["engagement"] in fu.ENGAGEMENT and fake.calls == before           # no model call was made
    text, program = fd.compose_opener(row, budget.worker("followups"))
    assert "physics" in text and program.startswith("root = Stack(")              # template opener, still works


def test_every_background_feature_asks_for_its_model_through_the_budget():
    """Guard against a new call site quietly bypassing the ceiling."""
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parent
    # the only places allowed to call the raw client: the budget itself, its definition,
    # test setup, and offline dev tools that are never run by the app
    allowed = {"brain/budget.py", "assistant/llm_client.py", "conftest.py", "brain_eval/probes.py"}
    offenders = []
    for p in root.rglob("*.py"):
        rel = p.relative_to(root).as_posix()
        if rel in allowed or rel.startswith("scripts/") or p.name.startswith("test_"):
            continue
        if re.search(r"get_worker_client\s*\(", p.read_text(encoding="utf-8", errors="ignore")):
            offenders.append(rel)
    assert offenders == [], f"background model calls must use budget.worker(): {offenders}"


def test_nightly_lets_routines_and_curiosity_take_their_own_budgeted_model(monkeypatch):
    """reflection's client is never blocked, so it must not be handed to features that should be."""
    from backend.brain import curiosity, reflection, routines
    seen = {}
    monkeypatch.setattr(routines, "run", lambda now, llm=None: seen.setdefault("routines", llm))
    monkeypatch.setattr(curiosity, "run_nightly", lambda now, llm=None: seen.setdefault("curiosity", llm))
    reflection.nightly(datetime(2026, 11, 25, 3, 0), llm=FakeLLM())
    assert seen == {"routines": None, "curiosity": None}


def test_exempt_reflection_does_not_use_up_the_ceiling(fake):
    r = budget.worker("reflection")
    for _ in range(5):
        r.chat([{"role": "user", "content": "x"}])    # over the ceiling of 3, but exempt
    budget.worker("capture").chat([{"role": "user", "content": "y"}])   # still admitted
    assert budget.used_today() == 1 and budget.snapshot()["remaining"] == 2
