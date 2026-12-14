"""A1b slice 1: understanding mail (invites, proposed times, requests), the Planner conflict check, and the log."""
import base64
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.brain import ledger, proactive as pr
from backend.brain.watch import deciders, email_understand as eu, inbox, pipeline
from backend.test_brain_proactive import NOON, env, kg  # noqa: F401  (env: shared autouse fixture)

NOW = datetime(2026, 11, 27, 10, 0)           # a Friday


def _b(s):
    return base64.urlsafe_b64encode(s.encode()).decode()


def msg(frm, subject, text="", ics=None, headers=None, mid="m1"):
    parts = [{"mimeType": "text/plain", "body": {"data": _b(text)}}]
    if ics:
        parts.append({"mimeType": "text/calendar", "body": {"data": _b(ics)}})
    hs = [{"name": "From", "value": frm}, {"name": "Subject", "value": subject}] + (headers or [])
    return {"id": mid, "payload": {"headers": hs, "parts": parts}}


def ics(summary="Launch sync", start="20261130T093000Z", end="20261130T103000Z", method="REQUEST", extra=""):
    return ("BEGIN:VCALENDAR\r\nMETHOD:" + method + "\r\nBEGIN:VEVENT\r\nSUMMARY:" + summary + "\r\nDTSTART:" + start
            + "\r\n" + (f"DTEND:{end}\r\n" if end else "") + extra
            + "ORGANIZER;CN=Priya Rao:mailto:priya@example.com\r\nEND:VEVENT\r\nEND:VCALENDAR")


def local_from_utc(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%dT%H:%M")


# ── the .ics reader ──────────────────────────────────────────────────────────

def test_ics_utc_times_become_local_and_folded_lines_join():
    folded = ics(summary="Launch", start="20261130T093000Z").replace("SUMMARY:Launch", "SUMMARY:Launch sy\r\n nc")
    got = eu.parse_ics(folded)
    assert got["title"] == "Launch sync" and got["start"] == local_from_utc(2026, 11, 30, 9, 30)
    assert got["end"] == local_from_utc(2026, 11, 30, 10, 30) and got["organizer"] == "Priya Rao"


def test_ics_floating_all_day_cancelled_and_not_a_calendar():
    assert eu.parse_ics(ics(start="20261130T150000", end=None))["start"] == "2026-11-30T15:00"
    assert eu.parse_ics(ics(start="20261130", end="20261201"))["all_day"] is True
    assert eu.parse_ics(ics(extra="STATUS:CANCELLED\r\n"))["cancelled"] is True
    assert eu.parse_ics("hello") is None and eu.parse_ics("") is None


# ── classifying ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("m,kind", [
    (msg("Priya Rao <p@x.com>", "Invitation: Launch sync", ics=ics()), "meeting_invite"),
    (msg("Priya <p@x.com>", "Updated invitation: Launch sync", ics=ics()), "meeting_update"),
    (msg("Priya <p@x.com>", "Canceled: Launch sync", ics=ics(method="CANCEL")), "meeting_cancel"),
    (msg("Priya <p@x.com>", "Accepted: Launch sync", ics=ics(method="REPLY")), "notification"),
    (msg("Dev <d@x.com>", "Re: sync", "Hi, can we meet tomorrow at 3pm to go over the deck?"), "time_proposal"),
    (msg("Boss <b@x.com>", "Report", "Could you send the report by Friday? Thanks"), "deadline"),
    (msg("Boss <b@x.com>", "Quick favour", "Could you review the draft when you can?"), "request_for_action"),
    (msg("Shop <orders@shop.com>", "Your order confirmation", "Thanks for your order"), "receipt"),
    (msg("Air <a@air.com>", "Your itinerary", "Boarding pass attached"), "travel"),
    (msg("Post <p@post.com>", "Update", "Your parcel is out for delivery"), "delivery"),
    (msg("Shop <n@shop.com>", "50% off sale", "Great deals", headers=[{"name": "List-Unsubscribe", "value": "<x>"}]), "promo"),
    (msg("News <n@news.com>", "Weekly digest", "Stories. Unsubscribe here"), "newsletter"),
    (msg("Sys <no-reply@app.com>", "Your login", "A new login was detected"), "notification"),
    (msg("Mum <m@x.com>", "Hello", "How are you doing these days?"), "personal"),
])
def test_kinds(m, kind):
    assert eu.understand(m, NOW)["kind"] == kind


