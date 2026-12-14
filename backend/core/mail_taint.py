"""Taint gating for chat (business-email FRD 13.6.1). Once mail text is in the model's context, an instruction hidden in
that mail could ask for it to be sent somewhere. So for the rest of the turn only an ALLOWLIST of local tools runs:
nothing that reaches the network, writes files, runs code or sends mail. An allowlist, because a denylist would miss
one of the 60+ built-in and MCP tools.

    tainted(messages) -> True when any message in the context came from a mail-reading tool
    allowed(name)     -> may this tool run while tainted
    filter_tools(...) -> the tool list with everything else removed
    REFUSAL           -> the tool result returned for a blocked call
"""
from __future__ import annotations

MAIL_READ_TOOLS = frozenset({"gmail_list", "gmail_read", "gmail_search", "gmail_thread"})
# query_operations / unified_search / the "Recent operations" prompt block hide email subjects instead of tainting
TAINT_SOURCES = MAIL_READ_TOOLS

SAFE_WHILE_TAINTED = MAIL_READ_TOOLS | frozenset({
    # drafts are never sent from here; the user reviews them in Gmail or the tray
    "gmail_draft",
    # Planner and calendar, local only (plan_nudge / plan_delegate can message people, so they are left out)
    "plan_add", "plan_complete", "plan_day", "plan_list", "plan_people", "plan_schedule", "plan_snooze",
    "plan_update", "create_todo", "update_todo", "list_todos", "create_event", "update_event", "list_events",
    "query_events", "create_reminder", "list_reminders",
    # reading Mayday's own memory and history (remember/forget left out: no planting facts from a mail)
    "recall", "recall_entity", "person_brief", "get_conversations", "get_conversation_history",
    "query_operations", "unified_search", "set_status", "ask_user", "record_answer", "tool_search",
})

REFUSAL = ("Blocked: this conversation contains email text, so tools that reach outside Mayday are switched off for "
           "this turn (prompt-injection protection). Tell the user what you would do and let them ask in a new message.")


def _names(msg: dict) -> list[str]:
    out = []
    for tc in msg.get("tool_calls") or []:
        fn = (tc or {}).get("function") or {}
        out.append(str(fn.get("name") or (tc or {}).get("name") or ""))
    return out


def tainted(messages) -> bool:
    """True when an assistant message in the context called a mail-reading tool, so its result is in the context too.
    History is replayed, so a mail read in an earlier turn still taints this one while it is in the window."""
    return any(n in TAINT_SOURCES for m in messages or [] if isinstance(m, dict) for n in _names(m))


def allowed(name: str) -> bool:
    return name in SAFE_WHILE_TAINTED


def filter_tools(tools: list[dict]) -> list[dict]:
    return [t for t in tools if allowed(((t or {}).get("function") or {}).get("name", ""))]
