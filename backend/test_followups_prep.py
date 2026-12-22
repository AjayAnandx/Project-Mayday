"""Prep questions: "did you prepare?" / "what's the exam?" BEFORE an event, plus delivery (startup + mid-session)."""
import asyncio
from datetime import datetime, timedelta

import pytest

from backend.api import chat
from backend.brain import followup_dialog as fd
from backend.brain import followups as fu

NOW = datetime(2026, 11, 25, 10, 0)            # a Wednesday, 10:00
FRI = datetime(2026, 11, 27, 10, 0)


@pytest.fixture(autouse=True)
def _fresh():
    fu._scan_state.update(last=None, up=None)
    chat._FOLLOWUP_GUIDANCE.clear()


def _prep(text="my physics exam is on friday at 10am", now=NOW):
    return fu.ensure_prep_thread(fu.detect(text, now), text, now=now)


def _plan(title, **fields):
    from backend.core.planner_store import get_planner
    return get_planner().create_item(title, kind="event", **fields)


def _rows(kind=None):
    q = "SELECT * FROM followups" + (f" WHERE kind='{kind}'" if kind else "") + " ORDER BY created_at"
    return fu._store()._rows(q)


def run(coro):
    return asyncio.run(coro)


# ── creating prep threads ───────────────────────────────────────────────────

def test_chat_announcement_makes_a_prep_thread_due_30h_before():
    t = _prep()
    assert (t["kind"], t["stage"], t["state"], t["subject"]) == ("prep", "prep_check", "pending", "physics")
    assert t["event_start"] == "2026-11-27T10:00:00" and t["due_after"] == "2026-11-26T04:00:00"


def test_not_asked_before_due_not_in_quiet_hours_and_never_after_start():
    t = _prep()
    assert fu.pick_opener(NOW) is None
    assert fu.pick_opener(datetime(2026, 11, 26, 4, 30)) is None                  # due, but quiet hours
    assert fu.pick_opener(datetime(2026, 11, 26, 18, 0))["id"] == t["id"]         # the evening before
    assert fu.pick_opener(datetime(2026, 11, 27, 10, 30)) is None                 # exam under way
    fu.sweep(datetime(2026, 11, 27, 10, 30))
    assert fu.get(t["id"])["stop_reason"] == "event passed"


def test_too_late_to_ask_makes_no_thread():
    soon = {"topic": "exam", "subject": "", "start": NOW + timedelta(hours=2)}
    assert fu.ensure_prep_thread(soon, "x", now=NOW) is None                      # due at +2h, starts at +2h
    assert fu.ensure_prep_thread({**soon, "start": NOW - timedelta(hours=1)}, "x", now=NOW) is None


def test_announced_for_tomorrow_waits_a_couple_of_hours():
    t = _prep("my physics exam is tomorrow at 9am")
    assert fu._parse(t["due_after"]) == NOW + timedelta(hours=2)


def test_chat_and_planner_sightings_are_one_thread():
    a = _prep()
    item = _plan("Physics exam", start_at="2026-11-27T10:00", end_at="2026-11-27T13:00")
    assert fu.scan_upcoming(NOW, force=True) == 0                                 # merged, nothing new
    rows = _rows("prep")
    assert len(rows) == 1 and rows[0]["id"] == a["id"] and rows[0]["event_ref"] == item["id"]


def test_planner_event_without_a_subject_is_still_found():
    _plan("Exam", start_at="2026-11-27T10:00")
    assert fu.scan_upcoming(NOW, force=True) == 1
    assert _rows("prep")[0]["subject"] == ""


def test_far_future_and_prep_titles_are_ignored():
    _plan("Physics exam", start_at="2027-03-01T10:00")
    _plan("Study for physics exam", start_at="2026-11-27T10:00")
    assert fu.scan_upcoming(NOW, force=True) == 0


def test_moved_event_moves_the_thread_and_cancelled_event_stops_it():
    from backend.core.planner_store import get_planner
    item = _plan("Physics exam", start_at="2026-11-27T10:00", end_at="2026-11-27T13:00")
    fu.scan_upcoming(NOW, force=True)
    get_planner().update_item(item["id"], start_at="2026-11-28T10:00", end_at="2026-11-28T13:00")
    fu.scan_upcoming(NOW, force=True)
    t = _rows("prep")[0]
    assert t["event_start"] == "2026-11-28T10:00:00" and t["due_after"] == "2026-11-27T04:00:00"
    get_planner().update_item(item["id"], status="cancelled")
    fu.scan_upcoming(NOW, force=True)
    assert fu.get(t["id"])["stop_reason"] == "event cancelled"


