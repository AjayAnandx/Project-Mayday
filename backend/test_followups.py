from datetime import datetime, timedelta

import pytest

from backend.brain import followups as fu

NOW = datetime(2026, 11, 25, 10, 0)  # a Wednesday, 10:00


# ── detection ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,topic,subject", [
    ("my exam starts today", "exam", ""),
    ("My physics exam is tomorrow, wish me luck", "exam", "physics"),
    ("I have an interview tomorrow at 3pm", "interview", ""),
    ("i have a maths test on friday", "exam", "maths"),
    ("my TCS exam starts today", "exam", "tcs"),
    ("I'm giving a presentation tomorrow", "presentation", ""),
    ("my dentist appointment is tomorrow", "appointment", "dentist"),
])
def test_detect_announcements(text, topic, subject):
    d = fu.detect(text, NOW)
    assert d and d["topic"] == topic and d["subject"] == subject


@pytest.mark.parametrize("text", [
    "when is my exam?",
    "what should I eat before my exam today",
    "show me my exam schedule for tomorrow",
    "my exam results are out today",
    "I had my exam yesterday and it was hard",
    "the exam page is broken",
    "exams are tough",
    "my exam",                      # no date: nothing to follow up on yet
    "remind me about interview prep notes tomorrow",  # no first-person event claim
    "",
])
def test_detect_ignores_non_announcements(text):
    assert fu.detect(text, NOW) is None


def test_detect_times_and_due_after():
    d = fu.detect("my exam starts today", NOW)  # no clock time: under way now, 3h exam
    assert d["start"] == NOW and d["due_after"] == NOW + timedelta(hours=3)
    d = fu.detect("I have an interview tomorrow at 3pm", NOW)
    assert d["start"] == datetime(2026, 11, 26, 15, 0) and d["time_explicit"]
    assert d["due_after"] == datetime(2026, 11, 26, 16, 30)
    d = fu.detect("my viva is on friday", NOW)
    assert d["start"] == datetime(2026, 11, 27, 9, 0)


def test_detect_weekday_same_day_means_next_week():
    d = fu.detect("my exam is on wednesday", NOW)  # NOW is Wednesday -> next one
    assert d["start"].date() == (NOW + timedelta(days=7)).date()


# ── threads ─────────────────────────────────────────────────────────────────

def _thread(text="my physics exam starts today", now=NOW):
    return fu.ensure_thread(fu.detect(text, now), text, now=now)


@pytest.mark.parametrize("text", ["I have to write tests for the planner tomorrow", "my tests are failing today",
                                  "I'm running the test suite today", "my integration tests break tomorrow"])
def test_software_tests_are_not_exams(text):
    assert fu.detect(text, NOW) is None


@pytest.mark.parametrize("text,subject", [("my maths test is tomorrow", "maths"),
                                          ("I have my unit test tomorrow", ""),
                                          ("I have to write my physics test tomorrow", "physics")])
def test_school_tests_still_detected(text, subject):
    d = fu.detect(text, NOW)
    assert d and d["topic"] == "exam" and d["subject"] == subject


def test_bare_afternoon_hour_means_pm():
    assert fu.detect("my exam is tomorrow at 2", NOW)["start"].hour == 14
    assert fu.detect("my exam is tomorrow at 9", NOW)["start"].hour == 9
    assert fu.detect("my exam is tomorrow at 2 am", NOW)["start"].hour == 2


def test_ensure_thread_dedupes_same_event():
    a = _thread()
    b = _thread("my physics exam is today, so nervous")
    assert a["id"] == b["id"] and a["state"] == "pending" and a["stage"] == "how_was_it"
    assert _thread("my chemistry exam starts today")["id"] != a["id"]


def test_disabled_creates_nothing(monkeypatch):
    monkeypatch.setattr(fu, "settings", lambda: {**fu.DEFAULTS, "enabled": False})
    assert _thread() is None


