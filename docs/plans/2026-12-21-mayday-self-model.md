# Mayday Self-Model (Levels 1–4) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Mayday keeps a grounded, evidence-backed record of itself. It records what it did, what it can do, how its code and capabilities changed, and how well it performs, and it acts on that record (self-regulation). Every self-claim cites a stored row.

**Architecture:** A new package `backend/brain/selfmodel/` writes to `brain.db` through the existing `BrainStore`. Tool outcomes are recorded from the chat loop. Ledger rows, capability snapshots, git history and `docs/status-log.md` are ingested into one `self_events` stream. Self-beliefs reuse the `facts` table (`subject_id="self"`, superseded and never overwritten), and daily self-episodes reuse `episodes` (`kind="self"`). A short self block is injected into context for self-referential questions. Five read-only tools and `/api/brain/self/*` endpoints expose the data. Weak tools trigger a confirmation gate.

**Tech Stack:** Python 3.11, FastAPI, SQLite (WAL) via `backend/brain/store.py`, pytest, React 18 + TypeScript + Tailwind (one new view).

**Spec:** `docs/self-model-plan.md` (phases S1–S7) and `docs/self-model-vision.md` (Level 4 and the hard lines). Research: `research/technical-agent-self-model-2026-12-21.md`.

**Out of scope (separate plans later, each its own subsystem):** Level 5, self-directed growth (patch proposals); Level 6, self-continuity (export bundle, multi-instance ledger, A2A card); Level 7, relational self. These come at the end of this doc.

## Global Constraints

- **Every factual self-statement cites a record.** Model-written self text is accepted only if `backend.brain.ledger.validate_why(why, evidence)` returns `ok`, and every evidence id resolves.
- **No claims of feelings or consciousness.** Self prompts must contain: `Describe yourself only through recorded facts and behaviour. Never claim feelings, emotions or consciousness.`
- **No self-modification.** `selfmodel` only reads git (fixed-argument `subprocess.run`, no shell, `timeout=20`, `cwd=` repo root) and never writes to the repo.
- **Privacy:** self events store tool names, argument *keys*, ids and outcomes. They never store argument values, message bodies or email content.
- **Timestamps:** store UTC ISO-8601 (`datetime.now(timezone.utc).isoformat()`). "Day" boundaries use local date, as `reflection.py` does.
- **Insufficient data:** a rate is reported only with `calls >= 10` (`self_model.min_calls`). Otherwise it reports `"not enough data"`, never `0%`.
- **Size caps:** self block ≤ 1500 chars; tool outputs ≤ 4000 chars; episode input ≤ 4000 chars.
- **Never raises into chat:** every hook into `chat.py`, `scheduler`, `reflection` or `main.py` is wrapped in `try/except Exception: logger.debug(...)`. Self-model failure must never break a reply.
- **Config block** (add to `config.yaml`, read via `selfmodel._cfg()` with these defaults):
  ```yaml
  self_model:
    enabled: true
    min_calls: 10
    strong_rate: 0.95
    weak_rate: 0.70
    window_days: 30
    gate_tools: [gmail_send, gmail_reply, delete_file, send_telegram]
    gate_rate: 0.80
    repo_path: "."
    status_log: docs/status-log.md
  ```
- Tests use the existing autouse isolation in `backend/conftest.py` (temp `brain.db`). Never touch the live db.

## Review Focus

1. **Fresh install / empty tables:** every tool and the self block answer "I don't have enough history yet", and nothing crashes or shows divide-by-zero. Pinned in Task 4 (`test_stats_empty`) and Task 8 (`test_tools_empty_db`).
2. **No git or not a repo** (packaged Electron build): the git ingest returns 0 and logs once. Capabilities and the rest still work. Pinned in Task 5 (`test_ingest_git_no_repo`).
3. **Secrets in tool arguments** (an email body, a file path with a name): no argument value reaches `self_events.summary`. Pinned in Task 2 (`test_record_tool_calls_never_stores_values`).
4. **Model invents a number or date in a self-episode:** items whose evidence doesn't resolve are dropped. If every item is dropped, no episode is written. Pinned in Task 6 (`test_episode_drops_unresolved`).
5. **Ingest runs twice / backend restarts mid-ingest:** no duplicate events, and the cursor only moves forward. Pinned in Task 2 (`test_ingest_ledger_idempotent`) and Task 3 (`test_snapshot_unchanged_no_insert`).

---

## File Structure

| File | Responsibility |
|---|---|
| `backend/brain/selfmodel/__init__.py` | `_cfg()`, `_store()`, `SUBJECT = "self"` |
| `backend/brain/selfmodel/events.py` | `self_events` writes: tool outcomes, ledger ingest, importance |
| `backend/brain/selfmodel/capabilities.py` | manifest build, snapshot + diff, `capabilities_at` |
| `backend/brain/selfmodel/metrics.py` | per-tool stats, strong/weak facts, reliability gate |
| `backend/brain/selfmodel/evolution.py` | git log + status-log ingest, path → area |
| `backend/brain/selfmodel/episodes.py` | nightly self-episode, weekly self-reflection |
| `backend/brain/selfmodel/block.py` | self block render + versioning, self-intent detection |
| `backend/brain/selfmodel/tools.py` | `whoami`, `my_changes`, `my_activity`, `my_performance`, `capabilities_at_tool` |
| `backend/brain_eval/self_qa.py` | self-QA benchmark |
| `frontend/src/components/brain/SelfView.tsx` | Self tab |
| `backend/test_self_model.py` | all backend tests for this plan |

