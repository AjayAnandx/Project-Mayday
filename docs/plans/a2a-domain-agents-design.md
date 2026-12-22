# A2A domain agents: design

Status: proposal (2026-12-21). Research behind it: `research/technical-mcp-wrapping-and-a2a-for-mayday-2026-12-21.md`.

## Goal

Split Mayday's domains (research, projects, music, mail) into **specialist agents** that the main assistant talks to over **A2A**. Each agent owns its store and its tools, which it can also expose over **MCP**. The user still talks to one Mayday.

## Decision (2026-12-21): MCP for every domain, A2A only for long jobs

- **All 179 built-in tools** are served as **12 domain MCP servers**: planner, memory, files, documents/OCR, data, research, projects, browser, system, mail, maps and music. Mayday's AI calls them over MCP. Inside Mayday the connection is in memory, so the cost per call is about 1 ms. The same servers run over stdio for Claude Code, Claude Desktop and IDEs.
- **A2A** is used only where a job runs for minutes in the background: the **research** and **builder** agents first, then **mail** (background triage) and, optionally, **music**. Planner, memory and system stay direct MCP calls. Almost every message uses them, and an A2A hop would roughly double the model calls and slow every reply.
- **Why not A2A for every domain:** every agent runs its own model loop. Multi-agent runs cost about 15× the tokens of a chat (Anthropic), and most multi-agent failures come from coordination between agents (MAST, NeurIPS 2025). See `research/technical-mcp-wrapping-and-a2a-for-mayday-2026-12-21.md`.

```
Mayday (one agent: recall · route · act · reply · capture)
 ├─ MCP (in memory) → mayday-planner · memory · files · documents · data · research
 │                    projects · browser · system · mail · maps · music
 ├─ MCP (stdio)     → git · GitHub · Exa · fetch · opencode · Playwright · UI design
 └─ A2A             → research agent · builder agent · (mail agent) · (music agent)
                      each agent uses the same domain MCP servers for its own tools
```

## The rule this design follows

From the A2A docs: *"A2A connects the agents to each other; MCP connects each agent to its own tools."* So:

- **Agents** talk to agents over **A2A** (tasks, streaming, push updates).
- **Tools** are reached over **MCP**, or by an in-process call inside their own agent.
- MCP servers never call each other. Data moves between domains only as A2A messages and artifacts.

## Where the lines go

The 25 tool groups in `GROUP_SETS` (`backend/api/chat.py`) map onto five agents:

| Agent | Owns (stores) | Tool groups | Why it is a separate agent |
|---|---|---|---|
| **Mayday (orchestrator)** | `mayday.db`, `brain.db`, planner | core, basic, todo, calendar, memory, conversation, notification, system, file, maps, skill, screenshot, document | Fast, personal and used in almost every turn. It holds the user context, so it stays the hub |
| **Research agent** | research store (`data.research_path`, research `.db`) | research, data, fetch, Exa | Long (minutes), broad, parallel work. This is the case where evidence shows multi-agent pays off |
| **Builder agent** | project store, sandbox, component store | project, scaffold, visual_test, git, github, opencode, browser, design_mcp | Long, multi-step coding with many tools. Its own context keeps code noise out of chat |
| **Music agent** | music history, taste, releases | music | Separate taste model; runs background release watching |
| **Mail agent** | Gmail store, mailboxes | gmail | Untrusted input. An isolated agent is a natural taint boundary |

Planner and memory are **not** split out. Every turn needs them, and an extra A2A hop would add a model round-trip to nearly every message.

## Architecture

```
                          User (desktop · phone · voice · Telegram)
                                        │  REST / WS (unchanged)
                     ┌──────────────────▼───────────────────┐
                     │  Mayday orchestrator (chat engine)   │
                     │  recall · route · act · reply · capture
                     │  planner + brain + core tools (in-process)
                     │  A2A client + agent registry          │
                     └───┬──────────┬───────────┬──────────┬─┘
                  A2A    │          │           │          │   (tasks, SSE, push)
            ┌────────────▼┐  ┌──────▼─────┐ ┌───▼──────┐ ┌─▼─────────┐
            │ Research    │  │ Builder    │ │ Music    │ │ Mail      │
            │ agent       │  │ agent      │ │ agent    │ │ agent     │
            │ /a2a/research│ │ /a2a/builder│ │ /a2a/music│ │ /a2a/mail │
            └──┬──────────┘  └──┬─────────┘ └──┬───────┘ └──┬────────┘
          MCP / in-process   MCP / in-proc   in-proc        in-proc
            │                  │               │              │
      research store,      project store,   music history,  Gmail store
      Exa, fetch, arXiv    sandbox, git,    taste, YouTube
                           GitHub, Playwright
```

Every agent runs **in the same FastAPI process** at first, mounted at `/a2a/{agent}` and served at `/.well-known/agent-card.json` per agent. That keeps it single-process and local, with no new services. Because A2A is plain HTTP, any agent can later move to another machine (for example a cloud box for the builder) without code changes.

## Pieces

1. **Agent card** per agent: name, skills (2–5 each), input/output modes, auth scheme. Example skills:
   - Research: `deep_research(question)`, `find_sources(topic)`, `export_report(topic, format)`
   - Builder: `build_site(spec)`, `run_and_screenshot(project)`, `fix_issue(project, description)`
   - Music: `play(request)`, `recommend(mood)`, `new_releases()`
   - Mail: `triage()`, `draft_reply(thread_id)`, `owed_replies()`. Sending stays with the orchestrator, behind an approval card.
