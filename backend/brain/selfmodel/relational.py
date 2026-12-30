"""Level 7, relational self: one timeline of the user's drift and Mayday's change, autonomy per tool group
earned from the record (the user can revoke it), and a yearly "state of us" review with cited evidence.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone

from backend.brain.selfmodel import NO_FEELINGS, SUBJECT, _cfg, _store
from backend.brain.selfmodel import events as ev

REVOKED_KEY = "self_autonomy_revoked"
MAX_INPUT = 12000  # a whole year: larger than the daily episode cap
CHANGE_KINDS = ("milestone", "code_change", "capability_added", "capability_removed", "model_change")


def timeline(since: str | None = None, limit: int = 500) -> list[dict]:
    st = _store()
    if st is None:
        return []
    rows = [{"ts": r["ts"], "who": "mayday", "text": r["summary"]}
            for r in ev.list_events(since=since, kinds=CHANGE_KINDS, limit=limit)]
    rows += [{"ts": r["ts"], "who": "user", "text": r["text"]}
             for r in st._rows("SELECT ts, text FROM candidates WHERE type LIKE 'drift%' AND ts >= ? "
                               "ORDER BY ts DESC LIMIT ?", (since or "", limit))]
    return sorted(rows, key=lambda r: r["ts"])[-limit:]


def _groups() -> dict[str, str]:
    from backend.brain.selfmodel.capabilities import latest
    snap = latest()
    tools = json.loads(snap["manifest"]).get("tools", []) if snap else []
    return {t["name"]: t.get("group", "other") for t in tools}


def revoked() -> list[str]:
    st = _store()
    return json.loads((st.get_meta(REVOKED_KEY) if st else None) or "[]")


def set_revoked(group: str, revoke: bool) -> list[str]:
    if revoke and group not in set(_groups().values()) | {"other"}:
        raise ValueError(f"unknown tool group '{group}'")
    cur = set(revoked())
    (cur.add if revoke else cur.discard)(group)
    if revoke:
        from backend.brain.proactive import preauthorized, set_preauthorized
        for k in set(GROUP_ACTIONS.get(group, ())) & preauthorized():
            set_preauthorized(k, False)
    _store().set_meta(REVOKED_KEY, json.dumps(sorted(cur)))
    return sorted(cur)


def autonomy() -> list[dict]:
    """Per group: 'earned' (3x min calls at the strong rate), 'confirm' (below the gate rate), else 'normal'.
    A group the user revoked is always 'revoked'."""
    from backend.brain.selfmodel.metrics import tool_stats
    cfg, groups, gone = _cfg(), _groups(), set(revoked())
    agg = defaultdict(lambda: [0, 0])
    for s in tool_stats():
        g = groups.get(s["tool"], "other")
        agg[g][0] += s["calls"]
        agg[g][1] += s["ok"]
    out = []
    for g in sorted(set(agg) | gone):
        calls, ok = agg[g]
        rate = ok / calls if calls >= cfg["min_calls"] else None
        if g in gone:
            level = "revoked"
        elif rate is not None and calls >= 3 * cfg["min_calls"] and rate >= cfg["strong_rate"]:
            level = "earned"
        elif rate is not None and rate < cfg["gate_rate"]:
            level = "confirm"
        else:
            level = "normal"
        out.append({"group": g, "calls": calls, "ok": ok, "rate": None if rate is None else round(rate, 4),
                    "level": level, "grantable": bool(GROUP_ACTIONS.get(g)) and level == "earned", "granted": granted(g)})
    return out


def is_revoked(tool: str) -> bool:
    gone = revoked()
    return bool(gone) and _groups().get(tool, "other") in gone


_REVIEW_PROMPT = """You are Mayday, a personal assistant, writing the yearly "state of us" review for {year}:
what you did for the user, what you got wrong, what you learned, and what you propose for next year. {rule}
Use only the evidence below and cite ids. Each item text is ONE specific sentence.

Return JSON only:
{{"did": [{{"text": "...", "evidence": ["<ids>"]}}], "wrong": [...], "learned": [...], "propose": [...]}}