Modified: `backend/brain/store.py` (schema), `config.yaml`, `backend/api/chat.py` (tool-outcome hook, gate, `GROUP_SETS`), `backend/core/query_classifier.py` (`self` intent), `backend/brain/context.py` (`now_block` self line), `backend/brain/reflection.py` (`maybe_reflect` hooks), `backend/main.py` (startup snapshot), `backend/assistant/function_registry.py` (5 tools), `backend/api/brain.py` (endpoints), `frontend/src/components/brain/BrainPanel.tsx` (tab), `backend/brain_eval/run.py`, `docs/brain.md`, `docs/api-endpoints.md`, `docs/status-log.md`.

---

### Task 1: Schema, config, package skeleton

**Files:**
- Modify: `backend/brain/store.py` (append to the schema string after the `embeddings` table)
- Modify: `config.yaml` (add the `self_model:` block from Global Constraints)
- Create: `backend/brain/selfmodel/__init__.py`
- Test: `backend/test_self_model.py`

**Interfaces:**
- Produces: tables `self_events`, `capability_snapshots`, `self_block_versions`; `selfmodel._cfg() -> dict` (defaults merged with `config.yaml` `self_model`); `selfmodel._store() -> BrainStore | None` (`get_graph()._store`); `SUBJECT = "self"`.

DDL to add (exact):
```sql
CREATE TABLE IF NOT EXISTS self_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL,
  summary TEXT NOT NULL, importance INTEGER NOT NULL DEFAULT 3, source TEXT NOT NULL,
  tool TEXT, ok INTEGER, conversation_id TEXT, model TEXT, UNIQUE(source, kind));
CREATE INDEX IF NOT EXISTS idx_self_events_ts ON self_events(ts);
CREATE INDEX IF NOT EXISTS idx_self_events_tool ON self_events(tool, ts);
CREATE TABLE IF NOT EXISTS capability_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, hash TEXT NOT NULL, manifest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS self_block_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, text TEXT NOT NULL, evidence TEXT);
```
`kind` values (closed set): `tool_call, action, suggestion, lesson, capability_added, capability_removed, model_change, code_change, milestone`.

- [ ] **Step 1: Write the failing test.** Start `backend/test_self_model.py` with this shared header. Later tasks reuse `FakeLLM`, `M1`/`M2` (defined in Task 3's step, move them up here) and `_calls` (Task 4's step, move up here too):
```python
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
```
```python
def test_schema_and_cfg():
    from backend.brain import selfmodel
    st = selfmodel._store()
    names = {r["name"] for r in st._rows("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"self_events", "capability_snapshots", "self_block_versions"} <= names
    cfg = selfmodel._cfg()
    assert cfg["min_calls"] == 10 and cfg["weak_rate"] == 0.70 and "gmail_send" in cfg["gate_tools"]
```
- [ ] **Step 2: Run it and confirm it fails.** `pytest backend/test_self_model.py::test_schema_and_cfg -v` → FAIL (`ModuleNotFoundError: backend.brain.selfmodel`).
- [ ] **Step 3: Implement** the DDL, the config block and `__init__.py` (`_cfg` follows the same `load_config().get(...)` + defaults pattern as `backend/brain/reflection.py::_cfg`).
- [ ] **Step 4: Run it and confirm it passes.** Same command → PASS. Then run `pytest backend/test_brain_p1.py -q` and confirm no regression from the schema.
- [ ] **Step 5: Commit.** `git commit -m "feat(self): schema, config and selfmodel package"`

---

### Task 2: Self event stream (tool outcomes + ledger ingest)

**Files:**
- Create: `backend/brain/selfmodel/events.py`
- Modify: `backend/api/chat.py` (next to the "Brain V3 P10: tool errors" block, ~line 2166)
- Test: `backend/test_self_model.py`