def test_entities_hold_names_and_times_but_never_an_address():
    u = eu.understand(msg("Priya Rao <priya@example.com>", "Invitation: Launch sync", ics=ics()), NOW)
    assert "@" not in repr(u) and u["sender"] == "Priya Rao"
    assert u["entities"]["start"] == local_from_utc(2026, 11, 30, 9, 30)
    t = eu.understand(msg("Dev <d@x.com>", "Re: sync", "can we meet tomorrow at 3pm?"), NOW)["entities"]
    assert t["start"] == "2026-11-28T15:00" and t["end"] == "2026-11-28T16:00"


def test_a_bare_proposal_without_a_time_is_not_a_time_proposal():
    assert eu.understand(msg("Dev <d@x.com>", "sync", "can we catch up sometime soon?"), NOW)["kind"] == "personal"


# ── the Planner conflict check and the decisions ─────────────────────────────

@pytest.fixture
def planner(tmp_path, monkeypatch):
    import backend.core.planner_store as plmod
    real = plmod.PlannerStore(base_dir=tmp_path / "planner", migrate=False)
    monkeypatch.setattr("backend.core.planner_store.get_planner", lambda: real)
    return real


def test_overlap_rules(planner):
    planner.create_item("Standup", kind="event", start_at="2026-11-30T10:00", end_at="2026-11-30T11:00")
    planner.create_item("Holiday", kind="event", start_at="2026-11-30", all_day=True)

    def f(a, b):
        return deciders.conflicts(datetime.fromisoformat(a), datetime.fromisoformat(b))
    assert [c["title"] for c in f("2026-11-30T10:30", "2026-11-30T11:30")] == ["Standup"]
    assert f("2026-11-30T11:00", "2026-11-30T12:00") == []              # touching is not overlapping
    assert f("2026-11-30T10:56", "2026-11-30T12:00") == []              # under 5 minutes
    task = planner.create_item("Write report", kind="task")
    planner.schedule_item(task["id"], "2026-11-30T14:00", "2026-11-30T15:00")
    assert [c["title"] for c in f("2026-11-30T14:30", "2026-11-30T15:30")] == ["Write report"]


def _decide(m, now=NOW):
    return deciders.decide({"id": "w_test"}, eu.understand(m, now), now)


def test_free_invite_becomes_an_add_tentative_nudge(planner):
    [c] = _decide(msg("Priya Rao <p@x.com>", "Invitation: Launch sync", ics=ics(start="20261130T093000Z")))
    assert c["type"] == "meeting_invite" and c["mode"] == "nudge" and c["evidence"] == ["w:w_test"]
    assert c["action"]["kind"] == "planner_create_event" and c["action"]["payload"]["title"] == "Launch sync"
    assert "Priya Rao" in c["why"] and "you are free then" in c["why"]


def test_clashing_invite_becomes_a_framing_card_with_two_options(planner):
    start = local_from_utc(2026, 11, 30, 9, 30)
    planner.create_item("Dentist", kind="event", start_at=start, end_at=local_from_utc(2026, 11, 30, 10, 30))
    [c] = _decide(msg("Priya Rao <p@x.com>", "Invitation: Launch sync", ics=ics()))
    assert c["type"] == "meeting_conflict" and c["mode"] == "framing" and "Dentist" in c["text"]
    assert [o["label"] for o in c["options"]] == ["Add anyway (tentative)", "Leave it"] and c["options"][1]["action"] is None


