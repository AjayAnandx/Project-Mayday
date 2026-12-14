"""A6 privacy compartments (design: docs/a6-compartments-design.md). Phase 1: the rules, no enforcement yet.

Every item that can become evidence belongs to one of five compartments. This module only DECIDES:

    classify(text, hint=...)        -> compartment      keyword rules; two matches -> the more restrictive
    resolve([evidence comps])       -> {compartment, blocked}   a suggestion takes the most restrictive evidence
    can_feed(evidence, suggestion)  -> bool             the may-feed matrix
    channel_ok(comp, channel)       -> bool             toast / chip / tray / digest_text / telegram / voice
    allow_cloud(text=, compartment=) -> bool            may this text go to the cloud worker model?
    filter_for_prompt(items, ...)   -> items            drop what may not inform a prompt for a compartment

    backfill(store, apply=False)    -> report          label existing rows; ``python -m backend.brain.compartments``

Callers (proactive G0, prompt builders, delivery paths) check ``enabled()`` themselves. The classifier
fails CLOSED: any error gives ``health``, so a bug makes Mayday quieter, never leakier.
Config: ``brain.compartments`` (config.yaml). User keywords ADD to the defaults; they never replace them.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Callable, Iterable

from backend.core.config import load_config

logger = logging.getLogger(__name__)

# least -> most restrictive. A tie between two matches goes to the later one.
ORDER = ("work", "personal", "family", "finance", "health")
FAIL_CLOSED = "health"

DEFAULT_KEYWORDS = {
    "health": ["doctor", r"dr\.?", "hospital", "clinic", "prescription", "medicine", "medication", "tablets?",
               r"\d+\s?mg", "dosage", "symptoms?", "diagnos\\w+", "surgery", "dentist", "therapy", "therapist",
               "blood (?:pressure|test|sugar)", "allerg\\w+", "vaccin\\w+", "physiotherapy"],
    "finance": ["salary", "invoice", "emi", "loan", "mortgage", "bank", "credit card", "debit card", "tax", "gst",
                "itr", "mutual funds?", "sip", "insurance", "upi",
                # "set a budget" in a trip plan is not finance; a budget or expense WITH an amount is
                r"budget (?:of |is |for )?(?:rs\.?|₹|\$|inr|usd)\s?\d+", r"expenses? (?:of |is )?(?:rs\.?|₹|\$|inr|usd)\s?\d+",
                "expense (?:claim|report)"],
    "family": ["mom", "mum", "mother", "dad", "father", "parents?", "brother", "sister", "wife", "husband", "son",
               "daughter", "kids?", "grandma", "grandpa", "family"],
    "work": ["client", "standup", "sprint", "stakeholder", "deployment", "quarterly"],
}

# evidence compartment -> suggestion compartments it may inform
DEFAULT_MAY_FEED = {
    "work": ["work", "personal"],
    "personal": ["work", "personal", "family"],
    "family": ["personal", "family"],
    "health": ["health"],
    "finance": ["finance"],
}
CHANNELS = ("toast", "chip", "tray", "digest_text", "telegram", "voice")
_LOCAL_ONLY = ("toast", "chip", "tray")
DEFAULT_CHANNELS = {c: list(CHANNELS) for c in ("work", "personal", "family")}
DEFAULT_CHANNELS.update({c: list(_LOCAL_ONLY) for c in ("health", "finance")})
DEFAULT_CLOUD = {"work": True, "personal": True, "family": True, "health": False, "finance": False}


def _cfg() -> dict:
    c = (load_config().get("brain", {}) or {}).get("compartments", {}) or {}
    rules = c.get("rules") or {}
    kw = {k: list(v) + list((rules.get(k) or {}).get("keywords") or []) for k, v in DEFAULT_KEYWORDS.items()}
    lists = {k: [str(x).lower() for x in ((rules.get(k) or {}).get("planner_lists") or [])] for k in ORDER}
    lists["work"] = lists["work"] or ["work"]
    return {"enabled": bool(c.get("enabled", False)), "default": c.get("default", "personal"),
            "keywords": kw, "planner_lists": lists,
            "may_feed": {**DEFAULT_MAY_FEED, **(c.get("may_feed") or {})},
            "channels": {**DEFAULT_CHANNELS, **(c.get("channels") or {})},
            "cloud": {**DEFAULT_CLOUD, **(c.get("cloud") or {})}}


def enabled() -> bool:
    try:
        return _cfg()["enabled"]
    except Exception:
        return False


def rank(comp: str) -> int:
    """Higher = more restrictive. Unknown names rank as the most restrictive (fail closed)."""
    return ORDER.index(comp) if comp in ORDER else len(ORDER)


def restrictive(*comps: str) -> str:
    return max(comps, key=rank) if comps else _cfg()["default"]


def classify_matched(text: str = "", hint: Iterable[str] | None = None,
                     planner_list: str | None = None) -> tuple[str, bool]:
    """(compartment, a rule matched). ``matched`` False means the item simply fell to the default: it is
    what the "Needs a label" queue lists. ``hint``: compartments inherited from where the item came from."""
    try:
        cfg = _cfg()
        found = [h for h in (hint or []) if h in ORDER]
        pl = (planner_list or "").strip().lower()
        found += [c for c, names in cfg["planner_lists"].items() if pl and pl in names]
        low = (text or "").lower()
        for comp, words in cfg["keywords"].items():
            if any(re.search(rf"\b(?:{w})\b" if not w.startswith(r"\d") else w, low) for w in words):
                found.append(comp)
        return (restrictive(*found), True) if found else (cfg["default"], False)
    except Exception as e:  # fail closed
        logger.warning("compartment classify failed, treating as %s: %s", FAIL_CLOSED, e)
        return FAIL_CLOSED, True


def classify(text: str = "", hint: Iterable[str] | None = None, planner_list: str | None = None) -> str:
    """Compartment for an item: keyword hits and hints combine to the most restrictive; nothing -> default."""
    return classify_matched(text, hint, planner_list)[0]


def can_feed(evidence: str, suggestion: str) -> bool:
    try:
        return suggestion in _cfg()["may_feed"].get(evidence, [])
    except Exception:
        return False


def resolve(evidence_comps: Iterable[str]) -> dict:
    """A suggestion's compartment is the most restrictive among its evidence. ``blocked`` lists the evidence
    compartments that may not inform it (non-empty means: do not deliver, log a thought)."""
    comps = [c for c in evidence_comps if c]
    comp = restrictive(*comps) if comps else _cfg()["default"]
    return {"compartment": comp, "blocked": sorted({c for c in comps if not can_feed(c, comp)}, key=rank)}


def channel_ok(compartment: str, channel: str) -> bool:
    try:
        return channel in _cfg()["channels"].get(compartment, [])
    except Exception:
        return False


def allow_cloud(text: str | None = None, compartment: str | None = None) -> bool:
    """May this text be sent to the cloud worker model? Pass the compartment if known, else the text is classified."""
    try:
        comp = compartment or classify(text or "")
        return bool(_cfg()["cloud"].get(comp, False))
    except Exception:
        return False


PRIVATE = ("health", "finance")


def chat_filter(block: str, message: str = "") -> str:
    """Line-level filter for context injected into a CHAT: health and finance lines are dropped unless the
    user's own message is about that compartment ("what did the doctor say?" may see health lines).
    A no-op while compartments are off."""
    if not block or not enabled():
        return block
    mine = classify(message)
    return "\n".join(l for l in block.split("\n") if classify(l) not in PRIVATE or classify(l) == mine)


def filter_for_prompt(items: Iterable[dict], for_compartment: str = "personal",
                      text_of: Callable[[dict], str] = lambda i: str(i.get("text") or i.get("object") or ""),
                      ) -> list[dict]:
    """Keep the items whose compartment may inform a prompt about ``for_compartment``. An item without a
    ``compartment`` is classified from its text."""
    out = []
    for it in items:
        comp = it.get("compartment") or classify(text_of(it))
        if can_feed(comp, for_compartment):
            out.append(it)
    return out


# ── evidence lookup (phase 3) ────────────────────────────────────────────────
# evidence id prefix -> (table, columns that hold its text). ids: fact f_*, episode e_*, commitment c_*,
# intent i:<id>, signal s:<id>. Planner (p:) and the rest are handled in code below.
_EVIDENCE_TABLES = {"f_": ("facts", ("predicate", "object", "quote"), False),
                    "e_": ("episodes", ("summary", "decisions", "open_loops"), False),
                    "c_": ("commitments", ("text", "quote"), False),
                    "i:": ("intents", ("goal", "implies"), True),
                    "s:": ("signals", ("kind",), True),
                    "w:": ("watch_events", ("kind", "summary"), True)}


def _of_evidence_id(eid: str) -> str:
    """Compartment of one evidence item: its stored label, else its text classified. A lookup that fails
    counts as the most restrictive compartment (fail closed)."""
    try:
        eid = str(eid or "")
        from backend.memory.knowledge_graph import get_graph
        store = get_graph()._store
        for prefix, (table, cols, strip) in _EVIDENCE_TABLES.items():
            if eid.startswith(prefix) and store is not None:
                key = eid[len(prefix):] if strip else eid
                rows = store._rows(f"SELECT compartment, {', '.join(cols)} FROM {table} WHERE id=?", (key,))
                if not rows:
                    return _cfg()["default"]
                return rows[0]["compartment"] or classify(" ".join(str(rows[0][c] or "") for c in cols))
        if eid.startswith("p:"):
            from backend.core.planner_store import get_planner
            it = get_planner().get_item(eid[2:]) or {}
            text = f"{it.get('title', '')} {it.get('notes', '')} {' '.join(it.get('tags') or [])}"
            return classify(text, planner_list=it.get("list"))
        if eid.startswith("conv:"):
            from backend.core.data_store import get_store
            conv = get_store().get_conversation(eid[5:]) or {}
            return classify(str(conv.get("title") or ""))   # title only: a whole chat is too much to scan here
        return classify(eid.split(":", 1)[-1])               # graph node ids carry their label ("person:Dinesh")
    except Exception as e:
        logger.warning("compartment lookup failed for %r, treating as %s: %s", eid, FAIL_CLOSED, e)
        return FAIL_CLOSED


def evidence_comps(candidate: dict) -> list[str]:
    """The compartments a candidate is built from: its own wording plus each piece of evidence."""
    # a generator that KNOWS the topic (a receipt is finance) says so; its wording alone might read as personal
    comps = [candidate.get("compartment") or classify(f"{candidate.get('text', '')} {candidate.get('why', '')}")]
    comps += [_of_evidence_id(e) for e in (candidate.get("evidence") or []) if e]
    return comps


# ── settings, labels and the "Needs a label" queue (phase 5) ─────────────────
_LABEL_TABLES = {"fact": ("facts", ("predicate", "object", "quote")),
                 "commitment": ("commitments", ("text", "quote")),
                 "intent": ("intents", ("goal", "implies")),
                 "episode": ("episodes", ("summary",))}


def _brain_store():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()._store


def paused() -> list[str]:
    """Compartments the user stopped collecting into (stored in brain.db meta). Fails closed: if the setting
    cannot be read, every compartment counts as paused rather than quietly collecting."""
    try:
        store = _brain_store()
        if store is None:
            return []
        return [c for c in json.loads(store.get_meta("compartments_paused") or "[]") if c in ORDER]
    except Exception as e:
        logger.warning("compartment pause setting unreadable, treating all as paused: %s", e)
        return list(ORDER)


def set_paused(comps: Iterable[str]) -> list[str]:
    keep = sorted({c for c in comps if c in ORDER}, key=rank)
    _brain_store()._set_meta("compartments_paused", json.dumps(keep))
    return keep


def is_paused(text: str) -> bool:
    p = paused()
    return bool(p) and classify(text) in p


def label_item(kind: str, item_id: str, compartment: str | None) -> bool:
    """Set an explicit label (it beats the rules everywhere). ``None`` clears it, back to classify-on-demand."""
    if kind not in _LABEL_TABLES or (compartment is not None and compartment not in ORDER):
        return False
    store = _brain_store()
    if store is None:
        return False
    table = _LABEL_TABLES[kind][0]
    with store._lock:
        cur = store._conn.execute(f"UPDATE {table} SET compartment=? WHERE id=?", (compartment, item_id))
    return cur.rowcount == 1


def needs_label(limit: int = 50) -> list[dict]:
    """Unlabelled items that no rule matched: what Mayday could not place, for the user to decide."""
    from backend.memory.sensitivity import redact
    store = _brain_store()
    out: list[dict] = []
    if store is None:
        return out
    for kind, (table, cols) in _LABEL_TABLES.items():
        for r in store._rows(f"SELECT id, {', '.join(cols)} FROM {table} WHERE compartment IS NULL LIMIT 500"):
            text = " ".join(str(r[c] or "") for c in cols)
            if not classify_matched(text)[1]:
                out.append({"kind": kind, "id": r["id"], "text": redact(text)[:140]})
                if len(out) >= limit:
                    return out
    return out


def overview() -> dict:
    """How many items sit in each compartment (explicit labels), and how many have none yet."""
    store = _brain_store()
    counts = {c: 0 for c in ORDER}
    unlabelled = 0
    if store is not None:
        for table, _cols in _LABEL_TABLES.values():
            for r in store._rows(f"SELECT compartment, COUNT(*) AS n FROM {table} GROUP BY compartment"):
                if r["compartment"] in counts:
                    counts[r["compartment"]] += r["n"]
                elif r["compartment"] is None:
                    unlabelled += r["n"]
    return {"counts": counts, "unlabelled": unlabelled}


# ── backfill (phase 2) ───────────────────────────────────────────────────────
# table -> columns whose text decides the label. ``signals`` is left out: their values are sanitised
# numbers and categories, and they get a label when the browser/clipboard sensors (A1) are built.
_TEXT_COLUMNS = {
    "facts": ("predicate", "object", "quote"),
    "episodes": ("summary", "decisions", "open_loops"),
    "commitments": ("text", "quote"),
    "intents": ("goal", "implies"),
    "candidates": ("text", "why"),
    "suggestions": ("text", "why"),
}
SAMPLES = 5


def backfill(store, apply: bool = False) -> dict:
    """Label every NULL row that a rule matches. A row no rule matches stays NULL (readers treat it as the
    default and it shows up in "Needs a label" for you to decide). A row that already has a label (an explicit
    choice or override) is never touched, so this is safe to re-run. Dry run unless ``apply``."""
    from backend.memory.sensitivity import redact
    report: dict = {"applied": False, "tables": {}}
    updates: list[tuple[str, str, str]] = []
    for table, cols in _TEXT_COLUMNS.items():
        counts: dict[str, int] = {c: 0 for c in ORDER}
        unmatched = 0
        samples: dict[str, list[str]] = {c: [] for c in ORDER if c != "personal"}
        for r in store._rows(f"SELECT id, {', '.join(cols)} FROM {table} WHERE compartment IS NULL"):
            text = " ".join(str(r[c] or "") for c in cols)
            comp, matched = classify_matched(text)
            if not matched:
                unmatched += 1       # no rule applies: stays unlabelled (read as the default) and joins "Needs a label"
                continue
            counts[comp] = counts.get(comp, 0) + 1
            updates.append((table, comp, r["id"]))
            if comp in samples and len(samples[comp]) < SAMPLES:
                samples[comp].append(redact(text)[:70])
        report["tables"][table] = {"counts": {c: n for c, n in counts.items() if n}, "unmatched": unmatched,
                                   "samples": samples}
    if apply and updates:
        with store._lock:
            for table, comp, rid in updates:
                store._conn.execute(f"UPDATE {table} SET compartment=? WHERE id=? AND compartment IS NULL", (comp, rid))
        report["applied"] = True
    return report


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Label existing brain.db rows with a privacy compartment (dry run by default).")
    ap.add_argument("--backfill", action="store_true", required=True)
    ap.add_argument("--apply", action="store_true", help="write the labels (back up first: python -m backend.brain.cli backup)")
    a = ap.parse_args(argv)
    from backend.memory.knowledge_graph import get_graph
    store = get_graph()._store
    if store is None:
        print("brain.db is not in use (memory.backend: json); nothing to label")
        return 1
    rep = backfill(store, apply=a.apply)
    print("APPLIED" if rep["applied"] else "DRY RUN (nothing written)")
    for table, t in rep["tables"].items():
        print(f"{table}: {t['counts'] or 'nothing to label'}; {t['unmatched']} matched no rule (left for 'Needs a label')")
        for comp, ex in t["samples"].items():
            for text in ex:
                print(f"   {comp:8} {text}")
    if not a.apply:
        print("Review the non-personal examples above. Re-run with --apply to write.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
