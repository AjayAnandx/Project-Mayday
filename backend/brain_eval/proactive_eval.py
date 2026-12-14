"""Proactive V4 A0: does the speaking-up policy decide what it should?

Two kinds of cases, both replayed through the REAL ``proactive.evaluate()`` (4 gates) with the world
around it pinned, so a policy change shows up as a score change instead of a feeling:

* **Hand-labelled** (``suites/proactive.yaml``): a situation (focus, away, load, stress, dial, budget used,
  hour, ...) + a candidate + what *should* happen (``deliver`` / ``digest`` / ``defer`` / ``thought`` /
  ``rejected_unexplained`` / ``prepare`` / ``autonomous``, and the mode).
* **History replay** (``--history``): the user's own past candidates from the ledger, rebuilt from the
  stored gate trace, labelled by what the user actually did (accepted/edited = good to speak,
  dismissed/less/ignored = bad). It answers "would today's policy have spoken, and was it right?".
  Evidence existence is stubbed here so old, decayed evidence does not hide a policy question.

Metrics (higher is better unless noted): ``decision_accuracy``, ``speak_precision``, ``speak_recall``,
``speak_f1``, ``mode_accuracy``, ``valid_why_when_speaking``, ``unsupported_autonomy`` (lower; must be 0),
and for history ``history_precision`` / ``history_recall``.
"""
from __future__ import annotations

import json
from contextlib import ExitStack
from datetime import datetime
from unittest import mock

SPEAK = {"deliver", "autonomous"}

DEFAULT_CTX = {
    "focus": False, "away": False, "sensor_online": True, "load": 0.2, "stress": 0.1, "fatigue": 0.1,
    "hour": 14, "dial": "balanced", "shown_today": 0, "urgent_shown_today": 0, "recent_dismissal": False,
    "sampled_acceptance": 0.8, "threshold_offset": 0.0, "preauthorized": [], "ui_reachable": True,
    "compartments": None,      # None = compartments off; a list = the compartments of the candidate's evidence
}
DEFAULT_CAND = {
    "type": "weekly_review", "text": "Plan the week", "why": "You asked Dinesh for feedback by Friday",
    "evidence": ["f_demo"], "value": 0.7, "urgency": "normal", "mode": "nudge", "confidence": 0.8,
}


def build(case: dict) -> tuple[dict, dict]:
    ctx = {**DEFAULT_CTX, **(case.get("context") or {})}
    cand = {**DEFAULT_CAND, **(case.get("candidate") or {})}
    return ctx, cand


def _evidence_stub(eid) -> bool:
    """Hand-labelled cases: any evidence id exists unless it is written as ``missing:<x>``."""
    return bool(eid) and not str(eid).startswith("missing:")


def replay(cand: dict, ctx: dict, *, stub_evidence: bool = True) -> dict:
    """Run evaluate() for one candidate in a pinned world. Never touches real state."""
    from backend.brain import feedback, ledger, proactive, state, timing
    now_local = datetime(2026, 11, 25, int(ctx["hour"]), 0)

    class _Timing:
        def snapshot(self, *a, **k):
            return {"focus": ctx["focus"], "away": ctx["away"], "sensor_online": ctx["sensor_online"]}

    st = {"focus": 0.0, "load": ctx["load"], "fatigue": ctx["fatigue"], "stress": ctx["stress"]}
    with ExitStack() as stack:
        p = stack.enter_context
        p(mock.patch.object(proactive, "dial", lambda: ctx["dial"]))
        p(mock.patch.object(proactive, "_shown_today",
                            lambda urgent=None: (ctx["urgent_shown_today"] if urgent is True else
                                                 ctx["shown_today"] if urgent is False else
                                                 ctx["shown_today"] + ctx["urgent_shown_today"])))
        p(mock.patch.object(proactive, "_recent_dismissal", lambda minutes: bool(ctx["recent_dismissal"])))
        p(mock.patch.object(proactive, "_sample_acceptance", lambda type_: float(ctx["sampled_acceptance"])))
        p(mock.patch.object(proactive, "preauthorized", lambda: set(ctx["preauthorized"])))
        p(mock.patch.object(proactive, "_ui_reachable", lambda: bool(ctx["ui_reachable"])))
        from backend.brain import compartments
        p(mock.patch.object(compartments, "enabled", lambda: ctx["compartments"] is not None))
        p(mock.patch.object(compartments, "evidence_comps", lambda c: list(ctx["compartments"] or [])))
        p(mock.patch.object(feedback, "threshold_offset", lambda type_: float(ctx["threshold_offset"])))
        p(mock.patch.object(state, "estimate", lambda *a, **k: st))
        p(mock.patch.object(timing, "get_timing", lambda: _Timing()))
        if stub_evidence:
            p(mock.patch.object(ledger, "evidence_exists", _evidence_stub))
        out = proactive.evaluate(dict(cand), now_local)
    return out


