"""Per event kind: the candidates (usually zero or one) to hand to `proactive.submit`.

Deterministic. The only outside look is the Planner conflict check for anything that proposes a time.
Everything here is a SUGGESTION: nothing is added to the Planner without the user's yes, and nothing is sent.

    conflicts(start, end)        -> Planner items overlapping that window (>= 5 minutes, like friction.py)
    decide(event, understood)    -> list of candidate dicts (each carries evidence ["w:<event id>"])
"""
from __future__ import annotations

from datetime import datetime, timedelta

MIN_OVERLAP_MIN = 5
_FMT = "%Y-%m-%dT%H:%M"


def _when(iso: str, now: datetime | None = None) -> str:
    """"2026-11-30T15:00" -> "Mon 30 Nov, 3:00 PM" (today / tomorrow when it is)."""
    date_only = len(iso) == 10
    try:
        d = datetime.strptime(iso, "%Y-%m-%d" if date_only else _FMT)
    except ValueError:
        return iso
    now = now or datetime.now()
    day = "today" if d.date() == now.date() else "tomorrow" if d.date() == (now + timedelta(days=1)).date() \
        else d.strftime("%a %d %b")
    return day if date_only else f"{day}, {d.strftime('%I:%M %p').lstrip('0')}"


def _timed_items(start: datetime, end: datetime) -> list[dict]:
    """Planner events (recurrence expanded) and time-blocked tasks around the window: {id,title,start,end}."""
    from backend.core.planner_store import get_planner, parse_time
    p = get_planner()
    out = []
    lo, hi = start - timedelta(days=1), end + timedelta(days=1)
    for it in p.all_items():
        if it.get("status") != "open":
            continue
        if it.get("kind") == "event":
            for inst in p.expand(it, lo, hi):
                s, has_time = parse_time(inst.get("start_at"))
                if s is None or not has_time:
                    continue          # all-day items don't block a time
                e, _ = parse_time(inst.get("end_at")) if inst.get("end_at") else (None, False)
                out.append({"id": it["id"], "title": it.get("title", ""), "start": s,
                            "end": e or s + timedelta(minutes=60)})
        block = it.get("scheduled_block")
        if block and block.get("start") and block.get("end"):
            s, _ = parse_time(block["start"])
            e, _ = parse_time(block["end"])
            if s and e:
                out.append({"id": it["id"], "title": it.get("title", ""), "start": s, "end": e})
    return out


def conflicts(start: datetime, end: datetime) -> list[dict]:
    hits = []
    for t in _timed_items(start, end):
        overlap = (min(end, t["end"]) - max(start, t["start"])).total_seconds() / 60
        if overlap >= MIN_OVERLAP_MIN:
            hits.append({**t, "overlap_min": round(overlap)})
    return sorted(hits, key=lambda t: t["start"])


def _match(title: str, start: str | None) -> dict | None:
    """An open Planner event with this title (and, when we know it, this start)."""
    from backend.core.planner_store import get_planner
    for it in get_planner().all_items():
        if it.get("kind") == "event" and it.get("status") == "open" \
                and (it.get("title") or "").strip().lower() == title.strip().lower() \
                and (not start or (it.get("start_at") or "").startswith(start[:16])):
            return it
    return None


def _create_event_action(title: str, start: str, end: str, sender: str) -> dict:
    return {"kind": "planner_create_event",
            "payload": {"title": title, "start_at": start, "end_at": end, "notes": f"From an email by {sender}."}}


def _candidate(event: dict, typ: str, text: str, why: str, **kw) -> dict:
    base = {"type": typ, "text": text, "why": why, "evidence": ["w:" + event["id"]], "source": "watch.email",
            "dedupe": event["id"], "urgency": "timely", "expires_in_min": 24 * 60}
    base.update(kw)
    return base