**Interfaces:**
- Consumes: `selfmodel._store()`, `_cfg()`.
- Produces:
  - `importance_for(kind: str, ok: bool | None) -> int`: the exact table is `tool_call` ok=2 / failed=6, `action`=5, `suggestion`=4, `lesson`=6, `capability_added`=7, `capability_removed`=7, `model_change`=8, `code_change`=5, `milestone`=6.
  - `record(kind: str, summary: str, source: str, *, ts: str | None = None, tool: str | None = None, ok: bool | None = None, conversation_id: str | None = None, model: str | None = None) -> bool`. It uses `INSERT OR IGNORE` under `store._lock`. It returns True if a row was inserted, and returns False when disabled or the row is a duplicate.
  - `record_tool_calls(conv_id: str, tool_calls_log: list[dict], model: str = "") -> int`. Source is `f"tool:{conv_id}:{ts}:{i}"`. The summary template is `"I called {tool} ({', '.join(arg_keys)}) — ok"` or `"… — failed"`. On failure it appends a ≤80-char error class (text up to the first `:`), and never argument values.
  - `ingest_ledger(now: datetime | None = None) -> int`. It reads `actions`, `suggestions` (only rows with a non-null `outcome`) and `lessons` (status `active`) whose `ts`/`created_at` is newer than meta `self_ingest_cursor`. It writes events with source `actions:{id}` / `suggestions:{id}` / `lessons:{id}`, then sets the cursor to the max ts seen.
  - `list_events(since: str | None = None, kind: str | None = None, limit: int = 200) -> list[dict]`.

- [ ] **Step 1: Write the failing tests**
```python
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
    ledger.record_action(mode="silent", type="move_block", payload={}, why="Moved the 3pm block to 4pm because of the dentist", evidence=[])
    n1 = ev.ingest_ledger(); n2 = ev.ingest_ledger()
    assert n1 == 1 and n2 == 0
```
(If `record_action` requires resolvable evidence, create a fact first with `store.add_fact(...)` and pass its id. Check its signature at `backend/brain/ledger.py:146`.)
- [ ] **Step 2: Run them and confirm they fail.** `pytest backend/test_self_model.py -k "record or ingest_ledger" -v` → FAIL (no module `events`).
- [ ] **Step 3: Implement** `events.py`. In `chat.py`, inside a new `try/except` right after the P10 block, call `record_tool_calls(conv.current_id or "", tool_calls_log, <current model name variable used in that function>)`. Treat a missing `is_error` key as ok.
- [ ] **Step 4: Run them and confirm they pass.** Same command → PASS. Then `pytest backend/test_brain_p1.py backend/test_tool_router.py -q` → green.
- [ ] **Step 5: Commit.** `git commit -m "feat(self): self_events stream from tool calls and ledger"`

---

### Task 3: Capability registry + diffs

**Files:**
- Create: `backend/brain/selfmodel/capabilities.py`
- Modify: `backend/main.py` (startup: run `snapshot()` in a thread after routers are included); `backend/brain/reflection.py::maybe_reflect` (call `snapshot()` once a day, guarded by meta `self_snapshot_date`)
- Test: `backend/test_self_model.py`

**Interfaces:**
- Consumes: `events.record`, `_store`, `FUNCTION_MAP` + `LOCAL_TOOL_DEFINITIONS` (`backend/assistant/function_registry.py`), `GROUP_SETS` (`backend/api/chat.py`), `load_config()`.
- Produces:
  - `build_manifest(cfg: dict | None = None, tool_defs: list[dict] | None = None, groups: dict | None = None) -> dict` → `{"tools": [{"name","group","description"}] sorted by name, "mcp_servers": sorted names from config mcp servers, "models": {"chat": ..., "worker": ...}, "features": sorted flag names that are true}`. The params are injectable for tests. Use the defaults when they are None.
  - `snapshot(now: datetime | None = None, manifest: dict | None = None) -> dict | None`. It computes the sha256 of `json.dumps(manifest, sort_keys=True)`. If that equals the last snapshot hash, it returns None. Otherwise it inserts a snapshot and diffs it against the previous one. It records `capability_added`/`capability_removed` per tool and MCP server (source `registry:{snapshot_id}:{name}`) and `model_change` per changed model key, and writes facts. It adds `store.add_fact(subject_id="self", predicate="has_tool", object=name, confidence=1.0, quote=f"registry snapshot {id}", source_ref=f"registry:{id}")` for each added tool. For each removed tool it calls `store.update_fact(fid, status="superseded", valid_to=now)`. It returns `{"id", "added": [...], "removed": [...], "model_changes": {...}}`. **The first-ever snapshot records no added events** (a baseline only; otherwise install day floods the stream).
  - `capabilities_at(ts: str) -> dict | None` returns the manifest of the latest snapshot with `ts <= ts`.

- [ ] **Step 1: Write the failing tests**
```python
M1 = {"tools": [{"name": "a", "group": "g", "description": ""}], "mcp_servers": [], "models": {"chat": "m1"}, "features": []}
M2 = {"tools": [{"name": "b", "group": "g", "description": ""}], "mcp_servers": ["hawkeye"], "models": {"chat": "m2"}, "features": []}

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
```
- [ ] **Step 2: Run them and confirm they fail.** `pytest backend/test_self_model.py -k "snapshot or capabilities or manifest" -v` → FAIL.
- [ ] **Step 3: Implement** `capabilities.py`. Group lookup: the first `GROUP_SETS` key whose set contains the name, else `"other"`. Import `GROUP_SETS` lazily inside the function to avoid a circular import with `chat.py`. Add the startup and daily hooks.
- [ ] **Step 4: Run them and confirm they pass.** Same command → PASS.
- [ ] **Step 5: Commit.** `git commit -m "feat(self): capability snapshots, diffs and capabilities_at"`

