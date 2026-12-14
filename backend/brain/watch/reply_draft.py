"""A1b reply drafts (design: docs/a1b-reply-drafts-design.md). A mail that proposes a time gets a DRAFTED reply.

Fixed templates, no model call, never sends: this module imports no send function (a test checks that). Nothing from
the mail body reaches the reply except the sender's first name and the time Mayday parsed. Off by default.

    free_slots(start, minutes, now, ...) -> next free slots of the same length inside working hours
    templates(first, start, options)     -> {"accept", "suggest", "decline"} texts
    eligible(...)                        -> (ok, reason) for the rules in section 3 of the design
    candidate(event, u, msg, account)    -> a tray candidate dict, or None (with a note in the watch log)
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from email.utils import parseaddr

from backend.core.config import load_config

logger = logging.getLogger(__name__)
_FMT = "%Y-%m-%dT%H:%M"
BLOCKED = ("health", "finance")          # the user answers these personally


def cfg() -> dict:
    c = (((load_config().get("brain") or {}).get("watch") or {}).get("reply_drafts")) or {}
    lo, _, hi = str(c.get("hours", "09:00-18:00")).partition("-")
    return {"enabled": bool(c.get("enabled", False)), "max_per_day": int(c.get("max_per_day", 5)),
            "hours": (lo.strip() or "09:00", hi.strip() or "18:00"), "alternatives": int(c.get("alternatives", 2)),
            "horizon_days": int(c.get("horizon_days", 3)), "signoff": str(c.get("signoff", "") or "").strip()[:80],
            "buffer_min": int(c.get("buffer_min", 15))}


def _hm(s: str) -> tuple[int, int]:
    h, _, m = s.partition(":")
    return int(h), int(m or 0)


def _busy(start: datetime, end: datetime) -> bool:
    from backend.brain.watch.deciders import conflicts
    return bool(conflicts(start, end))


# ── pure core ────────────────────────────────────────────────────────────────

def free_slots(start: datetime, minutes: int, now: datetime, c: dict | None = None, busy=None) -> list[datetime]:
    """The next `alternatives` free slots of the same length: working days only, inside working hours, with a buffer
    around other things, never the proposed time itself and never less than an hour away."""
    c, busy = c or cfg(), busy or _busy
    (h0, m0), (h1, m1) = _hm(c["hours"][0]), _hm(c["hours"][1])
    out: list[datetime] = []
    day, seen_days = now.replace(hour=0, minute=0, second=0, microsecond=0), 0
    while seen_days < c["horizon_days"] and len(out) < c["alternatives"] and (day - now).days < 14:
        if day.weekday() < 5:
            seen_days += 1
            t, close = day.replace(hour=h0, minute=m0), day.replace(hour=h1, minute=m1)
            while t + timedelta(minutes=minutes) <= close and len(out) < c["alternatives"]:
                buf = timedelta(minutes=c["buffer_min"])
                if t >= now + timedelta(hours=1) and t != start \
                        and not busy(t - buf, t + timedelta(minutes=minutes) + buf):
                    out.append(t)
                    t += timedelta(minutes=minutes + 60)     # leave a gap so the two options are not back to back
                else:
                    t += timedelta(minutes=30)
        day += timedelta(days=1)
    return out


def when_text(dt: datetime) -> str:
    """"Tue 1 Dec, 3:00 PM (UTC+05:30)": the zone is written out because the sender's zone is unknown."""
    off = dt.astimezone().strftime("%z") if dt.tzinfo else datetime.now().astimezone().strftime("%z")
    zone = f"UTC{off[:3]}:{off[3:]}" if off else ""
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')}, {dt.strftime('%I:%M %p').lstrip('0')}" + (f" ({zone})" if zone else "")


def first_name(display: str) -> str:
    """Letters only, 20 characters: the only text from the mail that ever reaches a reply."""
    m = re.match(r"[^\W\d_]+", (display or "").strip(), re.UNICODE)
    return m.group(0)[:20] if m else "there"


def templates(first: str, start: datetime, options: list[datetime], signoff: str = "") -> dict[str, str]:
    tail = f"\n\n{signoff}" if signoff else ""
    when = when_text(start)
    alts = " or ".join(when_text(o) for o in options)
    return {
        "accept": f"Hi {first}, {when} works for me.{tail}",
        "suggest": (f"Hi {first}, I can't do {when}. Would {alts} work instead?{tail}" if options else
                    f"Hi {first}, I can't make {when}, sorry. Could we find another time?{tail}"),
        "decline": f"Hi {first}, I can't make {when}, sorry. Could we find another time?{tail}",
    }


# ── rules ────────────────────────────────────────────────────────────────────

def _domain(addr: str) -> str:
    return parseaddr(addr or "")[1].rpartition("@")[2].lower()


