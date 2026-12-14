"""Thread state and reply-owed tracking (business-email FRD FR-R1..R3, FR-U3, NFR-R2). Ids, class and state only:
no mail body is stored (NFR-P3); the subject and sender NAME are kept, as the watch log already does.

    seen_elsewhere(msgid, account) -> True when another mailbox already has this message (FR-U3: shown once)
    record_inbound(account, msg, tri, u) / record_outbound(account, msg, asks)
    scan(now)       -> you-owe chips and they-owe Planner waiting items; retries pending messages
    pending_add / pending_done                  a failed message is retried, never lost (NFR-R2)
    triaged(mailbox, cls)                       rows for the dashboard filter (FR-U2) and the brief
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses, parseaddr

from backend.core.config import load_config

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS mail_threads (
    account TEXT NOT NULL, thread_id TEXT NOT NULL, counterpart TEXT, who TEXT, title TEXT, cls TEXT, priority INTEGER,
    reason TEXT, confidence REAL, check_flag INTEGER DEFAULT 0, by TEXT, last_dir TEXT, last_ts TEXT,
    owed TEXT DEFAULT '', out_count INTEGER DEFAULT 0, snoozed_until TEXT, chip_cid TEXT, waiting_id TEXT,
    updated TEXT, comp TEXT, last_msg TEXT, PRIMARY KEY (account, thread_id));
CREATE INDEX IF NOT EXISTS idx_mail_threads_owed ON mail_threads(owed, last_ts);
CREATE INDEX IF NOT EXISTS idx_mail_threads_cp ON mail_threads(counterpart);
CREATE TABLE IF NOT EXISTS mail_msgids (msgid TEXT PRIMARY KEY, account TEXT NOT NULL, thread_id TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS mail_pending (
    account TEXT NOT NULL, message_id TEXT NOT NULL, tries INTEGER DEFAULT 0, last_error TEXT, ts TEXT,
    PRIMARY KEY (account, message_id));
"""
MAX_TRIES = 5


def cfg() -> dict:
    c = (load_config().get("mail_agent") or {})
    return {"enabled": bool(c.get("enabled", True)), "you_owe_hours": float(c.get("you_owe_hours", 24)),
            "you_owe_hours_p1": float(c.get("you_owe_hours_p1", 4)), "they_owe_days": int(c.get("they_owe_days", 3))}


def _store():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()._store


def _exec(sql: str, args: tuple = ()) -> None:
    s = _store()
    with s._lock:
        s._conn.execute(sql, args)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def hash_addr(addr: str) -> str:
    return hashlib.sha256((addr or "").strip().lower().encode()).hexdigest()[:16]


def _headers(msg: dict) -> dict:
    return {h.get("name", "").lower(): h.get("value", "") for h in ((msg.get("payload") or {}).get("headers") or [])}


def _ts(msg: dict) -> str:
    try:
        return datetime.fromtimestamp(int(msg.get("internalDate")) / 1000, timezone.utc).isoformat()
    except (TypeError, ValueError):
        return _now().isoformat()


def is_sent(msg: dict) -> bool:
    return "SENT" in (msg.get("labelIds") or [])


# ── FR-U3: one message, shown once ──────────────────────────────────────────

def seen_elsewhere(msg: dict, account: str) -> bool:
    """Record the RFC Message-ID; True when a DIFFERENT mailbox recorded it first (Gmail thread ids are per mailbox)."""
    mid = _headers(msg).get("message-id", "").strip()
    if not mid:
        return False
    rows = _store()._rows("SELECT account FROM mail_msgids WHERE msgid=?", (mid,))
    if rows:
        return rows[0]["account"] != account
    _exec("INSERT OR IGNORE INTO mail_msgids (msgid, account, thread_id, ts) VALUES (?,?,?,?)",
          (mid, account, msg.get("threadId", ""), _now().isoformat()))
    return False


# ── thread state ────────────────────────────────────────────────────────────

def _row(account: str, tid: str) -> dict | None:
    rows = _store()._rows("SELECT * FROM mail_threads WHERE account=? AND thread_id=?", (account, tid))
    return rows[0] if rows else None


def replied_before(sender_addr: str) -> int:
    rows = _store()._rows("SELECT COALESCE(SUM(out_count),0) AS n FROM mail_threads WHERE counterpart=?",
                          (hash_addr(sender_addr),))
    return int(rows[0]["n"]) if rows else 0


def _upsert(account: str, tid: str, fields: dict) -> None:
    fields = {**fields, "updated": _now().isoformat()}
    if _row(account, tid):
        sets = ", ".join(f"{k}=?" for k in fields)
        _exec(f"UPDATE mail_threads SET {sets} WHERE account=? AND thread_id=?", (*fields.values(), account, tid))
    else:
        _store()._insert("mail_threads", {"account": account, "thread_id": tid, **fields})