---

### Task 4: Performance metrics + strong/weak beliefs

**Files:**
- Create: `backend/brain/selfmodel/metrics.py`
- Modify: `backend/brain/reflection.py::maybe_reflect` (daily `refresh_strengths()`, same guard as Task 3)
- Test: `backend/test_self_model.py`

**Interfaces:**
- Consumes: `self_events` rows with `kind='tool_call'`; `_cfg()`.
- Produces:
  - `tool_stats(days: int | None = None, now: datetime | None = None) -> list[dict]` → `[{"tool", "calls", "ok", "rate": float | None, "last_error": str | None}]` sorted by calls desc. `rate` is None when `calls < min_calls`.
  - `refresh_strengths(now: datetime | None = None) -> dict`. For each tool with a rate it writes `good_at` (rate ≥ `strong_rate`) or `weak_at` (rate ≤ `weak_rate`) facts on `subject_id="self"`. The object is the tool name, `quote=f"{ok}/{calls} ok in {days}d"` and `source_ref="metrics:{date}"`. An existing active fact for the same predicate+object is superseded (`supersedes=old_id`). A fact for a tool that no longer qualifies is set `status="superseded"`. It returns `{"good": [...], "weak": [...]}`.
  - `reliability(tool: str, now: datetime | None = None) -> dict` → `{"tool", "calls", "rate": float | None, "enough": bool}`.

- [ ] **Step 1: Write the failing tests**
```python
def _calls(tool, ok, bad):
    from backend.brain.selfmodel import events as ev
    for i in range(ok + bad):
        ev.record("tool_call", f"I called {tool}", f"t:{tool}:{i}", tool=tool, ok=i < ok)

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
```
- [ ] **Step 2: Run them and confirm they fail.** `pytest backend/test_self_model.py -k "stats" -v` → FAIL.
- [ ] **Step 3: Implement** `metrics.py` (one SQL `GROUP BY tool` over the window).
- [ ] **Step 4: Run them and confirm they pass.** → PASS.
- [ ] **Step 5: Commit.** `git commit -m "feat(self): tool stats, good_at/weak_at self facts, reliability"`

---

### Task 5: Code evolution awareness (git + status log)

**Files:**
- Create: `backend/brain/selfmodel/evolution.py`
- Modify: `backend/brain/reflection.py::maybe_reflect` (daily `ingest_git()` + `ingest_status_log()`)
- Test: `backend/test_self_model.py`

