"""LLMClient.chat_streaming: SSE text + tool-call deltas, and fallback to a normal call on failure.

All HTTP is mocked via httpx.MockTransport (no network, no keys).
"""
import json

import httpx
import pytest

import backend.assistant.llm_client as llmmod
import backend.assistant.providers.router as routermod
from backend.assistant.llm_client import LLMClient, reset_llm_clients
from backend.test_llm_gateway import _cfg


@pytest.fixture
def cfg(monkeypatch):
    c = _cfg()
    c["providers"]["default"] = "ollama_local"
    c["providers"]["fallback_order"] = []
    monkeypatch.setattr(llmmod, "load_config", lambda: c)
    monkeypatch.setattr(routermod, "load_config", lambda: c)
    reset_llm_clients()
    yield c
    reset_llm_clients()


def _sse(*events) -> bytes:
    lines = [": keep-alive"]
    for e in events:
        lines.append("data: " + (e if isinstance(e, str) else json.dumps(e)))
    return ("\n\n".join(lines) + "\n\n").encode()


def _delta(content=None, tool_calls=None):
    d = {}
    if content is not None:
        d["content"] = content
    if tool_calls is not None:
        d["tool_calls"] = tool_calls
    return {"choices": [{"delta": d}]}


def _client(handler):
    calls = []

    def wrapped(request):
        body = json.loads(request.content.decode())
        calls.append(body)
        return handler(body)

    http = httpx.Client(transport=httpx.MockTransport(wrapped))
    return LLMClient(provider="ollama_local", http_client=http, retry_delay=0), calls


def test_streams_text_deltas_in_order(cfg):
    client, calls = _client(lambda body: httpx.Response(200, content=_sse(
        _delta("root = Stack([t])\n"), _delta('t = Text("Hi'), _delta(' there")'), "[DONE]")))
    seen = []
    content, tool_calls = client.chat_streaming([{"role": "user", "content": "hi"}], on_delta=seen.append)
    assert seen == ["root = Stack([t])\n", 't = Text("Hi', ' there")']
    assert content == 'root = Stack([t])\nt = Text("Hi there")' and tool_calls is None
    assert calls[0]["stream"] is True


def test_accumulates_tool_call_deltas_by_index(cfg):
    client, _ = _client(lambda body: httpx.Response(200, content=_sse(
        _delta(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "web_search", "arguments": '{"query": "vil'}}]),
        _delta(tool_calls=[{"index": 0, "function": {"arguments": 'las"}'}}]),
        _delta(tool_calls=[{"index": 1, "function": {"name": "get_weather", "arguments": "{}"}}]),
        "[DONE]")))
    content, tool_calls = client.chat_streaming([{"role": "user", "content": "x"}], tools=[{"type": "function"}])
    assert content is None
    assert [t["function"]["name"] for t in tool_calls] == ["web_search", "get_weather"]
    assert json.loads(tool_calls[0]["function"]["arguments"]) == {"query": "villas"}
    assert tool_calls[0]["id"] == "c1" and tool_calls[1]["id"]  # missing ids are filled in


def test_mid_stream_error_falls_back_to_normal_call(cfg):
    def handler(body):
        if body.get("stream"):
            return httpx.Response(200, content=_sse(_delta("partial"), {"error": {"message": "overloaded"}}))
        return httpx.Response(200, json={"choices": [{"message": {"content": "full answer"}}]})

    client, calls = _client(handler)
    seen = []
    content, tool_calls = client.chat_streaming([{"role": "user", "content": "x"}], on_delta=seen.append)
    assert seen == ["partial"]                      # the caller replaces this with the returned content
    assert content == "full answer" and tool_calls is None
    assert [c.get("stream") for c in calls] == [True, False]


def test_http_error_falls_back(cfg):
    def handler(body):
        if body.get("stream"):
            return httpx.Response(503, json={"error": "busy"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client, _ = _client(handler)
    assert client.chat_streaming([{"role": "user", "content": "x"}]) == ("ok", None)