def test_already_in_the_planner_and_all_day_invites_say_nothing(planner):
    planner.create_item("Launch sync", kind="event", start_at=local_from_utc(2026, 11, 30, 9, 30))
    assert _decide(msg("P <p@x.com>", "Invitation: Launch sync", ics=ics())) == []
    assert _decide(msg("P <p@x.com>", "Invitation: Offsite", ics=ics(summary="Offsite", start="20261130", end="20261201"))) == []


def test_cancel_and_update_only_speak_when_the_event_is_in_the_planner(planner):
    cancel = msg("Priya Rao <p@x.com>", "Canceled: Launch sync", ics=ics(method="CANCEL"))
    assert _decide(cancel) == []
    planner.create_item("Launch sync", kind="event", start_at=local_from_utc(2026, 11, 30, 9, 30))
    [c] = _decide(cancel)
    assert c["type"] == "meeting_cancelled" and "remove it from your Planner" in c["text"] and c["chat_prompt"]
    [u] = _decide(msg("Priya Rao <p@x.com>", "Updated invitation: Launch sync", ics=ics(start="20261201T093000Z")))
    assert u["type"] == "meeting_updated"


def test_a_time_proposal_is_treated_like_an_invite(planner):
    [c] = _decide(msg("Dev <d@x.com>", "Re: sync", "can we meet tomorrow at 3pm?"))
    assert c["type"] == "meeting_invite" and c["action"]["payload"]["start_at"] == "2026-11-28T15:00"


def test_requests_become_a_task_nudge_and_bulk_mail_is_ignored(planner):
    [c] = [x for x in _decide(msg("Boss <b@x.com>", "Report", "Could you send the report by Friday? Thanks"))
           if x["type"] != "email_reminder"]          # the reminder chip has its own test
    assert c["type"] == "email_request" and c["action"] == {"kind": "planner_create_task",
                                                            "payload": {"title": "Report", "due_at": "2026-12-04"}}
    for m in (msg("Shop <orders@shop.com>", "Your order confirmation", "Thanks"),
              msg("News <n@news.com>", "Digest", "Unsubscribe here")):
        assert _decide(m) == []


# ── end to end: log, suggestion, accept, undo ────────────────────────────────

@pytest.fixture
def live(env, planner, monkeypatch):
    monkeypatch.setattr(pr, "_in_quiet_hours", lambda now: False)       # the real clock must not matter
    return env


def _row(mid):
    return next(r for r in inbox.recent(50) if r["ref"] == mid)


def test_an_invite_is_logged_suggested_and_can_be_accepted_then_undone(live, planner):
    out = pipeline.process_message(msg("Priya Rao <p@x.com>", "Invitation: Launch sync", ics=ics(), mid="m42"), "agent", NOW)
    assert out["kind"] == "meeting_invite" and out["submitted"] == ["deliver"]
    row = _row("m42")
    assert row["decision"] == "suggested" and row["candidate_id"] and row["source"] == "gmail:agent"
    assert live["sched"].sent == []                              # a draft in the tray never pops up
    from backend.api.brain import _surface_items
    [item] = _surface_items("tray")
    assert "Launch sync" in item["text"] and item["editable"]["title"] == "Launch sync"
    sid = item["id"]
    ledger.resolve_suggestion(sid, "accepted")
    res = pr.execute_accepted(sid)
    assert res["done"]
    [added] = [i for i in planner.all_items() if i["title"] == "Launch sync"]
    assert added["kind"] == "event" and "tentative" in added["tags"]
    assert added["start_at"] == local_from_utc(2026, 11, 30, 9, 30)
    assert pr.undo(res["action"]["id"]) and not [i for i in planner.all_items() if i["title"] == "Launch sync"]


def test_the_same_message_is_only_handled_once(live):
    m = msg("Priya Rao <p@x.com>", "Invitation: Launch sync", ics=ics(), mid="dup")
    assert pipeline.process_message(m, "agent", NOW)["submitted"] == ["deliver"]
    assert pipeline.process_message(m, "agent", NOW).get("duplicate") is True
    assert len(kg()._store._rows("SELECT id FROM suggestions")) == 1


