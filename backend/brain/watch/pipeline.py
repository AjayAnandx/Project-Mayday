"""Glue: a Gmail message in, one logged decision (and maybe one suggestion) out. Never raises into the poller."""
from __future__ import annotations

import logging
from datetime import datetime

from backend.core.config import load_config

logger = logging.getLogger(__name__)


def _cfg() -> dict:
    c = ((load_config().get("brain") or {}).get("watch")) or {}
    return {"enabled": bool(c.get("enabled", True)), "email": bool(c.get("email", True))}


# Some kinds imply a topic the words may not show ("your receipt" has no finance keyword).
KIND_COMPARTMENT = {"receipt": "finance"}
MAX_ICS_FILES, MAX_ICS_BYTES = 3, 200_000


def with_ics_attachments(msg: dict, account: str, fetch=None) -> dict:
    """Invites often arrive as an .ics ATTACHMENT, which the message body only points at. Fetch up to a few small ones
    and add them as inline calendar parts, so the understanding step reads them like any other invite. A fetch that
    fails just means the mail is read without it. Skipped when an inline calendar part already exists."""
    from backend.brain.watch.email_understand import parts_of
    payload = msg.get("payload") or {}
    if any(mime == "text/calendar" for mime, _ in parts_of(payload)):
        return msg
    extra: list[dict] = []

    def walk(p: dict) -> None:
        for q in p.get("parts") or []:
            walk(q)
        body = p.get("body") or {}
        is_ics = (p.get("filename") or "").lower().endswith(".ics") or (p.get("mimeType") or "").lower() == "text/calendar"
        if is_ics and body.get("attachmentId") and not body.get("data") and len(extra) < MAX_ICS_FILES \
                and int(body.get("size") or 0) <= MAX_ICS_BYTES:
            try:
                fetcher = fetch
                if fetcher is None:
                    from backend.core.gmail_service import get_attachment as fetcher
                data = (fetcher(msg.get("id", ""), body["attachmentId"], account) or {}).get("data")
            except Exception as e:
                logger.debug("watch: could not fetch an .ics attachment: %s", e)
                return
            if data:
                extra.append({"mimeType": "text/calendar", "body": {"data": data}})
    walk(payload)
    return {**msg, "payload": {**payload, "parts": [*(payload.get("parts") or []), *extra]}} if extra else msg


def asks_something(msg: dict) -> bool:
    """Does my sent message ask for something? Rules on the cleaned text (a question, or an ask phrase).
    shortcut: rules, not the FRD's quoted-model check; upgrade if they-owe items prove noisy."""
    from backend.brain.watch.email_understand import _ASK
    from backend.core.mail_clean import body_text, placeholder_links
    text, _ = placeholder_links(body_text(msg))       # a "?" inside a URL is not a question
    return "?" in text or bool(_ASK.search(text))


def _no_model(*_a):
    raise RuntimeError("rules only")


def triage_message(msg: dict, u: dict, comp: str, account: str, now: datetime | None = None,
                   rules_only: bool = False) -> dict:
    from email.utils import parseaddr

    from backend.brain.watch import threads, triage
    from backend.core import mailboxes
    box = mailboxes.get(account) or {}
    _, frm = parseaddr(next((h.get("value", "") for h in (msg.get("payload") or {}).get("headers") or []
                             if h.get("name", "").lower() == "from"), ""))
    return triage.classify(msg, u, comp, account, my_email=box.get("email", ""), category=mailboxes.category(account),
                           replied_before=threads.replied_before(frm), now=now, model=_no_model if rules_only else None)


def _addrs(msg: dict, *names: str) -> list[tuple[str, str]]:
    from email.utils import getaddresses
    hdr = {h.get("name", "").lower(): h.get("value", "") for h in (msg.get("payload") or {}).get("headers") or []}
    return [(n, a) for n, a in getaddresses([hdr.get(x, "") for x in names]) if a]


