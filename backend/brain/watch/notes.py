"""Non-mail watchers: log an event that reached Mayday and that another feature already handled (or that was
deliberately left alone), so "what did Mayday see?" has one complete answer.

    note(source, kind, summary, entities=..., decision="handled", reason=..., ref=...)

It never changes behaviour and never raises: it is called from inside Telegram, the research flow, the dev-server
monitor, the commute guard, the Planner alert loop and the follow-up scan. Message CONTENT is never logged, only the
fact that something arrived (and, for Telegram, its length).
"""
from __future__ import annotations

import logging

from backend.core.config import load_config

logger = logging.getLogger(__name__)


def _enabled() -> bool:
    c = ((load_config().get("brain") or {}).get("watch")) or {}
    return bool(c.get("enabled", True)) and bool(c.get("others", True))


def note(source: str, kind: str, summary: str, *, entities: dict | None = None, decision: str = "handled",
         reason: str = "", ref: str | None = None) -> dict | None:
    """Record one event with its decision. The same (source, ref) is only recorded once. Returns the row, or None."""
    try:
        if not _enabled():
            return None
        from backend.brain import compartments
        from backend.brain.watch import inbox
        event = inbox.observe(source, kind, entities or {}, summary, ref=ref, compartment=compartments.classify(summary))
        if event.get("duplicate"):
            return None
        inbox.decide(event["id"], decision, reason)
        return event
    except Exception as e:          # watching must never break what is being watched
        logger.debug("watch note failed (%s/%s): %s", source, kind, e)
        return None
