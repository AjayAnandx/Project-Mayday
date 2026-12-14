"""A1b slice 2: receipts / travel / delivery decisions, and invites that arrive as .ics attachments."""
from datetime import datetime

import pytest

from backend.brain import compartments as cp, proactive as pr
from backend.brain.watch import deciders, email_understand as eu, inbox, pipeline
from backend.test_brain_proactive import env, kg  # noqa: F401  (env: shared autouse fixture)
from backend.test_watch_email import NOW, _b, _row, ics, live, local_from_utc, msg, planner  # noqa: F401


def _entities(m):
    return eu.understand(m, NOW)["entities"]


# ── understanding ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,amount", [("Total paid: Rs. 1,299.00 for your order.", "Rs. 1,299.00"),
                                         ("You paid ₹499 today", "₹499"), ("Charged $40.50 to your card", "$40.50")])
def test_receipt_amounts(text, amount):
    assert _entities(msg("Shop <o@shop.com>", "Your order confirmation", text))["amount"] == amount


def test_travel_date_with_a_month_name_and_delivery_expected_date():
    t = _entities(msg("Air <a@air.com>", "Your itinerary", "Flight departs on 30 Nov at 10:15. Boarding pass attached"))
    assert t["date"] == "2026-11-30T10:15"
    d = _entities(msg("Post <p@post.com>", "Update", "Your parcel is out for delivery and arriving Friday"))
    assert d["expected"] == "2026-12-04" and d["carrier"] == "Post"


# ── decisions ────────────────────────────────────────────────────────────────

def _decide(m, reminders=False):
    out = deciders.decide({"id": "w_test"}, eu.understand(m, NOW), NOW)
    return out if reminders else [c for c in out if c["type"] != "email_reminder"]   # reminder chips: see below


def test_a_receipt_with_an_amount_becomes_a_finance_tray_draft_and_without_one_stays_quiet():
    [c] = _decide(msg("Shop <o@shop.com>", "Your order confirmation", "Total paid: Rs. 1,299.00"))
    assert c["type"] == "expense_receipt" and c["surface"] == "tray" and c["compartment"] == "finance"
    assert c["action"]["payload"]["title"] == "Log expense: Shop Rs. 1,299.00"
    assert _decide(msg("Shop <o@shop.com>", "Your order confirmation", "Thanks for your order")) == []


def test_travel_needs_a_date_and_delivery_needs_an_expected_date():
    [t] = _decide(msg("Air <a@air.com>", "Your itinerary", "Flight departs on 30 Nov at 10:15"))
    assert t["type"] == "trip_booking" and t["action"]["payload"] == {"title": "Trip: Your itinerary", "due_at": "2026-11-30T10:15"}
    assert "Mon 30 Nov, 10:15 AM" in t["text"]
    assert _decide(msg("Air <a@air.com>", "Your itinerary", "Boarding pass attached")) == []
    [d] = _decide(msg("Post <p@post.com>", "Update", "Your parcel is out for delivery and arriving Friday"))
    assert d["type"] == "delivery_expected" and d["action"]["payload"]["kind"] == "waiting"
    assert "Fri 04 Dec" in d["text"]                                       # a date with no time reads as a date
    assert _decide(msg("Post <p@post.com>", "Update", "Your parcel has shipped")) == []


def test_date_only_values_format_without_a_time():
    assert deciders._when("2026-12-04", NOW) == "Fri 04 Dec" and deciders._when("2026-11-28", NOW) == "tomorrow"
    assert deciders._when("2026-11-28T15:00", NOW) == "tomorrow, 3:00 PM"


# ── end to end ───────────────────────────────────────────────────────────────

def test_a_delivery_draft_creates_a_waiting_item_when_approved(live, planner):
    pipeline.process_message(msg("Post <p@post.com>", "Update", "Your parcel is out for delivery and arriving Friday", mid="d1"),
                             "agent", NOW)
    from backend.api.brain import _surface_items
    [item] = _surface_items("tray")
    assert item["editable"] == {"title": "Delivery from Post", "due_at": "2026-12-04"}
    from backend.brain import ledger
    ledger.resolve_suggestion(item["id"], "accepted")
    assert pr.execute_accepted(item["id"])["done"]
    [w] = [i for i in planner.all_items() if i["title"] == "Delivery from Post"]
    assert w["kind"] == "waiting" and w["due_at"] == "2026-12-04"


def test_receipts_are_labelled_finance_and_still_delivered_with_compartments_on(live, monkeypatch):
    monkeypatch.setattr(cp, "enabled", lambda: True)
    out = pipeline.process_message(msg("Shop <o@shop.com>", "Your receipt", "Total paid: $40.50", mid="r1"), "agent", NOW)
    assert out["kind"] == "receipt" and out["submitted"] == ["deliver"]
    assert _row("r1")["compartment"] == "finance"
    [s] = kg()._store._rows("SELECT channel, compartment FROM suggestions")
    assert (s["channel"], s["compartment"]) == ("tray", "finance")


def test_without_the_explicit_compartment_the_same_receipt_would_be_held_back(live, monkeypatch):
    """Why the hint exists: the wording alone reads as personal, which finance material may not feed."""
    monkeypatch.setattr(cp, "enabled", lambda: True)
    ev = inbox.observe("gmail:agent", "receipt", {}, "receipt: x", ref="x1", compartment="finance")
    u = eu.understand(msg("Shop <o@shop.com>", "Your receipt", "Total paid: $40.50"), NOW)
    [c] = deciders.decide(ev, u, NOW)
    c = {**c, "text": "Add this to your Planner?", "why": "Shop emailed \"Your receipt\" on Friday."}
    c.pop("compartment")
    out = pr.submit(c, NOW)
    assert out["decision"] == "thought" and "can't draw on" in out["reason"]