def test_opener_only_after_event_ends():
    t = _thread()
    assert fu.pick_opener(NOW + timedelta(hours=1)) is None          # exam still on
    later = NOW + timedelta(hours=4)                                  # 14:00
    assert fu.pick_opener(later)["id"] == t["id"]


def test_opener_respects_quiet_hours():
    _thread()
    assert fu.pick_opener(datetime(2026, 11, 25, 23, 30)) is None
    assert fu.pick_opener(datetime(2026, 11, 26, 6, 0)) is None
    assert fu.pick_opener(datetime(2026, 11, 26, 8, 0)) is not None


def test_quiet_hours_parsing():
    assert fu.in_quiet_hours(datetime(2026, 1, 1, 23, 0), "22:00-07:00")
    assert not fu.in_quiet_hours(datetime(2026, 1, 1, 12, 0), "22:00-07:00")
    assert fu.in_quiet_hours(datetime(2026, 1, 1, 13, 0), "12:00-14:00")  # same-day window
    assert not fu.in_quiet_hours(datetime(2026, 1, 1, 13, 0), "garbage")


def test_opened_thread_is_not_picked_again_and_marks_asked():
    t = _thread()
    later = NOW + timedelta(hours=4)
    row = fu.mark_opened(t["id"], "conv1", later)
    assert row["state"] == "open" and row["asked_count"] == 1 and row["conv_id"] == "conv1"
    assert fu.pick_opener(later + timedelta(minutes=1)) is None
    assert fu.pick_opener(later + timedelta(days=2)) is None  # open threads never re-open on their own


def test_only_one_connection_can_claim_an_opener():
    t = _thread()
    assert fu.claim(t["id"]) is True
    assert fu.claim(t["id"]) is False                  # second device/tab loses the race
    assert fu.pick_opener(NOW + timedelta(hours=4)) is None
    fu.release(t["id"])                                # opener failed to send: back in the queue
    assert fu.pick_opener(NOW + timedelta(hours=4))["id"] == t["id"]


def test_global_cooldown_between_threads():
    a = _thread("my physics exam starts today")
    b = _thread("my chemistry exam starts today")
    later = NOW + timedelta(hours=4)
    fu.mark_opened(a["id"], "c1", later)
    assert fu.pick_opener(later + timedelta(hours=1)) is None        # inside min_hours_between
    nxt = fu.pick_opener(later + timedelta(hours=7))
    assert nxt and nxt["id"] == b["id"]


# ── reply handling / stop rules ─────────────────────────────────────────────

def _open(now=NOW + timedelta(hours=4)):
    t = _thread()
    fu.mark_opened(t["id"], "c1", now)
    return t["id"], now


def test_engaged_replies_keep_thread_open_and_collect_facts():
    tid, now = _open()
    r = fu.apply_reply(tid, engagement="high", facts={"difficulty": "tough", "subject": "physics"},
                       next_stage="paper_details", now=now + timedelta(minutes=2))
    assert r["state"] == "open" and r["stage"] == "paper_details" and r["low_streak"] == 0
    assert fu.facts_of(r) == {"difficulty": "tough", "subject": "physics"}
    r = fu.apply_reply(tid, engagement="medium", facts={"paper": "paper 2", "difficulty": ""}, now=now)
    assert fu.facts_of(r)["paper"] == "paper 2" and fu.facts_of(r)["difficulty"] == "tough"  # blank never erases


def test_two_low_replies_in_a_row_stop_it():
    tid, now = _open()
    assert fu.apply_reply(tid, engagement="low", now=now)["state"] == "open"
    r = fu.apply_reply(tid, engagement="off", now=now)
    assert r["state"] == "stopped" and "low engagement" in r["stop_reason"]


