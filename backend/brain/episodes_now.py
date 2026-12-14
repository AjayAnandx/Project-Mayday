"""A2 short-horizon goal inference: what is the user trying to get done in the last half hour or so?

Reads what A1 logged (`watch_events` from the browser and the clipboard) plus the current app category, applies a few
plain rules, and returns goals:

    infer(now)       -> [{"goal", "kind", "topic", "confidence", "evidence", "expires_at", "facts"}]
    candidates(now)  -> proactive candidates for those goals (the `goal_assist` generator)

No model call: the rules are cheap and every goal cites the events it came from (`w:<id>`), so "Why?" can show them.
Health and finance pages never feed a goal. Every candidate is a quiet chip or a tray draft, never a toast.

shortcut: rules only, no model confirmation of a goal; add one (counted in the worker-call ceiling) if the rules
prove too noisy once real browsing history exists.
"""
from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

WINDOW_MIN = 45
COMPARE_KINDS = {"restaurant": "restaurants", "shopping": "products", "travel_booking": "trips"}
PRIVATE = {"health", "finance"}


def _store():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()._store


def window_events(now: datetime, minutes: int = WINDOW_MIN) -> list[dict]:
    """Browser / clipboard events in the window, oldest first, private kinds left out."""
    since = ((now if now.tzinfo else now.astimezone()).astimezone(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    rows = _store()._rows("SELECT * FROM watch_events WHERE source IN ('browser','clipboard') AND ts >= ? ORDER BY ts", (since,))
    out = []
    for r in rows:
        if r["kind"] in PRIVATE or (r.get("compartment") in PRIVATE):
            continue
        r["entities"] = json.loads(r["entities"] or "{}")
        out.append(r)
    return out


def _goal(goal: str, kind: str, topic: str, conf: float, events: list[dict], now: datetime, **facts) -> dict:
    return {"goal": goal, "kind": kind, "topic": topic, "confidence": round(min(conf, 0.9), 2),
            "evidence": [f"w:{e['id']}" for e in events][:6],
            "expires_at": (now + timedelta(minutes=WINDOW_MIN)).isoformat(), "facts": facts}


def _common_topic(events: list[dict]) -> str:
    c = Counter((e["entities"].get("topic") or "").lower() for e in events if e["entities"].get("topic"))
    return c.most_common(1)[0][0] if c else ""


def _app_category() -> str | None:
    try:
        from backend.brain.working import get_working
        return get_working().app_category
    except Exception:
        return None


def infer(now: datetime | None = None, app_category: str | None = None) -> list[dict]:
    now = now or datetime.now()
    ev = window_events(now)
    if not ev:
        return []
    app = app_category if app_category is not None else _app_category()
    goals: list[dict] = []
    by_kind: dict[str, list[dict]] = {}
    for e in ev:
        by_kind.setdefault(e["kind"], []).append(e)

    for kind, label in COMPARE_KINDS.items():
        pages = by_kind.get(kind, [])
        domains = {p["entities"].get("domain") for p in pages}
        topics = {(p["entities"].get("topic") or "").lower() for p in pages} - {""}
        if len(pages) >= 3 and (len(domains) >= 2 or len(topics) >= 3):
            goals.append(_goal(f"comparing {label}", kind, _common_topic(pages), 0.6 + 0.1 * (len(pages) - 3), pages, now,
                               pages=len(pages), domains=sorted(d for d in domains if d)))
    trips = by_kind.get("travel_booking", [])
    if len(trips) >= 2:
        goals.append(_goal("planning a trip", "trip", _common_topic(trips), 0.6 + 0.1 * (len(trips) - 2), trips, now,
                           pages=len(trips), domains=sorted({p["entities"].get("domain") for p in trips} - {None})))
    errors = by_kind.get("error_trace", [])
    if errors and (app == "code" or by_kind.get("code_review")):
        goals.append(_goal("debugging an error", "debugging", "", 0.7, errors + by_kind.get("code_review", []), now))
    for r in by_kind.get("receipt", []):
        if r["entities"].get("amount"):
            goals.append(_goal("logging an expense", "expense", r["entities"].get("domain", ""), 0.6, [r], now,
                               amount=r["entities"]["amount"], domain=r["entities"].get("domain", "")))
    return goals


def _cand(g: dict, typ: str, text: str, why: str, **kw) -> dict:
    base = {"type": typ, "text": text, "why": why, "evidence": g["evidence"], "source": "episodes_now",
            "dedupe": f"goal:{g['kind']}:{g['topic']}", "cooldown_hours": 6, "max_declines": 2,
            "value": 0.5, "urgency": "low", "confidence": g["confidence"], "mode": "nudge", "surface": "chip",
            "expires_in_min": WINDOW_MIN * 2}
    base.update(kw)
    return base


def candidates(now: datetime | None = None) -> list[dict]:
    """The `goal_assist` generator. Quiet by construction (chips and tray drafts)."""
    now = now or datetime.now()
    out = []
    for g in infer(now):
        topic = f" for \"{g['topic']}\"" if g["topic"] else ""
        n = g["facts"].get("pages")
        doms = ", ".join(g["facts"].get("domains") or [])
        seen = f"You opened {n} {g['kind'].replace('_', ' ')} pages ({doms}) in the last {WINDOW_MIN} minutes." if n else ""
        if g["kind"] in COMPARE_KINDS:
            what = COMPARE_KINDS[g["kind"]]
            out.append(_cand(g, "goal_compare", f"Want me to compare the {what} you are looking at{topic}?", seen,
                             chat_prompt=f"Help me compare {what}{topic}; I have been browsing several options."))
        elif g["kind"] == "trip":
            title = f"Plan trip: {g['topic']}" if g["topic"] else "Plan trip"
            out.append(_cand(g, "goal_trip", f"Add \"{title}\" to your Planner?", seen, value=0.55, surface="tray",
                             action={"kind": "planner_create_task", "payload": {"title": title}}))
        elif g["kind"] == "debugging":
            out.append(_cand(g, "goal_debug", "Stuck on an error? I can help work it out.",
                             "You copied an \"error trace\" while working in your code editor.",
                             chat_prompt="Help me debug the error I just copied."))
        elif g["kind"] == "expense":
            amt, dom = g["facts"]["amount"], g["facts"].get("domain") or "that shop"
            out.append(_cand(g, "goal_expense", f"Log expense {amt} from {dom} in your Planner?",
                             f"You opened an order page on {dom} showing {amt}.", value=0.5, surface="tray",
                             compartment="finance",
                             action={"kind": "planner_create_task", "payload": {"title": f"Log expense: {dom} {amt}"}}))
    return out