PRIVATE = ("health", "finance")


def is_private(row: dict) -> bool:
    return (row.get("comp") in PRIVATE) or row.get("by") == "rule_private"


def _own_addresses() -> set[str]:
    try:
        from backend.core import gmail_store, mailboxes
        own = {(m.get("email") or "").lower() for m in mailboxes.accounts()}
        own |= {(gmail_store.get_agent_email() or "").lower(), (gmail_store.get_user_email() or "").lower()}
        return own - {""}
    except Exception:
        return set()


def to_self_only(msg: dict) -> bool:
    """Mayday's own digests and notes to the user: every recipient is one of the user's mailboxes."""
    hdr = _headers(msg)
    rcpts = {a.lower() for _, a in getaddresses([hdr.get("to", ""), hdr.get("cc", "")]) if a}
    own = _own_addresses()
    return bool(rcpts) and rcpts <= own


def _stale(row: dict, msg: dict) -> bool:
    """A retried or re-listed older message must not overwrite newer thread state."""
    return bool(row and row.get("last_ts") and _ts(msg) <= row["last_ts"])


def _retract_chip(row: dict) -> None:
    """You answered (from any mail app): the chip leaves the bar. Marked 'unseen', not left to expire as 'ignored',
    so answering elsewhere never teaches the reply_owed type to be quieter."""
    if row and row.get("chip_cid"):
        _exec("UPDATE suggestions SET outcome='unseen', outcome_at=? WHERE candidate_id=? AND outcome IS NULL",
              (_now().isoformat(), row["chip_cid"]))


def _close_waiting(row: dict) -> None:
    if row and row.get("waiting_id"):
        try:
            from backend.core.planner_store import get_planner
            get_planner().complete_item(row["waiting_id"])
        except Exception as e:
            logger.debug("mail: could not close waiting item: %s", e)


def record_inbound(account: str, msg: dict, tri: dict, u: dict, comp: str = "", quiet: bool = False) -> None:
    """quiet (backfill): the thread is tracked but never chipped; old mail shows in the card and brief only."""
    tid = msg.get("threadId") or msg.get("id", "")
    row = _row(account, tid) or {}
    if _stale(row, msg):
        return
    owes = tri["cls"] == "needs_reply"
    if quiet and owes and _now() - datetime.fromisoformat(_ts(msg)) >= timedelta(hours=cfg()["you_owe_hours"]):
        owes = False      # backfill: mail you chose not to answer weeks ago is history, not a to-do
    _, frm = parseaddr(_headers(msg).get("from", ""))
    if row.get("owed") == "them":
        _close_waiting(row)              # they answered: the waiting item closes (FR-R3)
    _retract_chip(row)
    _upsert(account, tid, {"counterpart": hash_addr(frm), "who": u.get("sender", "")[:60],
                           "title": u.get("subject", "")[:120], "cls": tri["cls"], "priority": tri["priority"],
                           "reason": tri["reason"], "confidence": tri["confidence"], "check_flag": int(tri["check"]),
                           "by": tri["by"], "last_dir": "in", "last_ts": _ts(msg),
                           "owed": "you" if owes else "", "chip_cid": None,
                           "waiting_id": None, "comp": comp, "last_msg": msg.get("id", "")})


def record_outbound(account: str, msg: dict, asks: bool, quiet: bool = False) -> None:
    """A sent message (from ANY mail app): clears you-owe; they-owe when it asks for something."""
    tid = msg.get("threadId") or msg.get("id", "")
    row = _row(account, tid) or {}
    if _stale(row, msg) or to_self_only(msg):
        return
    hdr = _headers(msg)
    to = [a for _, a in getaddresses([hdr.get("to", "")]) if a]
    _retract_chip(row)
    if quiet and asks and _working_days(datetime.fromisoformat(_ts(msg)), _now()) >= cfg()["they_owe_days"]:
        asks = False      # backfill: an old unanswered ask is history, not a chase item
    _upsert(account, tid, {"counterpart": row.get("counterpart") or (hash_addr(to[0]) if to else ""),
                           "who": row.get("who") or (to[0].split("@")[0] if to else ""),
                           "title": row.get("title") or hdr.get("subject", "")[:120], "last_dir": "out",
                           "last_ts": _ts(msg), "owed": "them" if asks else "",
                           "out_count": int(row.get("out_count") or 0) + 1, "chip_cid": None})


