"""End-to-end of the web-chat wiring: detect -> opener -> replies -> stop, with a fake socket."""
import asyncio
from datetime import datetime, timedelta

import pytest

from backend.api import chat
from backend.brain import followups as fu


class FakeConv:
    def __init__(self, cid=None, messages=None):
        self.current_id = cid
        self.messages = list(messages or [])

    def ensure(self):
        self.current_id = self.current_id or "conv-1"
        return self.current_id

    def add_message(self, role, content, **kw):
        self.messages.append({"role": role, "content": content})

    def get_context(self, limit=20):
        return self.messages


class FakeSender:
    def __init__(self):
        self.sent = []

    async def send_json(self, data):
        self.sent.append(data)


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(fu, "settings", lambda: {**fu.DEFAULTS, "quiet_hours": ""})  # any time of day
    chat._FOLLOWUP_GUIDANCE.clear()


def _due_thread(text="my physics exam starts today"):
    """A thread whose exam ended hours ago, so it is due now."""
    then = datetime.now() - timedelta(hours=6)
    return fu.ensure_thread(fu.detect(text, then), text, now=then)


def run(coro):
    return asyncio.run(coro)


# ── detect + acknowledge ────────────────────────────────────────────────────

def test_announcement_creates_thread_and_ack_guidance():
    conv = FakeConv("c1")
    run(chat._prepare_followup(conv, "my physics exam starts today"))
    assert "wish them" in chat._FOLLOWUP_GUIDANCE["c1"]
    rows = fu._store()._rows("SELECT * FROM followups")
    assert len(rows) == 1 and rows[0]["topic"] == "exam" and rows[0]["subject"] == "physics"


def test_ordinary_messages_create_nothing():
    conv = FakeConv("c1")
    for text in ("what's the weather", "when is my exam?", "remind me to buy milk", "hello"):
        run(chat._prepare_followup(conv, text))
    assert "c1" not in chat._FOLLOWUP_GUIDANCE
    assert fu._store()._rows("SELECT * FROM followups") == []


def test_guidance_is_consumed_once_and_cleared_each_turn():
    conv = FakeConv("c1")
    run(chat._prepare_followup(conv, "my physics exam starts today"))
    assert chat._FOLLOWUP_GUIDANCE.pop("c1")
    run(chat._prepare_followup(conv, "my physics exam starts today"))      # same event again: still one thread
    assert len(fu._store()._rows("SELECT id FROM followups")) == 1
    chat._FOLLOWUP_GUIDANCE["c1"] = "stale"
    run(chat._prepare_followup(conv, "hello there"))                       # next ordinary turn wipes stale text
    assert "c1" not in chat._FOLLOWUP_GUIDANCE


# ── opener ──────────────────────────────────────────────────────────────────

def test_opener_sent_on_fresh_chat_and_stored():
    _due_thread()
    conv, sender = FakeConv(), FakeSender()
    run(chat._maybe_send_followup_opener(sender, conv))
    kinds = [m["type"] for m in sender.sent]
    assert kinds == ["final", "done"]
    program = sender.sent[0]["content"]
    assert program.startswith("root = Stack(") and "physics" in program and "QuickReplies" in program
    assert conv.messages == [{"role": "assistant", "content": program}]       # a real message in the conversation
    row = fu._store()._rows("SELECT * FROM followups")[0]
    assert row["state"] == "open" and row["conv_id"] == "conv-1" and row["asked_count"] == 1


def test_opener_not_repeated_on_reconnect_or_tab_focus():
    _due_thread()
    first = FakeSender()
    run(chat._maybe_send_followup_opener(first, FakeConv()))
    again = FakeSender()
    run(chat._maybe_send_followup_opener(again, FakeConv()))   # new socket, empty chat, thread already open
    assert again.sent == []


def test_opener_never_interrupts_a_conversation_in_progress():
    _due_thread()
    sender = FakeSender()
    run(chat._maybe_send_followup_opener(sender, FakeConv("c9", [{"role": "user", "content": "hi"}])))
    assert sender.sent == [] and fu._store()._rows("SELECT state FROM followups")[0]["state"] == "pending"


def test_opener_waits_until_the_event_is_over():
    now = datetime.now()
    fu.ensure_thread(fu.detect("my physics exam starts today", now), "my physics exam starts today", now=now)
    sender = FakeSender()
    run(chat._maybe_send_followup_opener(sender, FakeConv()))
    assert sender.sent == []


def test_opener_off_when_disabled(monkeypatch):
    _due_thread()
    monkeypatch.setattr(fu, "settings", lambda: {**fu.DEFAULTS, "quiet_hours": "", "enabled": False})
    sender = FakeSender()
    run(chat._maybe_send_followup_opener(sender, FakeConv()))
    assert sender.sent == []


# ── the whole conversation ──────────────────────────────────────────────────

def _open_conversation():
    _due_thread()
    conv = FakeConv()
    run(chat._maybe_send_followup_opener(FakeSender(), conv))
    return conv