def test_one_low_then_engaged_resets_the_streak():
    tid, now = _open()
    fu.apply_reply(tid, engagement="low", now=now)
    r = fu.apply_reply(tid, engagement="high", now=now)
    assert r["low_streak"] == 0 and r["state"] == "open"
    assert fu.apply_reply(tid, engagement="low", now=now)["state"] == "open"


def test_stop_request_and_topic_change_stop_immediately():
    tid, now = _open()
    assert fu.apply_reply(tid, engagement="high", wants_to_stop=True, now=now)["stop_reason"] == "user asked to stop"
    t2 = fu.ensure_thread(fu.detect("my maths exam starts today", NOW), "x", now=NOW)
    fu.mark_opened(t2["id"], "c2", NOW + timedelta(hours=8))
    assert fu.apply_reply(t2["id"], engagement="medium", topic_changed=True, now=now)["state"] == "stopped"


def test_question_limit_stops():
    tid, now = _open()
    for _ in range(4):
        fu.mark_opened(tid, "c1", now)  # four more questions asked -> 5
    assert fu.get(tid)["asked_count"] == 5
    assert fu.apply_reply(tid, engagement="high", now=now)["stop_reason"] == "question limit reached"


def test_stopped_thread_never_reopens_or_changes():
    tid, now = _open()
    fu.apply_reply(tid, engagement="high", wants_to_stop=True, now=now)
    assert fu.pick_opener(now + timedelta(days=3)) is None
    before = fu.get(tid)
    assert fu.apply_reply(tid, engagement="high", now=now)["state"] == "stopped"
    assert fu.mark_opened(tid, "c9", now)["asked_count"] == before["asked_count"]


def test_finished_marks_done():
    tid, now = _open()
    assert fu.apply_reply(tid, engagement="high", finished=True, now=now)["state"] == "done"


def test_open_thread_for_conversation_and_window():
    tid, now = _open()
    assert fu.open_thread_for("c1", now)["id"] == tid
    # reload + reply in a fresh conversation still finds it inside the reply window ...
    assert fu.open_thread_for("other", now + timedelta(hours=2))["id"] == tid
    # ... but not after the window has passed
    assert fu.open_thread_for("other", now + timedelta(hours=30)) is None


# ── ignored openers ─────────────────────────────────────────────────────────

def test_ignored_opener_reasked_once_next_morning_then_stopped():
    tid, now = _open()
    assert fu.sweep(now + timedelta(hours=1)) == 0                     # still inside the reply window
    day2 = now + timedelta(hours=20)
    assert fu.sweep(day2) == 1
    row = fu.get(tid)
    assert row["state"] == "pending" and row["ignored_count"] == 1
    assert row["due_after"] == "2026-11-27T09:00:00" or row["due_after"].endswith("T09:00:00")
    # shown again, ignored again -> stopped for good
    fu.mark_opened(tid, "c1", day2 + timedelta(days=1))
    assert fu.sweep(day2 + timedelta(days=2)) == 1
    row = fu.get(tid)
    assert row["state"] == "stopped" and row["stop_reason"] == "opener ignored twice"


def test_replied_opener_is_not_counted_as_ignored():
    tid, now = _open()
    fu.apply_reply(tid, engagement="high", facts={"difficulty": "tough"}, now=now + timedelta(minutes=5))
    assert fu.sweep(now + timedelta(hours=2)) == 0 and fu.get(tid)["state"] == "open"   # still talking
    # answered once, then went quiet mid-dialogue: closed (not "ignored"), and what we learned is kept
    assert fu.sweep(now + timedelta(days=2)) == 1
    row = fu.get(tid)
    assert row["state"] == "stopped" and row["stop_reason"] == "user went quiet" and row["ignored_count"] == 0
    assert _stats().get("ignores", 0) == 0 and _stats().get("dismisses", 0) == 0
    assert len(fu._store()._rows("SELECT * FROM episodes WHERE kind='followup'")) == 1


# ── Planner events become threads ───────────────────────────────────────────

