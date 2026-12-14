"""A6 explainability: turn a suggestion's evidence ids and gate trace into something a person can read.

    evidence_label(eid) -> {"id", "kind", "label"}     "f_ab12" -> "you takes 25 mg of medicine X"
    gate_summary(gates, decision, reason) -> [str]     the stored gate trace as plain sentences

Both only describe what is already stored; they never decide anything, and they never raise.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# evidence id prefix -> (kind shown to the user, table, id is prefixed in the table, columns, how to join them)
_TABLES = {"f_": ("fact", "facts", False, ("predicate", "object")),
           "e_": ("conversation summary", "episodes", False, ("day", "summary")),
           "c_": ("promise", "commitments", False, ("text",)),
           "i:": ("goal", "intents", True, ("goal",)),
           "s:": ("activity", "signals", True, ("kind", "ts")),
           "w:": ("email", "watch_events", True, ("summary",))}


def _clean(text: str, limit: int = 70) -> str:
    from backend.memory.sensitivity import redact
    text = " ".join(str(text or "").replace("_", " ").split())
    return redact(text)[:limit]


def evidence_label(eid: str) -> dict:
    eid = str(eid or "")
    out = {"id": eid, "kind": "note", "label": eid}
    try:
        from backend.memory.knowledge_graph import get_graph
        store = get_graph()._store
        for prefix, (kind, table, strip, cols) in _TABLES.items():
            if eid.startswith(prefix) and store is not None:
                rows = store._rows(f"SELECT {', '.join(cols)} FROM {table} WHERE id=?",
                                   (eid[len(prefix):] if strip else eid,))
                if rows:
                    out.update(kind=kind, label=_clean(" ".join(str(rows[0][c] or "") for c in cols)))
                return out
        if eid.startswith("p:"):
            from backend.core.planner_store import get_planner
            item = get_planner().get_item(eid[2:]) or {}
            out.update(kind="planner " + str(item.get("kind") or "item"), label=_clean(item.get("title") or eid))
        elif eid.startswith("conv:"):
            from backend.core.data_store import get_store
            conv = get_store().get_conversation(eid[5:]) or {}
            out.update(kind="conversation", label=_clean(conv.get("title") or "an earlier chat"))
        elif ":" in eid:                                  # graph node ids carry their label ("person:Dad")
            kind, label = eid.split(":", 1)
            out.update(kind=kind, label=_clean(label))
    except Exception as e:
        logger.debug("evidence label for %r failed: %s", eid, e)
    return out


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def gate_summary(gates: dict, decision: str = "", reason: str = "") -> list[str]:
    """The stored gate trace (candidates.gates) as short plain sentences, in the order the gates ran."""
    gates = gates or {}
    out: list[str] = []
    g0 = gates.get("G0") or {}
    if g0.get("blocked"):
        out.append(f"Held back: a {g0.get('compartment')} suggestion can't draw on {' / '.join(g0['blocked'])} material.")
    elif g0.get("compartment") in ("health", "finance"):
        out.append("Private topic: shown only inside Mayday, never by e-mail or on the cloud model.")
    g1 = gates.get("G1") or {}
    if _num(g1.get("value")) and _num(g1.get("threshold")):
        v, t = g1["value"], g1["threshold"]
        out.append(f"Worth showing: scored {v:.2f} against a bar of {t:.2f}." if v >= t
                   else f"Not worth interrupting for: scored {v:.2f}, the bar was {t:.2f}.")
    if g1.get("why_ok") is False:
        out.append("Its reason wasn't specific enough to show.")
    g2 = gates.get("G2") or {}
    if g2.get("ui_reachable") is False:
        out.append("No Mayday window was open, so it waited.")
    if g2.get("focus"):
        out.append("You were in deep focus, so it waited.")
    elif g2.get("away"):
        out.append("You were away, so it waited.")
    elif "focus" in g2 and decision in ("deliver", "autonomous"):
        out.append("You were free to be interrupted.")
    if _num(g2.get("sampled_acceptance")):
        out.append(f"From how you reacted to this kind before, a {g2['sampled_acceptance']:.0%} chance you'd welcome it.")
    g3 = gates.get("G3") or {}
    if g3.get("downgraded"):
        out.append(f"Lowered to a plain suggestion ({g3['downgraded']}).")
    g4 = gates.get("G4") or {}
    if _num(g4.get("budget")) and _num(g4.get("shown_today")):
        out.append(f"{g4['shown_today']} of {g4['budget']} suggestions used today.")
    if gates.get("dial"):
        out.append(f"Proactivity setting: {gates['dial']}.")
    if reason:
        out.append(f"Final reason: {reason}.")
    return out