def _decide_main(event: dict, u: dict, now: datetime) -> list[dict]:
    kind, ent, sender, subject = u["kind"], u["entities"], u["sender"], u["subject"]
    title = ent.get("title") or subject
    quote = f"\"{subject[:70]}\""

    if kind in ("meeting_invite", "time_proposal", "meeting_update", "meeting_cancel") and not ent.get("all_day"):
        start, end = ent.get("start"), ent.get("end")
        existing = _match(title, start if kind != "meeting_update" else None)
        if kind == "meeting_cancel":
            if not existing:
                return []             # not in the Planner, nothing to take back
            return [_candidate(event, "meeting_cancelled", f"\"{title}\" was cancelled by {sender}: remove it from your Planner?",
                               f"{sender} cancelled {quote}, and it is in your Planner.", value=0.7, confidence=0.85,
                               mode="nudge", surface="chip", chat_prompt=f"Remove \"{title}\" on {_when(existing.get('start_at') or '', now)} "
                                                         "from my Planner, it was cancelled.")]
        if not start or len(start) <= 10:
            return []
        if kind == "meeting_update" and existing:
            return [_candidate(event, "meeting_updated", f"{sender} updated \"{title}\" to {_when(start, now)}. Check your Planner entry.",
                               f"{sender} changed the time in {quote}, and it is in your Planner.", value=0.7,
                               confidence=0.85, mode="nudge", surface="chip",
                               chat_prompt=f"Move \"{title}\" in my Planner to {_when(start, now)}, {sender} updated it.")]
        if existing and (existing.get("start_at") or "").startswith(start[:16]):
            return []                 # already in the Planner at that time
        s, e = datetime.strptime(start, _FMT), datetime.strptime(end or start, _FMT)
        if e <= s:
            e = s + timedelta(minutes=60)
        add = _create_event_action(title, start, e.strftime(_FMT), sender)
        clash = conflicts(s, e)
        if clash:
            c = clash[0]
            return [_candidate(
                event, "meeting_conflict",
                f"\"{title}\" ({_when(start, now)}) overlaps \"{c['title']}\" ({_when(c['start'].strftime(_FMT), now)}). Add it anyway?",
                f"{sender} sent {quote} for {_when(start, now)}, which overlaps \"{c['title']}\".",
                value=0.8, confidence=0.8, mode="framing",
                options=[{"label": "Add anyway (tentative)", "action": add}, {"label": "Leave it", "action": None}])]
        return [_candidate(event, "meeting_invite", f"Add \"{title}\" ({_when(start, now)}) to your Planner as tentative?",
                           f"{sender} sent {quote} for {_when(start, now)}, and you are free then.",
                           value=0.75, confidence=0.85, mode="nudge", action=add, surface="tray")]

    if kind in ("request_for_action", "deadline"):
        due = ent.get("due")
        payload = {"title": title, **({"due_at": due} if due else {})}
        return [_candidate(event, "email_request",
                           f"Add \"{title}\" to your Planner" + (f" (due {_when(due, now)})" if due and "T" in due else
                                                                  f" (due {due})" if due else "") + "?",
                           f"{sender} emailed {quote} asking for this.", value=0.55, confidence=0.7, mode="nudge",
                           surface="tray", action={"kind": "planner_create_task", "payload": payload})]
    # The next three only speak when the mail names an amount or a date: without one there is nothing to put in the Planner.
    if kind == "receipt" and ent.get("amount"):
        amt, merchant = ent["amount"], ent.get("merchant") or sender
        return [_candidate(event, "expense_receipt", f"Log expense {amt} from {merchant} in your Planner?",
                           f"{sender} emailed {quote} showing {amt}.", value=0.5, confidence=0.7, mode="nudge",
                           surface="tray", compartment="finance",
                           action={"kind": "planner_create_task", "payload": {"title": f"Log expense: {merchant} {amt}"}})]
    if kind == "travel" and ent.get("date"):
        d, label = ent["date"], f"Trip: {title}"
        return [_candidate(event, "trip_booking", f"Add \"{label}\" ({_when(d, now)}) to your Planner?",
                           f"{sender} sent {quote} with travel on {_when(d, now)}.", value=0.65, confidence=0.75,
                           mode="nudge", surface="tray",
                           action={"kind": "planner_create_task", "payload": {"title": label, "due_at": d}})]
    if kind == "delivery" and ent.get("expected"):
        d, carrier = ent["expected"], ent.get("carrier") or sender
        return [_candidate(event, "delivery_expected", f"Keep an eye on the delivery from {carrier} (expected {_when(d, now)})?",
                           f"{sender} emailed {quote} saying it is expected {_when(d, now)}.", value=0.45,
                           confidence=0.7, mode="nudge", surface="tray",
                           action={"kind": "planner_create_task",
                                   "payload": {"title": f"Delivery from {carrier}", "kind": "waiting", "due_at": d}})]
    return []   # newsletters, promos, notifications, personal mail, and receipts/travel/delivery with no amount or date


def _remind_at(date_str: str, days_before: int, hour: int) -> str:
    d = datetime.strptime(date_str[:10], "%Y-%m-%d") - timedelta(days=days_before)
    return d.replace(hour=hour).strftime(_FMT)


def _reminders(event: dict, u: dict, now: datetime) -> list[dict]:
    """A quiet chip next to the Planner task: "remind me when it matters" (planner_add_reminder). Only when that moment
    is still more than two hours away, so a reminder is never created in the past."""
    kind, ent, sender = u["kind"], u["entities"], u["sender"]
    title = ent.get("title") or u["subject"]
    if kind == "travel" and ent.get("date"):
        at, label, why = _remind_at(ent["date"], 1, 18), f"Trip tomorrow: {title}", f"{sender} sent travel details for {_when(ent['date'], now)}."
    elif kind == "delivery" and ent.get("expected"):
        exp = ent["expected"]
        at = (datetime.strptime(exp, _FMT) - timedelta(hours=1)).strftime(_FMT) if "T" in exp else _remind_at(exp, 0, 9)
        carrier = ent.get("carrier") or sender
        label, why = f"Delivery from {carrier} expected today", f"{sender} said the delivery is expected {_when(exp, now)}."
    elif kind == "deadline" and ent.get("due"):
        at, label, why = _remind_at(ent["due"], 1, 9), f"Due tomorrow: {title}", f"{sender} asked for \"{title}\" by {_when(ent['due'], now)}."
    else:
        return []
    if datetime.strptime(at, _FMT) <= now + timedelta(hours=2):
        return []
    return [_candidate(event, "email_reminder", f"Remind you: \"{label}\" ({_when(at, now)})?", why, value=0.5, confidence=0.75,
                       mode="nudge", surface="chip", dedupe=event["id"] + ":remind", action={"kind": "planner_add_reminder", "payload": {"title": label, "due_at": at}})]


def decide(event: dict, u: dict, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now()
    return _decide_main(event, u, now) + _reminders(event, u, now)