2. **Agent runner**: a small loop that reuses `LLMClient` and the existing tool functions for that agent's groups only (about 10–40 tools, so no router is needed inside). It uses the worker tier model by default.
3. **A2A server**: the official `a2a-sdk` (pin spec 1.0), mounted on the existing app. Task state goes into a new `a2a_tasks` table in `mayday.db`.
4. **Orchestrator client**:
   - One tool per agent, `ask_<agent>(request)`, which the router sees as a normal tool.
   - A generic `delegate_task(agent, request)` for long jobs. It returns a task id at once.
   - Progress arrives by push or SSE and goes into the existing notification queue (`/api/notifications/fired`), so the desktop, phone and Telegram all see it.
5. **Optional MCP face**: each agent's tools can also be served over MCP (FastMCP, stdio) so Claude Code or Desktop can use the research or project store directly.

## How a request flows

"Research the best vector DBs and build a comparison page":

1. The orchestrator recalls context and routes. Intent = research + build.
2. `delegate_task(research, "compare vector DBs …")` returns task `T1` (state `working`). The chat replies at once: "Research started."
3. The research agent runs its own loop (search, extract, verify) and streams progress. It ends `completed` with an artifact: report.md plus a sources.json data part.
4. The orchestrator gets the push, notifies the user, then `delegate_task(builder, "build page from artifact T1")`. The artifact is passed as a data part, **marked tainted**.
5. The builder agent scaffolds, runs and screenshots, then returns the project path and a screenshot as artifacts.
6. The orchestrator replies with an OpenUI card (screenshot and link), and capture stores the decision in memory.

If an agent needs more from the user, it sets the task state to `input-required`. The orchestrator shows that as a chat question or chip, and sends the answer back on the same task.

## Safety

- **Taint crosses boundaries.** Text in every artifact or message from another agent is tainted for the rest of that turn, so the `mail_taint` rules apply to it as well.
- **Approvals stay at the hub.** No agent sends mail, deletes files or runs unknown commands itself. It returns a *proposed action*, and the orchestrator shows the existing approval card.
- **Auth.** At first the agents are only reachable on localhost behind `OriginGuard`, and each agent card declares a bearer token stored in `config.yaml`. Remote agents later need signed cards and mTLS.
- **Budget.** Agent model calls count against the existing daily background budget (`brain/budget.py`).

## Costs and when *not* to delegate

- Each hop adds a model call. Quick requests ("play something calm", "what's on today") call the agent's tools directly from the orchestrator, as today. Use A2A only for multi-step or long jobs.
- A multi-agent run uses roughly 15× the tokens of a chat (Anthropic). Keep agents on the worker tier, and keep the orchestrator on the interactive tier.
- Agents do not share memory. The orchestrator passes the needed context in the request; agents never read `brain.db` directly.

## Phases

See **Implementation plan** below. Part A (tasks A1–A5) builds the domain MCP servers. Part B (tasks B0–B6) builds the A2A agents. Part A ships on its own.

## Open questions

- Should quick music commands keep a direct path? Proposed: yes, and delegate only "make me a playlist for …".
- Should the builder later run on a separate machine (GPU or cloud)? A2A makes that a config change.
- Should we use bridge projects (`mcp-a2a-bridge`) instead of `a2a-sdk`? Proposed: no for our own agents; bridges only to reach outside A2A agents.

---

# Implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** (A) Serve all 179 built-in tools as 12 domain MCP servers (planner, memory, files, documents/OCR, data, research, projects, browser, system, mail, maps, music). Mayday's AI calls them over MCP (in memory), and Claude Code, Claude Desktop and IDEs can use them over stdio. (B) Split research, builder, music and mail into A2A agents that the Mayday orchestrator delegates long jobs to.

**Architecture:**

- **Part A, the domain MCP servers.** `build_domain_server()` wraps the existing functions and schemas, so no tool is defined twice and tool names stay the same. `MCPManager.add_server_inprocess()` connects them in memory, and a `tools.builtin_via_mcp` flag switches the chat engine over.
- **Part B, the A2A agents.** Each domain agent is an `AgentRunner`: a worker-tier model loop over only that agent's tool groups. Each one is mounted inside the existing FastAPI app at `/a2a/{name}` with the official `a2a-sdk`.
- **Delegation.** The orchestrator gets two tools, `delegate_task` and `get_delegated_task`. They talk to an agent through the A2A client, store task state in `mayday.db`, and fire a Mayday notification when a task finishes.

**Tech Stack:** Python 3.11, FastAPI, `mcp` 1.28.1 (installed; low-level `Server`), `a2a-sdk` (pinned in Task B0), pytest, SQLite through `backend/db/database.py`.

**Spec:** `docs/a2a-domain-agents-design.md`. Research behind it: `research/technical-mcp-wrapping-and-a2a-for-mayday-2026-12-21.md`.

### Global Constraints