def test_engaged_user_gets_one_question_at_a_time_down_the_ladder():
    conv = _open_conversation()
    run(chat._prepare_followup(conv, "It was tough honestly, the thermodynamics numericals were brutal and I "
                                     "ran out of time near the end of paper 2"))
    g = chat._FOLLOWUP_GUIDANCE.pop("conv-1")
    assert "exactly ONE question" in g and "difficulty: tough" in g
    row = fu._store()._rows("SELECT * FROM followups")[0]
    assert row["state"] == "open" and row["stage"] == "hard_parts"            # difficulty + paper already known
    assert row["asked_count"] == 2 and row["low_streak"] == 0


def test_two_brush_offs_stop_and_divert():
    conv = _open_conversation()
    run(chat._prepare_followup(conv, "ok"))
    assert "exactly ONE question" in chat._FOLLOWUP_GUIDANCE.pop("conv-1")     # one low reply: still asks
    run(chat._prepare_followup(conv, "hmm"))
    g = chat._FOLLOWUP_GUIDANCE.pop("conv-1")
    assert "NEVER bring" in g and "FOLLOW-UP ENDED" in g
    row = fu._store()._rows("SELECT * FROM followups")[0]
    assert row["state"] == "stopped" and "low engagement" in row["stop_reason"]
    run(chat._prepare_followup(conv, "ok"))                                    # nothing more once stopped
    assert "conv-1" not in chat._FOLLOWUP_GUIDANCE
    sender = FakeSender()
    run(chat._maybe_send_followup_opener(sender, FakeConv()))
    assert sender.sent == []


def test_explicit_not_now_stops_immediately():
    conv = _open_conversation()
    run(chat._prepare_followup(conv, "not now"))
    assert "NEVER bring" in chat._FOLLOWUP_GUIDANCE.pop("conv-1")
    assert fu._store()._rows("SELECT * FROM followups")[0]["stop_reason"] == "user asked to stop"


def test_unrelated_request_in_the_same_chat_drops_the_topic():
    conv = _open_conversation()
    run(chat._prepare_followup(conv, "remind me to call the bank at 5pm"))
    row = fu._store()._rows("SELECT * FROM followups")[0]
    assert row["state"] == "stopped" and row["stop_reason"] == "user changed the subject"


def test_unrelated_message_in_another_conversation_does_not_touch_the_thread():
    _open_conversation()
    other = FakeConv("other-conv", [{"role": "user", "content": "x"}])
    run(chat._prepare_followup(other, "play something calm"))
    assert fu._store()._rows("SELECT * FROM followups")[0]["state"] == "open"
    assert "other-conv" not in chat._FOLLOWUP_GUIDANCE


def test_reply_after_reload_in_a_fresh_conversation_is_still_read():
    _open_conversation()
    fresh = FakeConv("fresh-conv")
    run(chat._prepare_followup(fresh, "it went okay, a bit tough in the second section of the paper"))
    assert "exactly ONE question" in chat._FOLLOWUP_GUIDANCE["fresh-conv"]


def test_uploading_the_paper_during_the_checkin_starts_the_review():
    conv = _open_conversation()
    run(chat._prepare_followup(conv, "I've uploaded a document from 2 photos: **Photo of IMG_1.pdf** (2 pages, id: "
                                     "`abc`). Please read it and understand its contents so you can answer "
                                     "questions about it."))
    g = chat._FOLLOWUP_GUIDANCE.pop("conv-1")
    assert "solve each question yourself FIRST" in g and "can be wrong" in g
    row = fu._store()._rows("SELECT * FROM followups")[0]
    assert row["state"] == "open" and row["stage"] == "review"
    assert fu.facts_of(row)["paper_shared"] == "yes"


def test_ladder_ends_with_a_warm_wrapup_not_a_question():
    conv = _open_conversation()
    for _ in range(6):
        run(chat._prepare_followup(conv, "yes it was a long paper with many questions and I think I did fine "
                                         "on most of the paper to be honest with you"))
        g = chat._FOLLOWUP_GUIDANCE.pop("conv-1", "")
        if "NO question" in g or "NEVER bring" in g:
            break
    row = fu._store()._rows("SELECT * FROM followups")[0]
    assert row["state"] in ("done", "stopped") and row["asked_count"] <= 5


# ── awareness check-in no longer repeats every turn ─────────────────────────

def test_person_checkin_is_surfaced_once_per_cadence(monkeypatch):
    from backend.core import user_awareness as ua
    monkeypatch.setattr(chat, "_awareness_enabled", lambda: True)
    store = ua.get_awareness_store()
    store.create_followup("Meera", "sister")
    node = ua.get_graph().get_node_by_label("followup:" + ua._norm("Meera"))
    node["properties"]["next_ask_date"] = "2000-01-01"          # due
    first = chat._proactive_followup_section()
    again = chat._proactive_followup_section()
    assert "Meera" in first and again == ""
    assert store.mark_followup_asked("Nobody") is False
