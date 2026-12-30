"""Brain V3 P12: prep packs — prepare the work before an event, exam or deadline (silent preparation).

    targets(now)           upcoming timed events within lead_hours that involve people / projects /
                           prep words, plus important tasks due within 24 h
    gather(target)         deterministic: people + what Mayday knows about them, open promises both
                           ways, waiting-on items, recent decisions/episodes, related research answers,
                           project state, related emails (read-only, optional), traffic note
    build(target, llm)     ONE worker call -> briefing / what changed / to raise / action items;
                           every line must cite [n] sources that exist (others are dropped)
    run(now, llm)          builds at most max_per_day packs, each target once; submits a silent_prep
                           candidate (logged + audited) and, near the event, a "your prep is ready" nudge
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

from backend.brain.friction import PREP_WORDS, _has_time, _keywords, _t
from backend.core.config import load_config
from backend.memory.sensitivity import redact

logger = logging.getLogger(__name__)

_SCHEMA = """CREATE TABLE IF NOT EXISTS prep_packs (
    id TEXT PRIMARY KEY, target_key TEXT UNIQUE NOT NULL, target_id TEXT, title TEXT NOT NULL,
    starts_at TEXT, content TEXT NOT NULL, sources TEXT NOT NULL, created_at TEXT NOT NULL,
    opened_at TEXT, announced_at TEXT)"""


def _cfg() -> dict:
    c = (load_config().get("brain", {}) or {}).get("prep", {}) or {}
    return {"enabled": bool(c.get("enabled", True)), "lead_hours": int(c.get("lead_hours", 18)),
            "show_before_min": int(c.get("show_before_min", 30)), "max_per_day": int(c.get("max_per_day", 3)),
            "use_gmail": bool(c.get("use_gmail", True))}


def _store():
    from backend.memory.knowledge_graph import get_graph
    store = get_graph()._store
    if store is not None:
        with store._lock:
            store._conn.execute(_SCHEMA)
    return store


# ------------------------------------------------------------------ targets
def _people_in(text: str) -> list[dict]:
    out = []
    try:
        from backend.core.planner_store import get_planner
        for p in get_planner().list_people():
            first = (p.get("name") or "").split()[0] if p.get("name") else ""
            if first and len(first) >= 3 and re.search(r"\b" + re.escape(first) + r"\b", text, re.I):
                out.append({"name": p["name"], "email": p.get("email"), "planner_id": p["id"]})
    except Exception:
        pass
    try:
        from backend.memory.knowledge_graph import get_graph
        kg = get_graph()
        for n in kg.get_nodes_by_type("person"):
            name = (n.get("properties") or {}).get("name") or n["label"].split(":", 1)[-1]
            first = name.split()[0] if name else ""
            if len(first) >= 3 and re.search(r"\b" + re.escape(first) + r"\b", text, re.I) \
                    and not any(o["name"].lower() == name.lower() for o in out):
                out.append({"name": name, "node_id": n["id"]})
    except Exception:
        pass
    return out


_EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}")


def _mail_people(text: str, people: list[dict]) -> list[dict]:
    """Emails written in the event (e.g. pasted attendees) -> known mail contacts, added once each."""
    try:
        from backend.brain.watch import contacts
        from backend.brain.watch.threads import hash_addr
        for addr in dict.fromkeys(a.lower() for a in _EMAIL.findall(text)):
            row = contacts._store()._rows("SELECT hash, name, person_name FROM mail_contacts WHERE hash=?",
                                          (hash_addr(addr),))
            if row:
                name = row[0]["person_name"] or row[0]["name"]
                if not any(p["name"].lower() == (name or "").lower() for p in people):
                    people.append({"name": name, "mail_hash": row[0]["hash"]})
    except Exception:
        pass
    return people


def targets(now: datetime) -> list[dict]:
    from backend.core.planner_store import get_planner
    p = get_planner()
    hi = now + timedelta(hours=_cfg()["lead_hours"])
    out = []
    for i in p.all_items():
        if i.get("status") != "open":
            continue
        text = f"{i.get('title', '')} {i.get('notes', '')}"
        if i["kind"] == "event":
            for inst in p.expand(i, now, hi):
                if not _has_time(inst.get("start_at")):
                    continue
                people = _mail_people(text, _people_in(text))
                if people or PREP_WORDS.search(text):
                    out.append({"key": f"{i['id']}:{inst['start_at']}", "id": i["id"], "kind": "event",
                                "title": i.get("title", ""), "notes": i.get("notes", ""),
                                "starts_at": inst["start_at"], "people": people})
        elif i["kind"] == "task" and int(i.get("priority") or 4) <= 2:
            due = _t(i.get("due_at"))
            if due and now <= due <= now + timedelta(hours=24):
                out.append({"key": f"{i['id']}:{i.get('due_at')}", "id": i["id"], "kind": "deadline",
                            "title": i.get("title", ""), "notes": i.get("notes", ""),
                            "starts_at": i.get("due_at"), "people": _people_in(text)})
    return out


# ------------------------------------------------------------------ gather (deterministic)
def gather(target: dict) -> list[dict]:
    """Numbered sources: [{"n", "kind", "ref", "text"}] — only facts that exist."""
    from backend.memory.knowledge_graph import get_graph
    kg = get_graph()
    store = kg._store
    src: list[dict] = []

    def add(kind: str, ref: str, text: str) -> None:
        text = redact(" ".join(str(text).split()))[:300]
        if text and not any(s["text"] == text for s in src):
            src.append({"n": len(src) + 1, "kind": kind, "ref": ref, "text": text})

    add("planner", f"p:{target['id']}", f"{target['kind']}: {target['title']} at {target['starts_at']}"
        + (f" — notes: {target['notes']}" if target.get("notes") else ""))
    words = _keywords(target["title"] + " " + (target.get("notes") or ""))
    names = [p["name"] for p in target.get("people", [])]
    # people: what Mayday knows + promises both ways
    for person in target.get("people", []):
        nid = person.get("node_id")
        if not nid:
            n = kg.get_node_by_label(f"person:{person['name']}") or kg.get_node_by_label(person["name"])
            nid = n["id"] if n else None
        if nid:
            from backend.brain.context import _facts_for
            for f in _facts_for(kg, nid, limit=5):
                add("memory", nid, f.strip("- ").strip())
        try:
            from backend.core.planner_store import get_planner
            pl = get_planner()
            if person.get("planner_id"):
                led = pl.person_ledger(person["planner_id"])
                for it in led.get("they_owe", [])[:3]:
                    add("planner", f"p:{it['id']}", f"{person['name']} owes you: {it['title']}")
                for it in led.get("i_owe", [])[:3]:
                    add("planner", f"p:{it['id']}", f"You owe {person['name']}: {it['title']}")
        except Exception:
            pass
    if store is not None:
        for c in store.list_commitments("open", limit=30):
            if any(nm.split()[0].lower() in c["text"].lower() for nm in names) or (words & _keywords(c["text"])):
                add("commitment", c["id"], f"You promised: {c['text']}" + (f" (by {c['due']})" if c.get("due") else ""))
        for e in store.list_episodes("decision", limit=100) + store.list_episodes("day", limit=14):
            text = e["summary"] + " " + (e.get("data") or "")
            if (words and len(words & _keywords(text)) >= 2) or any(nm.split()[0].lower() in text.lower()
                                                                     for nm in names):
                label = "Past decision" if e["kind"] == "decision" else f"On {e['day']}"
                add("episode", e["id"], f"{label}: {e['summary']}")
    # project state
    try:
        from backend.core.project_store import get_project_store
        ps = get_project_store()
        for proj in ps.list_projects()[:50]:
            pname = str(proj.get("name", ""))
            if pname and pname.lower() in (target["title"] + " " + (target.get("notes") or "")).lower():
                tasks = [t for t in (proj.get("tasks") or []) if t.get("status") in ("pending", "in_progress", "blocked")]
                add("project", f"project:{pname}", f"Project {pname}: {len(tasks)} open tasks"
                    + (f"; blocked: {', '.join(t.get('title', '') for t in tasks if t.get('status') == 'blocked')[:120]}"
                       if any(t.get('status') == 'blocked' for t in tasks) else ""))
    except Exception:
        pass
    # research answers on the topic
    try:
        from backend.core.research_index import get_research_index
        for hit in get_research_index().search(" ".join(sorted(words))[:80], limit=3):
            add("research", f"research:{hit.get('topic')}", f"Research ({hit.get('topic')}): {hit.get('snippet', '')}")
    except Exception:
        pass
    # mail: client file, open threads both ways, promises (local tables only; no Gmail call)
    if _cfg()["use_gmail"]:
        try:
            _mail_facts(target, add)
        except Exception as e:
            logger.debug("prep mail: %s", e)
    return src


_PRIV = "COALESCE({0}comp,'') NOT IN ('health','finance')"


def _mail_facts(target: dict, add) -> None:
    """Linked mail contacts of the target's people -> brief lines, owed threads, open promises. Health/finance
    threads and promises are skipped: their text would reach the cloud model."""
    from backend.brain.watch import contacts
    store = contacts._store()
    hashes: list[str] = []
    for p in target.get("people", []):
        if p.get("mail_hash"):
            hashes.append(p["mail_hash"])
            continue
        for key in (p.get("planner_id") and f"pl:{p['planner_id']}", p.get("node_id") and f"kg:{p['node_id']}",
                    p.get("name")):
            rows = contacts.for_person(key) if key else []
            if rows:
                hashes += [r["hash"] for r in rows[:2]]
                break
    for h in dict.fromkeys(x for x in hashes if not contacts._private(x)):
        b = contacts.brief(h=h)
        for ln in (b or {}).get("lines", []):
            add("email", f"mail:{b['evidence']}", ln)
        for t in store._rows("SELECT * FROM mail_threads WHERE counterpart=? AND owed IN ('you','them') AND "
                             + _PRIV.format("") + " ORDER BY last_ts DESC LIMIT 4", (h,)):
            what = "You owe a reply to" if t["owed"] == "you" else "Waiting on their reply to"
            add("email", f"mail:{t['account']}:{t['last_msg'] or t['thread_id']}",
                f"{what} \"{t['title']}\" (since {(t['last_ts'] or '')[:10]})")
        for pr in store._rows("SELECT p.* FROM mail_promises p JOIN mail_threads t ON p.account=t.account AND "
                              "p.thread_id=t.thread_id WHERE t.counterpart=? AND p.status='open' AND "
                              + _PRIV.format("p.") + " ORDER BY p.due_at LIMIT 3", (h,)):
            add("email", f"mail:{pr['account']}:{pr['msg_id']}",
                f"You promised by mail: {pr['what']} (due {pr['due_at']})")
    if hashes:
        return
    for p in target.get("people", [])[:3]:          # no linked contact: subjects already stored, by first name
        first = (p.get("name") or "").split()[0] if p.get("name") else ""
        if len(first) < 3:
            continue
        for t in store._rows("SELECT * FROM mail_threads WHERE who LIKE ? AND " + _PRIV.format("")
                             + " ORDER BY last_ts DESC LIMIT 2", (f"%{first}%",)):
            add("email", f"mail:{t['account']}:{t['last_msg'] or t['thread_id']}",
                f"Mail with {t['who']}: \"{t['title']}\" ({(t['last_ts'] or '')[:10]})")


# ------------------------------------------------------------------ build (one model call)
_PROMPT = """Prepare a short prep pack for the user's upcoming {kind}: "{title}" at {starts}.
Use ONLY the numbered sources. Every line must end with the source numbers it relies on, like [2] or [1][4].