- Everything is off by default: `tools.builtin_via_mcp: false`, `mcp_server.enabled: false` and `agents.enabled: false` in `config.yaml`. With both off, Mayday must behave exactly as it does today.
- A2A spec version **1.0**. Pin `a2a-sdk` to the exact version recorded in Task B0.
- Agents run in-process at `/a2a/{name}`. The Agent Card is served at `/a2a/{name}/.well-known/agent-card.json`.
- Every A2A request needs the header `Authorization: Bearer <agents.token>`. OriginGuard (`backend/main.py:117`) still applies.
- Agents use `get_worker_client()`. The orchestrator stays on its current tier.
- Agent loop limit: `agents.max_rounds` (default **12**) rounds per task.
- Tool names never change when they move behind MCP. External clients never get `NEVER_EXTERNAL` (Task A4). Agents never run `NEVER_EXTERNAL` tools either; an agent returns a **proposed action** instead.
- Agent results are untrusted. `delegate_task` and `get_delegated_task` are added to `mail_taint.WEB_READ_TOOLS`.
- Agent model calls count against the brain daily budget (`backend/brain/budget.py`).
- Tests live in `backend/test_<name>.py` and use the existing pytest style. Do not call real network or LLM services; use fakes.

### Review Focus

1. **Agent unreachable or the token is wrong.** `delegate_task` must return a clear error string, not raise, and must not leave a task stuck in `working`. Tests: `test_delegate_unreachable_agent` and `test_a2a_rejects_bad_token`.
2. **The backend restarts while a task is `working`.** On startup, stale `working` tasks older than 30 minutes become `failed` with reason `"interrupted by restart"`. Test: `test_stale_tasks_failed_on_start`.
3. **An agent tries a destructive tool.** The runner must not execute it. It records a `proposed_action` artifact instead. Test: `test_runner_blocks_destructive_tool`.
4. **A tool is called through MCP that belongs to another domain, or approvals are skipped on the MCP path.** The server returns `isError`, and `fs_delete` still asks for approval. Tests: `test_domain_server_rejects_foreign_tool` and `test_file_confirm_still_enforced_via_mcp`.
5. **The agent's answer contains injected instructions.** After `get_delegated_task` returns, the turn is web-tainted, so `gmail_send`/file writes are filtered. Test: `test_delegate_result_taints_turn`.

---

### Part A: Built-in tools as domain MCP servers

All 179 functions in `FUNCTION_MAP` move behind **12 domain MCP servers**. The chat engine then discovers and calls them through `MCPManager`, like git or Exa. Tools are **not renamed**, so `GROUP_SETS`, `mail_taint`, `file_confirm` and the brain tool planner all keep working unchanged.

Inside Mayday each server is connected **in memory**, with no subprocess and no socket. External clients run the same servers over stdio.

| Server | Tools (by current name) |
|---|---|
| `mayday-planner` | `plan_*` (11), `create/update/delete/list_todo(s)`, `create/update/delete/list_event(s)`, `query_events`, `create/delete/list_reminder(s)`, `ask_user`, `record_answer` |
| `mayday-memory` | `recall`, `recall_entity`, `remember`, `forget`, `delete_entity`, `set_status`, `person_brief`, `get_conversations`, `get_conversation_history`, `mark_conversation_important`, `query_operations`, `unified_search` |
| `mayday-files` | `fs_*` (13), `read_file`, `write_file`, `append_file`, `list_directory` |
| `mayday-documents` (PDF, OCR, screenshots) | `upload_pdf`, `read_pdf`, `list_pdfs`, `search_pdfs`, `rename_pdf`, `delete_pdf`, `convert_md_to_pdf`, `locate_and_prepare_file`, `get/list/delete_screenshot(s)` |
| `mayday-data` (analysis) | `import_data`, `import_data_to_store`, `list_imported_files`, `extract_data_from_sources`, `add_data_point`, `batch_add_data_points`, `generate_chart`, `export_research_dataset`, `export_dataset_pdf` |
| `mayday-research` | the other `RESEARCH_TOOL_NAMES` (`research_*`, `create_research`, `search_academic`, reports, hypotheses …), `research_agent`, `web_search_and_fetch`, `web_search_exa`, `web_fetch_exa`, `web_search_advanced_exa` |
| `mayday-projects` | project and `sandbox_*` (20), scaffold and component store (4), `check_element`, `visual_diff`, `update_baseline`, `design_generate_*`, `design_write_spec`, `find_free_port` |
| `mayday-browser` | `Playwright_*` (10), `cdp_health_check`, `cdp_performance`, `capture_page_screenshot` |
| `mayday-system` | `open_application`, `close_application`, `get_active_window`, `get_system_info`, `get/set_volume`, `copy_to_clipboard`, `get_weather` |
| `mayday-mail` | `gmail_*` (9) |
| `mayday-maps` | `maps_*` (9) |
| `mayday-music` | `music_*` (4), `video_popup` |

A tool used by two groups, such as `add_data_point` (research and data), lives in **one** server only. `GROUP_SETS` still lets both intents route to it.

#### Task A1: Domain map and server factory

**Files:**
- Create: `backend/mcp_servers/__init__.py`, `backend/mcp_servers/domains.py`, `backend/mcp_servers/factory.py`
- Modify: `backend/assistant/function_registry.py`. Extract the `if name in FUNCTION_MAP:` branch of `dispatch_call` (lines 3103–3159) into `async def run_builtin(name: str, arguments: dict, mcp_manager=None) -> str`. Keep the code exactly as it is, including argument repair, retries, hints and token accounting. `dispatch_call` then calls `run_builtin` instead.
- Test: `backend/test_mcp_domains.py`

