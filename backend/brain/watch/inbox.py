"""The watch log: one row per event Mayday looked at, with the decision it reached.

Only what Mayday needs to explain itself is kept: the kind, a few extracted entities (title, time, sender name)
and a one-line summary. The message body is used for understanding and then dropped.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

_SCHEMA = """
CREATE TABLE IF NOT EXISTS watch_events (
    id TEXT PRIMARY KEY, ts TEXT NOT NULL, source TEXT NOT NULL, ref TEXT, kind TEXT NOT NULL,
    entities TEXT NOT NULL DEFAULT '{}', summary TEXT, decision TEXT NOT NULL DEFAULT 'pending',
    reason TEXT, candidate_id TEXT, compartment TEXT);
CREATE INDEX IF NOT EXISTS idx_watch_ts ON watch_events(ts);
CREATE INDEX IF NOT EXISTS idx_watch_ref ON watch_events(source, ref);
"""

# decisions: ignored (looked, nothing to do) | suggested (a suggestion was shown) | held (a suggestion was
# made but waits or was kept back by a gate) | handled (another feature already acted on it: a reply in chat,
# a notification, a follow-up check-in) | pending (not decided yet)
DECISIONS = ("ignored", "suggested", "held", "handled", "pending")


def _store():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()._store


def observe(source: str, kind: str, entities: dict | None = None, summary: str = "", ref: str | None = None,
            compartment: str | None = None) -> dict:
    """Record an event. The same (source, ref) is only recorded once: the row comes back with ``duplicate``."""
    store = _store()
    if ref:
        rows = store._rows("SELECT * FROM watch_events WHERE source=? AND ref=?", (source, ref))
        if rows:
            return {**rows[0], "duplicate": True}
    row = {"id": "w_" + uuid.uuid4().hex[:12], "ts": datetime.now(timezone.utc).isoformat(), "source": source,
           "ref": ref, "kind": kind, "entities": json.dumps(entities or {}, ensure_ascii=False),
           "summary": (summary or "")[:240], "decision": "pending", "reason": "", "candidate_id": None,
           "compartment": compartment}
    store._insert("watch_events", row)
    return row


def decide(event_id: str, decision: str, reason: str = "", candidate_id: str | None = None) -> None:
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {DECISIONS}")
    store = _store()
    with store._lock:
        store._conn.execute("UPDATE watch_events SET decision=?, reason=?, candidate_id=? WHERE id=?",
                            (decision, reason[:200], candidate_id, event_id))


def recent(limit: int = 50) -> list[dict]:
    rows = _store()._rows("SELECT * FROM watch_events ORDER BY ts DESC LIMIT ?", (max(1, min(int(limit), 200)),))
    for r in rows:
        r["entities"] = json.loads(r["entities"] or "{}")
    return rows


def day_line(since_iso: str) -> dict:
    """Counts since a moment (usually local midnight as UTC): 'Watched 63 - acted on 4 - ignored 59'."""
    rows = _store()._rows("SELECT decision, COUNT(*) AS n FROM watch_events WHERE ts >= ? GROUP BY decision",
                          (since_iso,))
    by = {r["decision"]: r["n"] for r in rows}
    total = sum(by.values())
    return {"watched": total, "suggested": by.get("suggested", 0), "held": by.get("held", 0),
            "handled": by.get("handled", 0), "ignored": by.get("ignored", 0), "pending": by.get("pending", 0),
            "line": f"Watched {total} - suggested {by.get('suggested', 0)} - handled {by.get('handled', 0)} "
                    f"- held back {by.get('held', 0)} - ignored {by.get('ignored', 0)}"}
