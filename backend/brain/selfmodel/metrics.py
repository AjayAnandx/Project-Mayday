"""How well Mayday's tools work, from its own tool_call events, and what it does about it (Level 4)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.brain.selfmodel import SUBJECT, _cfg, _store


def _since(days: int | None, now: datetime | None) -> str:
    days = days or _cfg()["window_days"]
    start = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).isoformat()
    from backend.brain.selfmodel.continuity import baseline_since
    return max(start, baseline_since() or "")  # Level 6: scores from an older chat model don't count


def tool_stats(days: int | None = None, now: datetime | None = None) -> list[dict]:
    st = _store()
    if st is None:
        return []
    min_calls = _cfg()["min_calls"]
    rows = st._rows("SELECT tool, COUNT(*) AS calls, SUM(ok) AS ok FROM self_events "
                    "WHERE kind='tool_call' AND tool IS NOT NULL AND ts >= ? GROUP BY tool ORDER BY calls DESC, tool",
                    (_since(days, now),))
    out = []
    for r in rows:
        calls, ok = int(r["calls"]), int(r["ok"] or 0)
        err = st._rows("SELECT summary FROM self_events WHERE kind='tool_call' AND tool=? AND ok=0 "
                       "ORDER BY ts DESC, id DESC LIMIT 1", (r["tool"],))
        last = err[0]["summary"].split("— failed", 1)[-1].lstrip(": ").strip() if err else None
        out.append({"tool": r["tool"], "calls": calls, "ok": ok,
                    "rate": round(ok / calls, 4) if calls >= min_calls else None,  # never "0%" from 2 calls
                    "last_error": last or None if err else None})
    return out


def reliability(tool: str, now: datetime | None = None) -> dict:
    s = next((r for r in tool_stats(now=now) if r["tool"] == tool), None)
    if not s:
        return {"tool": tool, "calls": 0, "rate": None, "enough": False}
    return {"tool": tool, "calls": s["calls"], "rate": s["rate"], "enough": s["rate"] is not None}


def refresh_strengths(now: datetime | None = None) -> dict:
    """good_at / weak_at facts on subject "self"; superseded, never overwritten."""
    st = _store()
    if st is None or not _cfg()["enabled"]:
        return {"good": [], "weak": []}
    cfg = _cfg()
    now = now or datetime.now(timezone.utc)
    day = now.date().isoformat()
    want = {"good_at": {}, "weak_at": {}}
    for s in tool_stats(now=now):
        if s["rate"] is None:
            continue
        quote = f"{s['ok']}/{s['calls']} ok in {cfg['window_days']}d"
        if s["rate"] >= cfg["strong_rate"]:
            want["good_at"][s["tool"]] = quote
        elif s["rate"] <= cfg["weak_rate"]:
            want["weak_at"][s["tool"]] = quote
    for pred, tools in want.items():
        active = {f["object"]: f for f in st.find_facts(SUBJECT, pred)}
        for tool, quote in tools.items():
            old = active.pop(tool, None)
            if old and old["quote"] == quote:
                continue  # same numbers: keep the existing fact
            if old:
                st.update_fact(old["id"], status="superseded", valid_to=now.isoformat())
            st.add_fact(subject_id=SUBJECT, predicate=pred, object=tool, confidence=1.0, quote=quote,
                        source_ref=f"metrics:{day}", supersedes=old["id"] if old else None)
        for gone in active.values():  # no longer qualifies
            st.update_fact(gone["id"], status="superseded", valid_to=now.isoformat())
    return {"good": sorted(want["good_at"]), "weak": sorted(want["weak_at"])}


def needs_confirmation(tool: str, args: dict | None) -> str | None:
    """Level 4: hold back a gated tool whose recorded success rate is low until the user confirms."""
    cfg = _cfg()
    if not cfg["enabled"]:
        return None
    from backend.brain.selfmodel.relational import is_revoked
    if is_revoked(tool):  # Level 7: the user took autonomy back; only the user's own tap on the card releases it
        import json
        from backend.core import file_confirm
        rest = {k: v for k, v in (args or {}).items() if k not in ("self_confirm", "self_confirmed")}
        extra = {"args": json.dumps(rest, sort_keys=True, default=str)}
        if file_confirm.consume((args or {}).get("self_confirm"), f"self:{tool}", [], extra):
            return None
        return file_confirm.request(f"self:{tool}", [], f"You revoked my autonomy for {tool}'s group, so I need "
                                    f"your OK to run {tool}. When approved, call it again with self_confirm=<id>.",
                                    extra)
    if (args or {}).get("self_confirmed") is True:
        return None
    if tool not in cfg["gate_tools"]:
        return None
    r = reliability(tool)
    if not r["enough"] or r["rate"] >= cfg["gate_rate"]:
        return None
    return (f"Held back: my {tool} success rate is {r['rate']:.0%} over the last {cfg['window_days']} days "
            f"({r['calls']} calls). Ask the user to confirm the details, then call {tool} again with "
            f"self_confirmed=true.")
