"""A6 phase 4: health and finance text stays off the cloud worker model, and out of unrelated chats."""
from datetime import datetime

import pytest

from backend.brain import budget, capture, compartments as cp, followup_dialog as fd, followups as fu
from backend.brain.budget import BudgetExceeded, CloudBlocked

NOW = datetime(2026, 11, 25, 10, 0)
HEALTH = "I take 25 mg of medicine X every morning after the doctor visit"


class FakeLLM:
    def __init__(self):
        self.calls = 0

    def chat(self, messages=None, **kw):
        self.calls += 1
        return {"content": '{"engagement": "high", "facts": {}}'}

    def extract_response(self, resp):
        return resp["content"], None


@pytest.fixture(autouse=True)
def _cap(monkeypatch):
    monkeypatch.setattr(budget, "ceiling", lambda: 100)
    budget._warned.clear()


@pytest.fixture
def fake(monkeypatch):
    llm = FakeLLM()
    import backend.assistant.llm_client as lc
    monkeypatch.setattr(lc, "get_worker_client", lambda: llm)
    return llm


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(cp, "enabled", lambda: True)


def _ask(purpose, text, positional=False):
    msgs = [{"role": "user", "content": f"Extract durable facts.\nUser message: {text}"}]
    w = budget.worker(purpose)
    return w.chat(msgs) if positional else w.chat(messages=msgs)


def test_private_prompt_is_refused_not_sent_and_not_charged(fake, on):
    with pytest.raises(CloudBlocked) as e:
        _ask("capture", HEALTH)
    assert isinstance(e.value, BudgetExceeded)                    # callers' existing fallbacks already catch this
    snap = budget.snapshot()
    assert fake.calls == 0 and snap["used"] == 0 and snap["kept_local"] == {"capture": 1}


def test_positional_messages_and_finance_are_guarded_too(fake, on):
    with pytest.raises(CloudBlocked):
        _ask("lessons", "my salary and EMI are due, the bank called", positional=True)
    assert fake.calls == 0


def test_the_nightly_reflection_is_guarded_even_though_it_never_hits_the_ceiling(fake, on):
    with pytest.raises(CloudBlocked):
        _ask("reflection", HEALTH)
    assert fake.calls == 0


def test_neutral_prompt_passes_and_is_counted(fake, on):
    _ask("capture", "I prefer morning meetings and like long walks")
    assert fake.calls == 1 and budget.snapshot()["used"] == 1 and budget.snapshot()["kept_local"] == {}


def test_nothing_changes_while_compartments_are_off(fake):
    _ask("capture", HEALTH)
    assert fake.calls == 1


def test_the_capture_prompt_template_itself_is_not_private(on):
    """A template that trips the rules would block EVERY capture call."""
    assert cp.allow_cloud(capture.build_prompt("I like long walks"))


def test_health_followups_use_heuristics_only(fake, on):
    text = "my dentist appointment starts today"
    row = fu.get(fu.ensure_thread(fu.detect(text, NOW), text, now=NOW)["id"])
    opener, program = fd.compose_opener(row, budget.worker("followups"))
    assert opener == fd.fallback_opener(row) and program.startswith("root = Stack(")
    out = fd.analyse_reply(row, "the doctor said it was fine, take 25 mg for a week and come back", budget.worker("followups"))
    assert out["engagement"] in fu.ENGAGEMENT and fake.calls == 0       # no model call was made for either


def test_chat_filter_hides_private_lines_unless_the_message_is_about_them(on):
    block = "- Dad likes cricket\n- you take 25 mg of medicine X\n- you pay the EMI on the 5th\n- you work at Orbit"
    work = cp.chat_filter(block, "plan my week")
    assert work.split("\n") == ["- Dad likes cricket", "- you work at Orbit"]
    health = cp.chat_filter(block, "when do I take my medicine?")
    assert "medicine" in health and "EMI" not in health            # health message: health lines, still no finance
    assert "EMI" in cp.chat_filter(block, "when is my EMI due?")


def test_chat_filter_is_a_no_op_while_off():
    block = "- you take 25 mg of medicine X"
    assert cp.chat_filter(block, "plan my week") == block


def test_now_block_follows_the_same_rule(on):
    from backend.brain import context
    from backend.memory.knowledge_graph import get_graph
    get_graph()._store.add_commitment(text="take the 25 mg medicine at 8", quote="x")
    assert "medicine" not in context.now_block("plan my day")
    assert "medicine" in context.now_block("when do I take my medicine?")


def test_health_page_says_what_was_kept_local(fake, on):
    from backend.brain import proactive_health as ph
    with pytest.raises(CloudBlocked):
        _ask("capture", HEALTH)
    m = next(x for x in ph.compute(7)["metrics"] if x["key"] == "worker_calls")
    assert "kept off the cloud model" in m["detail"] and "capture 1" in m["detail"]