def snooze(account: str, tid: str, days: int | None) -> bool:
    """FR-R4: 1 or 3 days, or None for never."""
    until = "9999-12-31" if days is None else (_now() + timedelta(days=days)).isoformat()
    if not _row(account, tid):
        return False
    _exec("UPDATE mail_threads SET snoozed_until=? WHERE account=? AND thread_id=?", (until, account, tid))
    return True


# ── NFR-R2: a failed message is retried ─────────────────────────────────────

def pending_add(account: str, message_id: str, error: str) -> None:
    _exec("INSERT INTO mail_pending (account, message_id, tries, last_error, ts) VALUES (?,?,1,?,?) "
          "ON CONFLICT(account, message_id) DO UPDATE SET tries=tries+1, last_error=excluded.last_error, ts=excluded.ts",
          (account, message_id, error[:200], _now().isoformat()))


def pending_done(account: str, message_id: str) -> None:
    _exec("DELETE FROM mail_pending WHERE account=? AND message_id=?", (account, message_id))


def _retry_pending() -> int:
    from backend.brain.watch.pipeline import on_email
    rows = _store()._rows("SELECT * FROM mail_pending WHERE tries < ? ORDER BY ts LIMIT 10", (MAX_TRIES,))
    for r in rows:
        on_email(r["account"], r["message_id"])
    return len(rows)


# ── FR-R2 / FR-R3: the owed scan ────────────────────────────────────────────

def _working_days(since: datetime, now: datetime) -> int:
    d, n = since.date(), 0
    while d < now.date():
        d += timedelta(days=1)
        n += d.weekday() < 5
    return n


def _mailbox_tag(account: str) -> dict:
    try:
        from backend.core import mailboxes
        m = mailboxes.get(account) or {}
        return {"mailbox": account, "mailbox_label": m.get("label", account), "mailbox_color": m.get("color", "")}
    except Exception:
        return {"mailbox": account, "mailbox_label": account, "mailbox_color": ""}


def scan(now: datetime | None = None) -> dict:
    """Chips for replies you owe, waiting items for replies they owe. Cheap SQL: runs with every poll."""
    c = cfg()
    if not c["enabled"]:
        return {"skipped": "disabled"}
    now = now or _now()
    out = {"chips": 0, "waiting": 0, "retried": 0}
    try:
        out["retried"] = _retry_pending()
    except Exception as e:
        logger.debug("mail: pending retry failed: %s", e)
    rows = _store()._rows("SELECT * FROM mail_threads WHERE owed != '' AND (snoozed_until IS NULL OR snoozed_until < ?)",
                          (now.isoformat(),))
    for r in rows:
        try:
            last = datetime.fromisoformat(r["last_ts"])
        except (TypeError, ValueError):
            continue
        if r["owed"] == "you" and not r.get("chip_cid"):
            limit = c["you_owe_hours_p1"] if r.get("priority") == 1 else c["you_owe_hours"]
            if now - last >= timedelta(hours=limit):
                out["chips"] += _chip(r, now)
        elif r["owed"] == "them" and not r.get("waiting_id") and _working_days(last, now) >= c["they_owe_days"]:
            out["waiting"] += _waiting(r)
    out["archive_offers"] = _archive_offers(now)
    return out


ARCHIVE_MIN = 5


def _archive_offers(now: datetime) -> int:
    """FR-M2: "archive 14 newsletters" in the tray, once a day per writable mailbox. Runs only on Approve."""
    from backend.brain import proactive
    from backend.core import mailboxes
    since = (now - timedelta(days=7)).isoformat()
    n = 0
    for box in mailboxes.accounts():
        if mailboxes.scope(box["id"]) != "gmail.modify" or not box.get("enabled", True):
            continue
        rows = _store()._rows("SELECT last_msg FROM mail_threads WHERE account=? AND cls='ignore' AND last_dir='in' "
                              "AND last_ts >= ? AND last_msg IS NOT NULL AND last_msg != ''", (box["id"], since))
        if len(rows) < ARCHIVE_MIN:
            continue
        tag = _mailbox_tag(box["id"])
        proactive.submit({
            "type": "mail_archive", "source": "mail.actions", "surface": "tray", "mode": "nudge", "urgency": "low",
            "text": f"[{tag['mailbox_label']}] Archive {len(rows)} newsletters and promos from this week?",
            "why": "Classed as bulk mail. Archive only removes them from the inbox; Undo puts them back.",
            "evidence": [f"mail:{box['id']}:archive"], "dedupe": f"archive:{box['id']}:{now.date()}",
            "value": 0.4, "confidence": 0.8, "expires_in_min": 24 * 60, "cooldown_hours": 20,
            "action": {"kind": "gmail_modify_mail", "payload": {"account": box["id"], "ids": [r["last_msg"] for r in rows],
                                                                 "remove": ["INBOX"]}}, **tag})
        n += 1
    return n


