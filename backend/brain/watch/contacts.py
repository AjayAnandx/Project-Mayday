"""Client files (business-email FRD FR-K1, K2, K4): one record per correspondent across mailboxes, from local data only.

    touch(account, addr, name, direction, msg_id, bulk) -> count an exchange; a record becomes a client file on the
                                                          first TWO-WAY exchange; bulk/no-reply senders never get one
    brief(addr)  -> 3 lines, no model call, < 300 ms: who / what is open both ways / the last exchange (+ evidence)
    clients()    -> the client files, newest contact first

    link()       -> connect contacts to known people: an exact email match links at once; a unique full-name match
                    only proposes the link in the tray (action link_contact). Link, never merge: undo = unlink().
    for_person() -> the linked contacts of one person (by Planner id, KG node id or name)

Only the address hash is stored, so the raw address is never written onto a person by a link.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

_SCHEMA = """
CREATE TABLE IF NOT EXISTS mail_contacts (
    hash TEXT PRIMARY KEY, name TEXT, domain TEXT, company TEXT, mailboxes TEXT DEFAULT '[]', n_in INTEGER DEFAULT 0,
    n_out INTEGER DEFAULT 0, first_seen TEXT, last_contact TEXT, last_msg TEXT, last_title TEXT, is_client INTEGER DEFAULT 0,
    person_id TEXT, person_name TEXT, link_by TEXT, link_at TEXT);
