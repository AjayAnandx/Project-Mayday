"""Regression: tool-protocol repair before a provider request.

Root cause of `LLM returned HTTP 400 (openai). Invalid parameter: messages with
role 'tool' must be a response to a preceeding message with 'tool_calls'` was a
rolling context window that sliced a tool exchange in half
(`get_recent_messages` took `messages[-20:]`). Two defenses:

  1. `_include_tool_parent` grows the window back to the declaring assistant
     turn (data_store), and
  2. `sanitize_messages` (providers/base) repairs anything that still slips
     through (crashed turns, legacy files, duplicate ids).
"""
import backend.core.data_store as dsmod
from backend.assistant.providers.base import sanitize_messages
from backend.assistant.providers.openai import load_spec


def _assistant_calls(*ids):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": i, "type": "function",
             "function": {"name": "t", "arguments": "{}"}}
            for i in ids
        ],
    }


def _tool(tid, content="ok"):
    return {"role": "tool", "tool_call_id": tid, "content": content}


def _store(monkeypatch, tmp_path):
    data = tmp_path / "data.json"
    conv_dir = tmp_path / "conversations"
    conv_dir.mkdir()
    cfg = {"data": {"storage_path": str(data)}}
    monkeypatch.setattr(dsmod, "load_config", lambda: cfg)
    dsmod._store = None
    store = dsmod.get_store()
    store._conv_dir = conv_dir
    return store


# ---------------------------------------------------------------- sanitizer

def test_valid_tool_exchange_is_untouched():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        _assistant_calls("a"),
        _tool("a"),
        {"role": "assistant", "content": "done"},
    ]
    out = sanitize_messages(msgs)
    assert [m["role"] for m in out] == ["system", "user", "assistant", "tool", "assistant"]
    assert out[2]["tool_calls"][0]["id"] == "a"


def test_leading_orphan_tool_is_dropped():
    """The exact 400 shape: window starts on a tool reply."""
    out = sanitize_messages([_tool("gone"), {"role": "user", "content": "next"}])
    assert [m["role"] for m in out] == ["user"]


def test_tool_reply_without_id_is_dropped():
    out = sanitize_messages([_tool(None), {"role": "user", "content": "x"}])
    assert [m["role"] for m in out] == ["user"]


def test_unanswered_tool_calls_are_stripped():
    """Crashed mid-loop: assistant declared calls but never got replies."""
    out = sanitize_messages([
        {"role": "user", "content": "hi"},
        _assistant_calls("a", "b"),
        _tool("a"),
        {"role": "user", "content": "again"},
    ])
    assert out[1]["tool_calls"] == [
        {"id": "a", "type": "function", "function": {"name": "t", "arguments": "{}"}}
    ]


def test_fully_unanswered_tool_calls_key_removed():
    out = sanitize_messages([_assistant_calls("a"), {"role": "user", "content": "x"}])
    assert "tool_calls" not in out[0]
    assert out[0]["content"] == ""


def test_duplicate_tool_reply_dropped():
    out = sanitize_messages([_assistant_calls("a"), _tool("a", "1"), _tool("a", "2")])
    assert len([m for m in out if m["role"] == "tool"]) == 1
    assert out[-1]["content"] == "1"


def test_missing_tool_call_id_inferred_for_single_pending():
    out = sanitize_messages([_assistant_calls("a"), {"role": "tool", "content": "r"}])
    assert out[-1]["tool_call_id"] == "a"


def test_arguments_object_is_serialized():
    out = sanitize_messages([{
        "role": "assistant", "content": None,
        "tool_calls": [{"id": "a", "function": {"name": "t", "arguments": {"q": 1}}}],
    }, _tool("a")])
    assert out[0]["tool_calls"][0]["function"]["arguments"] == '{"q": 1}'


def test_none_content_coerced_for_plain_roles():
    out = sanitize_messages([{"role": "user", "content": None}])
    assert out[0]["content"] == ""


def test_input_list_not_mutated():
    msgs = [_assistant_calls("a")]
    sanitize_messages(msgs)
    assert msgs[0]["tool_calls"][0]["id"] == "a"
    assert "content" in msgs[0]


def test_build_body_uses_sanitized_messages():
    spec = load_spec({"openai": {"api_key": "k"}})
    body = spec.build_body([_tool("orphan"), {"role": "user", "content": "hi"}], [])
    assert [m["role"] for m in body["messages"]] == ["user"]


# ------------------------------------------------------------ context window

def test_window_includes_parent_of_leading_tool_reply(monkeypatch, tmp_path):
    store = _store(monkeypatch, tmp_path)
    cid = store.create_conversation("t")["id"]
    store.add_message(cid, "user", "hi")
    store.add_message(cid, "assistant", None,
                      tool_calls=[{"id": "c1", "type": "function",
                                   "function": {"name": "t", "arguments": "{}"}}])
    store.add_message(cid, "tool", "r1", tool_call_id="c1")
    store.add_message(cid, "user", "again")
    store.add_message(cid, "assistant", None,
                      tool_calls=[{"id": "c2", "type": "function",
                                   "function": {"name": "t", "arguments": "{}"}}])
    store.add_message(cid, "tool", "r2", tool_call_id="c2")

    msgs = store.get_recent_messages(cid, 1)
    assert [m["role"] for m in msgs] == ["assistant", "tool"]
    assert msgs[0]["tool_calls"][0]["id"] == "c2"
    # Round-trips through the sanitizer with nothing dropped.
    assert sanitize_messages(msgs) == msgs


def test_window_untouched_when_it_starts_on_non_tool(monkeypatch, tmp_path):
    store = _store(monkeypatch, tmp_path)
    cid = store.create_conversation("t")["id"]
    store.add_message(cid, "user", "hi")
    store.add_message(cid, "assistant", "hello")
    store.add_message(cid, "user", "bye")
    assert [m["role"] for m in store.get_recent_messages(cid, 2)] == ["assistant", "user"]


def test_window_orphan_tool_without_parent_is_left_to_sanitizer(monkeypatch, tmp_path):
    store = _store(monkeypatch, tmp_path)
    cid = store.create_conversation("t")["id"]
    store.add_message(cid, "user", "hi")
    store.add_message(cid, "tool", "stale", tool_call_id="never-declared")
    msgs = store.get_recent_messages(cid, 1)
    assert [m["role"] for m in msgs] == ["tool"]
    assert [m["role"] for m in sanitize_messages(msgs)] == []


# ------------------------------------------------------- iterative loop window

class _FakeConv:
    def __init__(self, available):
        self.available = available
        self.limit_seen = None

    def get_context(self, limit=20):
        self.limit_seen = limit
        n = min(limit, self.available)
        return [{"role": "user", "content": f"m{i}"} for i in range(n)]


def test_loop_messages_never_shrinks_below_sent(monkeypatch):
    from backend.api.chat import _loop_messages

    conv = _FakeConv(80)
    msgs = _loop_messages("sys", conv, 34)
    assert conv.limit_seen == 34       # not the stale default 20
    assert len(msgs) == 35
    assert msgs[0]["role"] == "system"


def test_loop_messages_default_window_and_cap():
    from backend.api.chat import TOOL_LOOP_CONTEXT_LIMIT, _loop_messages

    conv = _FakeConv(200)
    _loop_messages("sys", conv, 0)
    assert conv.limit_seen == 20      # first call keeps the standard window

    conv = _FakeConv(200)
    _loop_messages("sys", conv, 500)
    assert conv.limit_seen == TOOL_LOOP_CONTEXT_LIMIT
