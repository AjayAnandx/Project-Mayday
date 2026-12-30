"""Proactive V4 A0: how is Mayday doing at speaking up? Measured from the ledger, not guessed.

``compute(days, now)`` reads ``suggestions`` / ``candidates`` / ``actions`` / ``prep_packs`` / ``frictions`` /
``state_log`` / ``followups`` / ``worker_calls`` and returns a list of metrics, each with its target and
``ok`` (True / False, or None when there is too little data to judge). Served at
``GET /api/brain/proactive/health``. (``GET /api/brain/health`` is the unrelated V3 memory-tier view.)

Targets come from plan.md "P15 — Brain health dashboard".
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

MIN_SAMPLE = 5  # fewer judged items than this and a rate says nothing yet


def _store():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()._store


def _has(store, table: str) -> bool:
    return bool(store._rows("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def _metric(key: str, label: str, value, target: str, ok, unit: str = "", detail: str = "", n: int | None = None) -> dict:
    return {"key": key, "label": label, "value": value, "unit": unit, "target": target, "ok": ok,
            "detail": detail, "n": n}


def _judge(rate: float | None, n: int, *, at_least: float | None = None, at_most: float | None = None):
    if rate is None or n < MIN_SAMPLE:
        return None
    if at_least is not None:
        return rate >= at_least
    return rate <= at_most


def _parse(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _suggestion_metrics(store, since: str, days: int) -> list[dict]:
    from backend.brain.proactive import DIALS, dial
    rows = store._rows("SELECT s.*, c.gates AS gates FROM suggestions s LEFT JOIN candidates c ON c.id = s.candidate_id "
                       "WHERE s.ts >= ? AND s.channel != 'digest'", (since,))
    # 'unseen' = expired while no UI showed it: not a judgement, so it stays out of the rates
    judged = [r for r in rows if r["outcome"] and r["outcome"] != "unseen"]
    out_c = Counter(r["outcome"] for r in judged)
    accepted = out_c["accepted"] + out_c["edited"]
    annoyed = out_c["dismissed"] + out_c["less"] + out_c["ignored"]
    n = len(judged)
    acc, ann = _rate(accepted, n), _rate(annoyed, n)
    never_seen = sum(1 for r in rows if r["outcome"] == "unseen")
    detail = (f"{len(rows)} shown, {n} judged ({dict(out_c)})"
              + (f"; {never_seen} never seen (no Mayday window was open)" if never_seen else ""))

    def deep_focus(r):
        try:
            return bool(json.loads(r["gates"] or "{}").get("G2", {}).get("focus"))
        except ValueError:
            return False
    silent = ("chip", "tray")           # these never pop up: they cannot interrupt deep focus or use the budget
    violations = [r for r in rows if not r["type"].startswith("urgent:") and r["channel"] not in silent and deep_focus(r)]

    per_day = Counter(r["ts"][:10] for r in rows if not r["type"].startswith("urgent:") and r["channel"] not in silent)
    budget = DIALS[dial()]["budget"]
    busiest = max(per_day.values(), default=0)

    return [
        _metric("acceptance", "Acceptance of shown suggestions", acc, "≥ 40%", _judge(acc, n, at_least=0.40), "rate",
                detail, n),
        _metric("annoyance", "Annoyance (dismissed + less + ignored)", ann, "≤ 25%", _judge(ann, n, at_most=0.25),
                "rate", detail, n),
        _metric("deep_focus_interruptions", "Non-urgent pop-ups during deep focus", len(violations), "0",
                (len(violations) == 0) if rows else None, "count", f"of {len(rows)} shown", len(rows)),
        _metric("unprompted_per_day", "Busiest day of unprompted suggestions", busiest, f"≤ {budget} (dial budget)",
                (busiest <= budget) if rows else None, "count", f"over {days} days; dial = {dial()}", len(rows)),
    ]


def _action_metrics(store, since: str) -> list[dict]:
    rows = store._rows("SELECT mode, undone_at FROM actions WHERE ts >= ?", (since,))
    auto = [r for r in rows if r["mode"] == "autonomous"]
    undone = sum(1 for r in auto if r["undone_at"])
    rate = _rate(undone, len(auto))
    return [_metric("autonomous_undone", "Autonomous actions undone", rate, "≤ 5%",
                    _judge(rate, len(auto), at_most=0.05), "rate",
                    f"{undone} of {len(auto)} autonomous; {len(rows)} actions in total", len(auto))]


def _explain_metrics(store, since: str) -> list[dict]:
    cands = store._rows("SELECT decision FROM candidates WHERE ts >= ?", (since,))
    rejected = sum(1 for c in cands if c["decision"] == "rejected_unexplained")
    shown = store._rows("SELECT why FROM suggestions WHERE ts >= ? AND channel != 'digest'", (since,))
    with_why = sum(1 for s in shown if (s["why"] or "").strip())
    rate = _rate(with_why, len(shown))
    return [_metric("valid_why", "Shown suggestions with a one-sentence why", rate, "100%",
                    (rate >= 1.0) if shown else None, "rate",
                    f"{rejected} candidate(s) were dropped for having no valid why", len(shown))]


def _local(s: str | None) -> datetime | None:
    """A stored time as naive LOCAL wall-clock. Planner times and friction stamps are already local and
    naive; ledger stamps (``opened_at``) are UTC-aware and get converted."""
    d = _parse(s) if s and ("+" in s[10:] or s.endswith("Z")) else None
    if d is not None:
        return d.astimezone().replace(tzinfo=None)
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def _prep_friction_metrics(store, now: datetime, since: str) -> list[dict]:
    out = []
    now_local = now.astimezone().replace(tzinfo=None)
    floor = since[:10]
    if _has(store, "prep_packs"):
        due = []
        for r in store._rows("SELECT starts_at, opened_at FROM prep_packs WHERE starts_at IS NOT NULL"):
            s = _local(r["starts_at"])
            if s and s < now_local and r["starts_at"][:10] >= floor:
                due.append((s, _local(r["opened_at"])))
        opened = sum(1 for s, o in due if o and o <= s)
        rate = _rate(opened, len(due))
        out.append(_metric("prep_opened_before", "Prep packs opened before the event", rate, "≥ 60%",
                           _judge(rate, len(due), at_least=0.60), "rate", f"{opened} of {len(due)} past events", len(due)))
    if _has(store, "frictions"):
        past = [r for r in store._rows("SELECT day, first_seen FROM frictions WHERE day IS NOT NULL AND day < ?",
                                       (now_local.date().isoformat(),)) if r["day"] >= floor]
        early = 0
        for r in past:
            seen, day = _local(r["first_seen"]), _local(r["day"])
            if seen and day and (day - seen) >= timedelta(hours=24):
                early += 1
        rate = _rate(early, len(past))
        out.append(_metric("frictions_early", "Frictions found ≥ 24 h ahead", rate, "≥ 80%",
                           _judge(rate, len(past), at_least=0.80), "rate", f"{early} of {len(past)} past frictions",
                           len(past)))
    return out


def _state_metrics(store, since: str, days: int) -> list[dict]:
    if not _has(store, "state_log"):
        return []
    n = store._rows("SELECT COUNT(*) n FROM state_log WHERE corrected IS NOT NULL AND ts >= ?", (since,))[0]["n"]
    per_week = round(n / max(days / 7, 1), 2)
    return [_metric("state_corrections", "State corrections per week", per_week, "≤ 1",
                    (per_week <= 1) if days >= 14 else None, "per week", f"{n} in {days} days", n)]


def _followup_metrics(store, since: str) -> list[dict]:
    if not _has(store, "followups"):
        return []
    rows = store._rows("SELECT * FROM followups WHERE last_asked_at IS NOT NULL AND last_asked_at >= ?", (since[:19],))
    answered = sum(1 for r in rows if r["last_reply_at"] and r["last_reply_at"] >= r["last_asked_at"])
    ignored = sum(1 for r in rows if int(r["ignored_count"]) > 0 and not r["last_reply_at"])
    stopped = Counter(r["stop_reason"] for r in rows if r["state"] == "stopped" and r["stop_reason"])
    done = sum(1 for r in rows if r["state"] == "done")
    rate = _rate(answered, len(rows))
    kinds = Counter(r.get("kind") or "after" for r in rows)
    return [_metric("followup_answered", "Follow-up openers answered", rate, "informational", None, "rate",
                    f"{len(rows)} shown" + (f" ({', '.join(f'{k} {v}' for k, v in sorted(kinds.items()))})" if len(kinds) > 1 else "")
                    + f", {answered} answered, {ignored} ignored, {done} finished; "
                    f"stopped: {dict(stopped) or 'none'}", len(rows))]


def _worker_metrics(days: int, now: datetime) -> list[dict]:
    from backend.brain import budget
    snap = budget.snapshot()
    cap = snap["ceiling"]
    ok = (snap["used"] <= cap) if cap else None
    parts = ", ".join(f"{k} {v}" for k, v in snap["by_purpose"].items()) or "none yet"
    detail = f"today: {parts}" + (f"; {snap['denied']} call(s) skipped by the ceiling" if snap["denied"] else "")
    if snap.get("kept_local"):    # A6: if one purpose is blocked on EVERY call, a prompt template probably trips the rules
        detail += "; kept off the cloud model (private topic): " + ", ".join(f"{k} {v}" for k, v in snap["kept_local"].items())
    return [_metric("worker_calls", "Background worker calls today", snap["used"], f"≤ {cap}" if cap else "no ceiling",
                    ok, "calls", detail, snap["used"])]


def _repeat_mistake_metrics(store, now: datetime, days: int) -> list[dict]:
    """Share of the lessons touched in a period that already existed before it (the same trigger came
    back). Judged against the previous period: falling is good, because a lesson that works stops recurring."""
    def window(start: datetime, end: datetime) -> tuple[int, int]:
        rows = store._rows("SELECT created_at FROM lessons WHERE updated_at >= ? AND updated_at < ? "
                           "AND status != 'rejected'", (start.isoformat(), end.isoformat()))
        return sum(1 for r in rows if r["created_at"] < start.isoformat()), len(rows)
    cur_start, prev_start = now - timedelta(days=days), now - timedelta(days=2 * days)
    again, touched = window(cur_start, now + timedelta(seconds=1))
    p_again, p_touched = window(prev_start, cur_start)
    rate = _rate(again, touched)
    prev = _rate(p_again, p_touched)
    ok = None if (rate is None or touched < MIN_SAMPLE or prev is None or p_touched < MIN_SAMPLE) else rate <= prev
    detail = f"{again} of {touched} lessons came up again" + (
        f" (previous {days} days: {p_again} of {p_touched})" if p_touched else "")
    return [_metric("repeat_mistakes", "Mistakes that came back (same lesson trigger)", rate, "falling vs previous period",
                    ok, "rate", detail, touched)]


_COORDS = re.compile(r"-?\d{1,3}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}")


def _privacy_metrics(store, since: str) -> list[dict]:
    """Scan what is STORED for things that must never be: forbidden signal keys (window titles, URLs, paths,
    coordinates...) and raw coordinate pairs in signals or suggestion text. Prompts are not stored, so the
    guarantee for them is the privacy tests; this catches a leak that reached the database."""
    from backend.brain.signals import _FORBIDDEN_KEYS
    bad_keys: Counter = Counter()
    coords = 0
    sig = store._rows("SELECT value FROM signals WHERE ts >= ? ORDER BY id DESC LIMIT 20000", (since,))
    for r in sig:
        try:
            v = json.loads(r["value"] or "{}")
        except ValueError:
            continue
        for k in (v if isinstance(v, dict) else {}):
            if str(k).lower() in _FORBIDDEN_KEYS:
                bad_keys[str(k).lower()] += 1
        if _COORDS.search(r["value"] or ""):
            coords += 1
    texts = store._rows("SELECT text, why FROM suggestions WHERE ts >= ?", (since,)) +         store._rows("SELECT text, why FROM candidates WHERE ts >= ?", (since,))
    coords += sum(1 for r in texts if _COORDS.search(f"{r['text']} {r['why']}"))
    total = sum(bad_keys.values()) + coords
    parts = [f"{n}× '{k}' key" for k, n in bad_keys.most_common(3)] + ([f"{coords} coordinate pair(s)"] if coords else [])
    detail = (f"scanned {len(sig)} signals and {len(texts)} suggestion/candidate texts"
              + (": found " + ", ".join(parts) if parts else ": clean")
              + ". Prompts are not stored, so they are covered by the privacy tests instead.")
    return [_metric("privacy_leaks", "Window titles / raw coordinates found in stored data", total, "0",
                    (total == 0) if (sig or texts) else None, "count", detail, len(sig) + len(texts))]


def _compartment_metrics(store, since: str) -> list[dict]:
    """How often privacy compartments held something back (informational: a high number is not a failure)."""
    from backend.brain import budget
    rows = store._rows("SELECT reason FROM candidates WHERE ts >= ? AND decision = 'thought' "
                       "AND reason LIKE 'a % suggestion can''t draw on%'", (since,))
    local = sum(budget.snapshot().get("kept_local", {}).values())
    return [_metric("compartment_blocks", "Held back by privacy compartments", len(rows), "informational", None,
                    "count", f"{len(rows)} suggestion(s) kept to themselves; {local} model call(s) kept off the cloud today",
                    len(rows))]


def compute(days: int = 14, now: datetime | None = None) -> dict:
    """All proactive health metrics for the last ``days`` days."""
    now = now or datetime.now(timezone.utc)
    days = max(1, min(int(days), 90))
    store = _store()
    if store is None:
        return {"error": "needs the sqlite brain backend", "metrics": []}
    since = (now - timedelta(days=days)).isoformat()
    metrics: list[dict] = []
    for part in (lambda: _suggestion_metrics(store, since, days), lambda: _action_metrics(store, since),
                 lambda: _explain_metrics(store, since), lambda: _prep_friction_metrics(store, now, since),
                 lambda: _state_metrics(store, since, days), lambda: _followup_metrics(store, since),
                 lambda: _repeat_mistake_metrics(store, now, days), lambda: _privacy_metrics(store, since), lambda: _compartment_metrics(store, since),
                 lambda: _worker_metrics(days, now)):
        try:
            metrics += part()
        except Exception as e:  # one broken source must not blank the whole view
            metrics.append(_metric("error", "A metric failed to compute", None, "", None, detail=str(e)[:160]))
    judged = [m for m in metrics if m["ok"] is not None]
    return {"days": days, "as_of": now.isoformat(), "metrics": metrics,
            "summary": {"on_target": sum(1 for m in judged if m["ok"]), "off_target": sum(1 for m in judged if not m["ok"]),
                        "not_enough_data": sum(1 for m in metrics if m["ok"] is None)}}


# ── weekly self-report (the Sunday evening digest) ───────────────────────────

def weekly_lines(now: datetime | None = None) -> list[str]:
    """"How Mayday did this week": top accepted types, what it learned, what it stopped doing.
    Plain sentences from real rows only; an empty list when there is nothing to say."""
    from backend.memory.sensitivity import redact
    now = now or datetime.now(timezone.utc)
    store = _store()
    if store is None:
        return []
    since = (now - timedelta(days=7)).isoformat()
    lines: list[str] = []
    rows = store._rows("SELECT type, outcome FROM suggestions WHERE ts >= ? AND channel != 'digest'", (since,))
    if rows:
        out = Counter(r["outcome"] for r in rows)
        good = Counter(r["type"] for r in rows if r["outcome"] in ("accepted", "edited"))
        bad = out["dismissed"] + out["less"] + out["ignored"]
        text = f"Suggested {len(rows)} thing{'s' if len(rows) != 1 else ''}: {out['accepted'] + out['edited']} used, {bad} turned down"
        if out["unseen"]:
            text += f", {out['unseen']} never seen (no Mayday window was open)"
        lines.append(text + ".")
        if good:
            lines.append("Most useful: " + ", ".join(f"{t.replace('_', ' ')} ×{n}" for t, n in good.most_common(3)))
    learned = store._rows("SELECT lesson FROM lessons WHERE created_at >= ? AND status != 'rejected' "
                          "ORDER BY votes DESC, created_at DESC LIMIT 3", (since,))
    from backend.brain import compartments
    for r in learned:
        if compartments.enabled() and compartments.classify(r["lesson"]) in ("health", "finance"):
            continue                                     # the report goes by e-mail: private topics stay in the app
        lines.append("Learned: " + redact(r["lesson"])[:140])
    stopped = store._rows("SELECT type FROM type_stats WHERE updated_at >= ? AND threshold_offset >= 0.3", (since,))
    if stopped:
        lines.append("Stopped bringing up: " + ", ".join(r["type"].replace("followup:", "check-ins about ").replace("_", " ")
                                                         for r in stopped) + " (you kept turning them down).")
    return lines
