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


# Levels 5-7
def _weak(tool="gmail_send"):
    from backend.brain.selfmodel import metrics
    _calls(tool, 5, 7)
    metrics.refresh_strengths()


def test_growth_proposes_and_briefs():
    from backend.brain.selfmodel import growth
    _weak()
    cs = growth.candidates()
    assert cs and cs[0]["type"] == "self_improvement" and "gmail_send" in cs[0]["text"]
    brief = growth.fix_brief("gmail_send")
    assert "failing pytest" in brief and "backend/brain/selfmodel/" in brief and "do not merge" in brief
    assert "no recorded failures" in growth.fix_brief("never_called")


def test_model_change_rebaselines():
    from backend.brain.selfmodel import capabilities, metrics
    _weak()
    assert metrics.reliability("gmail_send")["calls"] == 12
    capabilities.snapshot(manifest=M1)
    capabilities.snapshot(manifest=M2)  # chat model m1 -> m2
    assert metrics.reliability("gmail_send")["calls"] == 0


def test_bundle_roundtrip_and_tamper():
    from backend.brain.selfmodel import continuity
    _calls("x", 2, 0)
    blob = continuity.export_bundle("correct horse")
    with pytest.raises(ValueError):
        continuity.import_bundle(blob, "wrong pass!")
    with pytest.raises(ValueError):
        continuity.import_bundle(blob[:-3] + b"AAA", "correct horse")
    assert continuity.import_bundle(blob, "correct horse")["self_events"] == 0  # already present: no duplicates
    with pytest.raises(ValueError):
        continuity.export_bundle("short")


def test_agent_card():
    from backend.brain.selfmodel import capabilities, continuity
    capabilities.snapshot(manifest=M1)
    card = continuity.agent_card()
    assert card["name"] == "Mayday" and card["skills"][0]["id"] == "a"


def test_autonomy_revoke_gates_tool():
    from backend.brain.selfmodel import capabilities, metrics, relational
    capabilities.snapshot(manifest=M1)
    _calls("a", 30, 0)
    assert {r["group"]: r["level"] for r in relational.autonomy()}["g"] == "earned"
    assert metrics.needs_confirmation("a", {}) is None
    relational.set_revoked("g", True)
    assert relational.autonomy()[0]["level"] == "revoked"
    import json as _j
    from backend.core import file_confirm
    held = _j.loads(metrics.needs_confirmation("a", {"x": 1}))
    assert held["status"] == "needs_confirmation" and "revoked" in held["message"]
    assert metrics.needs_confirmation("a", {"x": 1, "self_confirmed": True})  # the model can't wave it through
    assert metrics.needs_confirmation("a", {"x": 1, "self_confirm": held["pending_id"]})  # id alone is not approval
    held = _j.loads(metrics.needs_confirmation("a", {"x": 1}))
    code = held["ui"] and file_confirm._PENDING[held["pending_id"]]["code"]
    file_confirm.note_user_message(f"Yes, confirm file op {held['pending_id']} #{code}")
    assert metrics.needs_confirmation("a", {"x": 2, "self_confirm": held["pending_id"]})  # other args: held
    assert metrics.needs_confirmation("a", {"x": 1, "self_confirm": held["pending_id"]}) is None
    relational.set_revoked("g", False)
    assert metrics.needs_confirmation("a", {}) is None


def test_state_of_us_keeps_only_cited_lines():
    from backend.brain.selfmodel import relational
    from backend.brain.selfmodel import events as ev
    ev.record("milestone", "Shipped the planner", "m:1", ts="2026-03-01T00:00:00+00:00")
    eid = "e" + str(ev.list_events(kind="milestone")[0]["id"])
    llm = FakeLLM({"did": [{"text": "I shipped the planner on 2026-03-01.", "evidence": [eid]},
                           {"text": "I made up a thing.", "evidence": ["nope"]}]})
    out = relational.state_of_us(2026, llm)
    assert [i["text"] for i in out["sections"]["did"]] == ["I shipped the planner on 2026-03-01."]
    assert "feelings" in llm.prompts[0]
    assert relational.maybe_yearly(datetime(2027, 1, 5, tzinfo=timezone.utc), llm) is False  # already written