def _on_sent(account: str, msg: dict, backfill: bool) -> None:
    """My own sent mail: thread state, contacts, promises closed (FR-P3) and found (FR-P1), style sample (FR-D1)."""
    from backend.brain import compartments
    from backend.brain.watch import contacts, promises, threads
    if threads.to_self_only(msg):
        return
    if threads._stale(threads._row(account, msg.get("threadId") or msg.get("id", "")) or {}, msg):
        return            # a retried or re-listed old message: already handled (no second model call)
    threads.record_outbound(account, msg, asks_something(msg), quiet=backfill)
    subject = next((h.get("value", "") for h in (msg.get("payload") or {}).get("headers") or []
                    if h.get("name", "").lower() == "subject"), "")
    comp = compartments.classify(subject)
    rcpts = _addrs(msg, "to", "cc")
    for name, addr in rcpts:
        contacts.touch(account, addr, name, "out", msg.get("id", ""), subject, comp=comp)
    try:
        from backend.brain.watch import style
        style.learn(account, msg)
    except Exception as e:
        logger.debug("watch: style sample skipped: %s", e)
    promises.close_by(account, msg)
    if not backfill:          # old promises are history, not tray items
        promises.extract(account, msg, comp, who=(rcpts[0][0] or rcpts[0][1]) if rcpts else "")


def process_message(msg: dict, account: str = "agent", now: datetime | None = None, fetch_attachment=None,
                    backfill: bool = False) -> dict:
    """Understand one full Gmail message, log it, and submit at most the candidates the deciders produce.
    backfill=True (importing old mail): thread state and client files only; no model, no suggestions, no chips."""
    from backend.brain import compartments, proactive
    from backend.brain.watch import inbox
    from backend.brain.watch.deciders import decide
    from backend.brain.watch.email_understand import understand
    cfg = _cfg()
    if not (cfg["enabled"] and cfg["email"]):
        return {"skipped": "disabled"}
    from backend.brain.watch import threads
    if threads.seen_elsewhere(msg, account):          # FR-U3: the mailbox that got it first owns it
        return {"duplicate": True, "elsewhere": True}
    if msg.get("id") and inbox._store()._rows("SELECT 1 FROM watch_events WHERE source=? AND ref=?",
                                              (f"gmail:{account}", msg["id"])):
        return {"duplicate": True}                    # seen before: no second triage call, no second label
    if threads.is_sent(msg):                          # your own reply, from any mail app (FR-R1)
        _on_sent(account, msg, backfill)
        return {"sent": True}
    u = understand(with_ics_attachments(msg, account, fetch_attachment), now)
    comp = compartments.restrictive(compartments.classify(f"{u['subject']} {u['summary']}"),
                                    KIND_COMPARTMENT.get(u["kind"], compartments.classify("")))
    tri = triage_message(msg, u, comp, account, now, rules_only=backfill)
    threads.record_inbound(account, msg, tri, u, comp, quiet=backfill)
    from backend.brain.watch import contacts
    frm = _addrs(msg, "from")
    if frm:
        contacts.touch(account, frm[0][1], u["sender"], "in", msg.get("id", ""), u["subject"],
                       bulk=tri["by"] == "rule" and tri["cls"] in ("ignore", "fyi"), comp=comp)
    if backfill:
        return {"backfill": True, "cls": tri["cls"]}
    auto_label(account, msg, tri["cls"])
    event = inbox.observe(f"gmail:{account}", u["kind"], u["entities"], u["summary"], ref=msg.get("id"), compartment=comp)
    if event.get("duplicate"):
        return {"duplicate": True, "event_id": event["id"]}
    cands = decide(event, u, now)
    skipped = ""
    try:                      # a drafted reply is optional: any failure here must not cost the Planner suggestion
        from backend.brain.watch import reply_draft
        rc, skipped = reply_draft.candidate(event, u, msg, account, comp, now)
        if rc:
            cands.append(rc)
    except Exception as e:
        logger.warning("watch: reply draft failed: %s", e)
    if tri["cls"] == "needs_reply" and not rc_made(cands):
        try:                  # Phase 4: a drafted reply in the user's voice (FR-D2); optional, never blocks the rest
            from backend.brain.watch import drafts
            dc = drafts.candidate(account, msg, u, tri, comp)
            if dc:
                cands.append(dc)
        except Exception as e:
            logger.warning("watch: voice draft failed: %s", e)
    outs = [proactive.submit(c) for c in cands]
    if not outs:
        inbox.decide(event["id"], "ignored", f"{u['kind']}: nothing to do" + (f" (no reply draft: {skipped})" if skipped else ""))
    else:
        first = outs[0]
        shown = first.get("decision") in ("deliver", "autonomous")
        inbox.decide(event["id"], "suggested" if shown else ("ignored" if first.get("decision") == "duplicate" else "held"),
                     first.get("reason") or first.get("decision", ""), first.get("candidate_id"))
    return {"event_id": event["id"], "kind": u["kind"], "submitted": [o.get("decision") for o in outs]}