**Interfaces:**
- Consumes: `FUNCTION_MAP`, `get_tool_definitions()` (the source of every schema), `run_builtin`
- Produces:
  - `DOMAINS: dict[str, frozenset[str]]`, with the 12 keys in the table above (without the `mayday-` prefix)
  - `domain_of(tool: str) -> str | None`
  - `builtin_definitions() -> list[dict]`, which is today's `get_tool_definitions(None)` minus any `_mcp_server` tools
  - `build_domain_server(domain: str, mcp_manager_ref: Callable[[], object | None] = lambda: None, only: set[str] | None = None) -> mcp.server.lowlevel.Server`

  The server's `list_tools` turns each OpenAI-format definition into `types.Tool(name, description, inputSchema)`. Its `call_tool` returns `[TextContent(text=await run_builtin(name, args, mcp_manager_ref()))]` and rejects names outside the domain (or outside `only`) with `isError=True`.

  `mcp_manager_ref` exists because some built-ins (for example Playwright wrappers) take `mcp_manager`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_every_builtin_in_exactly_one_domain():
    owned = [t for d in DOMAINS.values() for t in d]
    assert len(owned) == len(set(owned))
    exposed = {d["function"]["name"] for d in builtin_definitions()}
    assert exposed <= set(owned)            # every tool the model can see is served
    assert set(owned) <= set(FUNCTION_MAP)  # no phantom names

async def test_domain_server_lists_its_tools():
    # in-memory session to build_domain_server("planner")
    names = {t.name for t in (await s.list_tools()).tools}
    assert "plan_add" in names and "fs_delete" not in names

async def test_domain_server_calls_run_builtin(monkeypatch):
    # patch run_builtin -> "OK:"+name ; call plan_list -> text "OK:plan_list", isError False

async def test_domain_server_rejects_foreign_tool():
    r = await s.call_tool("fs_delete", {})   # on planner server
    assert r.isError is True

async def test_dispatch_call_unchanged_after_extract(monkeypatch):
    # existing behaviour: dispatch_call("get_weather", {...}) still returns the function's result
```

Use `mcp.shared.memory.create_connected_server_and_client_session(server)` for the sessions.

- [ ] **Step 2: Run** `pytest backend/test_mcp_domains.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the three modules and the `run_builtin` extraction.
- [ ] **Step 4: Run** `pytest backend/test_mcp_domains.py backend/test_tool_router.py backend/test_file_confirm.py backend/test_mail_taint.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(mcp): domain map and MCP server factory for built-in tools`.

#### Task A2: In-memory servers in MCPManager

**Files:**
- Modify: `backend/assistant/mcp_manager.py`
- Test: `backend/test_mcp_domains.py`

**Interfaces:**
- Produces:
  - `async MCPManager.add_server_inprocess(self, name: str, server: mcp.server.lowlevel.Server) -> None`. It opens an in-memory client session, using the same mechanism as `mcp.shared.memory.create_connected_server_and_client_session`, entered into an `AsyncExitStack` and stored in `self._sessions[name]` and `self._exit_stacks[name]`.
  - `close()` tears it down like the stdio servers.
  - `discover_tools()` and `call_tool()` need **no** changes.

- [ ] **Step 1: Write the failing tests.**
  - `test_manager_inprocess_discover_and_call`: add the planner server, then `discover_tools()` contains `plan_add` with `_mcp_server == "mayday-planner"`, and `call_tool("plan_list", {})` returns the patched text.
  - `test_manager_close_inprocess`: after `close()`, `_sessions` is empty and no task leaks. Use `asyncio.all_tasks()` before and after.
- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement** the method.
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** with `feat(mcp): in-process (in-memory) MCP servers in MCPManager`.

#### Task A3: The chat engine calls built-ins through MCP (behind a flag)

**Files:**
- Modify:
  - `backend/api/chat.py`, around line 2352. After the stdio servers, when `tools.builtin_via_mcp` is true, run `await mcp.add_server_inprocess(f"mayday-{d}", build_domain_server(d, lambda: mcp))` for each domain.
  - `backend/assistant/function_registry.py`:
    - `get_tool_definitions(mcp_tools, builtin_via_mcp=False)` drops the built-in definitions when the flag is on, because the MCP copies replace them.
    - `dispatch_call` sends a `FUNCTION_MAP` name to `mcp_manager.call_tool` when the flag is on and a manager is present; otherwise it calls `run_builtin`.
    - Read the flag once from `load_config()`, cached.
  - `config.yaml`: add `tools: {builtin_via_mcp: false}`.
- Test: `backend/test_mcp_domains.py`

Constraints:
- The `apply_overrides` brain description tweaks must still apply to the MCP copies. They already run on the merged list, so do not bypass them.
- Callers without an `MCPManager` keep the direct path: the scheduler, Telegram tools, agents and evals all call `dispatch_call(name, args)` with none.