def _plan(title, kind="event", **fields):
    from backend.core.planner_store import get_planner
    return get_planner().create_item(title, kind=kind, **fields)


def _threads():
    return fu._store()._rows("SELECT * FROM followups ORDER BY created_at")


@pytest.fixture(autouse=True)
def _fresh_scan():
    fu._scan_state["last"] = None


@pytest.mark.parametrize("title,expected", [
    ("Physics exam", ("exam", "physics")), ("Maths test", ("exam", "maths")),
    ("Interview with Acme", ("interview", "")), ("Final viva", ("exam", "")),
    ("Dentist appointment", ("appointment", "dentist")),
])
def test_titles_that_are_the_event(title, expected):
    assert fu.topic_of_title(title) == expected


@pytest.mark.parametrize("title", [
    "Study for physics exam", "Revise chemistry for exam", "Print exam hall ticket", "Exam fees payment",
    "Register for interview", "Prepare interview questions", "exam results", "when is the exam?",
    "Buy a test tube", "", "Buy groceries",
])
def test_prep_and_admin_titles_are_not_the_event(title):
    assert fu.topic_of_title(title) is None


def test_ended_exam_in_the_planner_creates_a_thread_linked_to_it():
    item = _plan("Physics exam", start_at="2026-11-25T09:00")           # ~3h exam -> over by 12:00
    assert fu.scan_planner(datetime(2026, 11, 25, 13, 0), force=True) == 1
    t = _threads()[0]
    assert (t["topic"], t["subject"], t["event_ref"], t["state"]) == ("exam", "physics", item["id"], "pending")
    assert fu.pick_opener(datetime(2026, 11, 25, 13, 5))["id"] == t["id"]


def test_planner_default_one_hour_end_does_not_trigger_early():
    _plan("Physics exam", start_at="2026-11-25T09:00")                  # Planner sets end_at = 10:00 itself
    assert fu.scan_planner(datetime(2026, 11, 25, 10, 30), force=True) == 0   # exam still on
    assert fu.scan_planner(datetime(2026, 11, 25, 12, 30), force=True) == 1


def test_a_later_end_set_by_the_user_is_respected():
    _plan("Physics exam", start_at="2026-11-25T09:00", end_at="2026-11-25T14:00")
    assert fu.scan_planner(datetime(2026, 11, 25, 13, 0), force=True) == 0
    assert fu.scan_planner(datetime(2026, 11, 25, 14, 30), force=True) == 1


def test_future_old_recurring_and_cancelled_items_are_skipped():
    _plan("Physics exam", start_at="2026-11-27T09:00")                  # not yet
    _plan("Chemistry exam", start_at="2026-11-10T09:00")                # long ago
    _plan("Maths exam", start_at="2026-11-25T09:00", recurrence={"freq": "weekly"})
    _plan("Biology exam", start_at="2026-11-25T09:00", status="cancelled")
    _plan("Study for history exam", kind="task", due_at="2026-11-25T08:00")
    assert fu.scan_planner(datetime(2026, 11, 25, 15, 0), force=True) == 0
    assert _threads() == []


def test_a_task_or_date_only_exam_counts_too():
    _plan("Economics exam", kind="task", due_at="2026-11-25")           # date only: over by 18:00
    assert fu.scan_planner(datetime(2026, 11, 25, 17, 0), force=True) == 0
    assert fu.scan_planner(datetime(2026, 11, 25, 19, 0), force=True) == 1


def test_scan_is_idempotent_and_throttled():
    _plan("Physics exam", start_at="2026-11-25T09:00")
    now = datetime(2026, 11, 25, 13, 0)
    assert fu.scan_planner(now) == 1
    assert fu.scan_planner(now + timedelta(minutes=1)) == 0              # throttled
    assert fu.scan_planner(now + timedelta(minutes=30)) == 0             # allowed again, nothing new
    assert len(_threads()) == 1