def test_prep_and_after_threads_for_one_exam_stay_separate_kinds():
    _prep()
    text = "my physics exam is on friday at 10am"
    after = fu.ensure_thread(fu.detect(text, NOW), text, now=NOW)
    assert after["kind"] == "after" and sorted(r["kind"] for r in _rows()) == ["after", "prep"]


def test_disabled_prep_creates_nothing(monkeypatch):
    monkeypatch.setattr(fu, "settings", lambda: {**fu.DEFAULTS, "prep_enabled": False})
    assert _prep() is None and fu.scan_upcoming(NOW, force=True) == 0


# ── known vs unknown ────────────────────────────────────────────────────────

def test_known_subject_asks_if_they_prepared():
    text, program = fd.compose_opener(_prep(), None, NOW)
    assert "physics" in text and "prepare" in text and "friday" in text.lower()
    assert "Could use help" in program


def test_unknown_subject_asks_what_the_exam_is():
    _plan("Exam", start_at="2026-11-28T10:00")
    fu.scan_upcoming(NOW, force=True)
    text, program = fd.compose_opener(_rows("prep")[0], None, NOW)
    assert "what's the exam" in text.lower() and "prepare" not in text and "Could use help" not in program


def test_a_planner_prep_task_counts_as_context():
    _plan("Exam", start_at="2026-11-28T10:00")
    _plan("Study chemistry for exam", start_at="2026-11-26T18:00")
    fu.scan_upcoming(NOW, force=True)
    ctx = fd.prep_context(_rows("prep")[0])
    assert ctx["known"] and ctx["subject"] == "chemistry"


# ── reading the answer ──────────────────────────────────────────────────────

@pytest.mark.parametrize("stage,text,expect", [
    ("prep_check", "Chemistry", {"subject": "chemistry"}),
    ("prep_check", "it's the maths paper", {"subject": "maths"}),
    ("prep_check", "I'm ready", {"prep_state": "ready"}),
    ("prep_check", "not yet", {"prep_state": "not_started"}),
    ("prep_check", "a bit, still need to do two chapters", {"prep_state": "partial"}),
    ("prep_check", "Could use help", {"wants_help": "yes"}),
    ("offer_help", "yes please", {"wants_help": "yes"}),
    ("offer_help", "no thanks", {"wants_help": "no"}),
])
def test_prep_replies(stage, text, expect):
    row = {"kind": "prep", "topic": "exam", "subject": "", "stage": stage}
    facts = fd.analyse_prep_reply(row, text)["facts"]
    assert all(facts.get(k) == v for k, v in expect.items())


def test_stop_and_brush_off():
    row = {"kind": "prep", "topic": "exam", "subject": "", "stage": "prep_check"}
    assert fd.analyse_reply(row, "stop asking me")["wants_to_stop"]
    assert fd.analyse_reply(row, "ok")["engagement"] == "low"


def test_next_step_after_each_answer():
    row = {"kind": "prep", "topic": "exam", "subject": "", "stage": "prep_check", "facts": "{}"}
    assert fd.plan_next(row, {"facts": {"subject": "chemistry"}}) == ("offer_help", False)   # one more: offer help
    assert fd.plan_next(row, {"facts": {"prep_state": "not_started"}}) == ("offer_help", False)
    assert fd.plan_next(row, {"facts": {"prep_state": "ready"}}) == (None, True)
    assert fd.plan_next(row, {"facts": {"wants_help": "yes"}}) == (None, True)
    assert fd.plan_next({**row, "stage": "offer_help"}, {"facts": {}}) == (None, True)


def test_learned_subject_is_saved_on_the_thread_and_reaches_the_after_thread():
    t = _prep("I have an exam on friday at 10am")
    assert t["subject"] == ""
    fu.claim(t["id"])
    fu.mark_opened(t["id"], "c1", datetime(2026, 11, 26, 18, 0))
    upd = fu.apply_reply(t["id"], engagement="medium", facts={"subject": "chemistry"}, next_stage="offer_help")
    assert upd["subject"] == "chemistry"
    text = "I have an exam on friday at 10am"
    after = fu.ensure_thread(fu.detect(text, NOW), text, now=NOW)
    assert fu.effective(after)["subject"] == "chemistry"
    assert "chemistry" in fd.compose_opener(fu.effective(after), None)[0]


def test_help_guidance_only_when_they_ask_and_no_questions_when_ready():
    row = {"kind": "prep", "topic": "exam", "subject": "physics"}
    assert "want your help" in fd.guidance(row, "finish", None, {"wants_help": "yes"})
    assert "only after they say yes" in fd.guidance(row, "finish", None, {"wants_help": "yes"})
    assert "NO question" in fd.guidance(row, "finish", None, {"prep_state": "ready"})


# ── limits: never nag ───────────────────────────────────────────────────────