- [ ] **Step 1: Write the failing tests.**
  - `test_flag_off_definitions_identical`: with the flag off, the names and schemas of `get_tool_definitions()` are identical to the current output (snapshot taken before the change).
  - `test_flag_on_same_names_and_schemas`: with the flag on, the merged tool names equal the flag-off set and each `parameters` is equal. Only `_mcp_server` is added.
  - `test_flag_on_dispatch_goes_through_mcp`: spy on `MCPManager.call_tool`, then `dispatch_call("plan_list", {}, mcp_manager=m)` calls it exactly once, and `run_builtin` is reached through the server.
  - `test_no_manager_falls_back_direct`: `dispatch_call("plan_list", {})` with no manager calls `run_builtin` directly.
  - `test_file_confirm_still_enforced_via_mcp`: `fs_delete` through MCP with no approval returns the pending-confirmation JSON, not a deletion.
- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest backend -q`. Expected: everything passes with the flag off, then everything passes with `MAYDAY_TOOLS_BUILTIN_VIA_MCP=1`. Add that env override through the `_walk_and_override` mechanism in `backend/core/config.py`.
- [ ] **Step 5: Commit** with `feat(mcp): chat engine can call built-in tools via domain MCP servers (flagged)`.

#### Task A4: The same servers for outside clients

**Files:**
- Create: `backend/mcp_servers/__main__.py`, `.mcp.json.example`
- Modify: `backend/mcp_servers/domains.py`, `config.yaml`
- Test: `backend/test_mcp_domains.py`

**Interfaces:**
- Produces:
  - `python -m backend.mcp_servers <domain>`, which runs `build_domain_server(domain, only=external_allowed(domain, cfg))` over `mcp.server.stdio.stdio_server()`
  - `NEVER_EXTERNAL: frozenset[str]`
  - `external_allowed(domain: str, cfg: dict) -> set[str]`

External clients (Claude Code, Desktop, IDEs) bypass Mayday's chat approvals, so external exposure is stricter:
- `NEVER_EXTERNAL` = `gmail_send`, `gmail_reply`, `gmail_modify`, `fs_delete`, `fs_move`, `fs_send`, `write_file`, `sandbox_exec`, `sandbox_delete_file`, `delete_pdf`, `delete_screenshot`, `plan_delete`, `plan_nudge`, `plan_delegate`, `forget`, `delete_entity`, `open_application`, `close_application`, `delete_todo`, `delete_event`, `delete_reminder`.
- Config `mcp_server: {enabled: false, domains: [planner, memory, research, documents, data], allow_write: false}`.
- With `allow_write: false`, only tools whose names start with `list_`, `get_`, `read_`, `search_`, `query_`, `recall` or `plan_list`/`plan_day`/`plan_people`, or that are in an explicit `READ_ONLY_EXTRA` set (`unified_search`, `person_brief`, `fs_tree`, `fs_find`, `fs_info`, `research_status`, `research_sources`, `research_claims`, `maps_route`, `get_weather`), are served.

- [ ] **Step 1: Write the failing tests.**
  - `test_external_never_serves_destructive`: for every domain with `allow_write: True`, `external_allowed(...)` and `NEVER_EXTERNAL` share nothing.
  - `test_external_read_only_by_default`: with `allow_write: False`, `"plan_add" not in external_allowed("planner", cfg)` and `"plan_list" in ...`.
  - `test_main_refuses_when_disabled`: running `__main__` with `enabled: false` exits non-zero with a message (use `subprocess` with `timeout=20`).
- [ ] **Step 2: Run the tests.** Expected: FAIL.
- [ ] **Step 3: Implement.** Add `.mcp.json.example` with one entry per domain, for example `"mayday-planner": {"command": ".\\venv\\Scripts\\python.exe", "args": ["-m", "backend.mcp_servers", "planner"]}`.
- [ ] **Step 4: Run the tests.** Expected: PASS. Manual check: with Claude Code in this repo, "what's on my plan today?" calls `plan_day` on `mayday-planner`.
- [ ] **Step 5: Commit** with `feat(mcp): run domain servers over stdio for Claude Code/Desktop, read-only by default`.

#### Task A5: Measure, then turn the flag on

**Files:**
- Create: `backend/scripts/bench_mcp_dispatch.py`
- Modify: `docs/status-log.md`, `docs/api-endpoints.md` (an "MCP servers" section), `CLAUDE.md` (one line: "Built-in tools are served as 12 domain MCP servers (`backend/mcp_servers/`), in-memory inside Mayday, stdio for external clients; flag `tools.builtin_via_mcp`")

- [ ] **Step 1:** The benchmark script calls `plan_list` and `get_weather` (patched) 200 times each, directly and through the in-memory MCP path. It prints p50 and p95 in ms. **Gate:** the in-memory p95 overhead is below 5 ms per call. If it is above, stop and report to the user before going on.
- [ ] **Step 2:** Run `python -m backend.brain_eval.run` with the flag off and with it on. **Gate:** tool-choice precision and recall are unchanged (±0.5 pt), because names and schemas are identical.
- [ ] **Step 3:** Live check with `npm run dev` and the flag on: chat "add pay rent friday p1", "read my last uploaded pdf", "import data.csv and chart column B", "list files in Downloads". Each works, and the backend logs show the `mayday-*` server names.
- [ ] **Step 4:** Set `tools.builtin_via_mcp: true` in `config.yaml` **only if both gates passed**. Record the numbers in the status log.
- [ ] **Step 5: Commit** with `feat(mcp): built-in tools served via domain MCP servers by default`.

---

### Part B: A2A domain agents

#### Task B0: Pin and verify `a2a-sdk` (spike, ½ day)

**Files:**
- Modify: `requirements.txt` (add `a2a-sdk[http-server]==<version>`)
- Create: `docs/a2a-sdk-notes.md` (≤40 lines)

- [ ] **Step 1:** Run `.\venv\Scripts\pip install "a2a-sdk[http-server]"`, then `pip show a2a-sdk`. Record the version.
- [ ] **Step 2:** Write a throwaway script in the scratchpad (not in the repo). It builds an `AgentCard` and an echo `AgentExecutor`, mounts the SDK's Starlette/FastAPI app, and calls it with the SDK client (`message/send` plus a streaming call).
- [ ] **Step 3:** Record in `docs/a2a-sdk-notes.md` the exact names of:
  - the app class
  - the `AgentExecutor.execute(context, event_queue)` signature
  - `TaskUpdater` methods
  - the client class
  - the method names (spec 1.0 versus 0.3)
  - how to add auth middleware

  Tasks B4 and B5 use these names. **If the SDK cannot be mounted under a prefix inside FastAPI, stop and tell the user.** The fallback is a separate uvicorn port per agent, and that changes the design.
- [ ] **Step 4: Commit** with `chore(a2a): pin a2a-sdk and record its API`.

#### Task B1: A2A task store

**Files:**
- Create: `backend/agents/__init__.py`, `backend/agents/task_store.py`
- Test: `backend/test_agent_tasks.py`

**Interfaces:**
- Produces: `class AgentTaskStore(db: Database)` with these methods:
  - `create(agent: str, request: str, conversation_id: str | None) -> str` (task id `t_<hex12>`)
  - `set_state(task_id: str, state: str, note: str = "") -> None`. Raises `ValueError` on an illegal transition.
  - `add_artifact(task_id: str, kind: str, content: str) -> None`. `kind` is one of `text|data|file|proposed_action`.
  - `get(task_id: str) -> dict | None`, returning `{id, agent, state, request, notes, artifacts, created_at, updated_at}`
  - `list_active() -> list[dict]`
  - `fail_stale(older_than_s: int = 1800) -> int`
  - a module-level `get_task_store() -> AgentTaskStore` singleton on `mayday.db`

States and legal transitions:

| From | To |
|---|---|
| `submitted` | `working`, `rejected`, `canceled` |
| `working` | `input-required`, `completed`, `failed`, `canceled` |
| `input-required` | `working`, `canceled` |

`completed`, `failed`, `canceled` and `rejected` are terminal.

Tables:
- `a2a_tasks(id TEXT PK, agent TEXT, state TEXT, request TEXT, conversation_id TEXT, notes TEXT, created_at REAL, updated_at REAL)`
- `a2a_artifacts(task_id TEXT, kind TEXT, content TEXT, created_at REAL)`

- [ ] **Step 1: Write the failing tests:**
  - `test_task_lifecycle_happy_path` (create → working → completed, artifacts kept)
  - `test_illegal_transition_raises` (completed → working raises `ValueError`)
  - `test_stale_tasks_failed_on_start` (a `working` task with `updated_at` older than 1800 s → `fail_stale()==1`, state `failed`, note `"interrupted by restart"`)

  Use a `Database(tmp_path / "t.db")`.
- [ ] **Step 2: Run** `pytest backend/test_agent_tasks.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Use `db.transaction()` for writes, and run `CREATE TABLE IF NOT EXISTS` in `__init__`.
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** with `feat(agents): A2A task store in mayday.db`.

