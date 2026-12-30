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
# Tools that put text from the open web into the context. They taint the rest of their own turn only
# (mail taints every turn while it is in history); while only web-tainted, more web reads stay allowed.
# shortcut: an injected page stays in history for later turns, which are not gated. Kept on purpose: the website
# build flow researches the web and then calls cc_task in the same chat, so persisting web taint would block every
# build. The code-running path is closed instead by needs_approval (no inline code, no unknown npx/pip packages run
# unasked). Extend this if a later-turn injection gets through that gate.
WEB_READ_TOOLS = frozenset({
    "web_search_and_fetch", "extract_data_from_sources", "capture_page_screenshot",
    "check_element_sandbox", "visual_diff_sandbox",
    "web_search_exa", "web_fetch_exa", "web_search_advanced_exa", "fetch",
    "Playwright_navigate", "Playwright_screenshot", "Playwright_get_visible_html", "Playwright_get_visible_text",
    # third-party documents: repo files, PDFs, papers, saved research notes
    "get_file_contents", "read_pdf", "search_academic", "search_research",
})
# query_operations / unified_search / the "Recent operations" prompt block hide email subjects instead of tainting
TAINT_SOURCES = MAIL_READ_TOOLS | WEB_READ_TOOLS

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
    # writes a plan only; nothing is built until the user approves in a new message (cc_approve_plan stays out)
    "cc_start_project", "cc_status",
})

REFUSAL = ("Blocked: this conversation contains email or web text, so tools that reach outside Mayday are switched off for "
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
    return any(n in MAIL_READ_TOOLS for m in messages or [] if isinstance(m, dict) for n in _names(m))


def allowed(name: str, web_only: bool = False) -> bool:
    """web_only: the taint came from web reads alone, so further web reads may run too."""
    return name in SAFE_WHILE_TAINTED or (web_only and name in WEB_READ_TOOLS)


def filter_tools(tools: list[dict], web_only: bool = False) -> list[dict]:
    return [t for t in tools if allowed(((t or {}).get("function") or {}).get("name", ""), web_only)]
