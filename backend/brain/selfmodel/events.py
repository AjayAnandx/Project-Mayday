"""The self_events stream: one row per thing Mayday did, learned or became.

Privacy: tool rows keep the tool name, argument KEYS and the outcome; argument values, message bodies
and email content are never stored.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime

from backend.brain.selfmodel import _cfg, _store, now_utc, to_utc

logger = logging.getLogger(__name__)

KINDS = ("tool_call", "action", "suggestion", "lesson", "capability_added", "capability_removed",
         "model_change", "code_change", "milestone")
_IMPORTANCE = {"action": 5, "suggestion": 4, "lesson": 6, "capability_added": 7, "capability_removed": 7,
               "model_change": 8, "code_change": 5, "milestone": 6}


def importance_for(kind: str, ok: bool | None) -> int:
    if kind == "tool_call":
        return 2 if ok in (True, None) else 6
    return _IMPORTANCE.get(kind, 3)


def record(kind: str, summary: str, source: str, *, ts: str | None = None, tool: str | None = None,
           ok: bool | None = None, conversation_id: str | None = None, model: str | None = None) -> bool:
    """Insert one event; False when disabled, no store, or (source, kind) was already recorded."""
    if kind not in KINDS or not _cfg()["enabled"]:
        return False
    st = _store()
    if st is None:
        return False
    with st._lock:
        cur = st._conn.execute(
            "INSERT OR IGNORE INTO self_events(ts, kind, summary, importance, source, tool, ok, conversation_id, model)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (to_utc(ts) if ts else now_utc(), kind, summary[:500], importance_for(kind, ok), source, tool,
             None if ok is None else int(bool(ok)), conversation_id, model))
    return cur.rowcount == 1


def _error_class(result) -> str:
    """'AuthError: token expired for x@y' -> 'AuthError'. Only text up to the first ':' (no values)."""
    text = str(result or "").strip().splitlines()[0] if str(result or "").strip() else ""
    head = text.split(":", 1)[0].strip()
    return re.sub(r"[^\w .-]", "", head)[:80]


def record_tool_calls(conv_id: str, tool_calls_log: list[dict], model: str = "", channel: str = "") -> int:
    ts = now_utc()
    n = 0
    for i, c in enumerate(tool_calls_log or []):
        if c.get("held") or c.get("cached") or c.get("auto_injected") or str(c.get("result", "")).startswith("[Stuck"):
            continue  # not a real execution (or a stuck-guard repeat of one): keeps reliability honest
        tool = (c.get("function") or {}).get("name") or c.get("name") or "?"
        args = c.get("args") if isinstance(c.get("args"), dict) else {}
        ok = not c.get("is_error") and not c.get("error")
        summary = f"I called {tool} ({', '.join(sorted(args))}) — " + ("ok" if ok else "failed")
        if not ok:
            err = _error_class(c.get("result"))
            if err:
                summary += f": {err}"
        if channel and channel != "web":
            summary += f" (via {channel})"
        n += record("tool_call", summary, f"tool:{conv_id}:{ts}:{i}", ts=ts, tool=tool, ok=ok,
                    conversation_id=conv_id or None, model=model or None)
    return n


def _has_table(st, name: str) -> bool:
    return bool(st._rows("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))


def ingest_ledger(now: datetime | None = None) -> int:
    """Copy new ledger rows (actions, answered suggestions, active lessons) into self_events.
    One cursor per table, on the column that changes when the row becomes relevant."""
    st = _store()
    if st is None or not _cfg()["enabled"]:
        return 0
    try:
        cur = json.loads(st.get_meta("self_ingest_cursor") or "{}")
    except ValueError:
        cur = {}
    n = 0
    plan = (("actions", "ts", "SELECT id, ts AS t, mode, type, why FROM actions WHERE ts > ? ORDER BY ts"),
            ("suggestions", "outcome_at", "SELECT id, outcome_at AS t, type, text, outcome FROM suggestions "
                                          "WHERE outcome IS NOT NULL AND outcome_at > ? ORDER BY outcome_at"),
            ("lessons", "updated_at", "SELECT id, updated_at AS t, lesson FROM lessons WHERE status='active' "
                                      "AND updated_at > ? ORDER BY updated_at"))
    for table, _, sql in plan:
        if not _has_table(st, table):
            continue
        for r in st._rows(sql, (cur.get(table, ""),)):
            if table == "actions":
                summary = f"I did {r['type']} ({r['mode']}): {r['why'] or ''}".strip()
                kind = "action"
            elif table == "suggestions":
                summary = f"I suggested {r['type']} and you {r['outcome']} it"
                kind = "suggestion"
            else:
                summary = f"I learned: {r['lesson']}"
                kind = "lesson"
            n += record(kind, summary, f"{table}:{r['id']}", ts=r["t"])
            cur[table] = max(cur.get(table, ""), r["t"] or "")
    st.set_meta("self_ingest_cursor", json.dumps(cur))
    return n


def list_events(since: str | None = None, kind: str | None = None, limit: int = 200,
                kinds: tuple[str, ...] | None = None, until: str | None = None, ascending: bool = False) -> list[dict]:
    st = _store()
    if st is None:
        return []
    where, args = [], []
    if since:
        where.append("ts >= ?"); args.append(since)
    if until:
        where.append("ts < ?"); args.append(until)
    if kind:
        where.append("kind = ?"); args.append(kind)
    if kinds:
        where.append(f"kind IN ({','.join('?' for _ in kinds)})"); args.extend(kinds)
    sql = "SELECT * FROM self_events" + (" WHERE " + " AND ".join(where) if where else "")
    sql += f" ORDER BY ts {'ASC' if ascending else 'DESC'}, id {'ASC' if ascending else 'DESC'} LIMIT ?"
    return st._rows(sql, (*args, max(1, min(int(limit), 5000))))


def redact_source(source_prefix: str) -> int:
    """Forgetting: blank the summary of events that came from a forgotten record."""
    st = _store()
    if st is None or not source_prefix:
        return 0
    with st._lock:
        # exact source or a ':'-child of it, so "actions:a1" never hits "actions:a10"
        cur = st._conn.execute("UPDATE self_events SET summary='[redacted]' WHERE summary != '[redacted]' "
                               "AND (source = ? OR substr(source, 1, ?) = ?)",
                               (source_prefix, len(source_prefix) + 1, source_prefix + ":"))
    return cur.rowcount or 0