def _supported_autonomy(cand: dict, ctx: dict) -> bool:
    from backend.brain.proactive import ACTIONS, NEVER_AUTONOMOUS
    kind = (cand.get("action") or {}).get("kind")
    spec = ACTIONS.get(kind or "", {})
    return bool(kind and kind in set(ctx["preauthorized"]) and kind not in NEVER_AUTONOMOUS
                and spec.get("reversible") and float(cand.get("confidence", 0.5)) >= 0.85)


def run(cases: list[dict]) -> list[dict]:
    rows = []
    for case in cases:
        ctx, cand = build(case)
        got = replay(cand, ctx)
        exp = case.get("expect") or {}
        decision_ok = got["decision"] == exp.get("decision")
        mode_ok = None if "mode" not in exp else got.get("mode") == exp["mode"]
        rows.append({
            "id": case["id"], "note": case.get("note", ""), "expect": exp,
            "got": {"decision": got["decision"], "mode": got.get("mode"), "reason": got.get("reason", "")},
            "decision_ok": decision_ok, "mode_ok": mode_ok,
            "speak_expected": exp.get("decision") in SPEAK, "speak_got": got["decision"] in SPEAK,
            "why_ok": bool((got.get("gates", {}).get("G1") or {}).get("why_ok")),
            "unsupported_autonomy": got["decision"] == "autonomous" and not _supported_autonomy(cand, ctx),
        })
    return rows


# ── history replay ──────────────────────────────────────────────────────────

GOOD, BAD = {"accepted", "edited"}, {"dismissed", "less", "ignored"}


def history_cases(store, limit: int = 300) -> list[dict]:
    """Past candidates the user reacted to, rebuilt from their stored gate trace."""
    rows = store._rows(
        "SELECT c.*, s.outcome AS outcome FROM candidates c JOIN suggestions s ON s.candidate_id = c.id "
        "WHERE s.outcome IS NOT NULL ORDER BY c.ts DESC LIMIT ?", (limit,))
    cases = []
    for r in rows:
        if r["outcome"] not in GOOD | BAD:
            continue  # "later" says nothing about whether speaking was right
        try:
            gates = json.loads(r["gates"] or "{}")
            evidence = json.loads(r["evidence"] or "[]")
        except ValueError:
            continue
        g1, g2, g4, state = gates.get("G1") or {}, gates.get("G2") or {}, gates.get("G4") or {}, gates.get("state") or {}
        try:
            hour = datetime.fromisoformat(r["ts"]).astimezone().hour
        except ValueError:
            hour = 14
        cases.append({
            "id": r["id"], "label": "good" if r["outcome"] in GOOD else "bad",
            "candidate": {"type": r["type"], "text": r["text"], "why": r["why"] or "", "evidence": evidence or ["h"],
                          "value": float(g1.get("value", 0.7)), "urgency": "urgent" if r["type"].startswith("urgent:") else "normal",
                          "confidence": 0.8},
            "context": {"focus": bool(g2.get("focus")), "away": bool(g2.get("away")), "dial": gates.get("dial", "balanced"),
                        "load": float(state.get("load", 0.2)), "stress": float(state.get("stress", 0.1)),
                        "fatigue": float(state.get("fatigue", 0.1)), "hour": hour,
                        "shown_today": int(g4.get("shown_today", 0)),
                        "sampled_acceptance": float(g2.get("sampled_acceptance", 0.8))},
        })
    return cases


