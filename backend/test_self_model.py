import json
from datetime import datetime, timezone
import pytest


class FakeLLM:  # same shape as backend/test_brain_drift_routines_curiosity.py
    def __init__(self, reply): self.reply, self.prompts = reply, []
    def chat(self, messages, **kw):
        self.prompts.append(messages[0]["content"]); return {"content": json.dumps(self.reply)}
    def extract_response(self, resp): return resp["content"], None


@pytest.fixture(autouse=True)
def sqlite_brain(monkeypatch):  # conftest isolates paths; force the sqlite backend
    import backend.memory.knowledge_graph as kgmod
    base = kgmod.load_config()
    monkeypatch.setattr(kgmod, "load_config", lambda: {**base, "memory": {**base["memory"], "backend": "sqlite"}})
    monkeypatch.setattr(kgmod, "_graph", None)


M1 = {"tools": [{"name": "a", "group": "g", "description": ""}], "mcp_servers": [], "models": {"chat": "m1"}, "features": []}
M2 = {"tools": [{"name": "b", "group": "g", "description": ""}], "mcp_servers": ["hawkeye"], "models": {"chat": "m2"}, "features": []}


def _calls(tool, ok, bad):
    from backend.brain.selfmodel import events as ev
    for i in range(ok + bad):
        ev.record("tool_call", f"I called {tool}", f"t:{tool}:{i}", tool=tool, ok=i < ok)


