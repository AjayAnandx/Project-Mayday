"""Rules that turn a Gmail message (format=full) into a kind and a few entities. No model, nothing stored.

    understand(msg, now) -> {"kind", "entities", "summary", "subject", "sender"}

kinds: meeting_invite | meeting_update | meeting_cancel | time_proposal | request_for_action | deadline |
       receipt | travel | delivery | newsletter | promo | notification | personal

Times come out as local wall-clock "YYYY-MM-DDTHH:MM" (the Planner's format). The first matching rule wins:
a calendar part, then a proposed time, then an ask or deadline, then receipts / travel / delivery, then bulk mail.

shortcut: invites are read from an inline text/calendar part only (an .ics ATTACHMENT needs another API call),
and RRULE / exotic time zones are ignored. Upgrade to the icalendar package if that starts to matter.
"""
from __future__ import annotations

import base64
import re
from datetime import datetime, timedelta, timezone

BS = chr(92)   # a backslash, spelled out so no regex escape can be mangled when this file is edited

_ICS_UNFOLD = re.compile(r"\r?\n[ \t]")
_BULK = re.compile(r"unsubscribe|view (?:this )?in (?:your )?browser|manage (?:your )?preferences", re.I)
_PROMO = re.compile(r"\b\d{1,2}% off\b|\bflash sale\b|\blimited[- ]time\b|\bspecial offer\b|\bdeals? (?:of|for) the\b", re.I)
_RECEIPT = re.compile(r"\b(receipt|payment (?:received|successful|confirmation)|order confirmation|your order|invoice)\b", re.I)
_TRAVEL = re.compile(r"\b(boarding pass|itinerary|e-?ticket|pnr|flight confirmation|booking confirmation|web check-?in)\b", re.I)
_DELIVERY = re.compile(r"\b(out for delivery|has shipped|tracking number|was delivered|delivery (?:update|scheduled))\b", re.I)
_PROPOSE = re.compile(r"\b(can we|could we|shall we|let'?s|are you free|free to|how about|does .{1,30} work|"
                      r"meet|call|catch up|sync|lunch|coffee|dinner|chat|demo)\b", re.I)
_WHEN = re.compile(r"\b(today|tomorrow|tonight|monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
                   r"mon|tue|wed|thu|fri|sat|sun|next week)\b|\b\d{1,2}(?::\d{2})?\s?(?:am|pm)\b|\b\d{1,2}:\d{2}\b|"
                   r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|"
                   r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}\b", re.I)
_MONEY = re.compile(r"(?:rs\.?|inr|₹|\$|usd|eur|€)\s?\d[\d,]*(?:\.\d{1,2})?", re.I)
_TRAVEL_ON = re.compile(r"\b(depart\w*|arriv\w*|check-?in|flight|boarding|journey|travel|on)\b", re.I)
_DELIVER_ON = re.compile(r"\b(arriv\w*|deliver\w*|expected|by)\b", re.I)
_ASK = re.compile(r"\b(could you|can you|would you|please (?:send|review|share|confirm|approve|sign|submit|fill|reply|update)|"
                  r"action required|needs? your (?:review|approval)|waiting (?:on|for) you)\b", re.I)
_DEADLINE = re.compile(r"\b(due (?:on|by)?|deadline|by (?:eod|end of day|tomorrow|friday|monday|tuesday|wednesday|thursday))\b", re.I)


# ── reading the message ──────────────────────────────────────────────────────

