"""A tool that writes must run at most once per call, whatever error it raises."""
import asyncio

from backend.assistant import function_registry as fr


def _run(name, fn, monkeypatch, args=None):
    monkeypatch.setitem(fr.FUNCTION_MAP, name, fn)
    return asyncio.run(fr.dispatch_call(name, args or {}))


def test_write_tool_not_rerun_on_timeout(monkeypatch):
    calls = []

    def cc_task_fake():
        calls.append(1)
        raise RuntimeError("Command 'npm test' timed out after 600 seconds")

    out = _run("cc_task", cc_task_fake, monkeypatch)
    assert len(calls) == 1 and "timed out" in out


def test_read_tool_retried_on_timeout(monkeypatch):
    calls = []

    def web_fake():
        calls.append(1)
        if len(calls) < 2:
            raise RuntimeError("connection timed out")
        return "ok"

    assert _run("web_fetch_fake", web_fake, monkeypatch) == "ok" and len(calls) == 2


def test_type_error_inside_tool_not_rerun(monkeypatch):
    calls = []

    async def plan_add_fake(title: str = ""):
        calls.append(1)
        raise TypeError("bug after side effect")

    out = _run("plan_add_fake", plan_add_fake, monkeypatch, {"title": "x"})
    assert len(calls) == 1 and "Error executing" in out