Return JSON only:
{{"briefing": ["<up to 5 lines: what this is about and the key context>"],
  "changed": ["<what changed recently, if anything>"],
  "raise": ["<open items or promises to bring up>"],
  "action_items": ["<concrete next steps for the user, short imperative>"]}}
Empty lists are fine. No line without a [n] citation.

Sources:
{sources}
JSON:"""
_CITE = re.compile(r"\[(\d+)\]")


def _keep_cited(lines, valid: set[int]) -> list[str]:
    out = []
    for ln in lines or []:
        ln = str(ln).strip()
        cites = {int(x) for x in _CITE.findall(ln)}
        if cites and cites <= valid:
            out.append(redact(ln)[:300])
    return out


def build(target: dict, llm, sources: list[dict]) -> dict | None:
    if len(sources) < 2:
        return None
    prompt = _PROMPT.format(kind=target["kind"], title=target["title"], starts=target["starts_at"],
                            sources="\n".join(f"[{s['n']}] {s['text']}" for s in sources))
    resp = llm.chat(messages=[{"role": "user", "content": prompt}], stream=False, tools=[], temperature=0)
    content, _ = llm.extract_response(resp)
    m = re.search(r"\{.*\}", content or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    valid = {s["n"] for s in sources}
    pack = {k: _keep_cited(data.get(k), valid) for k in ("briefing", "changed", "raise", "action_items")}
    if not pack["briefing"]:
        return None
    return pack


# ------------------------------------------------------------------ run
def _built_today(store) -> int:
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    return store._rows("SELECT COUNT(*) n FROM prep_packs WHERE created_at >= ?", (since,))[0]["n"]


def run(now: datetime | None = None, llm=None) -> list[dict]:
    """Build due prep packs (silently), and announce ready packs shortly before their event."""
    from backend.brain.proactive import submit
    cfg = _cfg()
    store = _store()
    if not cfg["enabled"] or store is None:
        return []
    now = now or datetime.now()
    results = []
    for t in targets(now):
        if store._rows("SELECT 1 FROM prep_packs WHERE target_key=?", (t["key"],)):
            continue
        if _built_today(store) >= cfg["max_per_day"]:
            break
        sources = gather(t)
        if llm is None:
            from backend.brain.budget import worker
            llm = worker("prep")
        try:
            pack = build(t, llm, sources)
        except Exception as e:
            logger.warning("prep pack failed for %s: %s", t["title"], e)
            continue
        if not pack:
            continue
        pid = "pp_" + uuid.uuid4().hex[:10]
        store._insert("prep_packs", {"id": pid, "target_key": t["key"], "target_id": t["id"], "title": t["title"],
                                     "starts_at": t["starts_at"], "content": json.dumps(pack, ensure_ascii=False),
                                     "sources": json.dumps(sources, ensure_ascii=False),
                                     "created_at": datetime.now(timezone.utc).isoformat(), "opened_at": None,
                                     "announced_at": None})
        res = submit({"type": "prep_pack", "source": "prep.run", "dedupe": t["key"],
                      "text": f"Prepared a prep pack for \"{t['title']}\"",
                      "why": f"\"{t['title']}\" starts at {t['starts_at'][11:16] or t['starts_at']} and I found "
                             f"{len(sources)} related notes.",
                      "evidence": [f"p:{t['id']}"], "value": 0.7, "urgency": "low", "confidence": 0.9,
                      "mode": "silent_prep", "action": {"kind": "prepare_note", "payload": {"title": t["title"],
                                                                                            "pack_id": pid}}})
        results.append({"pack_id": pid, **res})
    results += announce(now)
    return results


def _app_url() -> str:
    from backend.core.config import load_config
    return f"http://127.0.0.1:{((load_config().get('server') or {}).get('port')) or 8771}/"


def announce(now: datetime) -> list[dict]:
    """Shortly before the event (or for deadlines, in the morning), nudge that the pack is ready."""
    from backend.brain.proactive import submit
    store = _store()
    out = []
    for r in store._rows("SELECT * FROM prep_packs WHERE announced_at IS NULL AND opened_at IS NULL"):
        start = _t(r["starts_at"])
        if not start:
            continue
        minutes = (start - now).total_seconds() / 60
        if not -15 <= minutes <= max(_cfg()["show_before_min"], 120):
            continue
        res = submit({"type": "prep_ready", "source": "prep.announce", "dedupe": r["id"],
                      "text": f"Your prep for \"{r['title']}\" is ready (Brain → Thoughts).",
                      "why": f"\"{r['title']}\" starts at {r['starts_at'][11:16]} and the pack has "
                             f"{len(json.loads(r['content'])['briefing'])} key points.",
                      "evidence": [f"p:{r['target_id']}"], "value": 0.75,
                      "urgency": "urgent" if minutes <= _cfg()["show_before_min"] else "timely",
                      "confidence": 0.9, "mode": "nudge", "expires_in_min": max(30, int(minutes) + 30),
                      "surface": "chip",   # a quiet chip; an urgent one (starting very soon) is still a toast
                      "action": {"kind": "open_prep", "payload": {"target": _app_url()}}})
        if minutes > 0:       # offer quiet time before it starts: toasts wait until it is over (Undo ends it)
            submit({"type": "focus_offer", "source": "prep.announce", "dedupe": "focus:" + str(r["target_id"]),
                    "text": f"Mute Mayday toasts for an hour while \"{r['title']}\" is on?",
                    "why": f"\"{r['title']}\" starts at {r['starts_at'][11:16]}; urgent things would still come through.",
                    "evidence": [f"p:{r['target_id']}"], "value": 0.5, "urgency": "low", "confidence": 0.8,
                    "mode": "nudge", "surface": "chip", "expires_in_min": max(15, int(minutes)),
                    "action": {"kind": "focus_mode_on", "payload": {"minutes": 60}}})
        with store._lock:
            store._conn.execute("UPDATE prep_packs SET announced_at=? WHERE id=?",
                                (datetime.now(timezone.utc).isoformat(), r["id"]))
        out.append({"announced": r["id"], **res})
    return out


def list_packs(limit: int = 20) -> list[dict]:
    store = _store()
    rows = store._rows("SELECT * FROM prep_packs ORDER BY starts_at DESC LIMIT ?", (limit,))
    for r in rows:
        r["content"] = json.loads(r["content"])
        r["sources"] = json.loads(r["sources"])
    return rows


def open_pack(pid: str) -> dict | None:
    store = _store()
    rows = store._rows("SELECT * FROM prep_packs WHERE id=?", (pid,))
    if not rows:
        return None
    if not rows[0]["opened_at"]:
        with store._lock:
            store._conn.execute("UPDATE prep_packs SET opened_at=? WHERE id=?",
                                (datetime.now(timezone.utc).isoformat(), pid))
    r = rows[0]
    r["content"] = json.loads(r["content"])
    r["sources"] = json.loads(r["sources"])
    return r