**Interfaces:**
- Consumes: `events.record`, `_cfg()["repo_path"]`, `_cfg()["status_log"]`, meta `self_git_cursor` (last ingested commit ISO date).
- Produces:
  - `AREAS: list[tuple[str, str]]`: ordered prefix → plain-language area, first match wins: `("backend/brain/", "my memory")`, `("backend/api/chat.py", "how I chat")`, `("backend/functions/", "my tools")`, `("backend/assistant/", "my tools")`, `("backend/core/", "my core services")`, `("frontend/", "my interface")`, `("docs/", "my documentation")`, `("config.yaml", "my settings")`. Anything else → `"other parts of me"`.
  - `area_for(path: str) -> str` (normalise `\` → `/`).
  - `parse_git_log(text: str) -> list[dict]` parses the output of `git log --reverse --name-only --format=%x1e%H%x1f%aI%x1f%s` into `[{"sha", "ts", "subject", "areas": sorted unique}]`.
  - `ingest_git(repo: str | None = None) -> int` runs `["git", "-C", repo, "log", "--reverse", "--name-only", "--format=%x1e%H%x1f%aI%x1f%s"]` plus `f"--since={cursor}"` when a cursor exists. It records `code_change` with source `git:{sha}`, `ts=commit ts`, and summary `f"{subject} — changed {', '.join(areas)}"`. It returns the count. If git is missing, the path is not a repo, or the exit code is non-zero, it returns 0 and logs once at info level.
  - `ingest_status_log(path: str | None = None, date_of=None) -> int`. Lines that match `^\s*- \[x\] (.+)$` become `milestone` events with source `statuslog:{sha1(line)[:12]}`. Markdown `**` is stripped from the summary as `"I gained: {text}"`. `date_of(line) -> str | None` defaults to running `git log -S <first 60 chars> --format=%aI -1 -- <path>`. If it returns None, the file's mtime is used. Results are cached in meta `statuslog_dates` (JSON) so restarts do not re-run git per line.

- [ ] **Step 1: Write the failing tests**
```python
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
```
- [ ] **Step 2: Run them and confirm they fail.** `pytest backend/test_self_model.py -k "parse or ingest_git or status_log" -v` → FAIL.
- [ ] **Step 3: Implement** `evolution.py`. Use `subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)` and catch `FileNotFoundError`, `subprocess.TimeoutExpired` and `OSError`.
- [ ] **Step 4: Run them and confirm they pass.** → PASS. Then do a manual backfill check: `python -c "from backend.brain.selfmodel.evolution import ingest_git; print(ingest_git('.'))"` prints about 67 on the first run and 0 on the second (live db, so run it only once you're ready to keep the data).
- [ ] **Step 5: Commit.** `git commit -m "feat(self): ingest own git history and status-log milestones"`

---

### Task 6: Daily self-episode + weekly self-reflection

**Files:**
- Create: `backend/brain/selfmodel/episodes.py`
- Modify: `backend/brain/reflection.py` (in `nightly()` after the user episode: `write_self_episode(yesterday, llm)`; in `weekly()`: `self_reflect(now, llm)`)
- Test: `backend/test_self_model.py`

**Interfaces:**
- Consumes: `events.list_events`, `metrics.tool_stats`, `ledger.validate_why`, the existing `reflection._ask(llm, prompt)` / `_json` helpers (reuse them, don't copy), `store.add_episode`, `store.list_episodes`.
- Produces:
  - `day_digest(day: str) -> tuple[str, set[str]]`: the day's events (local date), sorted by importance desc then ts, each line `"[e{id}] {summary}"`, capped at 4000 chars. It returns the text and the set of valid ids `{"e12", ...}`.
  - `write_self_episode(day: str, llm) -> dict | None`. If the digest is empty, it returns None without calling the LLM. The prompt asks for JSON `{"summary": str, "highlights": [{"text","evidence":[ids]}], "struggles": [...], "learned": [...]}` and includes the Global Constraints no-feelings sentence. An item is kept only if all its evidence ids are in the valid set and `validate_why(text, evidence)` passes. If nothing survives, it returns None. Otherwise it calls `store.add_episode(kind="self", day=day, summary=..., data={"highlights","struggles","learned"})` and returns that row. It skips the day if a `kind="self"` episode already exists for it.
  - `self_reflect(now: datetime, llm) -> list[str]`. It uses the last 7 self-episodes plus `tool_stats()` and asks three fixed questions: `"What am I getting better at?"`, `"Where do I keep failing?"`, `"What changed in me?"`. Each surviving cited answer becomes a fact on `subject_id="self"` with predicate `improving` / `struggling` / `changed`, `quote=<joined evidence ids>` and confidence 0.6. Active facts with the same predicate and object are superseded. Each `struggling` item is also pushed to the lessons queue via `backend.brain.lessons.get_queue()` (use its existing push method for a mistake item; check `lessons.py:73-90`). It returns the fact ids.

- [ ] **Step 1: Write the failing tests** (use a `FakeLLM` like `test_brain_drift_routines_curiosity.py`)
```python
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
```
- [ ] **Step 2: Run them and confirm they fail.** `pytest backend/test_self_model.py -k episode -v` → FAIL.
- [ ] **Step 3: Implement** `episodes.py` and the two reflection hooks (each in its own `try/except`).
- [ ] **Step 4: Run them and confirm they pass.** → PASS. Then `pytest backend/ -k reflection -q` → green.
- [ ] **Step 5: Commit.** `git commit -m "feat(self): nightly self-episode and weekly self-reflection with cited evidence"`

---

### Task 7: Self block + `self` intent + context injection

**Files:**
- Create: `backend/brain/selfmodel/block.py`
- Modify: `backend/core/query_classifier.py` (new entry before the `memory` entry, ~line 78), `backend/brain/context.py::now_block` (append the self line or block), `backend/api/chat.py` (`GROUP_SETS["self"]`)
- Test: `backend/test_self_model.py`

**Interfaces:**
- Consumes: latest snapshot (`capabilities`), `metrics.tool_stats`, `store.find_facts("self", …)`, latest `kind="self"` episode, `events.list_events(kind="code_change", since=7 days ago)`.
- Produces:
  - `is_self_query(text: str) -> bool`, matched case-insensitively. The regex is `\b(about yourself|who are you|what are you|what can you( do)?|what did you( do)?|have you changed|what changed in you|your (abilities|capabilities|tools|performance|history|version|model)|how are you doing|whoami)\b`.
  - `identity_line() -> str`, always ≤ 160 chars: `"I am Mayday, running {chat model}, with {n} tools (last change {date of latest code_change or 'unknown'})."`.
  - `render() -> tuple[str, list[str]]` → `(text ≤ 1500 chars, evidence sources)`. The sections, in order, are: identity line; `New this week:` (capability_added/model_change, last 7 days, max 5); `Code changes this week:` (max 3 subjects); `Strong:` / `Weak:` (from facts, with the rate quote); `Yesterday:` (self-episode summary); `Caution:` (one line per weak tool: `"{tool} is {rate:.0%} reliable — confirm before using it."`). A section with no data is omitted. It truncates at a section boundary, never mid-line.
  - `save_version(text: str, evidence: list[str]) -> None`. It inserts into `self_block_versions` only if the text differs from the latest version.
  - Classifier entry: `("self", True, "auto", <sections as memory entry>, ["basic", "self", "memory"], [<the is_self_query regex>])`.
  - `now_block(message)` appends `render()[0]` when `is_self_query(message)` and otherwise only `identity_line()`. It calls `save_version` on a full render.

- [ ] **Step 1: Write the failing tests**
```python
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
```
- [ ] **Step 2: Run them and confirm they fail.** `pytest backend/test_self_model.py -k "self_query or render or classifier" -v` → FAIL.
- [ ] **Step 3: Implement** `block.py`, the classifier entry and the `now_block` append.
- [ ] **Step 4: Run them and confirm they pass.** → PASS. Then `pytest backend/test_tool_router.py backend/test_brain_context.py -q` → green. Router precision and recall must not drop. If an existing router case changes intent, inspect it and narrow the regex rather than editing the old expectation.
- [ ] **Step 5: Commit.** `git commit -m "feat(self): self block, self intent and context injection"`

---

### Task 8: Self tools (registry + routing)

**Files:**
- Create: `backend/brain/selfmodel/tools.py`
- Modify: `backend/assistant/function_registry.py` (5 definitions in `LOCAL_TOOL_DEFINITIONS`, 5 entries in `FUNCTION_MAP`), `backend/api/chat.py` (`SELF_TOOL_NAMES` set → `GROUP_SETS["self"]`)
- Test: `backend/test_self_model.py`

**Interfaces:**
- Consumes: Tasks 2–7.
- Produces (every function returns `str`, ≤ 4000 chars, and never raises; on error it returns `"Self-model unavailable: {short reason}"`):
  - `whoami(detail: bool = False) -> str`: `block.render()[0]`. With `detail=True` it adds the full tool list grouped by group.
  - `my_changes(since: str = "7d", area: str = "") -> str`: `code_change`, `milestone`, `capability_*` and `model_change` events since the date. `since` accepts `Nd`, `YYYY-MM-DD` or ISO. When `area` is set, keep events whose summary contains that area name. Each line is `"{local date} — {summary}"`.
  - `my_activity(day: str = "", since: str = "", kind: str = "") -> str`. It uses the self-episode for `day` if one exists, plus counts by kind and the top 10 events by importance. The default is today.
  - `my_performance(days: int = 30) -> str`: the `tool_stats` table as text, with good/weak facts, active lessons count, and `proactive_health.compute(days)` metrics where `ok is not None`.
  - `capabilities_at_tool(date: str) -> str`: the manifest summary at that date, or `"I have no record of my capabilities before {first snapshot date}."`.
  - Registered tool names: `whoami`, `my_changes`, `my_activity`, `my_performance`, `capabilities_at`. The tool descriptions must say "Answers from Mayday's own recorded history" so the model prefers them over guessing.

- [ ] **Step 1: Write the failing tests**
```python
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