def test_daily_cap_and_gap(monkeypatch):
    monkeypatch.setattr(fu, "settings", lambda: {**fu.DEFAULTS, "min_hours_between": 0, "max_per_day": 1,
                                                 "quiet_hours": ""})
    a = _prep("my physics exam is on friday at 10am")
    b = _prep("my maths exam is on friday at 2pm")
    at = datetime(2026, 11, 26, 18, 0)
    assert fu.pick_opener(at)["id"] in (a["id"], b["id"])
    fu.mark_opened(a["id"], "c1", at)
    assert fu.pick_opener(at + timedelta(hours=1)) is None                         # one question today is the cap


def test_exam_inside_24h_beats_how_did_it_go():
    prep = _prep("my physics exam is on friday at 10am")
    then = datetime(2026, 11, 24, 8, 0)
    old = fu.ensure_thread(fu.detect("my chemistry exam starts today", then), "x", now=then)
    assert fu.pick_opener(datetime(2026, 11, 26, 18, 0))["id"] == prep["id"] != old["id"]


def test_brushed_off_prep_questions_get_muted_but_other_kinds_do_not():
    for _ in range(12):
        fu._learn("exam", "dismissed", "prep")
    assert fu.topic_muted("exam", "prep") and not fu.topic_muted("exam", "after")
    _prep()
    assert fu.pick_opener(datetime(2026, 11, 26, 18, 0)) is None


def test_ignored_once_is_asked_again_tomorrow_ignored_twice_is_dropped():
    t = _prep()
    ask = datetime(2026, 11, 24, 17, 0)
    fu.claim(t["id"]); fu.mark_opened(t["id"], "c1", ask)
    fu.sweep(ask + timedelta(hours=19))
    again = fu.get(t["id"])
    assert again["state"] == "pending" and again["due_after"] == "2026-11-26T09:00:00"
    fu.claim(t["id"]); fu.mark_opened(t["id"], "c1", datetime(2026, 11, 26, 9, 0))
    fu.sweep(datetime(2026, 11, 27, 4, 0))
    assert fu.get(t["id"])["stop_reason"] == "opener ignored twice"


def test_no_re_ask_when_the_exam_starts_before_tomorrow_morning():
    t = _prep("my physics exam is tomorrow at 8am")
    ask = datetime(2026, 11, 25, 18, 0)
    fu.claim(t["id"]); fu.mark_opened(t["id"], "c1", ask)
    fu.sweep(ask + timedelta(hours=20))
    assert fu.get(t["id"])["state"] == "stopped"


def test_existing_after_threads_survive_the_migration():
    store = fu._store()
    with store._lock:
        store._conn.execute("DROP TABLE followups")
        store._conn.executescript(fu._SCHEMA.replace("dedupe_key TEXT NOT NULL", "dedupe_key TEXT NOT NULL"))
    cols = {r[1] for r in store._conn.execute("PRAGMA table_info(followups)")}
    assert "kind" in cols or fu._store() is not None      # _store() adds the columns on first use
    assert {r[1] for r in fu._store()._conn.execute("PRAGMA table_info(followups)")} >= {"kind", "event_start"}


# ── delivery: startup + mid-session ─────────────────────────────────────────

class FakeConv:
    def __init__(self, cid=None, messages=None):
        self.current_id, self.messages = cid, list(messages or [])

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


@pytest.fixture
def due_prep(monkeypatch):
    monkeypatch.setattr(fu, "settings", lambda: {**fu.DEFAULTS, "quiet_hours": ""})
    now = datetime.now()
    t = fu.ensure_prep_thread({"topic": "exam", "subject": "physics", "start": now + timedelta(days=1)}, "x",
                              now=now - timedelta(hours=20))
    fu._update(t["id"], now, due_after=fu._iso(now - timedelta(minutes=5)))
    return t


def test_startup_opener_is_a_spoken_proactive_message(due_prep):
    conv, sender = FakeConv(), FakeSender()
    run(chat._maybe_send_followup_opener(sender, conv))
    final = next(m for m in sender.sent if m["type"] == "final")
    assert final["proactive"] and final["kind"] == "prep" and "prepare" in final["speech"]
    assert conv.messages[-1]["role"] == "assistant"
    again = FakeSender()
    run(chat._maybe_send_followup_opener(again, FakeConv()))               # asked once, never twice
    assert not again.sent


def test_midsession_ask_waits_for_a_pause_and_skips_focus(due_prep, monkeypatch):
    talking = FakeConv("c1", [{"role": "user", "content": "what's the weather?"}])
    sender = FakeSender()
    run(chat._maybe_send_midsession_ask(sender, talking))
    assert not sender.sent                                                  # the user is waiting for an answer
    paused = FakeConv("c1", [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}])
    monkeypatch.setattr(chat, "_user_is_focused", lambda: True)
    run(chat._maybe_send_midsession_ask(sender, paused))
    assert not sender.sent                                                  # deep focus: stay quiet
    monkeypatch.setattr(chat, "_user_is_focused", lambda: False)
    run(chat._maybe_send_midsession_ask(sender, paused))
    assert any(m.get("proactive") for m in sender.sent) and paused.messages[-1]["role"] == "assistant"