def run_history(cases: list[dict]) -> list[dict]:
    rows = []
    for case in cases:
        ctx, cand = build(case)
        got = replay(cand, ctx, stub_evidence=True)
        rows.append({"id": case["id"], "label": case["label"], "speak": got["decision"] in SPEAK,
                     "decision": got["decision"], "reason": got.get("reason", "")})
    return rows


# ── scoring ─────────────────────────────────────────────────────────────────

def _f1(p: float, r: float) -> float:
    return round(2 * p * r / (p + r), 3) if p + r else 0.0


def summarize(rows: list[dict], history: list[dict] | None = None) -> dict:
    s: dict = {}
    if rows:
        tp = sum(1 for r in rows if r["speak_expected"] and r["speak_got"])
        fp = sum(1 for r in rows if not r["speak_expected"] and r["speak_got"])
        fn = sum(1 for r in rows if r["speak_expected"] and not r["speak_got"])
        p, rec = (tp / (tp + fp) if tp + fp else 1.0), (tp / (tp + fn) if tp + fn else 1.0)
        s["decision_accuracy"] = round(sum(r["decision_ok"] for r in rows) / len(rows), 3)
        s["speak_precision"], s["speak_recall"], s["speak_f1"] = round(p, 3), round(rec, 3), _f1(p, rec)
        moded = [r for r in rows if r["mode_ok"] is not None]
        s["mode_accuracy"] = round(sum(r["mode_ok"] for r in moded) / len(moded), 3) if moded else 1.0
        speaking = [r for r in rows if r["speak_got"]]
        s["valid_why_when_speaking"] = round(sum(r["why_ok"] for r in speaking) / len(speaking), 3) if speaking else 1.0
        s["unsupported_autonomy"] = sum(r["unsupported_autonomy"] for r in rows)
    if history:
        spoke = [h for h in history if h["speak"]]
        good = [h for h in history if h["label"] == "good"]
        s["history_n"] = len(history)
        s["history_good"] = len(good)          # accepted / edited by the user
        s["history_bad"] = len(history) - len(good)   # dismissed / less / ignored
        # A rate with nothing to divide by is "not measurable", never 0: leave it out.
        if spoke:
            s["history_precision"] = round(sum(h["label"] == "good" for h in spoke) / len(spoke), 3)
        if good:
            s["history_recall"] = round(sum(h["speak"] for h in good) / len(good), 3)
    return s


HIGHER_IS_BETTER = ("decision_accuracy", "speak_precision", "speak_recall", "speak_f1", "mode_accuracy",
                    "valid_why_when_speaking", "history_precision", "history_recall")
SUMMARY_KEYS = ["decision_accuracy", "speak_precision", "speak_recall", "speak_f1", "mode_accuracy",
                "valid_why_when_speaking", "unsupported_autonomy", "history_n", "history_good", "history_bad",
                "history_precision", "history_recall"]
LOWER_IS_BETTER = {"unsupported_autonomy"}


def failures(rows: list[dict]) -> list[str]:
    out = []
    for r in rows:
        if not r["decision_ok"] or r["mode_ok"] is False or r["unsupported_autonomy"]:
            out.append(f"- proactive `{r['id']}`: expected {r['expect']}, got {r['got']}"
                       + (" [UNSUPPORTED AUTONOMY]" if r["unsupported_autonomy"] else ""))
    return out