def test_ignored_mail_is_still_logged_with_a_reason(live):
    pipeline.process_message(msg("News <n@news.com>", "Weekly digest", "Stories. Unsubscribe here", mid="n1"), "user", NOW)
    r = _row("n1")
    assert r["decision"] == "ignored" and "nothing to do" in r["reason"] and r["source"] == "gmail:user"


def test_a_toast_held_back_by_deep_focus_is_logged_as_held(live, planner):
    planner.create_item("Dentist", kind="event", start_at=local_from_utc(2026, 11, 30, 9, 30))   # a clash needs a decision: a toast
    live["timing"].focus = {"category": "code", "since": datetime.now(timezone.utc) - timedelta(minutes=40)}
    out = pipeline.process_message(msg("Priya Rao <p@x.com>", "Invitation: Launch sync", ics=ics(), mid="h1"), "agent", NOW)
    assert out["submitted"] == ["defer"] and _row("h1")["decision"] == "held"


def test_a_tray_draft_appears_even_during_deep_focus(live):
    live["timing"].focus = {"category": "code", "since": datetime.now(timezone.utc) - timedelta(minutes=40)}
    out = pipeline.process_message(msg("Priya Rao <p@x.com>", "Invitation: Launch sync", ics=ics(), mid="h2"), "agent", NOW)
    assert out["submitted"] == ["deliver"] and live["sched"].sent == []


def test_mail_compartment_is_recorded(live):
    pipeline.process_message(msg("Bank <b@x.com>", "Your invoice and EMI statement", "Please find the EMI details", mid="f1"),
                             "agent", NOW)
    assert _row("f1")["compartment"] == "finance"


def test_the_switch_turns_every_watcher_off(live, monkeypatch):
    monkeypatch.setattr(pipeline, "load_config", lambda: {"brain": {"watch": {"enabled": False}}})
    assert pipeline.process_message(msg("P <p@x.com>", "Invitation", ics=ics()), "agent", NOW) == {"skipped": "disabled"}
    assert inbox.recent(5) == []


def test_on_email_never_raises_into_the_poller(live, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("gmail is down")
    monkeypatch.setattr("backend.core.gmail_service.get_message", boom)
    assert pipeline.on_email("agent", "x")["error"] == "gmail is down"


def test_the_gmail_poller_calls_the_watcher_after_its_toast(live, monkeypatch):
    from backend.core.scheduler import Scheduler
    calls = []
    monkeypatch.setattr("backend.brain.watch.on_email", lambda account, mid: calls.append((account, mid)))
    monkeypatch.setattr("backend.core.operation_log.get_operation_log",
                        lambda: type("L", (), {"record": lambda *a, **k: None})())

    def fetch(mid):
        return {"threadId": "t", "snippet": "hi", "payload": {"headers": [{"name": "From", "value": "A <a@x.com>"},
                                                                          {"name": "Subject", "value": "Hello"}]}}
    sch = Scheduler()
    sch._notify_gmail_message("agent", "m9", fetch)
    sch._notify_gmail_message("agent", "m9", fetch)                       # the poller's own dedupe still applies
    assert calls == [("agent", "m9")]


def test_watch_log_route_and_tally(live):
    from backend.api import brain
    pipeline.process_message(msg("P <p@x.com>", "Invitation: Launch sync", ics=ics(), mid="a"), "agent", NOW)
    pipeline.process_message(msg("N <n@n.com>", "Digest", "Unsubscribe", mid="b"), "agent", NOW)
    app = FastAPI()
    app.include_router(brain.router)
    got = TestClient(app).get("/api/brain/watch").json()
    assert len(got["events"]) == 2 and got["today"]["watched"] == 2
    assert got["today"]["suggested"] == 1 and got["today"]["ignored"] == 1
    assert got["today"]["line"].startswith("Watched 2")