# Task 1
def test_schema_and_cfg():
    from backend.brain import selfmodel
    st = selfmodel._store()
    names = {r["name"] for r in st._rows("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"self_events", "capability_snapshots", "self_block_versions"} <= names
    cfg = selfmodel._cfg()
    assert cfg["min_calls"] == 10 and cfg["weak_rate"] == 0.70 and "gmail_send" in cfg["gate_tools"]


# Task 2
def test_record_idempotent():
    from backend.brain.selfmodel import events as ev
    assert ev.record("milestone", "I gained X", "statuslog:abc") is True
    assert ev.record("milestone", "I gained X", "statuslog:abc") is False


def test_record_tool_calls_never_stores_values():
    from backend.brain.selfmodel import events as ev
    log = [{"function": {"name": "gmail_send"}, "args": {"to": "secret@x.com", "body": "PRIVATE"},
            "result": "AuthError: token expired for secret@x.com", "is_error": True},
           {"function": {"name": "list_todos"}, "args": {}, "result": "[]"}]
    assert ev.record_tool_calls("c1", log, "m") == 2
    rows = ev.list_events(kind="tool_call")
    text = " ".join(r["summary"] for r in rows)
    assert "secret@x.com" not in text and "PRIVATE" not in text
    assert {r["tool"]: r["ok"] for r in rows} == {"gmail_send": 0, "list_todos": 1}
    assert "AuthError" in text


def test_ingest_ledger_idempotent():
    from backend.brain import ledger
    from backend.brain.selfmodel import events as ev
    ledger.record_action(mode="silent", type="move_block", payload={}, undo_payload={},
                         why="Moved the 3pm block to 4pm because of the dentist", evidence=[])
    n1 = ev.ingest_ledger(); n2 = ev.ingest_ledger()
    assert n1 == 1 and n2 == 0


# Task 3
def test_snapshot_diff_and_baseline():
    from backend.brain.selfmodel import capabilities as cap, events as ev
    first = cap.snapshot(manifest=M1)
    assert first["added"] == [] and ev.list_events(kind="capability_added") == []
    d = cap.snapshot(manifest=M2)
    assert d["added"] == ["b", "hawkeye"] and d["removed"] == ["a"]
    assert d["model_changes"] == {"chat": ["m1", "m2"]}
    assert len(ev.list_events(kind="model_change")) == 1


def test_snapshot_unchanged_no_insert():
    from backend.brain.selfmodel import capabilities as cap
    cap.snapshot(manifest=M1)
    assert cap.snapshot(manifest=M1) is None


def test_capabilities_at():
    from backend.brain.selfmodel import capabilities as cap
    cap.snapshot(manifest=M1, now=datetime(2026, 6, 1, tzinfo=timezone.utc))
    cap.snapshot(manifest=M2, now=datetime(2026, 9, 1, tzinfo=timezone.utc))
    assert cap.capabilities_at("2026-07-01T00:00:00+00:00")["models"]["chat"] == "m1"
    assert cap.capabilities_at("2026-01-01T00:00:00+00:00") is None


def test_build_manifest_real_registry():
    from backend.brain.selfmodel import capabilities as cap
    m = cap.build_manifest()
    assert any(t["name"] == "recall" for t in m["tools"])


# Task 4
def test_stats_empty():
    from backend.brain.selfmodel import metrics as mt
    assert mt.tool_stats() == []
    assert mt.reliability("gmail_send") == {"tool": "gmail_send", "calls": 0, "rate": None, "enough": False}


def test_stats_and_strengths():
    from backend.brain.selfmodel import metrics as mt
    _calls("planner_add", 20, 0); _calls("gmail_send", 7, 3); _calls("rare", 2, 0)
    s = {r["tool"]: r for r in mt.tool_stats()}
    assert s["gmail_send"]["rate"] == 0.7 and s["rare"]["rate"] is None
    out = mt.refresh_strengths()
    assert out == {"good": ["planner_add"], "weak": ["gmail_send"]}
    mt.refresh_strengths()  # idempotent: still exactly one active fact each
    from backend.brain.selfmodel import _store
    assert len(_store().find_facts("self", "weak_at")) == 1


# Task 5
RAW = "\x1eaaa\x1f2026-12-01T10:00:00+05:30\x1ffeat: streaming\nbackend/api/chat.py\nfrontend/src/x.tsx\n" \
      "\x1ebbb\x1f2026-12-02T10:00:00+05:30\x1ffix: memory\nbackend/brain/store.py\n"


def test_parse_and_area():
    from backend.brain.selfmodel import evolution as evo
    c = evo.parse_git_log(RAW)
    assert [x["sha"] for x in c] == ["aaa", "bbb"]
    assert c[0]["areas"] == ["how I chat", "my interface"]
    assert evo.area_for("backend\\brain\\x.py") == "my memory"
    assert evo.area_for("weird/file") == "other parts of me"


def test_ingest_git_fixture_repo(tmp_path):
    import subprocess
    from backend.brain.selfmodel import evolution as evo
    run = lambda *a: subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    run("init"); run("config", "user.email", "t@t"); run("config", "user.name", "t")
    (tmp_path / "config.yaml").write_text("a: 1"); run("add", "."); run("commit", "-m", "feat: settings")
    assert evo.ingest_git(str(tmp_path)) == 1
    assert evo.ingest_git(str(tmp_path)) == 0


def test_ingest_git_no_repo(tmp_path):
    from backend.brain.selfmodel import evolution as evo
    assert evo.ingest_git(str(tmp_path)) == 0


def test_status_log(tmp_path):
    from backend.brain.selfmodel import evolution as evo
    p = tmp_path / "s.md"; p.write_text("- [x] **Voice**: realtime\n- [ ] todo\n")
    assert evo.ingest_status_log(str(p), date_of=lambda line: "2026-11-01T00:00:00+00:00") == 1
    assert evo.ingest_status_log(str(p), date_of=lambda line: None) == 0


# Task 6
def test_episode_skips_empty_day():
    from backend.brain.selfmodel import episodes as ep
    llm = FakeLLM({"summary": "x"})
    assert ep.write_self_episode("2026-12-20", llm) is None and llm.prompts == []


def test_episode_drops_unresolved():
    from backend.brain.selfmodel import events as ev, episodes as ep
    ev.record("tool_call", "I called list_todos — ok", "t1", ts="2026-12-20T10:00:00+00:00", tool="list_todos", ok=True)
    _, ids = ep.day_digest("2026-12-20"); good = sorted(ids)[0]
    llm = FakeLLM({"summary": "Quiet day", "highlights": [
        {"text": "I listed your todos at 10:00 for the weekly review", "evidence": [good]},
        {"text": "I sent 40 emails", "evidence": ["e99999"]}], "struggles": [], "learned": []})
    row = ep.write_self_episode("2026-12-20", llm)
    hl = json.loads(row["data"])["highlights"]
    assert len(hl) == 1 and hl[0]["evidence"] == [good]
    assert "Never claim feelings" in llm.prompts[0]


def test_episode_all_dropped_writes_nothing():
    from backend.brain.selfmodel import events as ev, episodes as ep
    ev.record("tool_call", "I called x — ok", "t2", ts="2026-12-19T10:00:00+00:00", tool="x", ok=True)
    llm = FakeLLM({"summary": "s", "highlights": [{"text": "made up", "evidence": ["e424242"]}], "struggles": [], "learned": []})
    assert ep.write_self_episode("2026-12-19", llm) is None


# Task 7
def test_is_self_query():
    from backend.brain.selfmodel.block import is_self_query
    assert is_self_query("What can you do now?") and is_self_query("what changed in you this week")
    assert not is_self_query("what can I cook tonight") and not is_self_query("add milk to my list")


def test_render_caps_and_caution():
    from backend.brain.selfmodel import block, metrics as mt
    _calls("gmail_send", 7, 3); mt.refresh_strengths()
    text, ev = block.render()
    assert len(text) <= 1500 and text.startswith("I am Mayday")
    assert "gmail_send is 70% reliable" in text


def test_render_empty_db():
    from backend.brain.selfmodel import block
    text, _ = block.render()
    assert text.startswith("I am Mayday") and "Weak:" not in text


def test_classifier_routes_self():
    from backend.core.query_classifier import QueryClassifier
    assert QueryClassifier().classify("what can you do?").intent == "self"


def test_block_versions_dedupe():
    from backend.brain.selfmodel import block, _store
    block.for_context("who are you"); block.for_context("who are you")
    assert len(_store()._rows("SELECT id FROM self_block_versions")) == 1
    assert block.for_context("add milk").startswith("I am Mayday")


# Task 8
def test_tools_empty_db():
    from backend.brain.selfmodel import tools as t
    for out in (t.whoami(), t.my_changes(), t.my_activity(), t.my_performance(), t.capabilities_at_tool("2026-01-01")):
        assert isinstance(out, str) and len(out) <= 4000 and "Traceback" not in out
    assert "no record" in t.capabilities_at_tool("2026-01-01")


def test_my_changes_since_parsing():
    from backend.brain.selfmodel import events as ev, tools as t
    ev.record("code_change", "feat: voice — changed my interface", "git:x", ts="2026-12-20T10:00:00+00:00")
    assert "feat: voice" in t.my_changes(since="2026-12-19")
    assert "feat: voice" not in t.my_changes(since="2026-12-21")


def test_offsets_normalised():  # git gives +05:30; string comparisons need one offset
    from backend.brain.selfmodel import events as ev
    ev.record("code_change", "x", "git:o", ts="2026-12-20T03:00:00+05:30")
    assert ev.list_events(kind="code_change")[0]["ts"] == "2026-12-19T21:30:00+00:00"


def test_registered_and_routed():
    from backend.assistant.function_registry import FUNCTION_MAP
    from backend.api.chat import GROUP_SETS
    names = {"whoami", "my_changes", "my_activity", "my_performance", "capabilities_at"}
    assert names <= set(FUNCTION_MAP) and names <= GROUP_SETS["self"]


# Task 9
def test_gate():
    from backend.brain.selfmodel import metrics as mt
    assert mt.needs_confirmation("gmail_send", {}) is None            # not enough data
    _calls("gmail_send", 7, 3)
    msg = mt.needs_confirmation("gmail_send", {"to": "a"})
    assert msg.startswith("Held back: my gmail_send success rate is 70%")
    assert mt.needs_confirmation("gmail_send", {"self_confirmed": True}) is None
    _calls("list_todos", 1, 9)
    assert mt.needs_confirmation("list_todos", {}) is None             # not a gated tool


def test_held_and_cached_not_counted():
    from backend.brain.selfmodel import events as ev
    log = [{"function": {"name": "gmail_send"}, "args": {}, "result": "Held back", "held": True},
           {"function": {"name": "x"}, "args": {}, "result": "[Cached]", "cached": True},
           {"function": {"name": "x"}, "args": {}, "result": "[Stuck: 6 calls] e", "is_error": True}]
    assert ev.record_tool_calls("c", log) == 0


# Task 10
def test_self_api():
    from fastapi.testclient import TestClient
    from backend.main import app
    c = TestClient(app)
    r = c.get("/api/brain/self/summary"); assert r.status_code == 200 and r.json()["block"].startswith("I am Mayday")
    assert c.get("/api/brain/self/events?limit=9999").status_code == 200
    assert c.get("/api/brain/self/capabilities?at=1999-01-01").status_code == 404
    assert c.get("/api/brain/self/timeline").status_code == 200
    assert c.get("/api/brain/self/episodes").status_code == 200


# Task 11
def test_self_qa_on_seeded_db():
    from backend.brain.selfmodel import capabilities as cap, events as ev
    from backend.brain_eval import self_qa
    cap.snapshot(manifest=M1, now=datetime(2026, 6, 1, tzinfo=timezone.utc))
    cap.snapshot(manifest=M2, now=datetime(2026, 9, 1, tzinfo=timezone.utc))
    ev.record("code_change", "feat: voice — changed my interface", "git:v", ts="2026-12-20T10:00:00+00:00")
    _calls("planner_add", 12, 0)
    res = self_qa.score(self_qa.generate(n=10))
    assert res["n"] > 0 and res["accuracy"] >= 0.9


# Task 12
def test_redact_source():
    from backend.brain.selfmodel import events as ev
    ev.record("action", "I moved the dentist block", "actions:a1")
    ev.record("action", "other", "actions:a10")
    assert ev.redact_source("actions:a1") == 1
    assert {r["source"]: r["summary"] for r in ev.list_events(kind="action")}["actions:a1"] == "[redacted]"
