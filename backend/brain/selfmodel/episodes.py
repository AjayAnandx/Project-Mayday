"""Mayday's own diary: a nightly self-episode and a weekly self-reflection, every line cited.

An item survives only if all its evidence ids are real and validate_why accepts it; a day with no
surviving item writes nothing. The model is told never to claim feelings or consciousness.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta

from backend.brain.selfmodel import NO_FEELINGS, SUBJECT, _cfg, _store
from backend.brain.selfmodel import events as ev
from backend.brain.selfmodel import metrics

logger = logging.getLogger(__name__)
MAX_INPUT = 4000


def day_digest(day: str) -> tuple[str, set[str]]:
    """The day's events (local date), most important first: ("[e12] I called …", {"e12", …})."""
    d = date.fromisoformat(day)
    rows = ev.list_events(since=(d - timedelta(days=1)).isoformat(), until=(d + timedelta(days=2)).isoformat(),
                          limit=2000)
    rows = [r for r in rows if datetime.fromisoformat(r["ts"]).astimezone().date() == d]
    rows.sort(key=lambda r: (-r["importance"], r["ts"]))
    lines, ids, size = [], set(), 0
    for r in rows:
        line = f"[e{r['id']}] {r['summary']}"
        if size + len(line) + 1 > MAX_INPUT:
            break
        lines.append(line)
        ids.add(f"e{r['id']}")
        size += len(line) + 1
    return "\n".join(lines), ids


def _keep(items, valid: set[str]) -> list[dict]:
    from backend.brain.ledger import validate_why
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        text = " ".join(str(it.get("text") or "").split())
        cites = [str(c) for c in (it.get("evidence") or [])]
        if text and cites and all(c in valid for c in cites) and validate_why(text, cites)[0]:
            out.append({"text": text, "evidence": cites})
    return out


_EPISODE_PROMPT = """You are Mayday, a personal assistant, writing a short factual log of YOUR OWN day: what
you did for the user, what went wrong and what you learned. {rule}
Use only the events below; cite their ids. Each item text is ONE specific sentence (name a tool, time or number).

Return JSON only:
{{"summary": "<2-3 sentences>",
  "highlights": [{{"text": "...", "evidence": ["e12"]}}],
  "struggles": [{{"text": "...", "evidence": ["e13"]}}],
  "learned": [{{"text": "...", "evidence": ["e14"]}}]}}

Date: {day}
Events:
{events}
JSON:"""


def write_self_episode(day: str, llm) -> dict | None:
    st = _store()
    if st is None or not _cfg()["enabled"]:
        return None
    if st._rows("SELECT 1 FROM episodes WHERE kind='self' AND day=?", (day,)):
        return None
    text, valid = day_digest(day)
    if not text:
        return None
    from backend.brain.reflection import _ask
    data = _ask(llm, _EPISODE_PROMPT.format(rule=NO_FEELINGS, day=day, events=text)) or {}
    kept = {k: _keep(data.get(k), valid) for k in ("highlights", "struggles", "learned")}
    if not any(kept.values()):
        return None
    # the summary is built from cited items only: the model's free "summary" has no evidence
    summary = " ".join(i["text"] for k in ("highlights", "struggles", "learned") for i in kept[k][:2])[:600]
    return st.add_episode(kind="self", day=day, summary=summary, data=kept)


_REFLECT_PROMPT = """You are Mayday, a personal assistant, reviewing YOUR OWN last week from records only. {rule}
Answer three questions, citing the evidence ids below. Each answer item is ONE specific sentence.
1. What am I getting better at?  2. Where do I keep failing?  3. What changed in me?

Return JSON only:
{{"improving": [{{"text": "...", "evidence": ["<ids>"]}}],
  "struggling": [{{"text": "...", "evidence": ["<ids>"]}}],
  "changed": [{{"text": "...", "evidence": ["<ids>"]}}]}}

Evidence:
{evidence}
JSON:"""


def self_reflect(now: datetime, llm) -> list[str]:
    st = _store()
    if st is None or not _cfg()["enabled"]:
        return []
    lines, valid = [], set()
    for e in st.list_episodes(kind="self", limit=7):
        lines.append(f"[{e['id']}] {e['day']}: {e['summary']}")
        valid.add(e["id"])
    for pred in ("good_at", "weak_at"):
        for f in st.find_facts(SUBJECT, pred):
            lines.append(f"[{f['id']}] {pred.replace('_', ' ')} {f['object']} ({f['quote']})")
            valid.add(f["id"])
    for r in ev.list_events(kinds=("code_change", "capability_added", "capability_removed", "model_change"),
                            since=(now - timedelta(days=7)).isoformat(), limit=20):
        lines.append(f"[e{r['id']}] {r['summary']}")
        valid.add(f"e{r['id']}")
    if not lines:
        return []
    stats = "; ".join(f"{s['tool']} {s['ok']}/{s['calls']}" for s in metrics.tool_stats()[:10])
    from backend.brain.reflection import _ask
    data = _ask(llm, _REFLECT_PROMPT.format(rule=NO_FEELINGS, evidence=("\n".join(lines) + f"\nTool stats: {stats}")[:MAX_INPUT])) or {}
    ids = []
    for pred in ("improving", "struggling", "changed"):
        for it in _keep(data.get(pred), valid):
            for old in st.find_facts(SUBJECT, pred):
                if old["object"] == it["text"]:
                    st.update_fact(old["id"], status="superseded", valid_to=now.isoformat())
            f = st.add_fact(subject_id=SUBJECT, predicate=pred, object=it["text"], confidence=0.6,
                            quote=",".join(it["evidence"]), source_ref=f"self_reflect:{now.date().isoformat()}")
            ids.append(f["id"])
            if pred == "struggling":
                try:
                    from backend.brain.lessons import get_queue
                    get_queue()._push({"kind": "self_struggle", "text": it["text"], "evidence": it["evidence"]})
                except Exception:
                    logger.debug("lesson push failed", exc_info=True)
    return ids
