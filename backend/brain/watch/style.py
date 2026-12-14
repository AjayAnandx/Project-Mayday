"""Style profile per mailbox (business-email FRD FR-D1): how the user writes from THAT mailbox, learned from sent mail.
Stored as small counts (greetings, sign-offs, length), never the mails themselves; <= 2 KB; shown and editable.

    learn(account, msg)  -> update the profile from one sent message (called for every sent mail, incl. backfill)
    get(account)         -> {"greetings", "signoffs", "avg_words", "n", "notes", "summary"}
    set_notes(account, notes) -> the user's own edits ("never use exclamation marks"), kept with the profile
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

_SCHEMA = """
CREATE TABLE IF NOT EXISTS style_profiles (account TEXT PRIMARY KEY, json TEXT NOT NULL, built_at TEXT);
"""
MAX_BYTES, TOP, WINDOW = 2048, 5, 200
_GREET = re.compile(r"^(hi|hello|hey|dear|good (?:morning|afternoon|evening)|greetings)\b[^\n]{0,40}$", re.I)
_SIGN = re.compile(r"^(best|thanks|thank you|regards|kind regards|best regards|cheers|warm regards|sincerely|"
                   r"thanks and regards|rgds)\b[ ,.!]*$", re.I)


def _store():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()._store


def _empty() -> dict:
    return {"greetings": {}, "signoffs": {}, "avg_words": 0.0, "n": 0, "notes": ""}


def _load(account: str) -> dict:
    rows = _store()._rows("SELECT json FROM style_profiles WHERE account=?", (account,))
    return {**_empty(), **json.loads(rows[0]["json"])} if rows else _empty()


def _save(account: str, prof: dict) -> None:
    for k in ("greetings", "signoffs"):        # keep it small: top N only
        prof[k] = dict(sorted(prof[k].items(), key=lambda kv: -kv[1])[:TOP])
    prof["notes"] = prof.get("notes", "")[:600]
    data = json.dumps(prof, ensure_ascii=False)
    assert len(data.encode()) <= MAX_BYTES, "style profile over 2 KB"
    s = _store()
    with s._lock:
        s._conn.execute("INSERT INTO style_profiles (account, json, built_at) VALUES (?,?,?) ON CONFLICT(account) "
                        "DO UPDATE SET json=excluded.json, built_at=excluded.built_at",
                        (account, data, datetime.now(timezone.utc).isoformat()))


def _shape(line: str) -> str:
    """"Hi Priya," -> "Hi <name>,": the person's name is not part of the style."""
    words = line.strip().split()
    if len(words) >= 2 and words[0].lower() in ("hi", "hello", "hey", "dear"):
        return f"{words[0]} <name>" + ("," if line.strip().endswith(",") else "")
    return line.strip()[:40]


def learn(account: str, msg: dict) -> dict:
    from backend.core.mail_clean import _SIG, body_text
    text = body_text(msg)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines:
        return _load(account)
    prof = _load(account)
    if _GREET.match(lines[0]):
        g = _shape(lines[0])
        prof["greetings"][g] = prof["greetings"].get(g, 0) + 1
    for l in lines[-3:]:
        if _SIGN.match(l):
            prof["signoffs"][l[:30]] = prof["signoffs"].get(l[:30], 0) + 1
            break
    words = len(re.findall(r"\w+", text))
    n = min(prof["n"], WINDOW - 1)                  # a moving average over roughly the last 200 mails
    prof["avg_words"] = round((prof["avg_words"] * n + words) / (n + 1), 1)
    prof["n"] = prof["n"] + 1
    _ = _SIG
    _save(account, prof)
    return prof


def summary(prof: dict) -> str:
    top = lambda d: max(d, key=d.get) if d else ""          # noqa: E731
    parts = []
    if prof["greetings"]:
        parts.append(f"usually opens with \"{top(prof['greetings'])}\"")
    if prof["signoffs"]:
        parts.append(f"signs off \"{top(prof['signoffs'])}\"")
    if prof["avg_words"]:
        parts.append(f"replies are about {int(prof['avg_words'])} words")
    s = "; ".join(parts) or "no sent mail learned yet"
    return s + (f". User notes: {prof['notes']}" if prof.get("notes") else "")


def get(account: str) -> dict:
    prof = _load(account)
    return {**prof, "summary": summary(prof)}


def set_notes(account: str, notes: str) -> dict:
    prof = _load(account)
    prof["notes"] = (notes or "").strip()
    _save(account, prof)
    return get(account)