def test_registered_and_routed():
    from backend.assistant.function_registry import FUNCTION_MAP
    from backend.api.chat import GROUP_SETS
    names = {"whoami", "my_changes", "my_activity", "my_performance", "capabilities_at"}
    assert names <= set(FUNCTION_MAP) and names <= GROUP_SETS["self"]
```
- [ ] **Step 2: Run them and confirm they fail.** `pytest backend/test_self_model.py -k "tools or my_changes or registered" -v` → FAIL.
- [ ] **Step 3: Implement** `tools.py` and the registrations (follow the `person_brief` definition at `function_registry.py:2099` as the template).
- [ ] **Step 4: Run them and confirm they pass.** → PASS. Then `pytest backend/test_tool_router.py -q` → green.
- [ ] **Step 5: Commit.** `git commit -m "feat(self): whoami / my_changes / my_activity / my_performance / capabilities_at tools"`

---

### Task 9: Level 4 self-regulation gate

**Files:**
- Modify: `backend/api/chat.py` (in the tool-dispatch path, before a tool's function is executed)
- Modify: `backend/brain/selfmodel/metrics.py` (add `needs_confirmation`)
- Test: `backend/test_self_model.py`

**Interfaces:**
- Consumes: `metrics.reliability`, `_cfg()["gate_tools"]`, `_cfg()["gate_rate"]`.
- Produces:
  - `needs_confirmation(tool: str, args: dict) -> str | None`. It returns None when the tool is not in `gate_tools`, when `args.get("self_confirmed") is True`, when there is not enough data, or when `rate >= gate_rate`. Otherwise it returns exactly: `f"Held back: my {tool} success rate is {rate:.0%} over the last {window_days} days ({calls} calls). Ask the user to confirm the details, then call {tool} again with self_confirmed=true."`.
  - Chat hook: if `needs_confirmation` returns text, do not execute the tool. Append it as the tool result (with `is_error: False`) and record a `self_events` `action` row: source `gate:{conv_id}:{ts}`, summary `"I held back {tool} to confirm with you (reliability {rate:.0%})"`. Strip `self_confirmed` from args before the real execution.

- [ ] **Step 1: Write the failing tests**
```python
def test_gate():
    from backend.brain.selfmodel import metrics as mt
    assert mt.needs_confirmation("gmail_send", {}) is None            # not enough data
    _calls("gmail_send", 7, 3)
    msg = mt.needs_confirmation("gmail_send", {"to": "a"})
    assert msg.startswith("Held back: my gmail_send success rate is 70%")
    assert mt.needs_confirmation("gmail_send", {"self_confirmed": True}) is None
    _calls("list_todos", 1, 9)
    assert mt.needs_confirmation("list_todos", {}) is None             # not a gated tool