def test_import_into_other_instance(tmp_path, monkeypatch):
    import backend.memory.knowledge_graph as kgmod
    from backend.brain.selfmodel import capabilities, continuity, relational
    from backend.brain.selfmodel import events as ev
    capabilities.snapshot(manifest=M1)
    ev.record("milestone", "source instance", "m:src")
    relational.set_revoked("g", True)
    blob = continuity.export_bundle("correct horse")
    monkeypatch.setattr(kgmod, "_graph", None)  # a second, fresh brain.db
    base = kgmod.load_config()
    monkeypatch.setattr(kgmod, "load_config", lambda: {**base, "memory": {**base["memory"], "backend": "sqlite",
                                                                          "db_path": str(tmp_path / "other.db")}})
    capabilities.snapshot(manifest=M2)
    ev.record("milestone", "target instance", "m:dst")
    with pytest.raises(ValueError, match="replace"):
        continuity.import_bundle(blob, "correct horse")
    continuity.import_bundle(blob, "correct horse", replace=True)
    assert [e["summary"] for e in ev.list_events(kind="milestone")] == ["source instance"]
    assert relational.revoked() == ["g"]


def test_revoked_gate_in_chat_log_and_validation():
    from backend.brain.selfmodel import capabilities, relational, tools
    capabilities.snapshot(manifest=M1)
    with pytest.raises(ValueError):
        relational.set_revoked("nope", True)
    assert "unknown tool group" in tools.my_autonomy("nope", True)
    tools.my_autonomy("g", True)
    tools.my_autonomy("g", False)  # chat cannot give it back
    assert relational.revoked() == ["g"]


def test_struggle_brief_and_submit():
    from backend.brain.selfmodel import SUBJECT, _store, growth
    _store().add_fact(subject_id=SUBJECT, predicate="struggling", object="Recurrence queries fail.",
                      confidence=0.6, quote="e1", source_ref="self_reflect:x")
    brief = growth.fix_brief("Recurrence queries fail.")
    assert "weekly self-review" in brief and "do not merge" in brief
    c = growth.candidates()[0]
    assert c["chat_prompt"].endswith("Recurrence queries fail.") and c["dedupe"] == "Recurrence queries fail."
    from backend.brain.proactive import submit
    d = submit(c)
    print("self_improvement decision:", d)
    assert d["decision"]


def test_prompt_rule_lifecycle_and_rollback():
    from datetime import timedelta
    from backend.brain.selfmodel import SUBJECT, _store, block, tuning
    from backend.brain.selfmodel import events as ev
    _store().add_fact(subject_id=SUBJECT, predicate="struggling", object="I misread recurrence.",
                      confidence=0.6, quote="e1", source_ref="x")
    r = tuning.propose(FakeLLM({"rule": "Restate the recurrence before saving it."}))
    assert r["status"] == "pending" and tuning.propose(FakeLLM({"rule": "x"})) is None  # one pending at a time
    assert "Restate" not in block.for_context("hello")
    now = datetime.now(timezone.utc)
    for i in range(10):  # 100% before activation
        ev.record("tool_call", "c", f"b{i}", tool="t", ok=True, ts=(now - timedelta(days=2)).isoformat())
    tuning.decide(r["id"], True)
    assert tuning.decide(r["id"], True)["status"] == "active"  # double click keeps it
    assert "Restate the recurrence" in block.for_context("hello")
    for i in range(10):  # 50% during the trial
        ev.record("tool_call", "c", f"a{i}", tool="t", ok=i < 5, ts=(now + timedelta(days=1)).isoformat())
    assert tuning.check_rollbacks(now + timedelta(days=8)) == [r["id"]]
    assert tuning.rules()[0]["status"] == "rolled_back" and "Restate" not in block.for_context("hello")


def test_model_compare_after_a_week():
    from datetime import timedelta
    from backend.brain.selfmodel import capabilities, continuity
    from backend.brain.selfmodel import events as ev
    _calls("t", 10, 0)
    capabilities.snapshot(manifest=M1)
    capabilities.snapshot(manifest=M2)
    now = datetime.now(timezone.utc)
    assert continuity.compare_models(now) is None  # too early
    for i in range(10):
        ev.record("tool_call", "c", f"n{i}", tool="t", ok=i < 8, ts=(now + timedelta(days=1)).isoformat())
    text = continuity.compare_models(now + timedelta(days=8))
    assert "t 100%→80%" in text and continuity.compare_models(now + timedelta(days=9)) is None