#### Task B2: Agent specs and the agent runner

**Files:**
- Create: `backend/agents/registry.py`, `backend/agents/runner.py`
- Test: `backend/test_agent_runner.py`

**Interfaces:**
- Consumes:
  - `GROUP_SETS` from `backend.api.chat`. If importing it causes a cycle, move `GROUP_SETS` to `backend/core/tool_groups.py` and re-import it in `chat.py`, so there is one source.
  - `FUNCTION_MAP`, `get_tool_definitions`, `dispatch_call`
  - `get_worker_client().chat(messages, tools=..., max_tokens=...)`
  - `budget` from `backend.brain.budget`
- Produces:
  - `@dataclass(frozen=True) AgentSpec(name: str, description: str, groups: tuple[str, ...], skills: tuple[dict, ...], system_prompt: str)`
  - `AGENTS: dict[str, AgentSpec]` with the keys `research`, `builder`, `music`, `mail`
  - `agent_tool_names(spec) -> set[str]`, which is the union of `GROUP_SETS[g]` minus `NEVER_EXTERNAL` (imported from `backend.mcp_servers.domains`)
  - `async run_agent(spec: AgentSpec, request: str, task_id: str, store: AgentTaskStore, llm=None, max_rounds: int = 12) -> str`, which returns the final text and also stores it as a `text` artifact

Groups for each agent come from the design doc:

| Agent | Groups |
|---|---|
| research | `research`, `data`, `fetch` |
| builder | `project`, `scaffold`, `visual_test`, `git`, `github`, `opencode`, `browser`, `design_mcp` |
| music | `music` |
| mail | `gmail` |