```
- [ ] **Step 2: Run it and confirm it fails.** `pytest backend/test_self_model.py::test_gate -v` → FAIL.
- [ ] **Step 3: Implement** `needs_confirmation` and the chat hook (wrapped so that a gate error lets the tool run normally).
- [ ] **Step 4: Run it and confirm it passes.** → PASS. Then do a manual live check after restarting the backend (`--reload` is unreliable on 8772; restart manually). Seed 10 failed `gmail_send` events, ask Mayday to email someone, and the reply should ask for confirmation first.
- [ ] **Step 5: Commit.** `git commit -m "feat(self): level-4 self-regulation — confirm before using unreliable tools"`

---

### Task 10: API endpoints + Self tab

**Files:**
- Modify: `backend/api/brain.py` (router prefix `/api/brain` already exists)
- Create: `frontend/src/components/brain/SelfView.tsx`
- Modify: `frontend/src/components/brain/BrainPanel.tsx` (add a "Self" tab next to the existing views)
- Modify: `docs/api-endpoints.md`
- Test: `backend/test_self_model.py`

**Interfaces:**
- Consumes: Tasks 2–8.
- Produces (all GET, JSON):
  - `/api/brain/self/summary` → `{"block": str, "stats": tool_stats(), "good": [..], "weak": [..], "snapshot_ts": str | None}`
  - `/api/brain/self/events?since=&kind=&limit=200` → `list_events(...)` (limit clamped 1–500)
  - `/api/brain/self/episodes?limit=30` → `list_episodes(kind="self", limit)` with `data` parsed
  - `/api/brain/self/capabilities?at=` → the manifest at `at`, or the latest; 404 if none
  - `/api/brain/self/timeline?since=` → events with kind in (`milestone, code_change, capability_added, capability_removed, model_change`) ascending, for the life-story view
- `SelfView.tsx` has four stacked cards using the existing `Page`/card styles and the palette:
  1. The block text, monospace.
  2. Timeline: a vertical list with a dot colour by kind: milestone `#22c55e`, code_change `#3b82f6`, capability `#eab308`, model_change `#a855f7`.
  3. Tool reliability table: tool, calls, rate, last error. Weak rows use red text `#ef4444`; "not enough data" uses `text-overlay1`.
  4. Recent self-episodes with highlights and struggles.

  Every row with evidence opens the existing `WhyPanel`. Empty states show: `"I'm still building my history — check back after I've done some work."`

- [ ] **Step 1: Write the failing test**
```python
def test_self_api():
    from fastapi.testclient import TestClient
    from backend.main import app
    c = TestClient(app)
    r = c.get("/api/brain/self/summary"); assert r.status_code == 200 and r.json()["block"].startswith("I am Mayday")
    assert c.get("/api/brain/self/events?limit=9999").status_code == 200
    assert c.get("/api/brain/self/capabilities?at=1999-01-01").status_code == 404
```
- [ ] **Step 2: Run it and confirm it fails.** `pytest backend/test_self_model.py::test_self_api -v` → FAIL (404 on summary).
- [ ] **Step 3: Implement** the endpoints, then the frontend tab.
- [ ] **Step 4: Run it and confirm it passes.** → PASS. Then run `cd frontend && npm run build`, which must finish with no TS errors. Open the Brain → Self tab in dev mode and confirm the empty state and populated state render.
- [ ] **Step 5: Commit.** `git commit -m "feat(self): /api/brain/self endpoints and Self tab"`

---

### Task 11: Self-QA benchmark

**Files:**
- Create: `backend/brain_eval/self_qa.py`
- Modify: `backend/brain_eval/run.py` (add the suite)
- Test: `backend/test_self_model.py`

**Interfaces:**
- Consumes: the tables above (ground truth) and the 5 self tools (answers). It is tool-level, with no LLM, so it runs in CI.
- Produces:
  - `generate(n: int = 20, seed: int = 0) -> list[dict]` → `[{"q", "tool", "args", "expect"}]`, drawn from real rows. The templates:
    - `"How many times did you call {tool} on {day}?"` → `my_activity(day)`, expecting the integer count.
    - `"When was {tool} added?"` → `my_changes(since=first snapshot)`, expecting the local date string.
    - `"Which chat model were you using on {date}?"` → `capabilities_at(date)`, expecting the model name.
    - `"What changed on {commit date}?"` → `my_changes(since=date)`, expecting the commit subject.
  - `score(items) -> dict` → `{"n", "correct", "accuracy"}`, where an item is correct if `str(expect)` is a substring of the tool output.
  - A suite in `run.py` prints the accuracy. The target is `accuracy >= 0.90`.

