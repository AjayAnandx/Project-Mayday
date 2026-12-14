"""Proactive V4 A0: the health metrics, each checked against a hand-computed answer."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.brain import budget, proactive_health as ph
from backend.brain.proactive import DIALS, dial

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)


def _store():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()._store


def _ts(days_ago=0.0, hours_ago=0.0):
    return (NOW - timedelta(days=days_ago, hours=hours_ago)).isoformat()


def _sug(outcome=None, *, type_="weekly_review", channel="toast", days_ago=1.0, why="because of a thing", cand=None):
    sid = "s_" + uuid.uuid4().hex[:8]
    _store()._insert("suggestions", {"id": sid, "candidate_id": cand, "ts": _ts(days_ago), "type": type_, "mode": "nudge",
                                     "channel": channel, "text": "x", "why": why, "expires_at": None,
                                     "outcome": outcome, "outcome_at": None, "latency_s": None})
    return sid


def _cand(gates=None, decision="deliver", days_ago=1.0):
    cid = "c_" + uuid.uuid4().hex[:8]
    _store()._insert("candidates", {"id": cid, "ts": _ts(days_ago), "type": "t", "source": "s", "text": "x", "why": "w",
                                    "evidence": "[]", "gates": json.dumps(gates or {}), "decision": decision,
                                    "reason": ""})
    return cid


def _metric(res, key):
    return next(m for m in res["metrics"] if m["key"] == key)


# ── empty database ──────────────────────────────────────────────────────────

def test_empty_history_judges_nothing_and_does_not_crash():
    res = ph.compute(14, NOW)
    assert {m["key"] for m in res["metrics"]} >= {"acceptance", "annoyance", "deep_focus_interruptions",
                                                  "unprompted_per_day", "autonomous_undone", "valid_why", "worker_calls"}
    for key in ("acceptance", "annoyance", "autonomous_undone", "valid_why", "deep_focus_interruptions"):
        assert _metric(res, key)["ok"] is None and _metric(res, key)["value"] in (None, 0)
    assert "error" not in {m["key"] for m in res["metrics"]}


# ── acceptance / annoyance ──────────────────────────────────────────────────

def test_acceptance_and_annoyance_from_real_reactions():
    for o in ["accepted"] * 5 + ["edited"] + ["dismissed", "dismissed", "less", "ignored"]:
        _sug(o)
    _sug(None)
    _sug(None)                                              # still pending: shown but not judged
    res = ph.compute(14, NOW)
    acc, ann = _metric(res, "acceptance"), _metric(res, "annoyance")
    assert acc["value"] == 0.6 and acc["ok"] is True and acc["n"] == 10        # 6 of 10 judged
    assert ann["value"] == 0.4 and ann["ok"] is False
    assert "12 shown, 10 judged" in acc["detail"]


def test_too_few_judged_items_means_no_verdict():
    for o in ["accepted", "dismissed", "accepted"]:
        _sug(o)
    res = ph.compute(14, NOW)
    assert _metric(res, "acceptance")["value"] == round(2 / 3, 3) and _metric(res, "acceptance")["ok"] is None


def test_digest_items_and_old_items_are_not_counted():
    for _ in range(6):
        _sug("accepted", channel="digest")                 # went to the digest: nothing was shown
        _sug("dismissed", days_ago=30)                     # outside the 14-day window
    assert _metric(ph.compute(14, NOW), "acceptance")["n"] == 0
    assert _metric(ph.compute(60, NOW), "acceptance")["n"] == 6      # a wider window sees the old ones


# ── deep focus, budget ──────────────────────────────────────────────────────

def test_non_urgent_popups_in_deep_focus_are_counted_but_urgent_are_not():
    bad = _cand({"G2": {"focus": True}})
    fine = _cand({"G2": {"focus": False}})
    _sug("accepted", cand=bad)
    _sug("accepted", cand=fine)
    _sug("accepted", cand=bad, type_="urgent:email")       # urgent mail may interrupt
    m = _metric(ph.compute(14, NOW), "deep_focus_interruptions")
    assert m["value"] == 1 and m["ok"] is False and "of 3 shown" in m["detail"]


def test_no_focus_violations_is_ok():
    _sug("accepted", cand=_cand({"G2": {"focus": False}}))
    assert _metric(ph.compute(14, NOW), "deep_focus_interruptions")["ok"] is True


def test_busiest_day_is_compared_to_the_dial_budget():
    budget_n = DIALS[dial()]["budget"]
    for _ in range(budget_n):
        _sug("accepted", days_ago=2.0)
    assert _metric(ph.compute(14, NOW), "unprompted_per_day")["ok"] is True
    _sug("accepted", days_ago=2.0)                         # one more on the same day
    m = _metric(ph.compute(14, NOW), "unprompted_per_day")
    assert m["value"] == budget_n + 1 and m["ok"] is False and f"≤ {budget_n}" in m["target"]


# ── actions, why ────────────────────────────────────────────────────────────

def _action(mode, undone=False, days_ago=1.0):
    _store()._insert("actions", {"id": "a_" + uuid.uuid4().hex[:8], "ts": _ts(days_ago), "mode": mode, "type": "k",
                                 "payload": "{}", "why": "w", "evidence": "[]", "undo_payload": "{}", "outcome": None,
                                 "undone_at": _ts(0.5) if undone else None})


def test_only_autonomous_actions_count_toward_undo_rate():
    for i in range(10):
        _action("autonomous", undone=(i == 0))
    for _ in range(4):
        _action("silent_prep", undone=True)                # prep notes being undone says nothing about autonomy
    m = _metric(ph.compute(14, NOW), "autonomous_undone")
    assert m["value"] == 0.1 and m["ok"] is False and m["n"] == 10 and "1 of 10 autonomous" in m["detail"]


def test_valid_why_rate_and_dropped_candidates():
    _sug("accepted", why="Because Dinesh's feedback is due Friday")
    _sug("accepted", why="   ")
    _cand(decision="rejected_unexplained")
    m = _metric(ph.compute(14, NOW), "valid_why")
    assert m["value"] == 0.5 and m["ok"] is False and "1 candidate(s) were dropped" in m["detail"]


# ── prep packs, frictions, state ────────────────────────────────────────────

def _prep(start_local: datetime, opened_before_h: float | None):
    opened = None
    if opened_before_h is not None:
        opened = (start_local - timedelta(hours=opened_before_h)).astimezone(timezone.utc).isoformat()
    _store()._insert("prep_packs", {"id": "p_" + uuid.uuid4().hex[:6], "target_key": uuid.uuid4().hex, "target_id": "x",
                                    "title": "t", "starts_at": start_local.strftime("%Y-%m-%dT%H:%M"), "content": "{}",
                                    "sources": "[]", "created_at": _ts(3), "opened_at": opened, "announced_at": None})


def test_prep_packs_opened_before_the_event_start():
    base = NOW.astimezone().replace(tzinfo=None)
    for i, opened in enumerate([2.0, 1.0, 0.5, None, -1.0]):     # -1 = opened an hour AFTER it started
        _prep(base - timedelta(days=1 + i * 0.1), opened)
    _prep(base + timedelta(days=2), None)                        # upcoming: not judged yet
    m = _metric(ph.compute(14, NOW), "prep_opened_before")
    assert m["n"] == 5 and m["value"] == 0.6 and m["ok"] is True and "3 of 5" in m["detail"]


def test_frictions_found_a_day_ahead():
    base = NOW.astimezone().replace(tzinfo=None)
    for i, lead_h in enumerate([48, 30, 26, 12, 3]):
        day = (base - timedelta(days=2 + i)).date()
        first_seen = datetime.combine(day, datetime.min.time()) - timedelta(hours=lead_h)
        _store()._insert("frictions", {"key": f"k{i}", "kind": "overlap", "severity": "high", "day": day.isoformat(),
                                       "title": "t", "detail": "{}", "evidence": "[]", "status": "open",
                                       "first_seen": first_seen.isoformat(timespec="seconds"),
                                       "last_seen": first_seen.isoformat(timespec="seconds")})
    m = _metric(ph.compute(14, NOW), "frictions_early")
    assert m["n"] == 5 and m["value"] == 0.6 and m["ok"] is False        # 3 of 5, target is 80%


def test_state_corrections_per_week():
    for i in range(3):
        _store()._conn.execute("INSERT INTO state_log(ts, state, reasons, corrected) VALUES (?,?,?,?)",
                               (_ts(i + 1), "stressed", "[]", "calm"))
    m = _metric(ph.compute(14, NOW), "state_corrections")
    assert m["value"] == 1.5 and m["ok"] is False
    assert _metric(ph.compute(7, NOW), "state_corrections")["ok"] is None       # judged only after 2 weeks


# ── follow-up openers ───────────────────────────────────────────────────────

def test_follow_up_opener_funnel():
    from backend.brain import followups as fu
    now = datetime(2026, 11, 25, 10, 0)
    for subj, how in (("physics", "answered"), ("chemistry", "ignored"), ("biology", "stopped")):
        t = fu.ensure_thread(fu.detect(f"my {subj} exam starts today", now), "x", now=now)
        fu.mark_opened(t["id"], "c-" + subj, now + timedelta(hours=4))
        if how == "answered":
            fu.apply_reply(t["id"], engagement="high", now=now + timedelta(hours=5))
        elif how == "stopped":
            fu.apply_reply(t["id"], engagement="off", wants_to_stop=True, now=now + timedelta(hours=5))
        else:
            fu.sweep(now + timedelta(hours=30))
    res = ph.compute(14, datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc))
    m = _metric(res, "followup_answered")
    assert m["n"] == 3 and m["ok"] is None                                    # informational: never red or green
    assert "3 shown, 2 answered" in m["detail"] and "user asked to stop" in m["detail"] and "1 ignored" in m["detail"]


# ── worker calls ────────────────────────────────────────────────────────────

def test_worker_calls_today_and_ceiling(monkeypatch):
    monkeypatch.setattr(budget, "ceiling", lambda: 4)
    import backend.assistant.llm_client as lc

    class L:
        def chat(self, *a, **k):
            return {}
    monkeypatch.setattr(lc, "get_worker_client", lambda: L())
    for _ in range(4):
        budget.worker("capture").chat([])
    with pytest.raises(budget.BudgetExceeded):
        budget.worker("prep").chat([])
    m = _metric(ph.compute(14, datetime.now(timezone.utc)), "worker_calls")
    assert m["value"] == 4 and m["ok"] is True and "capture 4" in m["detail"] and "1 call(s) skipped" in m["detail"]


# ── robustness, summary, endpoint ───────────────────────────────────────────

def test_one_broken_source_does_not_blank_the_view(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("table missing")
    monkeypatch.setattr(ph, "_action_metrics", boom)
    res = ph.compute(14, NOW)
    assert "error" in {m["key"] for m in res["metrics"]} and "acceptance" in {m["key"] for m in res["metrics"]}


def test_summary_counts_and_days_are_clamped():
    for o in ["accepted"] * 6:
        _sug(o)
    res = ph.compute(9999, NOW)
    assert res["days"] == 90
    s = res["summary"]
    assert s["on_target"] >= 1 and s["on_target"] + s["off_target"] + s["not_enough_data"] == len(res["metrics"])


def test_endpoint_is_separate_from_the_memory_tier_health_view():
    from backend.api import brain as brain_api
    app = FastAPI()
    app.include_router(brain_api.router)
    c = TestClient(app)
    res = c.get("/api/brain/proactive/health?days=7").json()
    assert res["days"] == 7 and any(m["key"] == "acceptance" for m in res["metrics"])
    old = c.get("/api/brain/health").json()                  # the V3 view is untouched
    assert "metrics" not in old and "graph" in old and "facts" in old


# ── weekly self-report ───────────────────────────────────────────────────────

def test_weekly_lines_nothing_to_say_is_empty():
    assert ph.weekly_lines(NOW) == []


def test_weekly_lines_summarise_use_learning_and_stopped_types():
    for outcome, t in [("accepted", "weekly_review"), ("accepted", "weekly_review"), ("edited", "prep_pack"),
                       ("dismissed", "intent_prereqs"), ("ignored", "intent_prereqs"), ("unseen", "intent_prereqs")]:
        _sug(outcome, type_=t, days_ago=2)
    _sug("accepted", type_="old_type", days_ago=20)                    # outside the week
    _store()._insert("lessons", {"id": "l1", "trigger": "t", "lesson": "Keep replies short, call 9876543210 never",
                                 "scope": None, "votes": 2, "status": "active", "evidence": "[]",
                                 "created_at": _ts(2), "updated_at": _ts(2)})
    _store()._insert("type_stats", {"type": "followup:exam", "accepts": 0, "dismisses": 4, "ignores": 0, "edits": 0,
                                    "undos": 0, "later": 0, "threshold_offset": 0.35, "updated_at": _ts(1)})
    lines = ph.weekly_lines(NOW)
    assert lines[0] == "Suggested 6 things: 3 used, 2 turned down, 1 never seen (no Mayday window was open)."
    assert lines[1] == "Most useful: weekly review ×2, prep pack ×1"
    assert lines[2].startswith("Learned: Keep replies short") and "9876543210" not in lines[2]   # redacted
    assert lines[3] == "Stopped bringing up: check-ins about exam (you kept turning them down)."
    assert not any("old type" in l for l in lines)


def test_sunday_evening_digest_has_the_weekly_section_and_other_days_do_not(monkeypatch):
    from datetime import datetime as dt
    from backend.core import planner_digest as pd
    monkeypatch.setattr(ph, "weekly_lines", lambda now=None: ["Suggested 1 thing: 1 used, 0 turned down."])
    sunday, monday = dt(2026, 11, 29, 21, 0), dt(2026, 11, 30, 21, 0)
    heads = lambda d: [h for h, _ in pd.build_digest("evening", now=d)["sections"]]
    assert "How Mayday did this week" in heads(sunday)
    assert "How Mayday did this week" not in heads(monday)
    morning = [h for h, _ in pd.build_digest("morning", now=dt(2026, 11, 29, 7, 30))["sections"]]
    assert "How Mayday did this week" not in morning                      # only the evening review carries it


# ── repeat mistakes and privacy leaks ────────────────────────────────────────

def _lesson(lid, created_days_ago, updated_days_ago, status="active"):
    _store()._insert("lessons", {"id": lid, "trigger": "t", "lesson": "l", "scope": None, "votes": 1, "status": status,
                                 "evidence": "[]", "created_at": _ts(created_days_ago),
                                 "updated_at": _ts(updated_days_ago)})


def test_repeat_mistakes_not_enough_data_is_not_judged():
    for i in range(3):
        _lesson(f"a{i}", 40, 2)                                   # 3 recurred, below the minimum sample
    m = _metric(ph.compute(14, NOW), "repeat_mistakes")
    assert m["value"] == 1.0 and m["ok"] is None and m["n"] == 3


def test_repeat_mistakes_judged_against_the_previous_period():
    for i in range(2):
        _lesson(f"new{i}", 3, 3)                                  # created this period: not a repeat
    for i in range(3):
        _lesson(f"rep{i}", 40, 2)                                 # came up again: 3 of 5 = 60%
    for i in range(8):
        _lesson(f"p{i}", 60, 20)                                  # previous period: 8 touched ...
    for i in range(2):
        _lesson(f"q{i}", 25, 20)                                  # ... 2 created in that period, 8 of 10 repeats = 80%
    m = _metric(ph.compute(14, NOW), "repeat_mistakes")
    assert m["value"] == pytest.approx(0.6) and m["ok"] is True   # 60% <= 80%: falling
    assert "3 of 5" in m["detail"] and "8 of 10" in m["detail"]
    _lesson("rejected", 40, 1, status="rejected")                 # a rejected lesson is not a mistake
    assert _metric(ph.compute(14, NOW), "repeat_mistakes")["n"] == 5


def _signal(value, days_ago=1.0):
    _store()._conn.execute("INSERT INTO signals(ts, kind, source, value) VALUES (?, 'app_focus', 'desktop', ?)",
                           (_ts(days_ago), json.dumps(value)))


def test_privacy_scan_is_clean_on_sanitised_data_and_unjudged_when_empty():
    assert _metric(ph.compute(14, NOW), "privacy_leaks")["ok"] is None
    _signal({"category": "code", "minutes": 20})
    _sug(None, why="You told me about the exam")
    m = _metric(ph.compute(14, NOW), "privacy_leaks")
    assert m["value"] == 0 and m["ok"] is True and "clean" in m["detail"]


def test_privacy_scan_finds_titles_urls_and_coordinates_that_reached_storage():
    _signal({"category": "browser", "title": "Bank statement - Chrome"})
    _signal({"url": "https://example.com/private", "note": "x"})
    _signal({"place": "home", "where": "12.97160, 80.22090"})
    _sug(None, why="You were near 12.9716, 80.2209 at noon")
    _signal({"title": "old row"}, days_ago=60)                    # outside the window
    m = _metric(ph.compute(14, NOW), "privacy_leaks")
    assert m["value"] == 4 and m["ok"] is False
    assert "'title' key" in m["detail"] and "'url' key" in m["detail"] and "2 coordinate pair" in m["detail"]