def _chip(r: dict, now: datetime) -> int:
    from backend.brain import proactive
    tag = _mailbox_tag(r["account"])
    hours = int((now - datetime.fromisoformat(r["last_ts"])).total_seconds() // 3600)
    private = is_private(r)
    what = "a private mail" if private else f"{r.get('who') or 'someone'}: \"{(r.get('title') or '')[:70]}\""
    c = {"type": "reply_owed", "source": "mail.owed", "surface": "chip", "mode": "nudge", "urgency": "timely",
         "text": f"[{tag['mailbox_label']}] You owe a reply to {what}", "compartment": r.get("comp") or None,
         "why": f"It has waited {hours} h. Priority {r.get('priority')}" + ("" if private else f": {r.get('reason') or ''}")[:180],
         "evidence": [f"mail:{r['account']}:{r['thread_id']}"], "dedupe": f"{r['account']}:{r['thread_id']}",
         "value": 0.75 if r.get("priority") == 1 else 0.6, "confidence": float(r.get("confidence") or 0.6),
         "expires_in_min": 24 * 60, # the thread id, never the subject: mail text must not enter chat as a USER message (taint, 13.6.1)
         "chat_prompt": f"Help me reply to mail thread {r['thread_id']} in mailbox {r['account']}.", **tag}
    res = proactive.submit(c)
    cid = res.get("candidate_id") or "submitted"
    _exec("UPDATE mail_threads SET chip_cid=? WHERE account=? AND thread_id=?", (cid, r["account"], r["thread_id"]))
    return 1


def _waiting(r: dict) -> int:
    from backend.core.planner_store import get_planner
    tag = _mailbox_tag(r["account"])
    title = "a private mail" if is_private(r) else f"\"{(r.get('title') or '')[:80]}\""
    item = get_planner().delegate(f"Reply about {title}", r.get("who") or "someone",
                                  notes=f"From your {tag['mailbox_label']} mailbox: you asked and they have not answered.")
    _exec("UPDATE mail_threads SET waiting_id=? WHERE account=? AND thread_id=?",
          (item.get("id"), r["account"], r["thread_id"]))
    return 1


def triaged(mailbox: str | None = None, category: str | None = None, cls: str | None = None,
            limit: int = 100) -> list[dict]:
    """Thread rows for the dashboard (FR-U2): newest first, each with its mailbox tag (FR-U1)."""
    sql, args = "SELECT * FROM mail_threads WHERE 1=1", []
    if mailbox:
        sql += " AND account=?"
        args.append(mailbox)
    if cls:
        sql += " AND cls=?"
        args.append(cls)
    rows = _store()._rows(sql + " ORDER BY last_ts DESC LIMIT ?", (*args, max(1, min(int(limit), 500))))
    if category:
        from backend.core import mailboxes
        rows = [r for r in rows if mailboxes.category(r["account"]) == category]
    return [{**r, **_mailbox_tag(r["account"])} for r in rows]


def brief_lines(limit: int = 5) -> list[str]:
    """FR-B1, inside the morning digest: the top replies you owe and the replies to chase, each with its mailbox tag.
    Private (health/finance) threads are counted, never named. Empty when nothing is owed (no padding).
    shortcut: rides the Planner morning digest time, not its own 08:30 setting; add one if the user wants it."""
    rows = _store()._rows("SELECT * FROM mail_threads WHERE owed != '' AND (snoozed_until IS NULL OR snoozed_until < ?) "
                          "ORDER BY priority, last_ts", (_now().isoformat(),))
    you = [r for r in rows if r["owed"] == "you"]
    them = [r for r in rows if r["owed"] == "them" and r.get("waiting_id")]
    out, private = [], 0
    for r in you[:limit]:
        if is_private(r):
            private += 1
            continue
        out.append(f"[{_mailbox_tag(r['account'])['mailbox_label']}] Reply to {r.get('who') or 'someone'}: "
                   f"\"{(r.get('title') or '')[:70]}\" (P{r.get('priority')})")
    for r in them[:limit]:
        out.append(f"[{_mailbox_tag(r['account'])['mailbox_label']}] Chase {r.get('who') or 'someone'}: "
                   f"\"{(r.get('title') or '')[:70]}\"")
    try:
        from backend.brain.watch.promises import due_lines
        out += due_lines()
    except Exception as e:
        logger.debug("mail brief: promises unavailable: %s", e)
    if private:
        out.append(f"{private} private mail{'s' if private != 1 else ''} also need{'' if private != 1 else 's'} a reply")
    return out