# ── .ics attachments ─────────────────────────────────────────────────────────

def _with_attachment(mid="a1", size=120, filename="invite.ics", mime="application/octet-stream", inline_ics=False):
    base = msg("Priya Rao <p@x.com>", "Invitation: Launch sync", "See attached.", ics=ics() if inline_ics else None, mid=mid)
    base["payload"]["parts"].append({"filename": filename, "mimeType": mime, "body": {"attachmentId": "att1", "size": size}})
    return base


def test_an_ics_attachment_is_fetched_and_read_like_an_inline_invite():
    calls = []

    def fetch(mid, att, account):
        calls.append((mid, att, account))
        return {"data": _b(ics())}
    m = pipeline.with_ics_attachments(_with_attachment(), "user", fetch)
    assert calls == [("a1", "att1", "user")]
    assert eu.understand(m, NOW)["kind"] == "meeting_invite"


def test_no_fetch_when_the_invite_is_already_inline_or_the_file_is_too_big_or_fetching_fails():
    def boom(*a):
        raise AssertionError("must not fetch")
    pipeline.with_ics_attachments(_with_attachment(inline_ics=True), "agent", boom)
    pipeline.with_ics_attachments(_with_attachment(size=500_000), "agent", boom)
    pipeline.with_ics_attachments(_with_attachment(filename="photo.png", mime="image/png"), "agent", boom)

    def down(*a):
        raise RuntimeError("gmail is down")
    m = pipeline.with_ics_attachments(_with_attachment(), "agent", down)
    assert eu.understand(m, NOW)["kind"] != "meeting_invite"             # read without it, no crash


def test_an_attached_invite_becomes_a_tray_draft_end_to_end(live):
    out = pipeline.process_message(_with_attachment(mid="att-mail"), "agent", NOW,
                                   fetch_attachment=lambda *a: {"data": _b(ics())})
    assert out["kind"] == "meeting_invite" and out["submitted"] == ["deliver"]
    assert _row("att-mail")["decision"] == "suggested"


def test_get_attachment_calls_the_gmail_api_with_the_right_ids(monkeypatch):
    seen = {}

    class Exec:
        def execute(self):
            return {"data": "abc", "size": 3}

    class Atts:
        def get(self, **kw):
            seen.update(kw)
            return Exec()

    class Msgs:
        def attachments(self):
            return Atts()

    class Users:
        def messages(self):
            return Msgs()

    class Svc:
        def users(self):
            return Users()
    from backend.core import gmail_service as gs
    monkeypatch.setattr(gs, "get_gmail_service", lambda account="agent": Svc())
    assert gs.get_attachment("m1", "att9", "user") == {"data": "abc", "size": 3}
    assert seen == {"userId": "me", "messageId": "m1", "id": "att9"}


# ── reminder chips (planner_add_reminder) ────────────────────────────────────

def test_travel_delivery_and_deadline_mails_also_offer_a_quiet_reminder_chip():
    [r] = [c for c in _decide(msg("Air <a@air.com>", "Your itinerary", "Flight departs on 30 Nov at 10:15"), True)
           if c["type"] == "email_reminder"]
    assert r["surface"] == "chip" and r["action"] == {"kind": "planner_add_reminder", "payload": {
        "title": "Trip tomorrow: Your itinerary", "due_at": "2026-11-29T18:00"}}
    assert r["dedupe"] == "w_test:remind"                                   # must not collide with the task candidate
    [d] = [c for c in _decide(msg("Post <p@post.com>", "Update", "Your parcel is out for delivery and arriving Friday"), True)
           if c["type"] == "email_reminder"]
    assert d["action"]["payload"]["due_at"] == "2026-12-04T09:00"
    [x] = [c for c in _decide(msg("Boss <b@x.com>", "Report", "Could you send the report by Friday? Thanks"), True)
           if c["type"] == "email_reminder"]
    assert x["action"]["payload"] == {"title": "Due tomorrow: Report", "due_at": "2026-12-03T09:00"}


def test_no_reminder_when_the_moment_is_already_past_or_too_close():
    soon = msg("Boss <b@x.com>", "Report", "Could you send the report by tomorrow at 10am? Thanks")
    assert not [c for c in deciders.decide({"id": "w"}, eu.understand(soon, NOW), NOW) if c["type"] == "email_reminder"]
    assert not [c for c in _decide(msg("Shop <o@shop.com>", "Your order confirmation", "Total paid: Rs. 99"), True)
                if c["type"] == "email_reminder"]


def test_an_accepted_reminder_chip_creates_a_reminder_and_undo_removes_it(live, planner):
    from backend.api.brain import _surface_items
    from backend.brain import ledger
    pipeline.process_message(msg("Boss <b@x.com>", "Report", "Could you send the report by Friday? Thanks", mid="r1"), "agent", NOW)
    [chip] = _surface_items("chip")
    assert chip["type"] == "email_reminder" and "Due tomorrow: Report" in chip["text"]
    ledger.resolve_suggestion(chip["id"], "accepted")
    res = pr.execute_accepted(chip["id"])
    [item] = [i for i in planner.all_items() if i["kind"] == "reminder"]
    assert item["due_at"] == "2026-12-03T09:00"
    assert pr.undo(res["action"]["id"]) and not [i for i in planner.all_items() if i["kind"] == "reminder"]
