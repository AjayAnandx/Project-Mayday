"""Chat tools that answer from Mayday's own recorded history. Each returns text and never raises."""
from __future__ import annotations

import functools
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from backend.brain.selfmodel import SUBJECT, _cfg, _store, to_utc
from backend.brain.selfmodel import events as ev

MAX = 4000
CHANGE_KINDS = ("code_change", "milestone", "capability_added", "capability_removed", "model_change")


def _safe(fn):
    @functools.wraps(fn)
    def wrap(*a, **kw):
        try:
            if not _cfg()["enabled"]:
                return "Self-model unavailable: disabled"
            if _store() is None:
                return "Self-model unavailable: needs the sqlite brain backend"
            return fn(*a, **kw)[:MAX]
        except Exception as e:
            return f"Self-model unavailable: {type(e).__name__}"
    return wrap


def _local_date(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone().date().isoformat()
    except ValueError:
        return ts[:10]


def _since(since: str) -> str:
    """'7d', 'YYYY-MM-DD' or ISO -> ISO lower bound."""
    s = (since or "7d").strip()
    if m := re.fullmatch(r"(\d+)\s*d", s):
        return (datetime.now(timezone.utc) - timedelta(days=int(m.group(1)))).isoformat()
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.astimezone()  # a bare date means local midnight
    return d.astimezone(timezone.utc).isoformat()


@_safe
def whoami(detail: bool = False) -> str:
    from backend.brain.selfmodel.block import render, _manifest
    text = render()[0]
    if detail:
        groups: dict[str, list[str]] = {}
        for t in _manifest().get("tools", []):
            groups.setdefault(t.get("group", "other"), []).append(t["name"])
        text += "\n\nTools:\n" + "\n".join(f"{g}: {', '.join(n)}" for g, n in sorted(groups.items()))
    return text


@_safe
def my_changes(since: str = "7d", area: str = "") -> str:
    rows = ev.list_events(since=_since(since), kinds=CHANGE_KINDS, limit=500, ascending=True)
    if area:
        rows = [r for r in rows if area.lower() in r["summary"].lower()]
    if not rows:
        return f"No recorded changes since {since}."
    return "\n".join(f"{_local_date(r['ts'])} — {r['summary']}" for r in rows)


@_safe
def my_activity(day: str = "", since: str = "", kind: str = "") -> str:
    if since:
        lo, hi, label = _since(since), None, f"since {since}"
    else:
        d = datetime.fromisoformat(day).date() if day else datetime.now().date()
        start = datetime.combine(d, datetime.min.time()).astimezone()
        lo, hi, label = to_utc(start.isoformat()), to_utc((start + timedelta(days=1)).isoformat()), d.isoformat()
    rows = ev.list_events(since=lo, until=hi, kind=kind or None, limit=5000)
    out = []
    if not since:
        eps = [e for e in _store().list_episodes(kind="self", limit=60) if e["day"] == label]
        if eps:
            out.append(f"Summary of {label}: {eps[0]['summary']}")
    if not rows:
        out.append(f"No recorded activity for {label}.")
        return "\n".join(out)
    tools = Counter(r["tool"] for r in rows if r["kind"] == "tool_call" and r["tool"])
    out.append(f"Activity {label}: " + ", ".join(f"{k} {v}" for k, v in Counter(r["kind"] for r in rows).most_common()))
    if tools:
        out.append("Tool calls: " + ", ".join(f"{t} {n}" for t, n in tools.most_common(15)))
    top = sorted(rows, key=lambda r: (-r["importance"], r["ts"]))[:10]
    out.append("Notable:\n" + "\n".join(f"[e{r['id']}] {r['summary']}" for r in top))
    return "\n".join(out)


@_safe
def my_performance(days: int = 30) -> str:
    from backend.brain.selfmodel.metrics import tool_stats
    st = _store()
    stats = tool_stats(days=int(days))
    out = [f"Tool reliability, last {days} days:"]
    out += [f"{r['tool']}: {r['ok']}/{r['calls']} ok" + (f" ({r['rate']:.0%})" if r["rate"] is not None else
            " (not enough data)") + (f", last error {r['last_error']}" if r.get("last_error") else "")
            for r in stats[:30]] or ["no tool calls recorded"]
    for pred, label in (("good_at", "Strong"), ("weak_at", "Weak")):
        facts = st.find_facts(SUBJECT, pred)
        if facts:
            out.append(f"{label}: " + "; ".join(f"{f['object']} ({f['quote']})" for f in facts))
    try:
        n = st._rows("SELECT COUNT(*) AS n FROM lessons WHERE status='active'")[0]["n"]
        out.append(f"Active lessons learned from corrections: {n}")
    except Exception:
        pass
    try:
        from backend.brain.proactive_health import compute
        ms = [m for m in compute(days).get("metrics", []) if m.get("ok") is not None]
        if ms:
            out.append("Proactive: " + "; ".join(f"{m['label']} {m['value']}{m.get('unit') or ''}" for m in ms))
    except Exception:
        pass
    return "\n".join(out)


@_safe
def capabilities_at_tool(date: str) -> str:
    from backend.brain.selfmodel.capabilities import capabilities_at, first_snapshot_ts
    ts = _since(date)
    if len(date.strip()) == 10:  # a whole day: include snapshots taken during it
        ts = (datetime.fromisoformat(ts) + timedelta(days=1)).isoformat()
    m = capabilities_at(ts)
    if m is None:
        first = first_snapshot_ts()
        return f"I have no record of my capabilities before {_local_date(first) if first else 'today'}."
    models = ", ".join(f"{k}: {v}" for k, v in (m.get("models") or {}).items() if v)
    return (f"On {date}: {len(m.get('tools', []))} tools; models {models or 'unknown'}; "
            f"connections: {', '.join(m.get('mcp_servers') or []) or 'none'}; "
            f"features: {', '.join(m.get('features') or []) or 'none'}.\n"
            f"Tools: {', '.join(t['name'] for t in m.get('tools', []))}")


@_safe
def self_fix_brief(tool: str) -> str:
    from backend.brain.selfmodel.growth import fix_brief
    return fix_brief(tool)


@_safe
def my_autonomy(group: str = "", revoke: bool = False) -> str:
    """Chat may only take autonomy away; giving it back is the user's (POST /api/brain/self/autonomy)."""
    from backend.brain.selfmodel import relational as rel
    if group and revoke:
        try:
            rel.set_revoked(group, True)
        except ValueError as e:
            return str(e)
    rows = rel.autonomy()
    if not rows:
        return "I have no recorded tool calls yet, so no autonomy is earned."
    return "\n".join(f"{r['group']}: {r['level']} ({r['ok']}/{r['calls']} ok)" for r in rows)


@_safe
def state_of_us(year: int | None = None) -> str:
    import json
    year = int(year or datetime.now().year - 1)
    raw = _store().get_meta(f"state_of_us:{year}")
    if not raw:
        return f"I have not written a review for {year}. It is written each January from my records."
    secs = json.loads(raw)["sections"]
    names = {"did": "What I did", "wrong": "What I got wrong", "learned": "What I learned", "propose": "What I propose"}
    return "\n".join(f"{names[k]}:\n" + "\n".join(f"- {i['text']} [{', '.join(i['evidence'])}]" for i in v)
                     for k, v in secs.items() if v) or f"My {year} review has no evidence-backed lines."


TOOL_DEFINITIONS = [
    {"type": "function", "function": {
        "name": "self_fix_brief",
        "description": "Writes a test-first Claude Code task to fix one of Mayday's own failing tools, from its "
                       "recorded failures. Mayday never applies it; the user runs it on a branch and merges.",
        "parameters": {"type": "object", "properties": {
            "tool": {"type": "string", "description": "The failing tool name, e.g. gmail_send"}},
            "required": ["tool"]}}},
    {"type": "function", "function": {
        "name": "my_autonomy",
        "description": "Shows the autonomy Mayday has earned per tool group from its track record. Pass group and "
                       "revoke=true ONLY when the user asks to take autonomy away. Restoring it is done by the "
                       "user in the app, not by this tool.",
        "parameters": {"type": "object", "properties": {
            "group": {"type": "string"}, "revoke": {"type": "boolean"}}}}},
    {"type": "function", "function": {
        "name": "state_of_us",
        "description": "Mayday's yearly evidence-linked review of the year with the user.",
        "parameters": {"type": "object", "properties": {
            "year": {"type": "integer", "description": "Default: last year"}}}}},
    {"type": "function", "function": {
        "name": "whoami",
        "description": "Answers from Mayday's own recorded history: who Mayday is, its model, tool count, recent "
                       "changes, strengths and weak tools. Use for 'what can you do', 'who are you'.",
        "parameters": {"type": "object", "properties": {
            "detail": {"type": "boolean", "description": "Also list every tool by group"}}}}},
    {"type": "function", "function": {
        "name": "my_changes",
        "description": "Answers from Mayday's own recorded history: how Mayday changed (code changes, new or "
                       "removed tools, model changes, milestones) since a date.",
        "parameters": {"type": "object", "properties": {
            "since": {"type": "string", "description": "'7d', '30d', 'YYYY-MM-DD' (default 7d)"},
            "area": {"type": "string", "description": "Optional area, e.g. 'my memory', 'my interface'"}}}}},
    {"type": "function", "function": {
        "name": "my_activity",
        "description": "Answers from Mayday's own recorded history: what Mayday did on a day (tool calls, actions, "
                       "suggestions) with counts. Use for 'what did you do today'.",
        "parameters": {"type": "object", "properties": {
            "day": {"type": "string", "description": "YYYY-MM-DD (default today)"},
            "since": {"type": "string", "description": "Instead of a day: '7d' or a date"},
            "kind": {"type": "string", "description": "Optional event kind, e.g. tool_call"}}}}},
    {"type": "function", "function": {
        "name": "my_performance",
        "description": "Answers from Mayday's own recorded history: per-tool success rates, strong and weak "
                       "tools, lessons learned. Use for 'how are you doing', 'how reliable are you'.",
        "parameters": {"type": "object", "properties": {
            "days": {"type": "integer", "description": "Window in days (default 30)"}}}}},
    {"type": "function", "function": {
        "name": "capabilities_at",
        "description": "Answers from Mayday's own recorded history: which tools and models Mayday had on a date.",
        "parameters": {"type": "object", "properties": {
            "date": {"type": "string", "description": "YYYY-MM-DD"}}, "required": ["date"]}}},
]

FUNCTIONS = {"whoami": whoami, "my_changes": my_changes, "my_activity": my_activity,
             "my_performance": my_performance, "capabilities_at": capabilities_at_tool,
             "self_fix_brief": self_fix_brief, "my_autonomy": my_autonomy, "state_of_us": state_of_us}
TOOL_NAMES = set(FUNCTIONS)
