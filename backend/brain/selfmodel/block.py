"""The self block: a short, cited description of Mayday injected into context on self-questions."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from backend.brain.selfmodel import SUBJECT, _cfg, _store, now_utc
from backend.brain.selfmodel import events as ev

SELF_RE = (r"\b(about yourself|who are you|what are you|what can you( do)?|what did you( do)?|have you changed|"
           r"what changed in you|your (abilities|capabilities|tools|performance|history|version|model)|"
           r"how are you doing|whoami)\b")
_SELF = re.compile(SELF_RE, re.I)
MAX = 1500


def is_self_query(text: str) -> bool:
    return bool(_SELF.search(text or ""))


def _manifest() -> dict:
    from backend.brain.selfmodel.capabilities import latest
    row = latest()
    return json.loads(row["manifest"]) if row else {}


def identity_line() -> str:
    m = _manifest()
    model = (m.get("models") or {}).get("chat") or "an unknown model"
    last = ev.list_events(kind="code_change", limit=1)
    when = last[0]["ts"][:10] if last else "unknown"
    return f"I am Mayday, running {model}, with {len(m.get('tools', []))} tools (last change {when})."[:160]


def render() -> tuple[str, list[str]]:
    st = _store()
    sections, evidence = [identity_line()], []
    if st is None or not _cfg()["enabled"]:
        return sections[0], evidence
    week = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()

    new = ev.list_events(since=week, kinds=("capability_added", "model_change"), limit=5)
    if new:
        sections.append("New this week: " + "; ".join(e["summary"] for e in new))
        evidence += [e["source"] for e in new]
    code = ev.list_events(since=week, kind="code_change", limit=3)
    if code:
        sections.append("Code changes this week: " + "; ".join(e["summary"].split(" — ")[0] for e in code))
        evidence += [e["source"] for e in code]
    good, weak = st.find_facts(SUBJECT, "good_at"), st.find_facts(SUBJECT, "weak_at")
    if good:
        sections.append("Strong: " + "; ".join(f"{f['object']} ({f['quote']})" for f in good[:6]))
        evidence += [f["id"] for f in good[:6]]
    if weak:
        sections.append("Weak: " + "; ".join(f"{f['object']} ({f['quote']})" for f in weak[:6]))
        evidence += [f["id"] for f in weak[:6]]
    eps = st.list_episodes(kind="self", limit=1)
    if eps and eps[0].get("summary"):
        sections.append("Yesterday: " + eps[0]["summary"][:300])
        evidence.append(eps[0]["id"])
    if weak:
        from backend.brain.selfmodel.metrics import reliability
        lines = []
        for f in weak[:4]:
            r = reliability(f["object"])
            if r["rate"] is not None:
                lines.append(f"Caution: {f['object']} is {r['rate']:.0%} reliable — confirm before using it.")
        if lines:
            sections.append("\n".join(lines))

    text = ""
    for s in sections:  # cut at a section boundary, never mid-line
        if len(text) + len(s) + 1 > MAX:
            break
        text = f"{text}\n{s}" if text else s
    return text, evidence


def save_version(text: str, evidence: list[str]) -> None:
    st = _store()
    if st is None or not text:
        return
    last = st._rows("SELECT text FROM self_block_versions ORDER BY id DESC LIMIT 1")
    if last and last[0]["text"] == text:
        return
    with st._lock:
        st._conn.execute("INSERT INTO self_block_versions(ts, text, evidence) VALUES (?,?,?)",
                         (now_utc(), text, json.dumps(evidence)))


def for_context(message: str) -> str:
    """Full block on a self-question (versioned), otherwise just the identity line."""
    if not _cfg()["enabled"]:
        return ""
    from backend.brain.selfmodel.tuning import active_text
    rules = active_text()  # Level 5: user-approved rules Mayday set for itself
    if is_self_query(message):
        text, evidence = render()
        save_version(text, evidence)
        return "\n".join(x for x in (text, rules) if x)
    return "\n".join(x for x in (identity_line(), rules) if x)