The mail agent removes `gmail_send`. Exa tools are MCP and are not in `FUNCTION_MAP`; the research agent reaches web search through `web_search_and_fetch`.

- [ ] **Step 1: Write the failing tests.** Use a `FakeLLM` whose `.chat()` returns scripted OpenAI-style responses.

```python
async def test_runner_calls_only_own_tools(): ...
    # fake asks for "plan_add" (not in research) -> tool result says not available; dispatch never called for it

async def test_runner_blocks_destructive_tool(): ...
    # builder fake asks for "delete_file" -> no dispatch; artifact kind "proposed_action" with name+args JSON

async def test_runner_stops_at_max_rounds(): ...
    # fake always returns a tool call -> state "failed", note contains "max rounds"

async def test_runner_completes_and_stores_text(): ...
    # one tool call then final text -> state "completed", text artifact == final text

def test_agent_tool_sets_disjoint_from_never_expose():
    for s in AGENTS.values(): assert not agent_tool_names(s) & NEVER_EXTERNAL
```

- [ ] **Step 2: Run** `pytest backend/test_agent_runner.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `run_agent`.**
  1. Build `messages = [system_prompt, user request]` and `tools` = the definitions filtered to `agent_tool_names`.
  2. Loop up to `max_rounds` times:
     - Call `llm.chat` through `asyncio.to_thread`.
     - For each tool call: if the name is not allowed, append a tool message `"not available to this agent"`. If it is in `NEVER_EXTERNAL`, record `proposed_action` and append a tool message `"recorded for user approval"`. Otherwise run `await dispatch_call(name, args)`.
     - Stop when a reply has no tool calls.
  3. Charge one budget unit per LLM call, using the brain budget's existing call (check its name in `backend/brain/budget.py`). When the budget is exhausted, end the task as `failed` with the note `"daily budget reached"`.
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** with `feat(agents): domain agent specs and worker-tier agent runner`.

#### Task B3: Mount the A2A server endpoints

**Files:**
- Create: `backend/agents/a2a_server.py`
- Modify: `backend/main.py` (mount when `agents.enabled`; call `get_task_store().fail_stale()` in the startup lifespan next to the scheduler start, around line 63), `config.yaml` (the `agents:` block)
- Test: `backend/test_a2a_server.py`

**Interfaces:**
- Consumes: the SDK names from `docs/a2a-sdk-notes.md`, `AGENTS`, `run_agent`, `get_task_store`
- Produces:
  - `build_agent_card(spec: AgentSpec, base_url: str) -> AgentCard`
  - `mount_agents(app: FastAPI, cfg: dict) -> list[str]` (the mounted names)
  - a `MaydayAgentExecutor(spec)` that implements the SDK executor: create or update the store task, `await run_agent(...)`, and emit SDK status and artifact events

Config:

```yaml
agents:
  enabled: false
  token: ""          # required when enabled; set via MAYDAY_AGENTS_TOKEN env
  max_rounds: 12
  public_base_url: http://localhost:8771
  list:
    research: {enabled: true,  url: ""}   # url "" = in-process mount
    builder:  {enabled: true,  url: ""}
    music:    {enabled: false, url: ""}
    mail:     {enabled: false, url: ""}
```

- [ ] **Step 1: Write the failing tests** with FastAPI `TestClient` and `run_agent` monkeypatched to return `"done"`:
  - `test_agent_card_served`: GET `/a2a/research/.well-known/agent-card.json` returns 200, the name is `research`, there is at least one skill, and the security scheme is bearer.
  - `test_a2a_rejects_bad_token`: a POST without the token returns 401.
  - `test_a2a_send_message_completes`: send a message with the token; the response task state is `completed` and its artifact text is `"done"`.
  - `test_agents_disabled_mounts_nothing`: `enabled: false` makes `/a2a/research/...` return 404.
  - `test_enabled_without_token_refuses_to_mount`: `mount_agents` raises `ValueError` with "agents.token".
- [ ] **Step 2: Run** `pytest backend/test_a2a_server.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Each enabled agent with `url: ""` gets its own SDK app mounted at `/a2a/{name}`, wrapped in a small ASGI bearer-token check. The token is compared with `hmac.compare_digest`.
- [ ] **Step 4: Run the tests.** Expected: PASS. Then run `pytest backend -q -x` and expect no regressions with agents disabled.
- [ ] **Step 5: Commit** with `feat(agents): mount domain agents as A2A servers`.

#### Task B4: Orchestrator delegation tools

**Files:**
- Create: `backend/agents/client.py`
- Modify:
  - `backend/assistant/function_registry.py`: add two functions to `FUNCTION_MAP` and their definitions
  - `backend/api/chat.py` (`GROUP_SETS`, line 925): add an `"agents"` group, and add keywords to the router index so "research … in the background" or "build … site" reaches it
  - `backend/core/mail_taint.py`: add both tools to `WEB_READ_TOOLS`
- Test: `backend/test_agent_delegate.py`