def _decode(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    except Exception:
        return ""


def parts_of(payload: dict) -> list[tuple[str, str]]:
    """(mime type, decoded text) for every inline part of a Gmail payload tree."""
    out: list[tuple[str, str]] = []

    def walk(p: dict) -> None:
        if not isinstance(p, dict):
            return
        data = (p.get("body") or {}).get("data")
        if data:
            out.append(((p.get("mimeType") or "").lower(), _decode(data)))
        for q in p.get("parts") or []:
            walk(q)
    walk(payload or {})
    return out


def _headers(msg: dict) -> dict:
    return {h.get("name", "").lower(): h.get("value", "") for h in ((msg.get("payload") or {}).get("headers") or [])}


def sender_name(frm: str) -> str:
    """"Priya Rao <priya@x.com>" -> "Priya Rao"; a bare address gives its local part. Addresses are never kept."""
    m = re.match(r'\s*"?([^"<]{1,200})"?\s*<', frm or "")
    name = m.group(1).strip() if m else (frm or "").split("@")[0].strip(" <>")
    return name[:60] or "Someone"


def _plain(parts: list[tuple[str, str]]) -> str:
    text = " ".join(t for m, t in parts if m == "text/plain")
    if not text:
        html = " ".join(t for m, t in parts if m == "text/html")
        text = re.sub(r"<[^>]+>", " ", html)
    return " ".join(text.split())


# ── a small .ics reader ──────────────────────────────────────────────────────

def _ics_value(raw: str) -> str:
    return (raw.replace(BS + "n", " ").replace(BS + "N", " ").replace(BS + ",", ",")
            .replace(BS + ";", ";").replace(BS + BS, BS).strip())


def _ics_time(value: str, params: str) -> tuple[str | None, bool]:
    """(local "YYYY-MM-DDTHH:MM" or "YYYY-MM-DD", is_all_day)."""
    value = value.strip()
    if re.fullmatch(r"\d{8}", value):
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}", True
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})?(Z?)", value)
    if not m:
        return None, False
    y, mo, d, h, mi, _s, z = m.groups()
    dt = datetime(int(y), int(mo), int(d), int(h), int(mi))
    if z:
        dt = dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    else:
        tz = re.search(r"TZID=([^;:]+)", params or "")
        if tz:
            try:
                from zoneinfo import ZoneInfo
                dt = dt.replace(tzinfo=ZoneInfo(tz.group(1))).astimezone().replace(tzinfo=None)
            except Exception:
                pass          # unknown zone name: read it as local time
    return dt.strftime("%Y-%m-%dT%H:%M"), False


def parse_ics(text: str) -> dict | None:
    """The first VEVENT of a calendar part: title, start, end, location, organizer, method, sequence, cancelled."""
    if not text or "BEGIN:VCALENDAR" not in text.upper():
        return None
    body = _ICS_UNFOLD.sub("", text)
    out: dict = {"method": "REQUEST", "sequence": 0, "cancelled": False}
    in_event = False
    for line in body.splitlines():
        if ":" not in line:
            continue
        head, value = line.split(":", 1)
        name, _, params = head.partition(";")
        name = name.upper()
        if name == "BEGIN" and value.strip().upper() == "VEVENT":
            in_event = True
        elif name == "END" and value.strip().upper() == "VEVENT":
            break
        elif name == "METHOD":
            out["method"] = value.strip().upper()
        elif not in_event:
            continue
        elif name == "SUMMARY":
            out["title"] = _ics_value(value)[:120]
        elif name == "LOCATION":
            out["location"] = _ics_value(value)[:120]
        elif name == "DTSTART":
            out["start"], out["all_day"] = _ics_time(value, params)
        elif name == "DTEND":
            out["end"], _ = _ics_time(value, params)
        elif name == "SEQUENCE" and value.strip().isdigit():
            out["sequence"] = int(value)
        elif name == "STATUS" and value.strip().upper() == "CANCELLED":
            out["cancelled"] = True
        elif name == "ORGANIZER":
            cn = re.search(r'CN="?([^";:]+)', params or "")
            out["organizer"] = cn.group(1).strip() if cn else ""
    return out if out.get("start") or out.get("title") else None


# ── classifying ──────────────────────────────────────────────────────────────

def _first_when(text: str, pattern: re.Pattern, now: datetime) -> tuple[str | None, str]:
    """(due_at from the first sentence matching `pattern` that also holds a date, that sentence)."""
    from backend.core.planner_parse import parse_quick_add
    for sentence in re.split(r"(?<=[.!?])\s+|\n", text[:900]):
        if pattern.search(sentence) and _WHEN.search(sentence):
            due = parse_quick_add(sentence, now).get("due_at")
            if due:
                return due, sentence.strip()
    return None, ""


