"""Follow-up threads: "my exam starts today" -> next visit: "how did it go?".

One thread per upcoming real-life event the user mentions. State machine::

    pending --opener shown--> open --reply(s)--> done | stopped
       ^                        |
       +--ignored once (re-ask next day)--+   (ignored twice -> stopped)

Everything here is deterministic and clock-injected (``now`` is a naive LOCAL datetime, like the
Planner's wall-clock times). The conversation side (reading replies, choosing the next question)
lives in followup_dialog.py; delivery is api/followups.py.

Config (config.yaml ``brain.followups``): enabled, max_questions, min_hours_between,
quiet_hours ("22:00-07:00"), reply_window_hours (an unanswered opener is "ignored" after this;
re-asked once at 09:00 next day, then stopped), cloud_worker.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta

_SCHEMA = """CREATE TABLE IF NOT EXISTS followups (
    id TEXT PRIMARY KEY, topic TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '', event_ref TEXT,
    source_text TEXT NOT NULL, due_after TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
    conv_id TEXT, stage TEXT NOT NULL DEFAULT 'how_was_it', asked_count INTEGER NOT NULL DEFAULT 0,
    ignored_count INTEGER NOT NULL DEFAULT 0, low_streak INTEGER NOT NULL DEFAULT 0,
    interest REAL NOT NULL DEFAULT 0.5, last_asked_at TEXT, last_reply_at TEXT,
    facts TEXT NOT NULL DEFAULT '{}', stop_reason TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    dedupe_key TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_followups_state ON followups(state, due_after);
CREATE UNIQUE INDEX IF NOT EXISTS idx_followups_dedupe ON followups(dedupe_key);"""

STATES = ("pending", "open", "stopped", "done")
ENGAGEMENT = ("high", "medium", "low", "off")

DEFAULTS = {
    "enabled": True, "max_questions": 5, "min_hours_between": 6.0,
    "quiet_hours": "22:00-07:00", "reply_window_hours": 18.0,
    "cloud_worker": True,
}


def _store():
    from backend.memory.knowledge_graph import get_graph
    store = get_graph()._store
    with store._lock:
        store._conn.executescript(_SCHEMA)
    return store


def settings() -> dict:
    try:
        from backend.core.config import load_config
        cfg = ((load_config().get("brain") or {}).get("followups")) or {}
    except Exception:
        cfg = {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in cfg.items() if k in DEFAULTS})
    return out


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _parse(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


# ── detection ───────────────────────────────────────────────────────────────

_TOPICS = {
    "exam": r"exams?|tests?|quiz(?:zes)?|viva|midterms?|mid-terms?|finals?|boards?|semester\s+exams?|practicals?",
    "interview": r"interviews?",
    "presentation": r"presentations?|pitch|demo|defen[cs]e",
    "appointment": r"appointments?|check-?up|surgery|dentist|doctor",
}
_EVENT_RE = {t: re.compile(rf"\b(?:(?P<pre>[A-Za-z][A-Za-z+#.\-]{{1,20}})\s+)?(?P<ev>{p})\b", re.I)
             for t, p in _TOPICS.items()}
# not an announcement about the event itself
_NOT_EVENT = re.compile(
    r"\b(?:exams?|tests?|interview|appointment|presentation|demo)\s+"
    r"(?:results?|schedule|timetable|time\s*table|hall\s*ticket|page|app|fees?|form|date\s*sheet|notes|"
    r"preparation|prep|tips|questions?\s+bank|paper\s+pattern|syllabus|cancell?ed|postponed)\b", re.I)
# software tests, not school tests ("unit test" alone stays an exam: it's a common school word)
_CODE_TEST = re.compile(
    r"\b(?:write|writing|run|running|fix|fixing|add|adding)\s+(?:some\s+|the\s+|more\s+|a\s+few\s+)?tests\b|"
    r"\btests?\s+(?:are\s+(?:failing|passing|broken|red|green)|is\s+(?:failing|passing|broken)|failing|failed|"
    r"passing|broke|suite|cases?|coverage|files?)\b|"
    r"\b(?:integration|e2e|end-to-end|regression|smoke|load|snapshot)\s+tests?\b|\b(?:pytest|jest|vitest|ci)\b", re.I)
_QUESTION = re.compile(r"^\s*(?:when|what|how|where|why|can|could|should|do|does|is|are|will|which|who)\b|\?\s*$", re.I)
_PAST = re.compile(r"\b(?:had|finished|wrote|completed|gave|attended|just\s+did|was\s+(?:my|the))\b", re.I)
_MINE = re.compile(r"\b(?:my|i\s+have|i've\s+got|i\s+got|i'm\s+(?:having|taking|writing|giving)|i\s+am\s+(?:having|taking|writing|giving)|"
                   r"i\s+(?:have\s+to\s+)?(?:write|take|give|attend))\b", re.I)
_SKIP_PRE = {"my", "the", "a", "an", "first", "final", "last", "big", "next", "this", "that", "of", "for", "have",
             "got", "has", "i", "ve", "is", "are", "was", "mid", "term", "semester", "unit", "model", "mock",
             "entrance", "oral", "written", "online", "important", "major", "minor", "and", "or", "to", "in", "on",
             "at", "starts", "start", "starting", "begins", "today", "tomorrow", "tonight", "bad", "good", "hard",
             "write", "writing", "take", "taking", "give", "giving", "attend", "attending"}
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_TIME_RE = re.compile(r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.I)
_DURATION_H = {"exam": 3.0, "interview": 1.5, "presentation": 1.0, "appointment": 1.5}


def _event_day_and_time(text: str, now: datetime) -> tuple[datetime, bool] | None:
    """(start datetime, time_was_explicit) or None when no date word is present."""
    low = text.lower()
    day = None
    if re.search(r"\b(today|tonight|this\s+(?:morning|afternoon|evening))\b", low):
        day = now.date()
    elif re.search(r"\btomorrow\b", low):
        day = (now + timedelta(days=1)).date()
    else:
        m = re.search(r"\b(?:on\s+|this\s+|next\s+)?(" + "|".join(_WEEKDAYS) + r")\b", low)
        if m:
            ahead = (_WEEKDAYS.index(m.group(1)) - now.weekday()) % 7
            day = (now + timedelta(days=ahead or 7)).date()
    if day is None:
        return None
    hour, minute, explicit = 9, 0, False
    tm = _TIME_RE.search(text)
    if tm:
        h, mi, ap = int(tm.group(1)), int(tm.group(2) or 0), (tm.group(3) or "").lower()
        if ap == "pm" and h < 12:
            h += 12
        if ap == "am" and h == 12:
            h = 0
        if not ap and 1 <= h <= 7:
            h += 12  # "exam at 2" means 2 pm; nobody sits an exam at 2 am
        if 0 <= h < 24 and 0 <= mi < 60:
            hour, minute, explicit = h, mi, True
    elif "tonight" in low or "this evening" in low:
        hour = 19
    elif "this afternoon" in low:
        hour = 14
    elif day == now.date():
        # "my exam starts today" with no clock time: assume it is under way / about to start now
        return now, False
    return datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute), explicit


def detect(text: str, now: datetime | None = None) -> dict | None:
    """Deterministic: does this user message announce an upcoming personal event? -> dict or None."""
    if not text or len(text) > 600:
        return None
    now = now or datetime.now()
    if _QUESTION.search(text) or _NOT_EVENT.search(text) or _CODE_TEST.search(text):
        return None
    if _PAST.search(text) and not re.search(r"\b(?:starts?|starting|begins?|going\s+to|will)\b", text, re.I):
        return None
    if not _MINE.search(text):
        return None
    for topic, rx in _EVENT_RE.items():
        m = rx.search(text)
        if not m:
            continue
        when = _event_day_and_time(text, now)
        if when is None:
            return None
        start, explicit = when
        pre = (m.group("pre") or "").strip()
        subject = "" if pre.lower() in _SKIP_PRE else pre
        if not subject:
            after = re.search(rf"\b{re.escape(m.group('ev'))}\s+(?:in|for|on)\s+([A-Za-z][A-Za-z +#.\-]{{1,30}}?)"
                              r"(?:\s+(?:today|tomorrow|tonight|at|on|this|next)\b|[.,!]|$)", text, re.I)
            if after and after.group(1).strip().lower() not in _SKIP_PRE:
                subject = after.group(1).strip()
        if not subject and m.group("ev").lower() in ("dentist", "doctor", "surgery", "check-up", "checkup"):
            subject = m.group("ev")  # the event word itself names it
        end = start + timedelta(hours=_DURATION_H[topic])
        return {"topic": topic, "subject": subject.lower(), "start": start, "due_after": end,
                "time_explicit": explicit}
    return None


# ── learning ────────────────────────────────────────────────────────────────

MUTE_OFFSET = 0.3  # learned threshold at/above which this kind of check-in is no longer opened


def _type(topic: str) -> str:
    return f"followup:{topic}"


def topic_muted(topic: str) -> bool:
    """The user has repeatedly brushed off this kind of check-in: stop opening it (replies still work)."""
    try:
        from backend.brain import feedback
        return feedback.threshold_offset(_type(topic)) >= MUTE_OFFSET
    except Exception:
        return False


def _learn(topic: str, reaction: str) -> None:
    try:
        from backend.brain import feedback
        feedback.update_type(_type(topic), reaction)
    except Exception:
        pass


_USER_STOPS = ("user asked to stop", "user changed the subject", "low engagement twice in a row")


def _finalize(row: dict, now: datetime) -> None:
    """A thread reached done/stopped: learn from how it went, keep what it taught us (once)."""
    if row.get("state") == "done" or row.get("stop_reason") == "question limit reached":
        _learn(row["topic"], "accepted")          # they talked to us all the way through
    elif row.get("stop_reason") in _USER_STOPS:
        _learn(row["topic"], "dismissed")
    _write_episode(row, now)


def _write_episode(row: dict, now: datetime) -> None:
    """One 'followup' episode per thread so later chats know how the exam went."""
    facts = facts_of(row)
    if not facts:
        return
    try:
        from backend.memory.sensitivity import redact
        store = _store()
        eid = "e_fu_" + row["id"][3:]
        if store._rows("SELECT 1 FROM episodes WHERE id=?", (eid,)):
            return
        what = f"{row['subject'] + ' ' if row.get('subject') else ''}{row['topic']}"
        bits = []
        if facts.get("difficulty"):
            bits.append(f"it was {facts['difficulty']}")
        if facts.get("paper"):
            bits.append(f"({facts['paper']})")
        if facts.get("hard_parts"):
            bits.append(f"hardest: {facts['hard_parts']}")
        if facts.get("score"):
            bits.append(f"result: {facts['score']}")
        summary = redact(f"After the {what}, the user said " + ", ".join(bits or ["how it went"]) + ".")
        store._insert("episodes", {
            "id": eid, "conversation_id": row.get("conv_id"), "day": now.date().isoformat(), "summary": summary,
            "decisions": "[]", "open_loops": "[]", "mood": "", "created_at": _iso(now), "kind": "followup",
            "outcome": row.get("state"), "data": json.dumps(facts, ensure_ascii=False)})
    except Exception:
        pass


# ── threads ─────────────────────────────────────────────────────────────────

def _dedupe_key(topic: str, subject: str, due: datetime) -> str:
    return f"{topic}|{subject}|{due.date().isoformat()}"


def ensure_thread(det: dict, source_text: str, event_ref: str | None = None,
                  now: datetime | None = None) -> dict | None:
    """Create the thread for a detection; one per topic+subject+day. Returns the row, or None if disabled."""
    if not settings()["enabled"]:
        return None
    now = now or datetime.now()
    store = _store()
    key = _dedupe_key(det["topic"], det["subject"], det["due_after"])
    existing = store._rows("SELECT * FROM followups WHERE dedupe_key=?", (key,))
    if existing:
        return _merge(existing[0], det, event_ref, now)
    # The same event told twice in different words ("my exam today" in chat, "Physics exam" in the
    # Planner) is one thread: same topic + day, and the subjects don't contradict each other.
    day = det["due_after"].date().isoformat()
    for r in store._rows("SELECT * FROM followups WHERE topic=? AND substr(due_after,1,10)=?", (det["topic"], day)):
        if not r["subject"] or not det["subject"] or r["subject"] == det["subject"]:
            return _merge(r, det, event_ref, now)
    row = {"id": "fu_" + uuid.uuid4().hex[:12], "topic": det["topic"], "subject": det["subject"],
           "event_ref": event_ref, "source_text": source_text[:300], "due_after": _iso(det["due_after"]),
           "state": "pending", "conv_id": None, "stage": "how_was_it", "asked_count": 0, "ignored_count": 0,
           "low_streak": 0, "interest": 0.5, "last_asked_at": None, "last_reply_at": None, "facts": "{}",
           "stop_reason": None, "created_at": _iso(now), "updated_at": _iso(now), "dedupe_key": key}
    store._insert("followups", row)
    return row


def _merge(row: dict, det: dict, event_ref: str | None, now: datetime) -> dict:
    """A second sighting of the same event: fill in what the first one didn't know."""
    fields = {}
    if not row["subject"] and det["subject"]:
        fields["subject"] = det["subject"]
    if not row.get("event_ref") and event_ref:
        fields["event_ref"] = event_ref
    if fields:
        _update(row["id"], now, **fields)
        return get(row["id"]) or row
    return row


# ── Planner events -> threads ───────────────────────────────────────────────

# "Study for physics exam", "Print exam hall ticket", "Register for interview": prep, not the event
_PREP_TITLE = re.compile(r"^\s*(?:prepare|prep|study|revise|revision|practice|practise|review|buy|print|book|register|"
                         r"apply|submit|collect|download|pay|renew|plan|schedule|reschedule|cancel|remind|finish|"
                         r"complete|do)\b|\b(?:prep|notes|revision|hall\s*ticket|admit\s*card|fees?|registration)\b", re.I)
_scan_state: dict = {"last": None}


def topic_of_title(title: str) -> tuple[str, str] | None:
    """(topic, subject) when a Planner title names the event itself ("Physics exam"), else None."""
    t = (title or "").strip()
    if not t or len(t) > 120 or _PREP_TITLE.search(t) or _NOT_EVENT.search(t) or _QUESTION.search(t):
        return None
    for topic, rx in _EVENT_RE.items():
        m = rx.search(t)
        if not m:
            continue
        pre = (m.group("pre") or "").strip()
        subject = "" if pre.lower() in _SKIP_PRE else pre
        if not subject and m.group("ev").lower() in ("dentist", "doctor", "surgery", "check-up", "checkup"):
            subject = m.group("ev")
        return topic, subject.lower()
    return None


def scan_planner(now: datetime | None = None, lookback_days: int = 3, force: bool = False) -> int:
    """Planner items that ARE an exam/interview/... and have just ended get a thread, same as if the user
    had said it in chat. Throttled to once per 10 minutes. Returns how many threads were created."""
    cfg = settings()
    now = now or datetime.now()
    last = _scan_state["last"]
    if not cfg["enabled"] or (not force and last and now - last < timedelta(minutes=10)):
        return 0
    _scan_state["last"] = now
    try:
        from backend.core.planner_store import get_planner, parse_time
        items = get_planner().all_items()
    except Exception:
        return 0
    made = 0
    for it in items:
        try:
            if it.get("kind") not in ("event", "task", "reminder") or it.get("status") == "cancelled" \
                    or it.get("recurrence"):
                continue
            hit = topic_of_title(it.get("title", ""))
            if not hit:
                continue
            anchor, has_time = parse_time(it.get("start_at") if it["kind"] == "event" else it.get("due_at"))
            if anchor is None and it["kind"] != "event":
                anchor, has_time = parse_time(it.get("start_at"))
            if anchor is None:
                continue
            planner_end = parse_time(it.get("end_at"))[0] if it.get("end_at") else None
            # The Planner defaults an event's end to start+1h, but an exam runs ~3h: never ask before the
            # typical length has passed, unless the user set a later end themselves.
            typical = anchor + timedelta(hours=_DURATION_H[hit[0]]) if has_time else anchor.replace(hour=18)
            end = max(typical, planner_end) if planner_end else typical
            if not (now - timedelta(days=lookback_days) <= end <= now):
                continue  # not over yet, or too long ago to ask about
            before = _store()._rows("SELECT COUNT(*) n FROM followups")[0]["n"]
            ensure_thread({"topic": hit[0], "subject": hit[1], "start": anchor, "due_after": end},
                          f"(planner) {it.get('title', '')}", event_ref=it.get("id"), now=now)
            created = _store()._rows("SELECT COUNT(*) n FROM followups")[0]["n"] - before
            made += created
            if created:
                try:   # A1b: the Planner is a watched source too (the thread itself is still made here)
                    from backend.brain.watch import note
                    note("planner", "event_ended", f"{it.get('title', '')} has ended", reason="check-in scheduled",
                         ref=f"ended:{it.get('id')}")
                except Exception:
                    pass
        except Exception:
            continue
    return made


def get(thread_id: str) -> dict | None:
    rows = _store()._rows("SELECT * FROM followups WHERE id=?", (thread_id,))
    return rows[0] if rows else None


def _update(thread_id: str, now: datetime, **fields) -> None:
    fields["updated_at"] = _iso(now)
    cols = ", ".join(f"{k}=?" for k in fields)
    store = _store()
    with store._lock:
        store._conn.execute(f"UPDATE followups SET {cols} WHERE id=?", (*fields.values(), thread_id))


def facts_of(row: dict) -> dict:
    try:
        return json.loads(row.get("facts") or "{}")
    except ValueError:
        return {}


def in_quiet_hours(now: datetime, spec: str | None = None) -> bool:
    spec = settings()["quiet_hours"] if spec is None else spec  # "" disables quiet hours
    try:
        a, b = spec.split("-")
        (ah, am), (bh, bm) = [int(x) for x in a.split(":")], [int(x) for x in b.split(":")]
    except Exception:
        return False
    cur, start, end = now.hour * 60 + now.minute, ah * 60 + am, bh * 60 + bm
    return (start <= cur < end) if start <= end else (cur >= start or cur < end)


def pick_opener(now: datetime | None = None) -> dict | None:
    """The one thread that should open the chat right now, or None.

    Due (event over), not asked recently (any thread), not in quiet hours, not stopped/open.
    Oldest due first so nothing starves.
    """
    cfg = settings()
    now = now or datetime.now()
    if not cfg["enabled"] or in_quiet_hours(now, cfg["quiet_hours"]):
        return None
    store = _store()
    gap = timedelta(hours=float(cfg["min_hours_between"]))
    for r in store._rows("SELECT last_asked_at FROM followups WHERE last_asked_at IS NOT NULL "
                         "ORDER BY last_asked_at DESC LIMIT 1"):
        last = _parse(r["last_asked_at"])
        if last and now - last < gap:
            return None
    rows = store._rows("SELECT * FROM followups WHERE state='pending' AND due_after<=? ORDER BY due_after ASC",
                       (_iso(now),))
    return next((r for r in rows if not topic_muted(r["topic"])), None)


def claim(thread_id: str, now: datetime | None = None) -> bool:
    """Atomically take a pending thread for one opener. False when another connection (a second
    device or tab) claimed it first, so only one of them sends "How did it go?"."""
    store = _store()
    with store._lock:
        cur = store._conn.execute("UPDATE followups SET state='open', updated_at=? WHERE id=? AND state='pending'",
                                  (_iso(now or datetime.now()), thread_id))
    return cur.rowcount == 1


def release(thread_id: str, now: datetime | None = None) -> None:
    """Undo ``claim`` when the opener could not be sent, so the next visit can try again."""
    _update(thread_id, now or datetime.now(), state="pending")


def mark_opened(thread_id: str, conv_id: str | None, now: datetime | None = None) -> dict | None:
    """The opener was shown: pending -> open, counts as one question asked."""
    now = now or datetime.now()
    row = get(thread_id)
    if not row or row["state"] not in ("pending", "open"):
        return row
    _update(thread_id, now, state="open", conv_id=conv_id or row.get("conv_id"),
            asked_count=int(row["asked_count"]) + 1, last_asked_at=_iso(now))
    return get(thread_id)


def stop(thread_id: str, reason: str, now: datetime | None = None) -> dict | None:
    _update(thread_id, now or datetime.now(), state="stopped", stop_reason=reason)
    return get(thread_id)


def finish(thread_id: str, now: datetime | None = None) -> dict | None:
    _update(thread_id, now or datetime.now(), state="done")
    return get(thread_id)


def open_thread_for(conv_id: str | None = None, now: datetime | None = None) -> dict | None:
    """The open thread a user message may belong to: the one tied to this conversation, else (the user
    reloaded and is replying in a fresh conversation) the most recently asked one inside the reply
    window. The caller must check that a reply in a *different* conversation is on-topic."""
    now = now or datetime.now()
    store = _store()
    if conv_id:
        rows = store._rows("SELECT * FROM followups WHERE state='open' AND conv_id=? ORDER BY last_asked_at DESC LIMIT 1",
                           (conv_id,))
        if rows:
            return rows[0]
    window = timedelta(hours=float(settings()["reply_window_hours"]))
    for r in store._rows("SELECT * FROM followups WHERE state='open' ORDER BY last_asked_at DESC LIMIT 3"):
        asked = _parse(r["last_asked_at"])
        if asked and now - asked <= window:
            return r
    return None


def apply_reply(thread_id: str, *, engagement: str, wants_to_stop: bool = False, topic_changed: bool = False,
                facts: dict | None = None, next_stage: str | None = None, finished: bool = False,
                now: datetime | None = None) -> dict:
    """Fold one analysed user reply into the thread and enforce the stop rules.

    Stop when: the user says stop, changes the subject away, is low/off-engaged twice in a row, or
    ``max_questions`` questions have been asked. Returns the updated row (check ``state``).
    """
    now = now or datetime.now()
    row = get(thread_id)
    if not row or row["state"] != "open":
        return row or {}
    engagement = engagement if engagement in ENGAGEMENT else "medium"
    score = {"high": 1.0, "medium": 0.6, "low": 0.25, "off": 0.0}[engagement]
    interest = round(0.6 * float(row["interest"]) + 0.4 * score, 3)
    low_streak = int(row["low_streak"]) + 1 if engagement in ("low", "off") else 0
    merged = facts_of(row)
    for k, v in (facts or {}).items():
        if v not in (None, "", [], {}):
            merged[k] = v
    fields = {"interest": interest, "low_streak": low_streak, "last_reply_at": _iso(now),
              "facts": json.dumps(merged, ensure_ascii=False)}
    if next_stage:
        fields["stage"] = next_stage
    reason = None
    if wants_to_stop:
        reason = "user asked to stop"
    elif topic_changed:
        reason = "user changed the subject"
    elif low_streak >= 2:
        reason = "low engagement twice in a row"
    elif int(row["asked_count"]) >= int(settings()["max_questions"]):
        reason = "question limit reached"
    if reason:
        fields.update(state="stopped", stop_reason=reason)
    elif finished:
        fields["state"] = "done"
    else:
        # the model is about to ask the next question: it counts toward max_questions
        fields["asked_count"] = int(row["asked_count"]) + 1
    _update(thread_id, now, **fields)
    out = get(thread_id)
    if out and out["state"] in ("stopped", "done"):
        _finalize(out, now)
    return out


def sweep(now: datetime | None = None) -> int:
    """Handle openers the user never answered. First time: re-ask once next day (back to pending);
    second time: stop for good. Returns how many threads changed."""
    cfg = settings()
    now = now or datetime.now()
    store = _store()
    changed = 0
    window = timedelta(hours=float(cfg["reply_window_hours"]))
    for r in store._rows("SELECT * FROM followups WHERE state='open'"):
        asked, replied = _parse(r["last_asked_at"]), _parse(r["last_reply_at"])
        if replied:
            # they answered, then went quiet mid-dialogue: close it so the episode is written.
            # Not "dismissed" (no learning penalty): they did talk to us.
            if now - replied >= window:
                _update(r["id"], now, state="stopped", stop_reason="user went quiet")
                _finalize(get(r["id"]), now)
                changed += 1
            continue
        if not asked or now - asked < window:
            continue
        ignored = int(r["ignored_count"]) + 1
        _learn(r["topic"], "ignored")
        if ignored >= 2:
            _update(r["id"], now, state="stopped", ignored_count=ignored, stop_reason="opener ignored twice")
        else:
            tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time()).replace(hour=9)
            _update(r["id"], now, state="pending", ignored_count=ignored, due_after=_iso(tomorrow))
        changed += 1
    return changed