**Interfaces:**
- Consumes: the SDK client (from the notes), `AGENTS`, `cfg["agents"]`, `get_task_store()`, `get_scheduler().fire_notification(title, body, category="agent_task", action_page="chat", extra={"task_id": ...})`
- Produces:
  - `async delegate_task(agent: str, request: str) -> str`. It returns JSON `{"task_id","agent","state"}` at once and starts a background `asyncio` task that streams or polls the agent until a terminal state, mirroring each state into the store.
  - `def get_delegated_task(task_id: str) -> str`, returning JSON: `get()` plus the artifacts, with each artifact truncated to 8,000 characters.
  - `def list_delegated_tasks() -> str`

  On a terminal state, `fire_notification(f"{agent} agent finished", first 200 chars of the text artifact)`. On `failed`, the title is `"{agent} agent failed"` and the body is the note.

- [ ] **Step 1: Write the failing tests.** Fake the SDK client; it must make no HTTP calls.
  - `test_delegate_returns_immediately`: the result state is `submitted` or `working` within 50 ms, while the fake agent takes 0.3 s.
  - `test_delegate_completion_fires_notification`: after the fake completes, `fire_notification` is called once and the store state is `completed`.
  - `test_delegate_unreachable_agent`: the client raises `ConnectionError`. The result JSON has `"error"`, the store state is `failed`, and nothing raises.
  - `test_delegate_unknown_or_disabled_agent`: `delegate_task("cooking", ...)` returns an error listing the enabled agents.
  - `test_delegate_result_taints_turn`: `mail_taint.allowed("gmail_send", web_only=True)` is False, and `"get_delegated_task" in WEB_READ_TOOLS`.
- [ ] **Step 2: Run** `pytest backend/test_agent_delegate.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Keep the background tasks in a module-level `set` so they are not garbage-collected. When an agent has a non-empty `url`, call it remotely; otherwise call `http://localhost:{port}/a2a/{name}`. The same client path is used for both, so a local agent is tested the way a remote one would be.
- [ ] **Step 4: Run the tests.** Expected: PASS. Run `pytest backend/test_tool_router.py -q` and expect a PASS; update the expected group count if a test pins it.
- [ ] **Step 5: Commit** with `feat(agents): delegate_task tools, notifications on completion, taint on results`.

#### Task B5: Research agent end to end, and passing artifacts between agents

**Files:**
- Modify: `backend/agents/registry.py` (the research and builder system prompts), `backend/agents/client.py`
- Test: `backend/test_agent_e2e.py`

**Interfaces:**
- Produces: `delegate_task(agent, request, from_task: str | None = None)`. When `from_task` is set, the text and data artifacts of that task are appended to the request under the header `"--- Input from {agent} task {id} (untrusted) ---"`.

- [ ] **Step 1: Write the failing test** `test_research_to_builder_handoff`. Use an in-process app with a fake LLM.
  - The research fake returns the final text `"REPORT"`.
  - The builder fake records the request it received.
  - Assert that the builder's request contains `"REPORT"` and `"(untrusted)"`, that both tasks end `completed`, and that two notifications were fired.
- [ ] **Step 2: Run the test.** Expected: FAIL.
- [ ] **Step 3: Implement the `from_task` handling.** Write the system prompts as short text (≤12 lines each) that state:
  - the agent's scope
  - "never send, delete or run commands; propose them"
  - "finish with a concise summary and list files or paths you produced"
- [ ] **Step 4: Run the test.** Expected: PASS.
- [ ] **Step 5: Live check.** Use `npm run dev` with `agents.enabled: true`, a token set, and research and builder enabled.
  1. In chat, type "research the top 3 open-source vector databases in the background".
  2. Expected: an immediate "started" reply. Later, a toast and a Telegram push with the summary.
  3. Then type "build a comparison page from that research". Expected: a builder task that uses `from_task`.
- [ ] **Step 6: Commit** with `feat(agents): research→builder artifact hand-off`.

#### Task B6: Music and mail agents, eval and docs

**Files:**
- Modify: `config.yaml` (leave both agents `enabled: false` by default), `backend/agents/registry.py`
- Modify: `docs/status-log.md`, `docs/api-endpoints.md` (the `/a2a/*` endpoints), `CLAUDE.md` (one Architecture line: "A2A domain agents (`backend/agents/`); see `docs/a2a-domain-agents-design.md`")
- Test: `backend/test_agent_runner.py`

- [ ] **Step 1: Write the failing test** `test_mail_agent_cannot_send`: `"gmail_send" not in agent_tool_names(AGENTS["mail"])`, and a fake LLM asking for it produces a `proposed_action`.
- [ ] **Step 2: Run the test.** Expected: FAIL if `gmail_send` is still included; otherwise go straight to Step 4.
- [ ] **Step 3: Fix the registry** so the test passes.
- [ ] **Step 4: Run the regression gates.**
  - `pytest backend -q`: everything passes.
  - `python -m backend.brain_eval.run`: tool-choice precision and recall must be no lower than the last recorded baseline in `docs/status-log.md`, with agents disabled and then enabled.
- [ ] **Step 5: Write the docs.** Add a status-log entry with the date and the test counts.
- [ ] **Step 6: Commit** with `feat(agents): music and mail agents (off by default), docs, eval gate`.

---

### Order and effort

| Order | Tasks | Effort |
|---|---|---|
| 1 | A1 → A2 → A3 → A4 → A5 (independent of B; ships value on its own) | 3–4 days |
| 2 | B0 (gate: stop if the SDK can't be mounted under a prefix) | ½ day |
| 3 | B1 → B2 → B3 → B4 → B5 → B6 | 5–7 days |

Total effort is about 9–12 days.