def test_chat_announcement_and_planner_item_are_one_thread():
    fu.ensure_thread(fu.detect("my exam starts today", datetime(2026, 11, 25, 9, 0)), "my exam starts today",
                     now=datetime(2026, 11, 25, 9, 0))                   # no subject known in chat
    item = _plan("Physics exam", start_at="2026-11-25T09:00")
    fu.scan_planner(datetime(2026, 11, 25, 13, 0), force=True)
    rows = _threads()
    assert len(rows) == 1 and rows[0]["subject"] == "physics" and rows[0]["event_ref"] == item["id"]


def test_two_different_exams_the_same_day_stay_two_threads():
    fu.ensure_thread(fu.detect("my physics exam starts today", datetime(2026, 11, 25, 9, 0)), "x",
                     now=datetime(2026, 11, 25, 9, 0))
    _plan("Chemistry exam", start_at="2026-11-25T09:00")
    fu.scan_planner(datetime(2026, 11, 25, 13, 0), force=True)
    assert sorted(r["subject"] for r in _threads()) == ["chemistry", "physics"]


def test_disabled_scan_creates_nothing(monkeypatch):
    _plan("Physics exam", start_at="2026-11-25T09:00")
    monkeypatch.setattr(fu, "settings", lambda: {**fu.DEFAULTS, "enabled": False})
    assert fu.scan_planner(datetime(2026, 11, 25, 13, 0), force=True) == 0


# ── learning ────────────────────────────────────────────────────────────────

def _stats(topic="exam"):
    from backend.brain import feedback
    return feedback.type_stat(f"followup:{topic}") or {}


def test_engaged_thread_teaches_that_this_kind_of_checkin_is_welcome():
    tid, now = _open()
    fu.apply_reply(tid, engagement="high", finished=True, now=now)
    assert _stats()["accepts"] == 1.0 and _stats()["threshold_offset"] < 0


def test_user_stop_teaches_dismissal_and_repeated_stops_mute_the_topic():
    subjects = ["physics", "chemistry", "biology", "history", "geography", "economics", "civics"]
    for i, subj in enumerate(subjects):  # 7 x +0.05 passes the 0.3 mute line
        t = fu.ensure_thread(fu.detect(f"my {subj} exam starts today", NOW), "x", now=NOW)
        fu.mark_opened(t["id"], f"c{i}", NOW + timedelta(hours=4))
        fu.apply_reply(t["id"], engagement="off", wants_to_stop=True, now=NOW)
    assert _stats()["dismisses"] == 7 and fu.topic_muted("exam")
    fresh = fu.ensure_thread(fu.detect("my maths exam starts today", NOW), "x", now=NOW)
    assert fresh and fu.pick_opener(NOW + timedelta(hours=40)) is None         # muted: never opened again
    assert not fu.topic_muted("interview")                                    # other topics unaffected


def test_ignored_openers_are_learned_as_ignores():
    tid, now = _open()
    fu.sweep(now + timedelta(hours=20))
    assert _stats()["ignores"] == 1


def test_finished_thread_leaves_one_episode_with_what_was_learned():
    tid, now = _open()
    fu.apply_reply(tid, engagement="high", facts={"difficulty": "tough", "hard_parts": "thermodynamics",
                                                  "score": "9876543210"}, now=now)
    fu.apply_reply(tid, engagement="high", finished=True, now=now)
    eps = fu._store()._rows("SELECT * FROM episodes WHERE kind='followup'")
    assert len(eps) == 1
    assert "tough" in eps[0]["summary"] and "thermodynamics" in eps[0]["summary"]
    assert "9876543210" not in eps[0]["summary"]                       # redacted like every prompt-bound string
    assert eps[0]["outcome"] == "done"


def test_no_facts_no_episode():
    tid, now = _open()
    fu.apply_reply(tid, engagement="off", wants_to_stop=True, now=now)
    assert fu._store()._rows("SELECT * FROM episodes WHERE kind='followup'") == []
