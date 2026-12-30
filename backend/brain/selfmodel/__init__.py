"""Mayday's self-model: a grounded, evidence-backed record of what it did, can do, how it changed and
how well it performs (plan: docs/plans/2026-12-21-mayday-self-model.md).

Rules: every self-statement cites a stored row; no claims of feelings or consciousness; read-only on the
repo; self events keep tool names, argument keys, ids and outcomes, never argument values or content.
"""
from __future__ import annotations

from datetime import datetime, timezone

from backend.core.config import load_config

SUBJECT = "self"
NO_FEELINGS = ("Describe yourself only through recorded facts and behaviour. "
               "Never claim feelings, emotions or consciousness.")

_DEFAULTS = {"enabled": True, "min_calls": 10, "strong_rate": 0.95, "weak_rate": 0.70, "window_days": 30,
             "gate_tools": ["gmail_send", "gmail_reply", "delete_file", "send_telegram"], "gate_rate": 0.80,
             "repo_path": ".", "status_log": "docs/status-log.md",
             "instance": "", "peer_url": ""}  # set both on a second machine to push its self events to the main one


def _cfg() -> dict:
    c = load_config().get("self_model") or {}
    out = {**_DEFAULTS, **{k: v for k, v in c.items() if v is not None}}
    for k in ("min_calls", "window_days"):
        out[k] = int(out[k])
    for k in ("strong_rate", "weak_rate", "gate_rate"):
        out[k] = float(out[k])
    out["gate_tools"] = list(out["gate_tools"] or [])
    out["enabled"] = bool(out["enabled"])
    return out


def _store():
    """The SQLite BrainStore, or None (json backend / not ready)."""
    try:
        from backend.memory.knowledge_graph import get_graph
        return get_graph()._store
    except Exception:
        return None


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def to_utc(ts: str) -> str:
    """Stored timestamps are compared as strings, so they must all share one offset (UTC)."""
    d = datetime.fromisoformat(ts)
    return (d if d.tzinfo else d.astimezone()).astimezone(timezone.utc).isoformat()