LABELS = {"needs_reply": "Mayday/Needs reply", "waiting_on_them": "Mayday/Waiting"}


def auto_label(account: str, msg: dict, cls: str) -> None:
    """FR-M1: labels under Mayday/ only, when switched on for the mailbox (default off). Logged with undo."""
    try:
        from backend.core import mailboxes
        box = mailboxes.get(account) or {}
        if not box.get("auto_labels") or mailboxes.scope(account) != "gmail.modify" or cls not in LABELS:
            return
        from backend.brain import proactive
        proactive.execute("gmail_modify_mail", {"account": account, "ids": [msg.get("id", "")],
                                                "add_names": [LABELS[cls]]},
                          mode="autonomous", why=f"Labelled {LABELS[cls]} (auto labels are on for this mailbox)",
                          evidence=[f"mail:{account}:{msg.get('id', '')}"])
    except Exception as e:
        logger.warning("watch: auto label failed: %s", e)


def rc_made(cands: list[dict]) -> bool:
    return any((c.get("action") or {}).get("kind") == "gmail_reply_draft" for c in cands)


def on_email(account: str, message_id: str) -> dict:
    """Called by the Gmail poller for each new message. Fetches the full message, then process_message."""
    try:
        if not (_cfg()["enabled"] and _cfg()["email"]):
            return {"skipped": "disabled"}
        from backend.core.gmail_service import get_message
        out = process_message(get_message(message_id, fmt="full", account=account), account)
        _pending(account, message_id, None)
        return out
    except Exception as e:     # mail understanding must never break mail polling; it is retried later (NFR-R2)
        logger.warning("watch: could not process %s (%s): %s", message_id, account, e)
        _pending(account, message_id, str(e))
        return {"error": str(e)[:120]}


def _pending(account: str, message_id: str, error: str | None) -> None:
    try:
        from backend.brain.watch import threads
        if error is None:
            threads.pending_done(account, message_id)
        else:
            threads.pending_add(account, message_id, error)
    except Exception as e:
        logger.debug("watch: pending queue unavailable: %s", e)


# ── backfill: 30 days of inbox, 90 days of sent (FRD D-decisions, FR-K1, FR-D1) ──────────────────────────────

BACKFILL: dict[str, dict] = {}       # account -> {"status", "done", "total", "error"}; shortcut: lost on restart


def _ids(account: str, query: str, cap: int) -> list[str]:
    from backend.core.gmail_service import list_messages
    ids, token = [], None
    while len(ids) < cap:
        page = list_messages(query=query, max_results=min(500, cap - len(ids)), page_token=token, account=account)
        ids += [m["id"] for m in page.get("messages") or []]
        token = page.get("nextPageToken")
        if not token:
            break
    return ids


def backfill(account: str, inbox_days: int = 30, sent_days: int = 90, cap: int = 3000) -> dict:
    """Import old mail QUIETLY: thread state, client files and style profile only; rules-only triage (no model
    cost), no promises, no chips, no tray items. Sent mail first, so replies already made are known."""
    from backend.core.gmail_service import get_message
    st = BACKFILL[account] = {"status": "running", "done": 0, "total": 0, "error": ""}
    try:
        ids = _ids(account, f"in:sent newer_than:{sent_days}d", cap)
        ids += [i for i in _ids(account, f"-in:sent -in:chats newer_than:{inbox_days}d", cap) if i not in ids]
        st["total"] = len(ids)
        for mid in ids:
            try:
                process_message(get_message(mid, fmt="full", account=account), account, backfill=True)
            except Exception as e:          # one bad message must not stop the import
                logger.debug("backfill %s/%s: %s", account, mid, e)
            st["done"] += 1
        try:
            from backend.brain.watch import contacts
            contacts.link()
        except Exception as e:
            logger.debug("backfill link: %s", e)
        st["status"] = "done"
    except Exception as e:
        st.update(status="error", error=str(e)[:160])
        logger.warning("backfill %s failed: %s", account, e)
    return st