def test_run_fix_in_worktree(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace
    from backend.brain.selfmodel import growth
    import backend.core.project_runner as pr
    repo = tmp_path / "repo"; repo.mkdir()
    for c in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(repo), *c], check=True)
    (repo / "a.py").write_text("x = 1\n"); subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
    monkeypatch.setattr(pr, "PROJECTS_DIR", tmp_path / "projects")
    _calls("gmail_send", 2, 3)

    def good(d, prompt): (d / "a.py").write_text("x = 2\n"); return SimpleNamespace(ok=True, error="", cost_usd=0.1)
    run = growth.run_fix("gmail_send", repo=repo, worker=good, checks=("python -c 1",))
    assert run["status"] == "ready_for_review" and run["files"] == ["a.py"]
    assert subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout \
        != subprocess.run(["git", "-C", str(repo), "rev-parse", run["branch"]], capture_output=True, text=True).stdout
    assert (repo / "a.py").read_text() == "x = 1\n"  # main checkout untouched

    def evil(d, prompt):
        (d / "backend/brain_eval").mkdir(parents=True); (d / "backend/brain_eval/x.py").write_text("")
        return SimpleNamespace(ok=True, error="")
    monkeypatch.setattr(growth, "_slug", lambda t: "evil")
    assert growth.run_fix("gmail_send", repo=repo, worker=evil, checks=())["status"] == "rejected"


def test_grant_earned_autonomy_and_revoke_withdraws():
    from backend.brain.proactive import preauthorized
    from backend.brain.selfmodel import capabilities, relational
    m = {**M1, "tools": [{"name": "plan_add", "group": "todo", "description": ""}]}
    capabilities.snapshot(manifest=m)
    with pytest.raises(ValueError):
        relational.grant("todo")  # not earned yet
    _calls("plan_add", 30, 0)
    row = {r["group"]: r for r in relational.autonomy()}["todo"]
    assert row["grantable"] and not row["granted"] and relational.earned_offers()
    assert "planner_create_task" in relational.grant("todo")
    assert "planner_create_task" in preauthorized() and relational.earned_offers() == []
    relational.set_revoked("todo", True)
    assert "planner_create_task" not in preauthorized()


def test_model_level_self_qa_and_compare():
    from datetime import timedelta
    from backend.brain.selfmodel import capabilities, continuity
    from backend.brain.selfmodel import events as ev
    _calls("t", 10, 0)
    capabilities.snapshot(manifest=M1)

    class Echo:  # answers by repeating the records: knows everything
        def chat(self, messages, **kw): return {"content": messages[0]["content"]}
        def extract_response(self, r): return r["content"], None

    class Dumb(Echo):
        def chat(self, messages, **kw): return {"content": "I don't know"}
    assert continuity.measure_model(Echo())["accuracy"] == 1.0
    capabilities.snapshot(manifest=M2)  # m1 -> m2
    now = datetime.now(timezone.utc)
    for i in range(10):
        ev.record("tool_call", "c", f"n{i}", tool="t", ok=True, ts=(now + timedelta(days=1)).isoformat())
    text = continuity.compare_models(now + timedelta(days=8), llm=Dumb())
    assert "self-QA 100%→0%" in text
    assert set(continuity.qa_scores()) == {"m1", "m2"}


def test_channel_tag_and_remote_ingest_and_push():
    from backend.brain.selfmodel import continuity
    from backend.brain.selfmodel import events as ev
    ev.record_tool_calls("c1", [{"function": {"name": "plan_add"}, "args": {}}], channel="telegram")
    assert ev.list_events(kind="tool_call")[0]["summary"].endswith("(via telegram)")
    with pytest.raises(ValueError):
        continuity.ingest_remote("Bad Name!", [])
    got = continuity.ingest_remote("laptop", [{"ts": "2026-12-01T00:00:00+00:00", "kind": "tool_call",
                                               "summary": "I called x", "source": "tool:a:1", "tool": "x", "ok": 1},
                                              {"ts": "x", "kind": "evil_kind", "source": "s"}])
    assert got == 1
    assert continuity.ingest_remote("laptop", [{"ts": "2026-12-01T00:00:00+00:00", "kind": "tool_call",
                                                "summary": "dup", "source": "tool:a:1"}]) == 0
    sent = []
    assert continuity.push_to_peer("http://main", "laptop", post=lambda b: sent.append(b) or {"stored": 1}) == 1
    assert len(sent[0]["events"]) == 1 and not any(e["source"].startswith("inst:") for e in sent[0]["events"])
    assert continuity.push_to_peer("http://main", "laptop", post=lambda b: {"stored": 9}) == 0  # cursor moved