def _clean_subject(subject: str) -> str:
    s = re.sub(r"^(?:\s*(?:re|fwd?)\s*:\s*)+", "", subject or "", flags=re.I).strip()
    return s[:120] or "(no subject)"


def _plus(start: str, minutes: int = 60) -> str:
    return (datetime.strptime(start, "%Y-%m-%dT%H:%M") + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M")


def understand(msg: dict, now: datetime | None = None) -> dict:
    from backend.memory.sensitivity import redact
    now = now or datetime.now().replace(second=0, microsecond=0)
    hdr = _headers(msg)
    subject = _clean_subject(hdr.get("subject", ""))
    sender = sender_name(hdr.get("from", ""))
    parts = parts_of(msg.get("payload") or {})
    text = _plain(parts)
    low = f"{subject} {text[:900]}".lower()
    bulk = bool(_BULK.search(hdr.get("from", "") + " " + text[-600:])) or "list-unsubscribe" in hdr or \
        hdr.get("precedence", "").lower() == "bulk"
    kind, ent = "personal", {"title": subject, "sender": sender}

    ics = next((parse_ics(t) for m, t in parts if m == "text/calendar" and t), None)
    if ics:
        ent.update({k: ics[k] for k in ("start", "end", "location", "organizer") if ics.get(k)})
        ent["title"] = ics.get("title") or subject
        if ent.get("start") and "T" in ent["start"] and not ent.get("end"):
            ent["end"] = _plus(ent["start"])
        if ics["cancelled"] or ics["method"] == "CANCEL":
            kind = "meeting_cancel"
        elif ics["method"] in ("REQUEST", "PUBLISH"):
            updated = ics["sequence"] > 0 or subject.lower().startswith(("updated", "update:"))
            kind = "meeting_update" if updated else "meeting_invite"
        else:
            kind = "notification"       # REPLY / COUNTER / REFRESH: someone answered an invite, nothing to do
        if kind != "notification" and ent.get("start") and len(ent["start"]) == 10:
            ent["all_day"] = True
    elif bulk:
        kind = "promo" if _PROMO.search(low) else "newsletter"
    else:
        start, sentence = _first_when(subject + ". " + text, _PROPOSE, now)
        if start and len(start) > 10:
            kind, ent = "time_proposal", {**ent, "start": start, "end": _plus(start), "quote": sentence[:140]}
        elif _ASK.search(low) or _DEADLINE.search(low):
            due, sentence = _first_when(subject + ". " + text, _DEADLINE, now)
            kind = "deadline" if due else "request_for_action"
            if due:
                ent["due"] = due
        elif _TRAVEL.search(low):
            kind = "travel"
        elif _DELIVERY.search(low):
            kind = "delivery"
        elif _RECEIPT.search(low):
            kind = "receipt"
        elif _PROMO.search(low):
            kind = "promo"
        elif "noreply" in hdr.get("from", "").lower().replace("-", "").replace("_", ""):
            kind = "notification"

    if kind == "receipt":
        m = _MONEY.search(subject + " " + text[:900])
        if m:
            ent["amount"] = " ".join(m.group(0).split())
        ent["merchant"] = sender
    elif kind == "travel":
        date, _ = _first_when(subject + ". " + text, _TRAVEL_ON, now)
        if date:
            ent["date"] = date
    elif kind == "delivery":
        expected, _ = _first_when(subject + ". " + text, _DELIVER_ON, now)
        if expected:
            ent["expected"] = expected
        ent["carrier"] = sender

    when = ent.get("start") or ent.get("due") or ent.get("date") or ent.get("expected") or ""
    summary = redact(f"{kind}: {ent['title']}" + (f" ({when})" if when else "") + f" from {sender}")
    return {"kind": kind, "entities": ent, "summary": summary, "subject": subject, "sender": sender}