- [ ] **Step 1: Write the failing test**
```python
def test_self_qa_on_seeded_db():
    from backend.brain.selfmodel import capabilities as cap, events as ev
    from backend.brain_eval import self_qa
    cap.snapshot(manifest=M1, now=datetime(2026, 6, 1, tzinfo=timezone.utc))
    cap.snapshot(manifest=M2, now=datetime(2026, 9, 1, tzinfo=timezone.utc))
    ev.record("code_change", "feat: voice — changed my interface", "git:v", ts="2026-12-20T10:00:00+00:00")
    _calls("planner_add", 12, 0)
    res = self_qa.score(self_qa.generate(n=10))
    assert res["n"] > 0 and res["accuracy"] >= 0.9
```
- [ ] **Step 2: Run it and confirm it fails.** `pytest backend/test_self_model.py::test_self_qa_on_seeded_db -v` → FAIL.
- [ ] **Step 3: Implement** `self_qa.py` and wire it into `run.py`.
- [ ] **Step 4: Run it and confirm it passes.** → PASS. Then `python -m backend.brain_eval.run` prints a `self_qa accuracy` line.
- [ ] **Step 5: Commit.** `git commit -m "feat(self): self-QA benchmark in brain_eval"`

---

### Task 12: Docs, privacy hook, full verification

**Files:**
- Modify: `backend/brain/` forget path (find where `forget` supersedes or deletes a fact: `grep -n "def forget" backend/brain backend/memory`)
- Modify: `docs/brain.md` (new "Self-model" section: tables, jobs, tools, the citation rule), `docs/status-log.md` (entry with the test count), `docs/self-model-plan.md` (Status → implemented S1–S7 + L4)
- Test: `backend/test_self_model.py`

**Interfaces:**
- Produces: `events.redact_source(source_prefix: str) -> int`. It sets `summary = "[redacted]"` for rows whose `source` starts with the prefix. `forget` calls it for `actions:`/`suggestions:` rows whose evidence includes the forgotten fact id (look up via `actions.evidence LIKE '%{fid}%'`).

- [ ] **Step 1: Write the failing test**
```python
def test_redact_source():
    from backend.brain.selfmodel import events as ev
    ev.record("action", "I moved the dentist block", "actions:a1")
    assert ev.redact_source("actions:a1") == 1
    assert ev.list_events(kind="action")[0]["summary"] == "[redacted]"
```
- [ ] **Step 2: Run it and confirm it fails.** → FAIL.
- [ ] **Step 3: Implement** `redact_source` and the forget hook. Then update the docs.
- [ ] **Step 4: Full verification.** Run `pytest backend/ -q` (the whole suite must be green, and report the count), then `cd frontend && npm run build`, then `python -m backend.brain_eval.run` (self_qa ≥ 0.90 and the existing metrics not below baseline). Restart the backend and ask in chat: "what can you do?", "what changed in you this week?", "what did you do today?", "how are you doing?". Each answer must quote real numbers and dates from the tables and claim no feelings.
- [ ] **Step 5: Commit.** `git commit -m "docs(self): brain.md, status log; forget redacts self events"`

---

## Production rollout checklist

1. Back up `database/brain/brain.db` (WAL: copy while the backend is stopped).
2. Deploy, then restart the NSSM service (port 8771). The schema is created on start, and the first capability snapshot is the baseline.
3. Run the one-time backfill: `ingest_git('.')` and `ingest_status_log()`. Expect ~67 code changes plus the milestones.
4. Watch it for 48 hours. `self_events` should grow with tool calls, the nightly self-episode should appear the next morning, and errors in the log should stay at debug level only.
5. Kill switch: `self_model.enabled: false` stops all writes, the block and the gate. The tools then return "Self-model unavailable: disabled".

## Follow-up plans (separate, after this ships)

Each is its own subsystem and gets its own plan when this one is live and self-QA holds ≥ 0.90 for 2 weeks.

- **Plan B — Level 5 self-directed growth:** a weekly `propose_improvements()` call. It reads `struggling` facts plus failing tool clusters, writes a failing test drawn from logged cases, and generates a patch on a branch through the sandbox/opencode tools. The patch must pass `pytest` + `brain_eval` + `self_qa`, and it appears as a proactive card. **Merge is human-only.** It may never touch `selfmodel/`, `brain_eval/`, `ledger.validate_why` or config guardrails. Also included: workflow proposals from repeated tool sequences (`workflows` table) and versioned prompt self-tuning with auto-rollback.
- **Plan C — Level 6 self-continuity:** a re-baseline on model change (when `model_change` happens, re-run self_qa and reset strength windows), a signed encrypted export/import of self tables, a shared ledger for Telegram/voice/A2A instances, and an A2A `agent-card.json` generated from the latest snapshot.
- **Plan D — Level 7 relational self:** a combined timeline of user drift plus self evolution, per-domain earned-autonomy levels computed from the track record (user-revocable), and a yearly "state of us" review generated with the same citation rule.