Evidence:
{evidence}
JSON:"""


def state_of_us(year: int, llm) -> dict:
    """Every kept line cites a real record (episodes._keep). Stored once per year in meta."""
    from backend.brain.reflection import _ask
    from backend.brain.selfmodel.episodes import _keep
    st = _store()
    lines, valid = [], set()
    for pred in ("good_at", "weak_at", "improving", "struggling"):
        for f in st.find_facts(SUBJECT, pred):
            lines.append(f"[{f['id']}] {pred.replace('_', ' ')} {f['object']} ({f['quote']})")
            valid.add(f["id"])
    for r in ev.list_events(since=f"{year}-01-01", until=f"{year + 1}-01-01", kinds=CHANGE_KINDS, limit=60):
        lines.append(f"[e{r['id']}] {r['ts'][:10]} {r['summary']}")
        valid.add(f"e{r['id']}")
    by_month = defaultdict(list)  # a few episodes from every month, not just December
    for e in st.list_episodes(kind="self", limit=400, since_day=f"{year}-01-01"):
        if e["day"] <= f"{year}-12-31":
            by_month[e["day"][:7]].append(e)
    for month in sorted(by_month):
        for e in by_month[month][:3]:
            lines.append(f"[{e['id']}] {e['day']}: {e['summary']}")
            valid.add(e["id"])
    if not lines:
        return {"year": year, "sections": {}, "note": "No records for that year."}
    data = _ask(llm, _REVIEW_PROMPT.format(year=year, rule=NO_FEELINGS, evidence="\n".join(lines)[:MAX_INPUT])) or {}
    out = {"year": year, "sections": {k: _keep(data.get(k), valid) for k in ("did", "wrong", "learned", "propose")},
           "ts": datetime.now(timezone.utc).isoformat()}
    if any(out["sections"].values()):  # an empty/failed answer is retried next week
        st.set_meta(f"state_of_us:{year}", json.dumps(out))
    return out


def maybe_yearly(now: datetime, llm) -> bool:
    """In January, write last year's review once."""
    st = _store()
    year = now.year - 1
    if now.month != 1 or st is None or not _cfg()["enabled"] or st.get_meta(f"state_of_us:{year}"):
        return False
    state_of_us(year, llm)
    return True


# Earned autonomy, made real: an earned tool group can be granted (by the user only) the reversible proactive
# actions of its domain. proactive.set_preauthorized refuses anything in NEVER_AUTONOMOUS.
GROUP_ACTIONS = {
    "todo": ("planner_create_task", "planner_add_reminder", "planner_schedule_task", "planner_move_own_block"),
    "calendar": ("planner_create_event", "planner_move_own_block", "planner_schedule_task"),
    "gmail": ("gmail_draft",),
    "memory": ("fact_keep",),
}


def grant(group: str) -> list[str]:
    """User only (API). Only an 'earned' group; returns the action kinds now allowed without asking."""
    from backend.brain.proactive import set_preauthorized
    row = next((r for r in autonomy() if r["group"] == group), None)
    if not row or row["level"] != "earned":
        raise ValueError(f"'{group}' has not earned autonomy")
    kinds = GROUP_ACTIONS.get(group, ())
    if not kinds:
        raise ValueError(f"'{group}' has no actions Mayday could take on its own")
    for k in kinds:
        set_preauthorized(k, True)
    ev.record("milestone", f"You let me act on my own for {group} ({', '.join(kinds)})",
              f"autonomy:{group}:{datetime.now(timezone.utc).isoformat()}")
    return list(kinds)


def granted(group: str) -> bool:
    from backend.brain.proactive import preauthorized
    kinds = GROUP_ACTIONS.get(group, ())
    return bool(kinds) and set(kinds) <= preauthorized()


def earned_offers() -> list[dict]:
    """Weekly card for each earned group not yet granted; accepting it opens the Self tab (the user decides there)."""
    out = []
    for r in autonomy():
        if r["level"] == "earned" and GROUP_ACTIONS.get(r["group"]) and not granted(r["group"]):
            out.append({"type": "self_autonomy_offer", "source": "selfmodel", "dedupe": r["group"],
                        "text": f"I've handled {r['group']} {r['ok']}/{r['calls']} times without failing. Want me "
                                f"to do routine {r['group']} steps on my own? You can take it back any time.",
                        "why": f"Recorded tool calls: {r['ok']}/{r['calls']} ok.", "evidence": [],
                        "value": 0.4, "urgency": "low", "confidence": 0.7, "cooldown_hours": 14 * 24,
                        "max_declines": 2, "expires_in_min": 7 * 24 * 60,
                        "chat_prompt": f"Show my autonomy for {r['group']}."})
    return out