"""
FREE_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
             "me.com", "proton.me", "protonmail.com", "aol.com", "rediffmail.com", "zoho.com"}
_ROBOT = re.compile(r"^(no-?reply|do-?not-?reply|notifications?|mailer-daemon|bounce|alerts?|news(letter)?|info|support)@",
                    re.I)


def _store():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()._store


def _exec(sql: str, args: tuple = ()) -> None:
    s = _store()
    with s._lock:
        s._conn.execute(sql, args)


def company_of(domain: str) -> str:
    if not domain or domain in FREE_MAIL:
        return ""
    parts = domain.split(".")
    core = parts[-3] if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac", "gov") else parts[-2] \
        if len(parts) >= 2 else domain
    return core.capitalize()


def touch(account: str, addr: str, name: str, direction: str, msg_id: str, title: str = "", bulk: bool = False,
          comp: str = "") -> None:
    """comp health/finance: the exchange is counted but its subject is never kept (it would reach briefs and drafts)."""
    from backend.brain.watch.threads import PRIVATE, hash_addr
    if comp in PRIVATE:
        title = ""
    addr = (addr or "").strip().lower()
    if not addr or "@" not in addr or bulk or _ROBOT.match(addr):
        return
    h, domain, now = hash_addr(addr), addr.rpartition("@")[2], datetime.now(timezone.utc).isoformat()
    rows = _store()._rows("SELECT * FROM mail_contacts WHERE hash=?", (h,))
    if rows:
        r = rows[0]
        boxes = sorted(set(json.loads(r["mailboxes"] or "[]")) | {account})
        n_in, n_out = r["n_in"] + (direction == "in"), r["n_out"] + (direction == "out")
        _exec("UPDATE mail_contacts SET name=COALESCE(NULLIF(?, ''), name), mailboxes=?, n_in=?, n_out=?, "
              "last_contact=?, last_msg=?, last_title=?, is_client=? WHERE hash=?",
              (name if direction == "in" else "", json.dumps(boxes), n_in, n_out, now, f"{account}:{msg_id}",
               title[:120], int(n_in > 0 and n_out > 0), h))
        if not r.get("is_client") and n_in > 0 and n_out > 0 and not r.get("person_id") and comp not in PRIVATE:
            try:
                link(only=h)                                 # just became a client: connect it to a known person
            except Exception:
                pass
    else:
        _store()._insert("mail_contacts", {
            "hash": h, "name": (name if direction == "in" else addr.split("@")[0])[:60], "domain": domain,
            "company": company_of(domain), "mailboxes": json.dumps([account]), "n_in": int(direction == "in"),
            "n_out": int(direction == "out"), "first_seen": now, "last_contact": now, "last_msg": f"{account}:{msg_id}",
            "last_title": title[:120], "is_client": 0})


def clients(limit: int = 100) -> list[dict]:
    rows = _store()._rows("SELECT * FROM mail_contacts WHERE is_client=1 ORDER BY last_contact DESC LIMIT ?", (limit,))
    for r in rows:
        r["mailboxes"] = json.loads(r["mailboxes"] or "[]")
    return rows


def brief(addr: str = "", h: str = "") -> dict | None:
    """FR-K2: three lines from local tables only. Every fact names its evidence message (FR-K4)."""
    from backend.brain.watch.threads import hash_addr
    h = h or hash_addr(addr)
    rows = _store()._rows("SELECT * FROM mail_contacts WHERE hash=?", (h,))
    if not rows:
        return None
    c = rows[0]
    threads = _store()._rows("SELECT owed, COUNT(*) AS n FROM mail_threads WHERE counterpart=? AND owed != '' "
                             "GROUP BY owed", (h,))
    owed = {t["owed"]: t["n"] for t in threads}
    promises = _store()._rows("SELECT COUNT(*) AS n FROM mail_promises p JOIN mail_threads t "
                              "ON p.account=t.account AND p.thread_id=t.thread_id WHERE t.counterpart=? "
                              "AND p.status='open'", (h,))[0]["n"]
    boxes = ", ".join(json.loads(c["mailboxes"] or "[]"))
    who = c["name"] + (f" ({c['company']})" if c["company"] else "")
    lines = [f"{who}: {c['n_in']} mails in, {c['n_out']} out, via {boxes}.",
             f"Open: you owe {owed.get('you', 0)}, they owe {owed.get('them', 0)}, your promises {promises}.",
             f"Last: \"{c['last_title'] or '(no subject)'}\" on {(c['last_contact'] or '')[:10]}."]
    return {"hash": h, "lines": lines, "evidence": c["last_msg"], "is_client": bool(c["is_client"])}


# ── links to known people (Planner people + brain person nodes) ──────────────
def _people() -> list[dict]:
    """[{id, name, email}] — Planner people ("pl:<id>") then brain person nodes ("kg:<id>") not already listed."""
    out: list[dict] = []
    try:
        from backend.core.planner_store import get_planner
        out += [{"id": f"pl:{p['id']}", "name": p.get("name") or "", "email": p.get("email") or ""}
                for p in get_planner().list_people()]
    except Exception:
        pass
    try:
        from backend.memory.knowledge_graph import get_graph
        names = {p["name"].lower() for p in out}
        for n in get_graph().get_nodes_by_type("person"):
            props = n.get("properties") or {}
            name = props.get("name") or n["label"].split(":", 1)[-1]
            if name and name.lower() not in names:
                out.append({"id": f"kg:{n['id']}", "name": name, "email": props.get("email") or ""})
    except Exception:
        pass
    return out


def _private(h: str) -> bool:
    """A private correspondent (doctor, bank): every known thread is health/finance. A client who also sends an
    invoice is not; their private threads are skipped one by one where facts are read."""
    r = _store()._rows("SELECT COUNT(*) AS n, SUM(COALESCE(comp,'') IN ('health','finance')) AS p "
                       "FROM mail_threads WHERE counterpart=?", (h,))[0]
    return bool(r["n"]) and r["p"] == r["n"]


def set_link(h: str, person_id: str, person_name: str, by: str) -> bool:
    if not _store()._rows("SELECT 1 FROM mail_contacts WHERE hash=?", (h,)):
        return False
    _exec("UPDATE mail_contacts SET person_id=?, person_name=?, link_by=?, link_at=? WHERE hash=?",
          (person_id, person_name, by, datetime.now(timezone.utc).isoformat(), h))
    return True


def unlink(h: str) -> bool:
    if not _store()._rows("SELECT 1 FROM mail_contacts WHERE hash=? AND person_id IS NOT NULL", (h,)):
        return False
    _exec("UPDATE mail_contacts SET person_id=NULL, person_name=NULL, link_by='unlinked', link_at=? WHERE hash=?",
          (datetime.now(timezone.utc).isoformat(), h))
    return True


def link(only: str = "") -> dict:
    """Link every unlinked contact (or just hash `only`). An unlink by the user is final (link_by='unlinked')."""
    from backend.brain.watch.threads import hash_addr
    people = _people()
    by_email = {hash_addr(p["email"]): p for p in people if "@" in p["email"]}
    by_name: dict[str, list[dict]] = {}
    for p in people:
        if len(p["name"].split()) >= 2:                      # first-name-only matches are too risky
            by_name.setdefault(p["name"].strip().lower(), []).append(p)
    sql = "SELECT * FROM mail_contacts WHERE person_id IS NULL AND COALESCE(link_by,'') != 'unlinked'"
    rows = _store()._rows(sql + (" AND hash=?" if only else ""), (only,) if only else ())
    out = {"linked": 0, "proposed": 0}
    for c in rows:
        if _private(c["hash"]):                              # health/finance correspondents are never linked
            continue
        p = by_email.get(c["hash"])
        if p:
            out["linked"] += set_link(c["hash"], p["id"], p["name"], "email")
            continue
        hits = by_name.get((c["name"] or "").strip().lower(), [])
        if len(hits) == 1 and c["is_client"]:
            out["proposed"] += _propose(c, hits[0])
    return out


def _propose(c: dict, p: dict) -> int:
    from backend.brain import proactive
    proactive.submit({
        "type": "mail_link", "source": "mail.contacts", "surface": "tray", "mode": "nudge", "urgency": "low",
        "text": f"Is the {c['name']} who mails you from {c['domain']} the {p['name']} you know?",
        "why": f"Same full name; {c['n_in']} mails in, {c['n_out']} out.",
        "evidence": [f"mail:{c['last_msg']}"], "dedupe": f"link:{c['hash']}", "value": 0.4, "confidence": 0.7,
        "expires_in_min": 7 * 24 * 60,
        "action": {"kind": "link_contact", "payload": {"hash": c["hash"], "person_id": p["id"],
                                                       "person_name": p["name"]}}})
    return 1


def for_person(person: str) -> list[dict]:
    """person = 'pl:<id>' / 'kg:<id>' / a bare Planner id / a name. Health/finance correspondents are left out: their
    brief lines would reach the chat context and prep packs."""
    ids = [person] if person.startswith(("pl:", "kg:")) else [f"pl:{person}"]
    rows = _store()._rows("SELECT * FROM mail_contacts WHERE person_id IN ({}) OR LOWER(person_name)=? "
                          "ORDER BY last_contact DESC".format(",".join("?" * len(ids))),
                          (*ids, person.strip().lower()))
    rows = [r for r in rows if not _private(r["hash"])]
    for r in rows:
        r["mailboxes"] = json.loads(r["mailboxes"] or "[]")
    return rows