def eligible(*, headers: dict, start: datetime, now: datetime, compartment: str | None, known: set[str],
             own: set[str], last_from: str | None, drafts_today: int, c: dict) -> tuple[bool, str]:
    """The conditions of design section 3 that depend on this one mail. (Once per thread is the candidate's dedupe key.)"""
    sender = parseaddr(headers.get("from", ""))[1].lower()
    if not c["enabled"]:
        return False, "reply drafts are off"
    if not sender or sender not in known:
        return False, "sender is not someone in your Planner people"
    reply_to = headers.get("reply-to", "")
    if reply_to and _domain(reply_to) != _domain(sender):
        return False, "Reply-To points to a different domain"
    if last_from is None:
        return False, "could not read the thread"
    if parseaddr(last_from)[1].lower() in own:
        return False, "you already answered in this thread"
    if start < now + timedelta(hours=1):
        return False, "the proposed time is less than an hour away"
    if compartment in BLOCKED:
        return False, f"a {compartment} mail: you answer those yourself"
    if drafts_today >= c["max_per_day"]:
        return False, "daily limit of reply drafts reached"
    return True, ""


def _own_addresses() -> set[str]:
    from backend.core.gmail_store import get_agent_email, get_user_email
    return {a.lower() for a in (get_agent_email(), get_user_email()) if a}


def _known_addresses() -> set[str]:
    from backend.core.planner_store import get_planner
    return {(p.get("email") or "").strip().lower() for p in get_planner().list_people() if p.get("email")}


def _drafts_today() -> int:
    from backend.brain.proactive import _store
    since = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).astimezone().isoformat()
    rows = _store()._rows("SELECT COUNT(*) AS n FROM candidates WHERE type='reply_draft' AND ts >= ?", (since,))
    return int(rows[0]["n"]) if rows else 0


def _thread_last_from(thread_id: str, account: str) -> str | None:
    """From header of the newest message in the thread, None when it cannot be read (fail closed)."""
    try:
        from backend.core.gmail_service import get_thread
        msgs = get_thread(thread_id, fmt="metadata", account=account).get("messages") or []
        if not msgs:
            return None
        last = max(msgs, key=lambda m: int(m.get("internalDate") or 0))
        return next((h.get("value", "") for h in (last.get("payload") or {}).get("headers") or []
                     if h.get("name", "").lower() == "from"), None)
    except Exception as e:
        logger.debug("reply draft: thread unreadable: %s", e)
        return None


def candidate(event: dict, u: dict, msg: dict, account: str, compartment: str | None = None,
              now: datetime | None = None, last_from_fn=None) -> tuple[dict | None, str]:
    """(tray candidate, "") or (None, why not). Only for a `time_proposal`."""
    c = cfg()
    if not c["enabled"] or u.get("kind") != "time_proposal":
        return None, ""
    from backend.brain.watch import deciders
    from backend.brain.watch.email_understand import _headers
    now = now or datetime.now()
    ent, hdr = u["entities"], _headers(msg)
    start = datetime.strptime(ent["start"], _FMT)
    end = datetime.strptime(ent.get("end") or ent["start"], _FMT)
    minutes = max(15, int((end - start).total_seconds() // 60) or 60)
    thread_id = msg.get("threadId") or ""
    last = (last_from_fn or _thread_last_from)(thread_id, account) if thread_id else None
    ok, why = eligible(headers=hdr, start=start, now=now, compartment=compartment, known=_known_addresses(),
                       own=_own_addresses(), last_from=last, drafts_today=_drafts_today(), c=c)
    if not ok:
        return None, why
    free = not deciders.conflicts(start, end)
    options = [] if free else free_slots(start, minutes, now, c)
    texts = templates(first_name(u["sender"]), start, options, c["signoff"])
    default = "accept" if free else "suggest"
    reply = {"variants": texts, "default": default, "thread_id": thread_id,
             "mode": "draft" if account == "agent" else "copy",
             "link": f"https://mail.google.com/mail/u/0/#all/{thread_id}" if thread_id else ""}
    cand = deciders._candidate(
        event, "reply_draft", f"Reply to {u['sender']} about {deciders._when(ent['start'], now)}?",
        f"{u['sender']} proposed {deciders._when(ent['start'], now)}, and " + ("you are free then." if free else "you are busy then."),
        value=0.6, confidence=0.8, mode="nudge", surface="tray", dedupe=f"reply:{thread_id or event['id']}",
        cooldown_hours=24 * 30, reply=reply)
    cand["reply"]["text"] = texts[default]
    if account == "agent":
        cand["action"] = {"kind": "gmail_reply_draft", "payload": {
            "message_id": msg.get("id", ""), "thread_id": thread_id, "account": "agent", "text": texts[default]}}
    return cand, ""
