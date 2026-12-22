"""FRD 13.6.1: once mail text is in context, only allowlisted local tools may run."""
from backend.core import mail_taint as mt


def _call(name):
    return {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "function": {"name": name, "arguments": "{}"}}]}


def test_clean_context_is_not_tainted():
    assert not mt.tainted([{"role": "user", "content": "hi"}, _call("plan_list")])


def test_mail_read_taints_even_from_an_earlier_turn():
    msgs = [{"role": "system", "content": "s"}, _call("gmail_read"), {"role": "tool", "content": "mail body"},
            {"role": "user", "content": "now search the web"}]
    assert mt.tainted(msgs)


def test_outbound_tools_are_not_allowed():
    for name in ("gmail_send", "gmail_reply", "web_fetch_exa", "web_search_exa", "Playwright_navigate", "write_file",
                 "fs_send", "sandbox_exec", "bash", "plan_nudge", "remember", "get_weather", "mcp_unknown_tool"):
        assert not mt.allowed(name), name
    assert mt.allowed("gmail_draft") and mt.allowed("plan_add") and mt.allowed("recall")


def test_filter_tools_keeps_only_the_allowlist():
    tools = [{"type": "function", "function": {"name": n}} for n in ("gmail_send", "plan_add", "web_fetch_exa")]
    assert [t["function"]["name"] for t in mt.filter_tools(tools)] == ["plan_add"]


def test_every_safe_tool_exists():
    """A renamed tool would silently drop out of the allowlist; catch that here."""
    from backend.assistant.function_registry import FUNCTION_MAP
    extra = {"tool_search"}
    missing = [n for n in mt.SAFE_WHILE_TAINTED if n not in FUNCTION_MAP and n not in extra]
    assert not missing, missing


def test_chat_engine_gates_at_dispatch():
    src = open("backend/api/chat.py", encoding="utf-8").read()
    assert "_taint and not _mt.allowed(fn_name, web_only=not _mail)" in src
    assert src.count("_mt.filter_tools(") == 2