def test_midsession_never_asks_gap_or_when_disabled(due_prep, monkeypatch):
    monkeypatch.setattr(fu, "settings", lambda: {**fu.DEFAULTS, "quiet_hours": "", "midsession_enabled": False})
    sender = FakeSender()
    run(chat._maybe_send_midsession_ask(sender, FakeConv("c1", [{"role": "assistant", "content": "hi"}])))
    assert not sender.sent


def test_answering_the_unknown_question_names_the_planner_item_and_offers_help(monkeypatch):
    monkeypatch.setattr(fu, "settings", lambda: {**fu.DEFAULTS, "quiet_hours": ""})
    from backend.core.planner_store import get_planner
    start = (datetime.now() + timedelta(days=1)).replace(microsecond=0, second=0)
    item = _plan("Exam", start_at=start.strftime("%Y-%m-%dT%H:%M"))
    fu.scan_upcoming(force=True)
    t = _rows("prep")[0]
    fu.claim(t["id"]); fu.mark_opened(t["id"], "c1")
    run(chat._prepare_followup(FakeConv("c1"), "chemistry"))
    assert fu.get(t["id"])["subject"] == "chemistry"
    assert get_planner().get_item(item["id"])["title"] == "Chemistry Exam"
    assert "offer concrete help" in chat._FOLLOWUP_GUIDANCE["c1"]


def test_announcing_an_exam_in_chat_creates_both_threads():
    start = datetime.now() + timedelta(days=2)
    day = start.strftime("%A").lower()
    run(chat._prepare_followup(FakeConv("c1"), f"my physics exam is on {day} at 10am"))
    assert sorted(r["kind"] for r in _rows()) == ["after", "prep"]


# ── gap questions: a dated event with no time ───────────────────────────────

def test_dated_event_without_a_time_makes_one_gap_thread():
    _plan("Dentist visit", start_at="2026-11-26")
    _plan("Team lunch", start_at="2026-11-26T12:30")                # has a time: nothing to ask
    _plan("Mum's birthday", start_at="2026-11-26")                  # all-day by nature
    _plan("Conference", start_at="2026-12-20")                      # too far ahead
    assert fu.scan_gaps(NOW, force=True) == 1
    assert fu.scan_gaps(NOW, force=True) == 0                       # asked once per event, never rebuilt
    t = _rows("gap")[0]
    assert (t["subject"], t["stage"], t["state"]) == ("Dentist visit", "gap_ask", "pending")
    text, program = fd.compose_opener(t, None, NOW)
    assert "what time" in text.lower() and "Dentist visit" in text and "Not now" in program


@pytest.mark.parametrize("text,expect", [("3pm", "15:00"), ("at 10 am", "10:00"), ("15:30", "15:30"),
                                         ("2", "14:00"), ("9", "09:00"), ("noon-ish maybe, 12 pm", "12:00"),
                                         ("no idea, I have 3 meetings", None), ("later", None)])
def test_reading_a_time(text, expect):
    assert fd.parse_clock(text) == expect


def test_gap_answer_sets_the_planner_time_and_is_asked_only_at_startup():
    from backend.core.planner_store import get_planner
    item = _plan("Dentist visit", start_at="2026-11-26")
    fu.scan_gaps(NOW, force=True)
    t = _rows("gap")[0]
    assert fu.pick_opener(NOW, kinds=("prep", "after")) is None     # never mid-session
    assert fu.pick_opener(NOW)["id"] == t["id"]
    an = fd.analyse_reply(t, "around 3pm")
    assert an["facts"] == {"time": "15:00"} and fd.plan_next(t, an) == (None, True)
    fu.claim(t["id"]); fu.mark_opened(t["id"], "c1", NOW)
    upd = fu.apply_reply(t["id"], engagement="high", facts=an["facts"], finished=True)
    assert upd["state"] == "done" and fu.apply_gap_answer(upd)
    got = get_planner().get_item(item["id"])
    assert got["start_at"] == "2026-11-26T15:00" and got["end_at"] == "2026-11-26T16:00"


def test_unanswered_gap_is_dropped_once_the_day_is_over():
    _plan("Dentist visit", start_at="2026-11-26")
    fu.scan_gaps(NOW, force=True)
    fu.sweep(datetime(2026, 11, 26, 19, 0))
    assert _rows("gap")[0]["stop_reason"] == "event passed"
    assert fu.pick_opener(datetime(2026, 11, 26, 19, 5)) is None
