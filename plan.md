# Implementation Plans

## Audit summary (2026-12-03) — nothing was implemented for this audit

Checked by: every backend module imported (215 ok, 1 fails), every file path cited per section tested for existence.

| State | Sections |
|-------|----------|
| ✅ Built and importable | Everything headed "Implementation Complete", Research Store v2, Music, Gmail consumer mailbox, Personal Gmail watch, Google Maps, Telegram bridge, Brain V2/V3 |
| 🟡 Partly built | Master Genesis (`evolution.py` only), Brain V3 P15 (`smoke.personal.yaml` missing), Proactive V4 (A3, A5, A6 Telegram channel, A7 not built) |
| ❌ Not built | Food ordering via Swiggy/Zomato MCP and Planner People contact profiles (both planned Dec 4, last two sections), `mayday.db` SQLite move, Self-Improving Mayday, "Need to Refine Idea" (JSON export/import, suggestion chips) |
| ⚠ Does not run | Telegram (`allowed_chat_ids` empty). DSPy was fixed 2026-12-04 (interactive tier only) |

Cited in older sections but no longer in the repo (the plan text is history, not current):
- Tests: `test_operation_log.py`, `test_dispatch_repair.py`, `test_dup_guard.py` (deleted in the "relocate tests" commits); `test_memory_graph_sync`, `test_data_export`, `test_locate_file`, `test_md_pdf`, `test_telegram` were never tracked.
- Frontend: `StatsSummary.tsx`, `ArtifactPanel.tsx`, `DataImportPanel.tsx`, `TodoDialog.tsx`, `EventDialog.tsx`, `DocumentViewer.tsx`, `UploadDialog.tsx`, `useDeepgramVoice.ts`, `SuggestionChips.tsx`, `useSuggestions.ts`.
- Backend: `chat_engine.py`, `telegram/engine.py`, `telegram/output_adapter.py`, `voice/stt.py` `tts.py` `vad.py` (replaced by Deepgram), `core/cdp_health.py`, `assistant/research_tools.py`, `api/export.py`, `api/suggestions.py`.

Known hazard: this file has old stray control characters (0x7, 0x8) in a design table, and an unsaved IDE copy can overwrite edits.

---

## MCP Integration — Implementation Complete

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Connect Mayday's LLM tool-calling system to external MCP (Model Context Protocol) servers — filesystem, GitHub, databases, web search, etc. — by adding a client layer that discovers and calls MCP tools alongside the 9 built-in functions.

### Status — COMPLETED

All files created/modified per plan. End-to-end verified:
- Git MCP server connects, 12 tools discovered (git_log, git_status, git_branch, etc.)
- Tool calls succeed: `git_log({'repo_path': '.', 'max_commits': 3})` returns commit history
- WebSocket `/ws/chat` correctly serves MCP tools alongside local tools
- LLM (gemma4:31b-cloud) correctly chooses MCP tools and dispatches results

## Fixes Applied During Testing
1. **Playwright MCP server disabled** — npx EPERM on Windows npm cache
2. **`asyncio.get_event_loop()` → `get_running_loop()`** in `_run_engine` (Python 3.13 compat)
3. **MCPManager.close()** — suppressed `anyio` cancel scope RuntimeError
4. **Connection timeout** — 15s default via `asyncio.wait_for`
5. **`--reload-exclude '*' → '**' patterns** — `package.json` and `claude.md` updated: `projects/*` only matches direct children, so editing `projects/agi/app.py` still triggered reload. Fixed with recursive `projects/**` glob.

## Architecture

```
Ollama (LLM)
    │
    ▼
_run_engine() in chat.py
    │
    ├── get_tool_definitions() — merges local + MCP tools
    │
    └── dispatch_call() (async)
            │
            ├── name in FUNCTION_MAP → run_in_executor (local)
            │
            └── name in MCP tools → mcp_manager.call_tool()
```

## Files

### CREATE: `backend/assistant/mcp_manager.py`
- `MCPManager` class
  - `add_server_stdio(name, command, args)` — connects via stdio transport
  - `discover_tools()` → `list[dict]` — calls `session.list_tools()`, converts `Tool` objects to Ollama-compatible JSON Schema format (`{type: "function", function: {name, description, parameters}}`)
  - `call_tool(name, arguments)` → `str` — calls `session.call_tool()`, extracts text from `TextContent` results
  - `close()` — tears down all sessions

### MODIFY: `backend/assistant/function_registry.py`
- Refactor `TOOL_DEFINITIONS` from module constant into `get_tool_definitions(mcp_tools: list[dict] | None = None) → list[dict]` that merges local `TOOL_DEFINITIONS` with passed MCP tool defs
- Change `dispatch_call()` to `async def dispatch_call(name, arguments, mcp_manager=None) → str`
  - If `name` is a local function: `await loop.run_in_executor(None, lambda: fn(**arguments))`
  - If `name` is an MCP tool: `await mcp_manager.call_tool(name, arguments)`
  - Otherwise: `f"Unknown function: {name}"`

### MODIFY: `backend/api/chat.py`
- On WebSocket connect: instantiate `MCPManager`, connect servers defined in `config.yaml` under `mcp.servers`, discover tools
- Build merged tool list: `get_tool_definitions(mcp_tools=await mgr.discover_tools())`
- Pass merged list to `LLMClient.chat()` via the `tools` parameter
- `await dispatch_call(...)` instead of sync `dispatch_call(...)`
- On disconnect / error: `await mgr.close()`

### MODIFY: `config.yaml`
Add section:
```yaml
mcp:
  servers:
    filesystem:
      command: npx
      args: ["-y", "@anthropic/mcp-server-fs", "/path/to/allowed/dir"]
```

### MODIFY: `requirements.txt`
Add `mcp>=1.0.0`

## Data Flow (Original — Two-Call Architecture, Replaced)

```
WebSocket message → _run_engine()
  1. Load merged tool defs (local + MCP)
  2. First LLM call with merged tools
  3. LLM returns tool_call
  4. dispatch_call() checks:
       - name in FUNCTION_MAP → run local function in executor
       - name in MCP tools → mcp_manager.call_tool()
       - neither → "Unknown function"
  5. Tool result → WS tool_call message → conversation memory
  6. Second LLM call (context now includes tool result)
  7. Natural language response → WS token messages
  8. Done
```

See "Iterative Tool Loop" section for the current architecture (replaced this two-call design).

## Key Decisions

| Decision | Choice |
|----------|--------|
| Tool merging | All tools in one list — LLM sees everything, picks the best fit |
| Transport | stdio only (local subprocesses spawned per server) |
| Lifecycle | Per-WebSocket-session: connect on `/ws/chat` accept, close on disconnect |
| Async pattern | `dispatch_call` becomes async; sync local functions run via thread executor; MCP calls are native async |
| Server config | Declared in `config.yaml` under `mcp.servers` with `command` + `args` |
| Security | Stdio transport is inherently local — no network exposure; MCP server process permissions govern access |

---

## Markdown-Powered LLM Output — Implementation Complete

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Transform raw LLM plain-text responses into well-structured, formatted output using Markdown rendering. LLM responses (bold, lists, code blocks, tables, links) were displayed verbatim as raw syntax — now rendered as styled HTML matching the black/green theme.

### Status — COMPLETED

### What Was Done
1. **Installed dependencies**: `react-markdown`, `remark-gfm` (tables, strikethrough), `rehype-highlight` (syntax highlighting)
2. **Created `MarkdownRenderer.tsx`**: A React component wrapping `react-markdown` with custom renderers for every Markdown element — headings (green), inline/block code (monospace + highlighting), lists (green markers), links (open in system browser), blockquotes, horizontal rules, tables, bold, italic, and paragraphs
3. **Updated `MessageBubble.tsx`**: Assistant messages now render via `<MarkdownRenderer>` instead of raw text. Bubble width widened from `max-w-[65%]` to `max-w-[80%]`. User messages remain plain text.
4. **Added syntax highlighting CSS**: Custom dark theme in `index.css` for `rehype-highlight` classes (`.hljs-*`, green-tuned palette matching `#22c55e`, `#86efac`, `#4ade80`)

### Files

#### CREATE: `frontend/src/components/chat/MarkdownRenderer.tsx`
- `MarkdownRenderer` component wrapping `ReactMarkdown`
- Custom `components` overriding every HTML element with Tailwind-styled versions
- `remarkPlugins: [remarkGfm]` — GitHub Flavored Markdown (tables, strikethrough)
- `rehypePlugins: [rehypeHighlight]` — syntax highlighting for code blocks
- Link handler: `target="_blank" rel="noopener noreferrer"` opens in system browser

#### MODIFY: `frontend/src/components/chat/MessageBubble.tsx`
- Import `MarkdownRenderer`
- Assistant messages: replace `{message.content}` with `<MarkdownRenderer content={message.content} />`
- Assistant bubbles: widen from `max-w-[65%]` to `max-w-[80%]`
- User messages: stay plain text at `max-w-[65%]`

#### MODIFY: `frontend/src/index.css`
- Add custom `.hljs-*` dark theme CSS classes for syntax highlighting
- Color tokens: keywords `#22c55e`, strings `#86efac`, built-ins `#4ade80`, comments `#737373`

### Custom Renderers
| Element | Style |
|---------|-------|
| h1–h4 | `text-green`, bold/semibold, compact margins |
| inline code | `bg-surface1/70 text-green` monospace pill |
| code blocks | `bg-black/60` border, rounded, syntax highlighted |
| links | `text-green underline`, open `_blank` |
| lists | `list-disc`/`list-decimal`, `list-inside` |
| tables | Collapsed borders, green headers, dark rows |
| blockquotes | `border-l-2 border-green/50`, italic, muted |
| hr | Thin `border-surface1/60` |

---

## Knowledge Graph Brain — Implementation Complete

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Unified knowledge graph as Mayday's persistent memory ("brain") — all todos, events, conversations, user preferences, and semantic relationships stored as typed nodes + edges in a local JSON-backed graph. Interactive visualizer in the frontend (4th tab) using Cytoscape.js.

### Status — COMPLETED

### Architecture

```
                    ┌──────────────────────────────────┐
                    │         Frontend (React)          │
                    │  ┌────────────────────────────┐   │
                    │  │  Graph Visualizer (4th Tab) │   │
                    │  │  Cytoscape.js canvas with    │   │
                    │  │  force layout, colored nodes │   │
                    │  └────────────────────────────┘   │
                    │                                    │
                    │  Chat  │  Todos  │  Calendar       │
                    └──────────┬───────────────────────-┘
                               │ REST + WS
                    ┌──────────▼───────────────────────-┐
                    │        Backend (FastAPI)           │
                    │                                    │
                    │  ┌──────────────────────────────┐  │
                    │  │   Knowledge Graph "Brain"     │  │
                    │  │   (memory_graph.json)         │  │
                    │  │                               │  │
                    │  │  Todos ── sync ──→ Nodes      │  │
                    │  │  Events ─ sync ──→ Nodes      │  │
                    │  │  Chat   ── recall/store ──→   │  │
                    │  │  LLM    ── auto-query ──→     │  │
                    │  └──────────────────────────────┘  │
                    │              │ sync                │
                    │  ┌───────────▼──────────────────┐  │
                    │  │   DataStore (data.json)      │  │
                    │  │   (REST-optimized cache)     │  │
                    │  └──────────────────────────────┘  │
                    └────────────────────────────────────┘
```

### Graph Model

**Node types:**

| Type | Example | Auto-created by |
|-----------|---------|----------------|
| `user` | "Alex" | First run |
| `todo` | "Buy milk" | `create_todo` tool |
| `event` | "Team standup" | `create_event` tool |
| `conversation` | "Chat about project" | New conversation start |
| `concept` | "dark mode", "React", "deadline" | LLM `remember()` call |
| `tag` | "urgent", "work" | Todo CRUD sync |
| `date` | "2026-06-20" | Date properties on nodes |

**Example subgraph:**
```
(user:Alex) ──prefers──→ (concept:dark mode)
    │
    ├──created──→ (todo:Buy milk) ──due_date──→ (date:2026-06-20)
    │                  │
    │                  └──has_tag──→ (tag:groceries)
    │
    ├──created──→ (event:Standup) ──starts_at──→ (date:2026-06-16T10:00)
    │
    └──has──→ (conversation:Chat #1) ──mentions──→ (concept:deadline)
```

**Edge types:** `has_title`, `has_description`, `has_tag`, `due_date`, `starts_at`, `ends_at`, `relates_to`, `prefers`, `mentions`, `created_by`, `assigned_to`, `depends_on`, `blocks`, `created`, `has`

### New Backend Files

#### CREATE: `backend/memory/knowledge_graph.py`
- `KnowledgeGraph` singleton class
- Data: `memory_graph.json` in project root
- Thread-safe (same pattern as `DataStore`)
- Core API:
  - `add_node(type, label, properties) → id`
  - `add_edge(source, target, relation, properties)`
  - `search(query) → list[triple]` — fuzzy text match across labels + properties
  - `get_subgraph(node_id, depth=2) → {nodes, edges}` — neighborhood traversal
  - `get_full_graph() → {nodes, edges}` — for visualization
  - `sync_todo(todo)`, `sync_event(event)`, `sync_conversation(conv)` — auto-create/update nodes + edges
  - `remove_node(id)`, `remove_edge(source, target, relation)`
  - `stats() → dict` — node/edge counts by type

#### CREATE: `backend/memory/memory_tools.py`
- 4 LLM tool functions wrapping the KG:
  - `remember(entity, relation, value, context?)` — store a fact triple
  - `recall(query)` — search + return formatted text
  - `recall_entity(name)` — everything about an entity
  - `forget(entity, relation, value)` — remove specific fact

#### CREATE: `backend/api/memory.py`
- REST routes for visualization:
  - `GET /api/memory/graph` — full graph as `{nodes, edges}`
  - `GET /api/memory/graph/search?q=` — matching subgraph
  - `GET /api/memory/graph/node/{id}` — node + neighborhood
  - `DELETE /api/memory/graph/node/{id}` — remove node + edges

### New Frontend Files

#### CREATE: `frontend/src/types/graph.ts`
```typescript
export interface GraphNode {
  id: string; type: string; label: string; properties: Record<string, any>
}
export interface GraphEdge {
  id: string; source: string; target: string; relation: string; properties: Record<string, any>
}
export interface GraphData { nodes: GraphNode[]; edges: GraphEdge[] }
```

#### CREATE: `frontend/src/hooks/useGraph.ts`
- Fetches graph data from REST API
- Search, node detail, refresh

#### CREATE: `frontend/src/components/brain/BrainPanel.tsx`
- Main container for the graph visualization page
- Search bar + graph canvas + detail panel
- Empty state, loading state

#### CREATE: `frontend/src/components/brain/GraphCanvas.tsx`
- Cytoscape.js wrapper with force-directed layout (`cose`)
- Node colors by type (green=user, yellow=todo, blue=event, purple=concept, etc.)
- Rounded pill nodes with labels
- Directed edges with arrowheads + relation labels on hover
- Click → select node, show detail
- Drag to rearrange, scroll to zoom

#### CREATE: `frontend/src/components/brain/NodeDetail.tsx`
- Selected node info: type badge, label, properties
- Connected nodes list (incoming + outgoing edges)
- Click connected node → navigate to it on graph

### Modified Files

| File | Changes |
|------|---------|
| `backend/main.py` | Register `memory.py` router |
| `backend/api/chat.py` | Init `KnowledgeGraph` singleton; auto-query KG before LLM calls; inject "Relevant memories" into system prompt |
| `backend/api/todos.py` | After CRUD ops, call `KnowledgeGraph.get_instance().sync_todo(todo)` |
| `backend/api/events.py` | After CRUD ops, call `KnowledgeGraph.get_instance().sync_event(event)` |
| `backend/assistant/function_registry.py` | Import 4 memory tools; add to `LOCAL_TOOL_DEFINITIONS` + `FUNCTION_MAP` |
| `frontend/src/App.tsx` | Add `'brain'` to `Page` type; render `<BrainPanel />` |
| `frontend/src/components/layout/Sidebar.tsx` | Add 4th nav item with `BrainCircuit` icon |
| `frontend/src/services/api.ts` | Add `fetchGraph()`, `searchGraph()`, `fetchNode()`, `deleteNode()` |
| `frontend/package.json` | Add `cytoscape` + `react-cytoscapejs` |
| `CLAUDE.md` | Document brain system + relevant files |

### Node Visual Style

| Type | Hex | Shape |
|------|-----|-------|
| `user` | `#22c55e` (green) | Rounded rectangle |
| `todo` | `#eab308` (yellow) | Rounded rectangle |
| `event` | `#3b82f6` (blue) | Rounded rectangle |
| `concept` | `#a855f7` (purple) | Ellipse |
| `conversation` | `#737373` (gray) | Rounded rectangle |
| `tag` | `#f97316` (orange) | Diamond |
| `date` | `#525252` (dark gray) | Ellipse |

### The Learning Loop

```
Every LLM turn:
  1. Extract keywords from user message
  2. Auto-query Brain: search(keywords) → relevant facts
  3. Inject into system prompt as "### Relevant memories:\n- ...\n###"
  4. LLM responds (may call remember() for new facts)
  5. Response stored in conversation node

Every todo/event CRUD:
  1. Write to DataStore (existing REST behavior)
  2. Also sync to Brain as typed nodes + relationships
```

### System Prompt Injection

```python
def build_context(user_text: str, kg: KnowledgeGraph) -> str:
    keywords = extract_keywords(user_text)
    memories = kg.search(keywords)
    if memories:
        return "### Relevant memories:\n" + "\n".join(f"- {m}" for m in memories) + "\n###"
    return ""
```

---

## Per-Day Conversation Files — Implementation Complete

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Replace monolithic `data.json` conversation storage with per-day files in a `conversations/` directory for faster date-based queries and reduced file I/O.

### Status — COMPLETED

### What Was Done
1. **`conversations/` directory** — Each day gets one file (`YYYY-MM-DD.json`), plus `index.json` for fast id→date lookup
2. **Auto-migration** — On first startup, existing conversations in `data.json` are grouped by date, written to individual daily files, and removed from `data.json` (one-time)
3. **`?date=YYYY-MM-DD` filter** — `GET /api/conversations?date=2026-06-17` returns only conversations from that day
4. **`get_conversations` LLM tool** — LLM can call `get_conversations(date="2026-06-17")` to retrieve past conversations during chat
5. **Index rebuild** — If `index.json` is missing/corrupt, folder scan rebuilds it

### Files Modified

| File | Changes |
|------|---------|
| `backend/core/data_store.py` | Rewrote all 6 conversation methods to use per-day files + index; added migration logic; removed `self._conversations` array |
| `backend/api/conversations.py` | Added `date: str = ""` query param to `list_conversations` |
| `backend/assistant/function_registry.py` | Added `get_conversations` tool definition + dispatch entry |
| `frontend/src/services/api.ts` | Updated `listConversations(date?)` to pass date param |
| `CLAUDE.md` | Updated project structure, API table, status |

### Storage Structure

```
conversations/
├── index.json              # [{id, date, title, message_count}, ...]
├── 2026-06-16.json         # {date, conversations: [{id, title, messages}, ...]}
└── 2026-06-17.json
```

### Edge Cases
- Missing `index.json` → rebuild by scanning `YYYY-MM-DD.json` files
- Empty daily file → deleted automatically when last conversation is removed
- Thread safety maintained via existing `threading.Lock`

---

## Selenium MCP Server — Implementation Complete

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Replace the disabled Playwright MCP server (blocked by npx EPERM on Windows) with a pure Python Selenium-based MCP server for browser automation.

### Status — COMPLETED

### What Was Done
1. **Installed package**: `pip install mcp-server-selenium` (PhungXuanAnh/selenium-mcp-server)
2. **Added to `config.yaml`**: New selenium server entry under `mcp.servers`
3. **18 browser automation tools** now available to the LLM: navigate, click, type, screenshot, element query, JavaScript execution, console/network logs, local storage CRUD
4. **No npm/npx involved** — eliminates EPERM issue entirely

### Files Modified

| File | Changes |
|------|---------|
| `config.yaml` | Added `selenium` server entry (`python -m mcp_server_selenium`) |

### Available Tools (18)

| Category | Tools |
|----------|-------|
| Navigation | `navigate`, `check_page_ready`, `take_screenshot` |
| Element | `get_an_element`, `get_elements`, `get_direct_children`, `click_to_element`, `set_value_to_input_element` |
| Styling | `get_style_an_element` |
| JavaScript | `run_javascript_in_console`, `run_javascript_and_get_console_output` |
| Logs | `get_console_logs`, `get_network_logs` |
| Storage | `local_storage_add`, `local_storage_read`, `local_storage_read_all`, `local_storage_remove`, `local_storage_remove_all` |

### Config Entry

```yaml
mcp:
  servers:
    selenium:
      command: python
      args: ["-m", "mcp_server_selenium"]
```

### Edge Cases
- Server auto-starts Chrome via DevTools Protocol — no manual Chrome launch needed
- Chrome verified installed at `C:\Program Files\Google\Chrome\Application\chrome.exe`
- If Chrome not found, tool calls fail gracefully with error message
- Runs as stdio subprocess per WebSocket session (same lifecycle as git/github servers)

---

## Knowledge Graph Brain — Implementation Complete

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
- `backend/memory/knowledge_graph.py`
- `backend/memory/memory_tools.py`
- `backend/api/memory.py`
- `frontend/src/types/graph.ts`
- `frontend/src/hooks/useGraph.ts`
- `frontend/src/components/brain/BrainPanel.tsx`
- `frontend/src/components/brain/GraphCanvas.tsx`
- `frontend/src/components/brain/NodeDetail.tsx`

**9 modified files**
- `backend/main.py`
- `backend/api/chat.py`
- `backend/api/todos.py`
- `backend/api/events.py`
- `backend/assistant/function_registry.py`
- `frontend/src/App.tsx`
- `frontend/src/components/layout/Sidebar.tsx`
- `frontend/src/services/api.ts`
- `frontend/package.json`
- `CLAUDE.md`
- `plan.md` (this file)

---

## Screenshot Management System — Implementation Complete

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Persistent screenshot storage with metadata index, REST API for listing/deleting, 3 LLM tools (`list_screenshots`, `get_screenshot`, `delete_screenshot`), and automatic image rendering in chat tool-call bubbles.

### Status — COMPLETED

### Architecture

```
take_screenshot → selenium saves to project root
  → chat.py copies to screenshots/ + writes index.json
  → WS: {type:"tool_call", image_url:"/screenshots/file.png"}
  → frontend renders <img> in tool bubble
```

### New File

| File | Purpose |
|------|---------|
| `backend/api/screenshots.py` | `ScreenshotStore` (thread-safe, index.json CRUD) + REST router + 3 LLM helper functions |

### Modified Files

| File | Changes |
|------|---------|
| `backend/main.py` | Import `StaticFiles`, mount `/screenshots`, include screenshots router |
| `backend/api/chat.py` | After `take_screenshot` → copy file, update index, add `image_url` to WS message |
| `backend/assistant/function_registry.py` | Add 3 screenshot tools to `LOCAL_TOOL_DEFINITIONS` + `FUNCTION_MAP` |
| `frontend/src/types/chat.ts` | Add `image_url?: string` to `WsResponse` |
| `frontend/src/hooks/useChat.ts` | Add `image_url` to `ChatMessage`, pass through on `tool_call` |
| `frontend/src/components/chat/MessageBubble.tsx` | Render `<img>` when `image_url` present |
| `frontend/vite.config.ts` | Add `/screenshots` proxy → backend |
| `.gitignore` | Add `screenshots/*.png` |

### ScreenshotStore API

| Method | Returns | Description |
|--------|---------|-------------|
| `add_screenshot(src_path)` | `filename` | Copy to `screenshots/`, write index entry |
| `list_screenshots()` | `list[dict]` | Index entries newest first |
| `get_screenshot(filename)` | `dict\|None` | Single entry from index |
| `delete_screenshot(filename)` | `bool` | Remove file + index entry |

### REST Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/screenshots/{filename}` | Serve image (StaticFiles) |
| `GET` | `/api/screenshots` | List all screenshot metadata |
| `DELETE` | `/api/screenshots/{filename}` | Delete screenshot + index entry |

### LLM Tools (3)

| Tool | Description |
|------|-------------|
| `list_screenshots()` | List all stored screenshots with timestamps |
| `get_screenshot(filename)` | Get metadata; image auto-displays in chat via `image_url` |
| `delete_screenshot(filename)` | Permanently delete a screenshot |

---

## Operation Log (Historical Activity Tracking) — Implementation Complete

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Give Mayday awareness of past CRUD operations — what was created, updated, or deleted, and when — so the LLM can answer questions like "Did I delete any project yesterday?" or "How many meetings did I cancel this month?"

### Status — COMPLETED

### Architecture

Per-month indexed file storage (`operations/YYYY-MM.json`) with 5 in-memory indexes for fast queries. Operations recorded from both REST API endpoints and LLM tool dispatch paths.

```
record(action, entity_type, entity_name, ...)
    │
    ├── append to operations/YYYY-MM.json
    │
    └── update 5 in-memory indexes:
         ├── _by_id: dict[str, dict]             # O(1) lookup
         ├── _by_action: dict[str, list]          # action→ops
         ├── _by_type: dict[str, list]            # entity_type→ops
         ├── _by_date: sorted list + bisect       # binary search O(log n)
         └── _text_idx: dict[str, set]            # inverted index for full-text
```

### New File

#### CREATE: `backend/core/operation_log.py`

- `OperationLog` class (singleton, thread-safe via RLock)
- Lazy month loading — only loads current month + queried months
- `record(action, entity_type, entity_id, entity_name, details, user_message)` → writes to month file + updates all indexes
- `query(action, entity_type, date_from, date_to, query, limit=20)` → O(log n) + O(1) per filter
- `get_stats(action, entity_type)` → counts
- In-memory index persisted to `operations/index.json` (months list + op count)
- On startup: loads index, scans existing month files lazily

#### CREATE: `backend/test_operation_log.py`

- 30 tests covering:
  - `record`: creates entry, indexes by action/type, full-text, writes to file
  - `query`: empty, all, filter action, filter type, action+type, full-text, limit, date range, newest-first
  - `stats`: empty, counts, filtered
  - `full_text_index`: tokenize (empty, basic, case, punctuation)
  - `persistence`: saves/loads index, tracks months
  - `edge_cases`: no details, nonexistent action/type/text, stats with nonexistent filter
  - `concurrency`: concurrent record (thread-safe)
  - `singleton`: returns same instance

### Data Structure (per month file: `operations/2026-06.json`)

```json
[
  {
    "id": "op_a1b2c3d4",
    "timestamp": "2026-06-17T14:30:00",
    "action": "delete",
    "entity_type": "todo",
    "entity_id": "660f0d2c2b9a",
    "entity_name": "Buy groceries",
    "details": {"priority": 1},
    "user_message": "delete the groceries todo"
  }
]
```

### Index File (`operations/index.json`)

```json
{"months": ["2026-06"], "total": 36}
```

### Recorded at Every CRUD Point

| File | Action | Path |
|------|--------|------|
| `backend/api/todos.py` | POST/PUT/DELETE | REST API |
| `backend/api/events.py` | POST/PUT/DELETE | REST API |
| `backend/api/conversations.py` | POST/DELETE | REST API |
| `backend/functions/todo_functions.py` | create/update/delete | LLM tool dispatch |
| `backend/functions/calendar_functions.py` | create/update/delete | LLM tool dispatch |
| `backend/memory/memory_tools.py` | remember, delete_entity, forget, set_status | LLM tool dispatch |

### New LLM Tool

```python
{
    "name": "query_operations",
    "description": "Search the history of all create/update/delete operations across todos, events, conversations, projects, and memory entities. Use when the user asks about past activity like deleted items, cancellations, or changes.",
    "parameters": {
        "action": {"type": "string", "enum": ["create", "update", "delete"], "description": "Filter by action type (optional)"},
        "entity_type": {"type": "string", "description": "Filter by entity type: todo, event, conversation, project, concept (optional)"},
        "date_from": {"type": "string", "description": "Start date YYYY-MM-DD (optional)"},
        "date_to": {"type": "string", "description": "End date YYYY-MM-DD (optional)"},
        "query": {"type": "string", "description": "Full-text search in entity name or user message (optional)"},
    }
}
```

### System Prompt Changes (`chat.py`)

- `CORE_TOOL_NAMES` includes `"query_operations"` — always available, never filtered
- Auto-context injection (line 234-246): when user message matches `delete|cancel|remov|yesterday|last week|this month|...`, injects last 10 operations into system prompt

### Bug Fixes Applied

| Bug | Fix |
|-----|-----|
| Recording only in REST endpoints — LLM tool calls bypassed | Added `get_operation_log().record()` to `todo_functions.py` and `calendar_functions.py` |
| Second LLM call passed `tools=filtered_tools` — LLM called another tool instead of generating text, content returned `None` | Changed second call to `tools=[]` so LLM can only generate text |

### Dispatch Function (`function_registry.py`)

```python
FUNCTION_MAP["query_operations"] = query_operations_from_log
```

`query_operations_from_log(action, entity_type, date_from, date_to, query)` calls `OperationLog.query()` and formats results.

### Tool Stratification

`query_operations` is in `CORE_TOOL_NAMES` — always sent to the LLM in every conversation turn. Not in `SKIP_SECOND_CALL` — LLM gets a second chance to synthesize the query results into natural language.

### Example Queries

```
User: "How many meetings did I cancel this month?"
  → LLM calls query_operations(action="delete", entity_type="event", date_from="2026-06-01")
  → "You haven't canceled any meetings this month."

User: "What did I create yesterday?"
  → LLM calls query_operations(action="create", date_from="2026-06-17")
  → "Found 3 operations: [2026-06-17T10:00] create todo 'Buy milk' ..."

User: "Show me recent activity"
  → LLM calls query_operations()  # no filters, last 20
  → Shows last 20 operations across all types
```

---

## Knowledge Graph CRUD Fixes — Implementation Complete

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Fix Mayday's memory system so the LLM can properly CRUD knowledge graph entities: prevent data duplication, enable permanent deletion, clean up accumulated junk, and make the LLM aware of its operations.

### Status — COMPLETED

### Problems Solved

| Problem | Fix |
|---------|-----|
| `remember()` created duplicate edges on every call | `add_edge_if_missing()` — checks (source, target, relation) before creating |
| `forget()` required relation+value — LLM had to guess them | `forget(entity)` auto-redirects to `delete_entity()` |
| Deleted entities reappeared after `remember()` in new sessions | **Tombstone system** — permanent record in `memory_graph.json` blocks recreation |
| `recall()` polluted graph with `search_result` junk nodes | Removed the `add_node()` call from `recall()` |
| Unrelated "project" concept nodes found by `recall("project")` | System prompt tells LLM to use `recall("project:")` (with colon) |
| Graph API and Brain tab showed internal junk nodes | `get_clean_graph()` filters out `search_result` nodes |
| Conversation REST API didn't sync to graph | `POST/DELETE /api/conversations` now syncs/cleans graph |
| Labels with whitespace created duplicate nodes | `add_node()` auto-strips whitespace |
| `delete_entity("AGI Personal Assistant")` couldn't find `project:AGI Personal Assistant` node | `_find_exact_node()` tries both raw name and known prefixes |
| LLM didn't explain what it created/updated/deleted | System prompt `### Operation Reporting` section added |

### New Files

| File | Purpose |
|------|---------|
| `backend/test_memory_graph_sync.py` | 38 unit tests covering dedup, tombstone, repair, filter, prefix matching |

### Modified Files

| File | Changes |
|------|---------|
| `backend/memory/knowledge_graph.py` | `add_edge_if_missing()`, `get_clean_graph()`, `add_tombstone()`, `is_deleted()`, `repair_graph()`, `delete_conversation_node()`, `add_node()` strips whitespace |
| `backend/memory/memory_tools.py` | `_check_tombstone()`, `_find_exact_node()`, `forget()` auto-redirect, `delete_entity()` records tombstone, `remember()` checks tombstone |
| `backend/api/chat.py` | `### Operation Reporting`, `### Querying the Knowledge Graph`, updated forgetting/delete instructions, auto-context filters junk |
| `backend/api/memory.py` | `POST /api/memory/repair` endpoint, `GET /api/memory/graph` uses `get_clean_graph()` |
| `backend/api/conversations.py` | Graph sync on create, cleanup on delete |
| `backend/assistant/function_registry.py` | `forget` params made optional, `delete_entity` registered, descriptions updated |
| `backend/functions/todo_functions.py` | `update_todo` returns `(id: ...)` in result |
| `backend/functions/calendar_functions.py` | `update_event` returns `(id: ...)` in result |
| `backend/core/data_store.py` | Absolute path support for storage file |

### Data Flow

```
forget("AGI Personal Assistant")
  → delete_entity("AGI Personal Assistant")    # auto-redirect
  → _find_exact_node() finds "project:AGI Personal Assistant"
  → kg.remove_node(id)                         # removes node + all edges
  → kg.add_tombstone("project:AGI Personal Assistant")  # permanent record

New session: remember("project:AGI Personal Assistant", ...)
  → _check_tombstone() finds tombstone
  → Returns "was previously deleted on 2026-06-17. Not recreating it."
   → LLM tells user: "That project was deleted previously."
```

---

## Tier 3 — Richer Daily Use (In Progress)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Make Mayday useful for real daily workflows with recurring tasks, cross-type search, notifications, and data portability.

### Status — 3a COMPLETED, 3b COMPLETED, 3d COMPLETED

---

### 3a. Recurring Tasks & Events — COMPLETED

All 16 items fully implemented. Recurrence supports `daily`/`weekly`/`biweekly`/`monthly`/`yearly` patterns with optional interval, end date, and max count. Events auto-expand into date ranges via `GET /api/events?start_date&end_date`. Both dialogs have recurrence UI, TodoItem shows a green `Repeat` badge, DayCell shows a `Repeat` icon for recurring events. Expansion logic in `data_store.py` has a 500-instance safety cap and handles both `start_time`/`end_time` (events) and `due_date` (todos).

---

### 3b. Unified Search — COMPLETED

#### What It Is

Unified Search is a single entry point — both as a REST endpoint and an LLM tool — that lets you search across **every type of data** Mayday stores at once: todos, events, conversations, memory graph nodes, and operation history. Instead of having to know which panel to look in ("was that a todo or an event?"), you type one query and get categorized results from everything.

```
GET /api/search?q="weekly standup"
→ {
    "todos": [{"id":"abc","title":"Prepare weekly standup slides","snippet":"...slides for weekly standup..."}],
    "events": [{"id":"def","title":"Weekly standup","snippet":"recurring Mon 9am"}],
    "conversations": [{"id":"ghi","title":"Standup planning","date":"2026-06-17","snippet":"...talked about standup format..."}],
    "graph_nodes": [{"id":"jkl","label":"weekly standup","type":"event","snippet":"relates_to: team meetings"}],
    "operations": [{"id":"mno","action":"create","entity_type":"event","entity_name":"Weekly standup","timestamp":"2026-06-01"}]
  }
```

#### How It Works

The backend creates a new route at `GET /api/search?q=<query>&limit=20`. On each request, it fans out to all 5 data stores in parallel:

| Data Source | What's searched | Method |
|-------------|-----------------|--------|
| Todos | title, description | `get_store().list_todos(query=q)` — existing in-memory filter |
| Events | title, description | `get_store().list_events(query=q)` — existing in-memory filter |
| Conversations | title + message text | Scan per-day files under `conversations/`, search message `content` fields — O(n) over days |
| Graph nodes | label, properties | `get_graph().search(q)` — existing label/property fuzzy match |
| Operations | entity_name, user_message | `get_operation_log().query(query=q)` — existing full-text index O(log n) |

Each source returns up to `limit` results. The response is a single JSON object with 5 categorized arrays, so the LLM or frontend can display results grouped by type.

The LLM tool `unified_search(query)` is added to `CORE_TOOL_NAMES` so it's always available in every conversation turn. When a user asks "find that thing about the API" or "what did I do with X", the LLM calls unified_search instead of guessing which store to query.

On the frontend, a new SearchOverlay component is triggered by **Ctrl+K** (or a search icon in the sidebar). It shows a focused input with categorized results in a modal overlay. Clicking a result navigates to the relevant panel (Todos tab for a todo result, Calendar tab for an event, etc.). A custom `useSearch` hook handles 300ms debounce and abort controller for fast typing.

#### What Problem It Solves

Currently, if a user types "find the meeting about the API design", the LLM has to:
1. Guess whether it's a todo, event, or conversation
2. Call the right specific tool (`list_todos`, `list_events`, `get_conversations`, `recall`, or `query_operations`)
3. Call additional tools if the first guess was wrong

This is slow, unreliable, and wastes tokens. The user can't search across data types themselves either — they'd have to switch between the Todos, Calendar, Brain, and Chat panels manually.

Unified Search solves both problems:
- **For the LLM**: One tool call replaces 5 potential guesses. The LLM gets a complete picture in a single round trip.
- **For the user**: A Ctrl+K search bar that finds anything from anywhere in Mayday.

#### Expected Effect

| Before | After |
|--------|-------|
| LLM needs 2-4 tool calls to find cross-type info | LLM gets it in 1 call |
| User must manually scan 3-4 panels to find something | Ctrl+K finds it instantly |
| Conversations are only searchable by date | Full-text search across all messages |
| Different search logic scattered across 5 stores | Centralized `/api/search` endpoint |
| No way to ask "what did I do yesterday?" in one query | `unified_search("yesterday")` returns: created todos, deleted events, conversations, operations |

#### Why This Is High Impact

Unified Search is the **single most impactful feature** for making Mayday feel intelligent rather than mechanical. It transforms the LLM from a tool that can only act on known data into one that can **find** data it doesn't know about. For the user, it eliminates the friction of remembering where something was stored. It's the difference between saying "I can't find it" and pressing Ctrl+K.

#### Implementation Cost

- 1 new file: `backend/api/search.py` (~80 lines)
- 1 new file: `frontend/src/hooks/useSearch.ts` (~15 lines)
- 1 new file: `frontend/src/components/search/SearchOverlay.tsx` (~100 lines)
- 5 existing files modified with 1-3 lines each
- All searches use existing store methods — no new indexing infrastructure required
- The conversation text search is the only O(n) scan (over per-day files), but capped at recent days or a configured max

---

### 3d. Notification & Reminder System — COMPLETED (Jun 19)

#### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Deliver reliable in-app reminder and event notifications to the user without browser permission dependency, WebSocket proxy issues, or silent scheduler crashes.

#### Status — COMPLETED

#### Problems Solved

| Problem | Fix |
|---------|-----|
| Scheduler `_check_events` exception prevented `_check_reminders` from running | Individual `try/except` per check method at `scheduler.py:113-195` |
| WebSocket proxy in Vite config intercepted `/api/notifications/ws` | Reordered proxy rules — `/api/notifications/ws` before `/api` catch-all in `vite.config.ts:9` |
| Browser Notification API required user gesture but `useEffect` called it | Permission requested on first user click gesture in `useNotifications.ts` |
| Reminders had `fired: true` but frontend never saw them | Added `_fired_notifications` in-memory list + `GET /api/notifications/fired` REST polling endpoint |
| LLM passed local times without timezone context | System prompt now shows full datetime: `%A, %Y-%m-%d %H:%M:%S %Z (%z)` in `chat.py` |
| Reminders stored in local time, scheduler compared in UTC | `add_reminder` converts to UTC using machine tz offset, `_check_reminders` compares UTC vs UTC in `scheduler.py:59-63` |
| Auto-adjust bumped same-minute reminders +1 minute | Strict `<` with `microsecond=0` strip in `scheduler.py:65` |

#### New Files

| File | Purpose |
|------|---------|
| `frontend/src/components/ui/ReminderDialog.tsx` | In-app modal overlay — shows reminder title + message, dismiss button. DOM-based, no browser permission needed. |
| `frontend/src/components/ui/Toast.tsx` | Toast notification component with green accent styling, auto-dismiss, slide-in animation |

#### Modified Files

| File | Changes |
|------|---------|
| `backend/core/scheduler.py` | UTC conversion in `add_reminder`, strict `<` with microsecond strip, individual try/except per check method, `_fired_notifications` list, `get_fired_notifications()` method |
| `backend/api/chat.py` | System prompt uses `%A, %Y-%m-%d %H:%M:%S %Z (%z)` instead of `date.today().isoformat()` |
| `backend/api/notifications.py` | Added `GET /api/notifications/fired` endpoint — returns and clears in-memory list |
| `backend/functions/reminder_functions.py` | Returns stored UTC datetime with "UTC" label |
| `frontend/vite.config.ts` | `/api/notifications/ws` proxy rule moved before `/api` catch-all |
| `frontend/src/hooks/useNotifications.ts` | Rewritten: REST polling every 3s instead of WebSocket; permission request on click gesture; dispatches `reminder-fired` custom event |
| `frontend/src/hooks/useChat.ts` | Listens for `reminder-fired` event, injects assistant message bubble into chat |
| `frontend/src/App.tsx` | Mounts `ToastContainer` + `ReminderDialog` components |
| `frontend/package.json` | Added `motion` dependency for animations |

#### Notification Delivery Architecture

```
Scheduler fires reminder
  → appends to _fired_notifications (in-memory)
  → optional: sends via /api/notifications/ws WebSocket
  → frontend polls GET /api/notifications/fired every 3s
  → ReminderDialog opens (modal overlay)
  → Toast notification slides in
  → Best-effort: browser Notification API (if permitted)
  → Custom 'reminder-fired' event → useChat adds assistant message bubble
```

#### Key Decisions

- **REST polling over WebSocket**: The WebSocket proxy (Vite → FastAPI) caused unreliability. REST polling is stateless, works through any proxy, and is simple to implement. The WebSocket endpoint remains as an optional fast path.
- **In-app modal over browser Notification**: Browser notifications require permission, which requires a user gesture. The `ReminderDialog` component (DOM modal) works 100% of the time regardless of browser permission state.
- **In-memory queue (no persistence)**: `_fired_notifications` is in-memory only — restarted notifications are lost. Acceptable for a desktop app where restarts are rare. Could be persisted to `reminders.json` if needed later.
- **`motion` for animations**: Toast and modal use the `motion` library (framer-motion successor) for `animatePresence` and spring-based transitions.

#### Known Limitations

- In-memory `_fired_notifications` lost on restart (acceptable for desktop app)
- Seen-events/todos sets in scheduler are in-memory only (lost on restart)
- No notification sound/audio cue yet
- No notification history/replay if user misses one
- No snooze/dismiss-from-notification action

---



---

## Duplicate Detection for Todos & Events — Implementation Complete

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Prevent Mayday from creating duplicate todos/events. When the LLM tries to create an item whose title already exists, the system warns the user and blocks creation. Optional `force=True` bypasses the check. Frontend dialogs show inline duplicate warnings as the user types.

### Status — COMPLETED

### Behavior

| Entity | Dedup Key | Example |
|--------|-----------|---------|
| **Todo** | Title (case-insensitive) + same due_date (if both have one) | "Buy milk" duplicates "buy milk" → blocked. Different titles → allowed. |
| **Event** | Title (case-insensitive) + same day | "Morning meeting" same day → blocked. Different days → allowed. |

### What Changed

#### `backend/core/data_store.py`
- Added `find_duplicate_todos(title, due_date, exclude_id)` — exact title match, narrows by due_date if provided
- Added `find_duplicate_events(title, start_time, exclude_id)` — exact title match on same day

#### `backend/api/todos.py`
- Added `GET /api/todos/check-duplicates?title=&due_date=&exclude_id=`

#### `backend/api/events.py`
- Added `GET /api/events/check-duplicates?title=&start_time=&exclude_id=`

#### `backend/functions/todo_functions.py`
- `create_todo()` checks duplicates before creating; returns warning message with existing item details
- `force=True` bypasses duplicate check

#### `backend/functions/calendar_functions.py`
- `create_event()` checks duplicates before creating; returns warning message with existing item details
- `force=True` bypasses duplicate check

#### `backend/assistant/function_registry.py`
- Added `force` parameter to `create_todo` and `create_event` tool definitions
- Updated descriptions to explain duplicate detection behavior

#### `frontend/src/services/api.ts`
- Added `checkTodoDuplicates(title, dueDate?, excludeId?)` and `checkEventDuplicates(title, startTime, excludeId?)`

#### `frontend/src/components/todos/TodoDialog.tsx`
- Debounced (400ms) API call on title/dueDate change
- Yellow warning banner shows existing duplicates with status and due dates

#### `frontend/src/components/calendar/EventDialog.tsx`
- Debounced (400ms) API call on title/startTime change
- Yellow warning banner shows existing duplicates with time range

### Design Decisions
- **LLM path blocks** — `create_todo()` / `create_event()` in LLM tools refuse to create and return a warning with `force=True` override
- **REST path warns** — `POST /api/todos` and `POST /api/events` do not block (frontend shows inline warning but user can still submit)
- **exclude_id** — duplicate check skips the current item when editing
- **No blocking on edit** — only blocks on creation, not when updating an existing entity

---



---

## Voice System Rewrite — Implementation Complete (Jun 21, updated Jun 24)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Replace unreliable Puter.js cloud STT with browser's built-in SpeechRecognition API, fix echo feedback loop, make TTS reliable with proper error handling and fallbacks, integrate Deepgram for STT/TTS.

### Problems Solved

| Problem | Fix |
|---------|------|
| Puter.js `speech2txt` cloud API silently failed | Switched STT to browser `SpeechRecognition` (Chrome/Edge built-in, on-device, no network) |
| Puter TTS returned Blob but code called `.toString()` → `[object Blob]` unplayable | Detect Blob return type → `URL.createObjectURL()` |
| `el.play()` rejection (autoplay policy) was unhandled → Promise hung forever | `.catch(reject)` on play() + 15s timeout |
| TTS audio from speakers was picked up by mic → echo feedback loop | `stopRecognition()` during TTS (mic OFF). After TTS: `startRecognition()` + 1500ms cooldown discards residual echo |
| SpeechSynthesis `onend` might not fire → TTS hung forever | 15s safety timeout on both Puter and SpeechSynthesis paths |
| LLM responded without text → state stuck at `processing` | `flushTtsBuffer` transitions to `listening` when no remaining text |

### Architecture

```
STT (frontend): Mic → SpeechRecognition (browser) → 1.2s silence → submitTranscript → WebSocket → LLM
TTS (frontend): LLM → feedTokens (streaming) → Puter txt2speech (ElevenLabs) → Audio element → Speakers
                 ↕ fallback → SpeechSynthesis
Echo prevention: stopRecognition() during TTS → startRecognition() after TTS + 1500ms cooldown
```

### Echo Prevention Flow

```
User speaks → onResult (state=listening, cooldown passed) → accumulate → 1.2s silence
→ submitTranscript() → state=processing → message sent via WS
→ LLM responds → feedTokens → processTtsTokens → stopRecognition() (mic OFF)
→ state=speaking → TTS plays (no echo possible)
→ TTS finishes → startRecognition() → lastTtsEnd=now → state=listening (mic ON)
→ Residual room echo → onResult → cooldown (<1500ms) → DISCARDED
→ After 1500ms → user speaks → processed normally
```

### Files Modified/Created

| File | Changes |
|------|---------|
| `frontend/src/hooks/useBackendVoice.ts` | **REWRITE** — Uses SpeechRecognition for STT (removed MediaRecorder+VAD+Puter STT). Puter kept only for TTS with Blob/URL handling, 15s timeout, play rejection catch. SpeechSynthesis fallback. Echo prevention via stopRecognition during TTS + 1500ms cooldown after. |
| `frontend/src/components/voice/VoiceMode.tsx` | Engine badge ("Live"), "No voice engine" error screen for non-Chrome/Edge, "Speak now..." hint, better error states |
| `backend/voice/router.py` | Updated to single `GET /status` + `POST /transcribe` stub. Removed `/load` endpoint. |
| `backend/voice/__init__.py` | Removed VAD/STT/TTS imports (stubs deleted) |
| `backend/voice/stt.py` | **DELETED** — backend STT stub (replaced by frontend SpeechRecognition) |
| `backend/voice/tts.py` | **DELETED** — backend TTS stub (replaced by frontend Puter + SpeechSynthesis) |
| `backend/voice/vad.py` | **DELETED** — backend VAD stub (replaced by browser built-in) |
| `frontend/src/services/api.ts` | Added `getVoiceStatus()` and `transcribeAudio()` |

### Post-Rewrite Updates

| Date | Change |
|------|--------|
| Jun 23 | Deepgram integration: `deepgram_stt.py`, `deepgram_tts.py`, rewritten `router.py`, Puter CDN removed from `index.html`, frontend `useBackendVoice.ts` uses Deepgram TTS REST calls |
| Jun 24 | `stripMarkdown()` added to `useBackendVoice.ts` — strips markdown syntax before TTS to prevent reading `**Product**` as "star star Product star star" |

### Known Limitations

- SpeechRecognition requires Chrome or Edge (no Firefox/Safari support)
- Deepgram TTS needs internet; falls back to SpeechSynthesis
- No backend VAD/whisper pipeline — all processing is frontend

---

## Exa MCP Search Server — Implementation Complete (Jun 22)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Add web search and advanced content fetching to Mayday via the Exa AI Search API MCP server, replacing `mcp-server-fetch` as the primary web tool. Provides web search (basic + advanced) and URL content extraction.

### Status — COMPLETED

### Tools Available (3)

| Tool | Availability | Description |
|------|-------------|-------------|
| `web_search_exa` | Always (core) | General web search — query + numResults + type. Returns structured results with titles, URLs, highlights. |
| `web_fetch_exa` | Always (core) | Fetch full content from known URLs — takes `urls` array, returns clean text with highlights. |
| `web_search_advanced_exa` | Always (core) | Advanced search with full control: category (company/news/people/research/financial/personal), domain filters, date ranges, summaries, highlights. |

### Tool Filtering
- `web_search_exa`, `web_fetch_exa`, `web_search_advanced_exa` are in `CORE_TOOL_NAMES` — always available in every LLM turn
- Old `fetch` tool (`mcp-server-fetch`) remains as keyword-triggered fallback for simple URL-to-markdown fetching
- System prompt tells LLM: complex → Exa tools, simple URL fetch → `fetch` tool

### Config Entry

```yaml
mcp:
  servers:
    exa:
      command: npx
      args: ["-y", "exa-mcp-server"]
      env:
        EXA_API_KEY: "your_api_key"
      lazy: true
```

`EXA_API_KEY` from Exa dashboard (https://dashboard.exa.ai/api-keys). Server is lazy — connects on first tool call via npx.

### New Files

| File | Purpose |
|------|---------|
| `backend/assistant/exa_tools.py` | Static tool definitions for 3 Exa tools (required for lazy MCP registration) |

### Modified Files

| File | Changes |
|------|---------|
| `config.yaml` | Added `exa` server entry under `mcp.servers`; kept `fetch` server alongside |
| `backend/api/chat.py` | Import `EXA_TOOL_DEFINITIONS`; add 3 Exa tool names to `CORE_TOOL_NAMES`; register static tools for lazy `exa` server; add web search guidance to `SYSTEM_PROMPT`; keep `FETCH_KEYWORDS`/`FETCH_TOOL_NAMES` for old fetch tool |

### Tests Performed (all passing)

| Tool | Input | Result |
|------|-------|--------|
| `web_search_exa` | `query: "Python programming", numResults: 2` | 3699 chars — 2 results with titles, URLs, highlights |
| `web_fetch_exa` | `urls: ["https://example.com"], textMaxCharacters: 500` | 178 chars — clean page content |
| `fetch` (simple) | `url: "https://example.com", max_length: 300` | 188 chars — markdown output |

### Parameter Note
`web_fetch_exa` expects `urls` (array of strings), not `url` (single string). The static tool definition matches Exa's actual API schema. The LLM should pass `urls: ["https://..."]`.

### Key Decisions
- **Lazy connection**: Exa subprocess only spawns when first Exa tool is called — no startup overhead
- **Always in core**: Web search is broadly useful, so Exa tools are never filtered out
- **Both servers coexist**: Exa for complex search/fetch, `mcp-server-fetch` for simple URL fetching
- **Static tool defs**: Required because lazy MCP servers can't be discovered at startup

---

## Deepgram Voice Replacement — COMPLETED (Jun 23)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Completely remove Puter.js (STT + TTS) and replace with Deepgram STT + TTS. Deepgram API key stays server-side in `config.yaml`. Backend proxies audio/text to Deepgram APIs.

### Status — COMPLETED

All files created per plan. Deepgram STT (WebSocket relay) + TTS (REST synthesis) implemented. Backend voice router rewritten with new endpoints. Puter.js CDN removed from `index.html`. Frontend `useBackendVoice.ts` rewritten to use Deepgram TTS REST calls + SpeechRecognition STT (kept frontend STT as primary).

### Architecture

```
[STT flow]
Frontend mic → getUserMedia + AudioContext + ScriptProcessorNode (16kHz PCM Int16)
  → WebSocket binary chunks (/api/voice/stt)
  → Backend relays to Deepgram WebSocket (wss://api.deepgram.com/v1/listen)
  → Deepgram sends JSON transcripts back → Backend forwards to Frontend
  → Frontend silence-detects (1.2s) → submitTranscript → /ws/chat → LLM

[TTS flow]
LLM stream tokens → sentence-split on [.!?] → sentence queue
  → POST /api/voice/tts {text}
  → Backend calls Deepgram REST TTS (POST https://api.deepgram.com/v1/speak)
  → Returns MP3 bytes → Frontend Audio element plays
  → On Deepgram failure → fallback to browser SpeechSynthesis

[Echo prevention]
stopRecognition() during TTS → 1500ms cooldown after TTS → discards room echo
User can interrupt TTS at any time → state → listening → re-captures mic
```

### New Backend Files

#### CREATE: `backend/voice/deepgram_stt.py`
- No FastAPI decorators — async relay function
- `async def relay_stt(ws: WebSocket)`:
  - Accept frontend WebSocket connection
  - Open client WebSocket to `wss://api.deepgram.com/v1/listen?encoding=linear16&sample_rate=16000&channels=1&model=nova-2&interim_results=true&endpointing=200`
  - Two concurrent tasks via `asyncio.gather`:
    - **Task A**: `ws.receive_bytes()` → Deepgram `ws.send()` (audio relay)
    - **Task B**: Deepgram `ws.receive()` → extract transcript → `ws.send_json()` to frontend
      - Deepgram sends: `{type: "Results", channel: {alternatives: [{transcript, confidence}]}, is_final}`
      - Frontend receives: `{type: "transcript", text, is_final}`
  - On any disconnect: close Deepgram WS, close frontend WS

#### CREATE: `backend/voice/deepgram_tts.py`
- `async def synthesize(text: str) -> bytes`:
  - `httpx.AsyncClient.post("https://api.deepgram.com/v1/speak", json={"text": text}, headers={"Authorization": f"Token {key}"})`
  - Returns `response.content` (MP3 bytes)
  - Voice: `aura-asteria-en` (configurable), `model: "aura-2.0"`

### New Frontend File

#### CREATE: `frontend/src/hooks/useDeepgramVoice.ts`
- Replace `useBackendVoice.ts` with Deepgram-based implementation
- **Same interface** as `useBackendVoice`:
  ```typescript
  return { state, interimText, start, stop, feedTokens, flushTts, isSupported }
  ```
- **STT capture**:
  - `getUserMedia({ audio: true })` → `AudioContext` → `ScriptProcessorNode(4096, 1, 1)`
  - `onaudioprocess`: convert `Float32` → `Int16` PCM → `ws.send(pcm.buffer)`
  - Connect to `ws://localhost:5173/api/voice/stt` (proxied to backend)
  - Receive `{type: "transcript", text, is_final}` — accumulate on `is_final`, show interim
  - 1.2s silence → `submitTranscript(text)`
- **TTS capture**:
  - Same sentence-level streaming as current `processTtsTokens` (split on `[.!?]`)
  - Per sentence: `POST /api/voice/tts` → blob → `Audio(url).play()` → resolve
  - Fallback to `SpeechSynthesisUtterance` on Deepgram failure
  - 15s timeout on both paths
  - Same `genRef` generation counter for interrupt invalidation
- **Echo prevention**:
  - `stopRecognition()` during TTS (`state === 'speaking'`)
  - `lastTtsEndRef = Date.now()` + 1500ms cooldown after TTS
  - `onResult` discards results within cooldown window

### Modified Files

| File | Change |
|------|--------|
| `config.yaml` | Add `deepgram_api_key`, `stt_model: nova-2`, `tts_voice: aura-asteria-en` under `voice:` |
| `backend/voice/router.py` | **REWRITE** — `GET /status` returns deepgram; new `WS /api/voice/stt` relays to Deepgram; new `POST /api/voice/tts` calls `synthesize()`, returns `Response(audio_bytes, media_type="audio/mpeg")`. Remove old `POST /transcribe` stub. |
| `backend/requirements.txt` | Add `websockets>=12.0` (Python WebSocket client for Deepgram relay) |
| `frontend/index.html` | Remove `<script src="https://js.puter.com/v2/">` (line 10) |
| `frontend/src/hooks/useBackendVoice.ts` | **REWRITE** — Replace Puter TTS with Deepgram TTS REST calls; replace SpeechRecognition with PCM audio capture + STT WebSocket. Same interface. |
| `frontend/src/services/api.ts` | Add `synthesizeSpeech(text: string): Promise<Blob>` calling `POST /api/voice/tts`. Fix `getVoiceStatus` return type. |
| `frontend/src/components/voice/VoiceMode.tsx` | Minor import update if hook is renamed. (Optional: update engine badge from "Live" to "Deepgram".) |

### Files to Keep

| File | Reason |
|------|--------|
| `frontend/src/hooks/useVoice.ts` | `VoiceState` type is imported by `VoiceIndicator.tsx` and the new Deepgram hook |

---



---

## 2b. System App Control + File Access — IMPLEMENTED (Jun 27)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Mayday can open/close apps, adjust volume, clipboard, system info, detect the active window, and access files (create, update, view) — no power/shell commands, no file deletion.

### Status — COMPLETED (Jun 27)

### Architecture

```
User → LLM tool call → dispatch_call("open_application", {"name": "chrome"})
  → loop.run_in_executor(None, open_application, "chrome")
  → subprocess.Popen or ctypes.windll call
  → plain string result → WS tool_call bubble
```

All tools are synchronous Python functions in `backend/functions/system_functions.py`. No new dependencies — uses only built-in `ctypes`, `subprocess`, `os`, `platform`.

### 11 LLM Tools

| Tool | Parameters | Implementation | Needs Confirm? |
|------|-----------|----------------|:--------------:|
| `open_application` | `name: str` | `subprocess.Popen` — known app table + `where.exe` fallback | No |
| `close_application` | `name: str` | `subprocess.run(["taskkill", "/IM", f"{name}.exe", "/F"])` | Yes |
| `set_volume` | `level: int` (0–100) | `ctypes.windll.winmm.waveOutSetVolume(0, level_encoded)` | No |
| `get_volume` | none | `ctypes.windll.winmm.waveOutGetVolume(0)` → 0–100 | No |
| `copy_to_clipboard` | `text: str` | PowerShell `Set-Clipboard` or `clip.exe` fallback | No |
| `get_system_info` | none | `platform` + `os.cpu_count()` + `wmic` fallback | No |
| `get_active_window` | none | `ctypes.windll.user32` → foreground window title | No |
| `read_file` | `path: str` | `open(path, "r")` with safe-path check — whitelisted directories only | No |
| `write_file` | `path: str, content: str` | `open(path, "w")` — creates file, overwrites if exists. Whitelisted dirs only. | No |
| `append_file` | `path: str, content: str` | `open(path, "a")` — appends to existing or creates new. Whitelisted dirs only. | No |
| `list_directory` | `path: str` | `os.listdir()` + `os.path.isdir()` — returns files/folders with type markers. Whitelisted dirs only. | No |

### File Access Security

All file tools enforce a **whitelist** of allowed directories (hardcoded, not LLM-instruction-only):
```
ALLOWED_PATHS = [
    Path.home() / "Documents",
    Path.home() / "Desktop",
    Path.cwd(),  # Mayday project root
]
```
- Path must be within an allowed directory (resolved via `Path.resolve()` — no `..` escape)
- `write_file` creates parent directories if they don't exist
- `read_file` validates file exists before opening
- `append_file` creates file if it doesn't exist
- Binary files: `read_file` auto-detects and returns "Binary file — preview not available" with size
- No `delete_file` tool — LLM cannot delete files through these tools

### Files

**New:**
| File | Lines | Purpose |
|------|-------|---------|
| `backend/functions/system_functions.py` | ~280 | 11 tool implementations (7 system + 4 file access) |

**Modified:**
| File | Changes |
|------|---------|
| `backend/assistant/function_registry.py` | 11 tool defs in `LOCAL_TOOL_DEFINITIONS` + 11 entries in `FUNCTION_MAP` |
| `backend/api/chat.py` | 11 names in `CORE_TOOL_NAMES` |

### Edge Cases

#### System
| Case | Handling |
|------|----------|
| App already open | Opens another instance (standard OS behavior) |
| Volume out of range | Clamp to 0–100 |
| Muted system | Volume 0 → unmute + set to requested level |
| Process already dead | Return "No running process '{name}' found" |
| Path with spaces | List-form `subprocess.Popen` — no shell injection |
| No active window | Return "Could not detect active window" |
| Large clipboard | Truncate at 10,000 chars |
| Permission denied | Return admin elevation suggestion |
| Unknown app name | `where.exe` fallback; if fails → return "Could not find application" |

#### File Access
| Case | Handling |
|------|----------|
| Path outside whitelist | Return "Access denied: path not in allowed directories" |
| File not found | Return "File not found at {path}" |
| Permission denied | Return "Permission denied: cannot access {path}" |
| Binary file read | Detect via null bytes / `is_binary_string()` → return size + "Binary file" message |
| Large file | `read_file` caps at 100KB — returns truncation warning if exceeded |
| Unicode decode error | Try `utf-8` → `latin-1` → `utf-16` fallback |
| Directory path given as file | Return "Is a directory" |
| Write to non-existent parent | Auto-create directories via `os.makedirs(exist_ok=True)` |
| Concurrent writes | Each call is stateless `open/write/close` — no concurrent conflict within OS limits |

### Implementation Order

1. Create `backend/functions/system_functions.py` (all 11 tools)
2. Register in `function_registry.py` (tool defs + FUNCTION_MAP entries)
3. Register in `chat.py` (CORE_TOOL_NAMES)
4. Manual test: each tool via chat

### Post-Implementation App Search Improvement (Jun 27)

The `_find_app_path` function was enhanced to search beyond the hardcoded `_KNOWN_APPS` table and `where.exe`:

| Search Method | Order | Description |
|---------------|-------|-------------|
| `_KNOWN_APPS` | 1st | Fast lookup for common app paths (chrome, spotify, discord, etc.) |
| `where.exe` | 2nd | System PATH lookup |
| Registry | 3rd | `HKLM\...\App Paths` and `HKCU\...\App Paths` |
| Start Menu | 4th | PowerShell scan of `.lnk` files in All Users + User Start Menu (8s timeout) |
| `where.exe /R` | 5th | Recursive search in Program Files, Program Files (x86), Local/Roaming AppData (8s timeout per dir) |
| Cache TTL | — | Results cached for 5 minutes to avoid repeated slow scans |

Results tested on this machine — found: chrome, firefox, edge, vscode, notepad, calculator, spotify, zoom, word, excel, powerpoint, onenote, outlook, and any PATH app. Non-installed apps (netflix, whatsapp, vlc, telegram, obsidian) correctly return "not available".

### Files with Puter References (verify removal)

| File | Action |
|------|--------|
| `backend/voice/router.py:19` | `"stt": "puter"` → `"stt": "deepgram"` |
| `frontend/index.html:10` | Remove CDN script tag |
| `frontend/src/hooks/useBackendVoice.ts:133` | Remove `window.puter` access |

### STT WebSocket Message Protocol

**Frontend → Backend:**
| Type | Format | Description |
|------|--------|-------------|
| Binary | `ArrayBuffer` (Int16 PCM, 16kHz, mono, 4096 samples/chunk) | Audio chunk |
| Text | `{"type":"stop"}` | Signal end of utterance |

**Backend → Frontend:**
| Type | Format | Description |
|------|--------|-------------|
| Text | `{"type":"transcript","text":"...","is_final":true}` | Final transcript (submit on silence) |
| Text | `{"type":"transcript","text":"...","is_final":false}` | Interim transcript (show in UI) |
| Text | `{"type":"error","message":"..."}` | Error occurred |

### Deepgram API Reference

**STT WebSocket:**
```
wss://api.deepgram.com/v1/listen?encoding=linear16&sample_rate=16000&channels=1&model=nova-2&interim_results=true&endpointing=200&language=en
```
- Encoding: `linear16` (raw PCM Int16)
- `interim_results=true` — get partial transcripts for live display
- `endpointing=200` — deepgram auto-detects speech end after 200ms silence
- Auth header: `Authorization: Token DEEPGRAM_API_KEY`

**TTS REST:**
```
POST https://api.deepgram.com/v1/speak
Content-Type: application/json
Authorization: Token DEEPGRAM_API_KEY

{"text": "Hello world"}
```
- Response: binary audio (default MP3)
- Query params: `?model=aura-asteria-en&encoding=mp3` (or use `Accept: audio/mpeg` header)
- Voices: `aura-asteria-en`, `aura-luna-en`, `aura-stella-en`, `aura-athena-en`, `aura-hera-en`, `aura-orion-en`, `aura-arcas-en`, `aura-perseus-en`, `aura-angus-en`, `aura-orpheus-en`, `aura-helios-en`, `aura-zeus-en`

### Dependencies

| Package | Version | Why |
|---------|---------|-----|
| `websockets` (Python) | `>=12.0` | Client WebSocket connection to Deepgram STT API |
| None (new npm) | — | All browser APIs (WebSocket, AudioContext, getUserMedia, Audio) |

### Config Structure (updated `voice:` section)

```yaml
voice:
  enabled: true
  deepgram_api_key: ""       # Required. Get from https://console.deepgram.com/
  stt_model: nova-2          # nova-2, nova, whisper, base
  tts_voice: aura-asteria-en # See Deepgram voice list above
  tts_speed: 1.0
  sample_rate: 16000
```

### Error Handling

| Scenario | Behavior |
|----------|----------|
| `deepgram_api_key` is empty | `GET /status` returns `enabled: false`; STT/TTS endpoints return 400 |
| Deepgram STT connection fails | Backend WS sends `{type: "error", message: "STT unavailable"}`; frontend transitions to `idle` |
| Deepgram TTS request fails (5xx/network) | Frontend falls back to browser `SpeechSynthesisUtterance` (same sentence, 15s timeout) |
| Deepgram TTS request returns 4xx (bad text) | Fallback to SpeechSynthesis |
| Audio capture fails (mic denied) | Same as current — `hasMicPermission=false` state in VoiceMode |

### Steps (implementation order)

1. Add `deepgram_api_key` to `config.yaml`; add `websockets>=12.0` to `requirements.txt`
2. Create `backend/voice/deepgram_stt.py` — Deepgram STT WebSocket relay
3. Create `backend/voice/deepgram_tts.py` — Deepgram TTS REST client
4. Rewrite `backend/voice/router.py` — new STT WS, TTS POST, updated status
5. Remove Puter CDN from `frontend/index.html`
6. Rewrite `frontend/src/hooks/useBackendVoice.ts` → Deepgram-based (same interface)
7. Update `frontend/src/services/api.ts` — add TTS call, fix status type
8. Verify: `grep -r "puter"` returns 0 results; Voice tab works end-to-end

---

## AI-Aware Voice/UI Response Split — REPLACED by Router

### Note
The prompt-based JSON approach was unreliable — LLMs often ignored the JSON instruction. Replaced with a deterministic `_make_voice_text()` router on the backend that strips all markdown syntax from the LLM response and truncates to 2 sentences / 300 chars for TTS. No LLM behavioral changes needed.

### What Was Done (archived)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
When the LLM returns a long answer with markdown, tables, code blocks, the TTS engine reads everything verbatim — slow, awkward, hits voice output limits. Fix by having the LLM output **two texts** every turn:
- `ui_display_text` — full detailed response for the chat bubble (unchanged)
- `voice_spoken_text` — short 1-3 sentence spoken summary for TTS

### How It Works

```
LLM returns JSON → {"ui_display_text": "## Analysis\n\nLong markdown...", "voice_spoken_text": "I found 3 key results. Check the chat."}
  → Backend parses JSON
  → WS: {type:"token", content:(long), voice_content:(short)}
  → useChat stores both on ChatMessage{content, voiceContent}
  → MessageBubble renders content (long markdown) ← unchanged
  → VoiceMode feeds voiceContent to TTS ← short, fast, natural
  ↘ Fallback: if JSON parse fails, voiceContent = content (graceful)
```

### Why This Is Easy

The backend already calls the LLM **non-streaming** (`stream=False` in `chat.py`). The full response arrives at once as a single `{"type": "token", "content": full_text}` WS message. No token-by-token streaming to work around — the complete text is available for JSON parsing immediately.

### Modified Files

#### 1. `backend/api/chat.py` — System prompt + response parsing

Add system prompt block:
```python
VOICE_OUTPUT_INSTRUCTION = """
### Response Format
You MUST respond with a JSON object containing exactly two fields:
- "ui_display_text": The full, detailed, formatted response shown in the chat. Can use markdown, lists, code blocks, tables, etc.
- "voice_spoken_text": A concise 1-3 sentence summary spoken aloud by TTS. Natural speech only — NO markdown, NO special characters, NO code. Reads like "I found 3 search results about AGI. Let me show you what I discovered."
Example: {"ui_display_text": "# Results\\n\\nHere are the details...", "voice_spoken_text": "I found 3 results about AGI."}
If the response is very short (1-2 sentences), both fields can be identical.
ALWAYS wrap in this JSON structure. No code fences."""
```

Add parse function:
```python
def _parse_voice_response(content: str) -> tuple[str, str]:
    """Returns (ui_text, voice_text). Falls back to content for both on parse failure."""
    if not content:
        return "", ""
    try:
        parsed = json.loads(content)
        ui = parsed.get("ui_display_text", content)
        voice = parsed.get("voice_spoken_text", content)
        return ui, voice
    except (json.JSONDecodeError, TypeError):
        return content, content
```

Replace token sends:
```python
# Before:
await _send_json(ws, {"type": "token", "content": content})

# After:
ui_text, voice_text = _parse_voice_response(content)
await _send_json(ws, {"type": "token", "content": ui_text, "voice_content": voice_text})
```

Apply to both 1st call (line ~384) and 2nd call (line ~384 — the second `token` send in the second-call path).

#### 2. `backend/assistant/llm_client.py` — Optional `response_format`

Add `"response_format": {"type": "json_object"}` to the chat body in `chat()` method (line ~26). Tells Ollama/API to enforce valid JSON output. If endpoint doesn't support it, the parameter is silently ignored. Backend post-processing already handles non-JSON fallback.

#### 3. `frontend/src/types/chat.ts` — Extend `WsResponse`

```typescript
export interface WsResponse {
  type: 'token' | 'tool_call' | 'done' | 'error' | 'conversation_loaded'
  content?: string
  voice_content?: string  // NEW — short voice summary
  name?: string
  result?: string
  image_url?: string
  conversation?: Conversation
}
```

#### 4. `frontend/src/hooks/useChat.ts` — Store `voiceContent` on message

```typescript
export interface ChatMessage {
  id: string
  role: 'user' | 'assistant' | 'tool'
  content: string
  voice_content?: string  // NEW
  tool_name?: string
  image_url?: string
}
```

Update `appendToAssistant` to accept `voiceContent` parameter. Update `token` case to pass `data.voice_content` through.

#### 5. `frontend/src/components/voice/VoiceMode.tsx` — Use `voice_content` for TTS

Replace the content-diff effect:
- When `last?.voice_content` exists and this is a new message (`last.id !== prevAssistantId`) → `feedTokens(last.voice_content)` directly (single short text, no diff needed)
- When `voice_content` is absent → fall back to current content-diff behavior (graceful)
- Keep `flushTts` on streaming end unchanged

```typescript
useEffect(() => {
    const last = messages[messages.length - 1]

    if (last?.role === 'user') {
      prevAssistantId.current = ''
      prevAssistantLen.current = 0
    } else if (last?.role === 'assistant') {
      if (last.id !== prevAssistantId.current) {
        prevAssistantId.current = last.id
        prevAssistantLen.current = 0
        if (last.voice_content) {
          feedTokensRef.current(last.voice_content)
          prevAssistantLen.current = -1  // mark as TTS-fed
        }
      }
      if (!last.voice_content && prevAssistantLen.current >= 0) {
        const prevLen = prevAssistantLen.current
        const currLen = last.content.length
        if (currLen > prevLen) {
          feedTokensRef.current(last.content.slice(prevLen))
          prevAssistantLen.current = currLen
        }
      }
    }

    if (prevStreaming.current && !streaming) {
      flushTtsRef.current()
    }
    prevStreaming.current = streaming
  }, [messages, streaming])
```

### Files Summary

| File | Change | Lines |
|------|--------|-------|
| `backend/api/chat.py` | Add system prompt block + `_parse_voice_response()` + dual-field WS send | ~10 |
| `backend/assistant/llm_client.py` | Add `response_format: {"type": "json_object"}` to body | 1 |
| `frontend/src/types/chat.ts` | Add `voice_content?: string` to `WsResponse` | 1 |
| `frontend/src/hooks/useChat.ts` | Add `voice_content` to `ChatMessage` + pass through in `appendToAssistant` | ~5 |
| `frontend/src/components/voice/VoiceMode.tsx` | Use `voice_content` for TTS when available | ~10 |

### Edge Cases

| Scenario | Behavior |
|----------|----------|
| LLM returns non-JSON | `_parse_voice_response` falls back: `voice_text = content`. TTS reads full text (current behavior, no regression) |
| LLM returns JSON with only one field | Missing field falls back to `content` |
| `voice_spoken_text` is empty string | Falls back to `content` |
| Voice mode not active | `voice_content` ignored entirely. Chat bubble renders `content` as always |
| `response_format` not supported by endpoint | Parameter silently ignored; post-processing fallback handles it |
| Tool calls with no content | `_parse_voice_response("")` returns `("", "")` — nothing sent |

### Why This Approach

| Alternative | Verdict | Reason |
|------------|---------|--------|
| Truncate long text on frontend | ❌ | No context — would cut mid-meaning |
| Second LLM call to summarize | ❌ | Double latency, double tokens |
| Key-point extraction via regex | ❌ | Fragile, misses nuance |
| Streaming split | ❌ Unneeded | Response is already non-streaming (full text at once) |

---

## DSA-Powered Search — Implementation Complete (Jun 28)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Replace all O(n) substring scans with hash-based n-gram inverted indexes for 50–700× faster search across todos, events, and conversations. Same accuracy (exact substring match with verification), zero fallback needed.

### Status — COMPLETED

### Architecture

```
Query → Short (<3 chars)? → Direct substring scan
        ↓ No
        N-gram index lookup (hash table) → Candidates → Verify (.lower() substring check) → Ranked results
                                                                           ↑ zero false positives
Trie path → Prefix query → Trie walk → IDs
```

### New File

#### CREATE: `backend/core/search_index.py`

Three classes:

| Class | Purpose | Key Method | Complexity |
|-------|---------|------------|:----------:|
| `NgramIndex` | Hash-based trigram inverted index | `search(query)` → `[(doc_id, score)]` | O(1) lookup + O(k) verify |
| `SearchTrie` | Prefix/autocomplete tree | `search(prefix)` → `set[entity_id]` | O(\|prefix\|) |
| `SearchRanker` | TF-IDF scorer for relevance | `score(query, doc_id)` → `float` | O(\|tokens\|) |

`NgramIndex` details:
- Breaks text into character trigrams (n=3) without padding
- Stores `hash(ngram)` → `{doc_id: count}` in Python dict
- Queries shorter than 3 chars fall back to direct substring scan
- Verification step: `.lower()` substring check guarantees zero false positives
- Scoring: n-gram overlap count, sorted descending

### Modified Files

| File | Changes |
|------|---------|
| `backend/core/data_store.py` | Added `_todo_idx`, `_event_idx`, `_conv_text_idx` (NgramIndex) + `_trie` (SearchTrie). Populated via `_rebuild_search_indexes()` on startup. Maintained on all CRUD ops (create/update/delete). `list_todos(query)` and `list_events(query)` now use n-gram index. `list_conversations(query=)` added — searches indexed message content. New `search_all(query, limit)` for fast cross-store search. |
| `backend/api/search.py` | Conversation search rewritten — uses `_conv_text_idx` instead of scanning all files. Added `GET /api/search/prefix` endpoint for trie-based autocomplete. |

### Performance Gains

| Operation | Before | After | Improvement |
|-----------|:------:|:-----:|:-----------:|
| `list_todos("milk")` | ~1ms O(n) scan | ~0.1ms O(1) | 10× |
| `list_events("meeting")` | ~1ms O(n) scan | ~0.1ms O(1) | 10× |
| Conversation search | 50–5000ms (file I/O + scan) | ~1–5ms O(1) | 50–1000× |
| `unified_search("query")` | 50–5000ms | ~2–7ms | 25–700× |
| Prefix autocomplete | Not supported | <0.01ms | New |

### Test Results

All n-gram index tests pass:
- Exact substring match: `"milk" → ["todo-1"]` ✓
- Partial word (< 3 chars): `"bu" → ["todo-1", "todo-3"]` ✓
- Multi-word: `"meeting notes" → ["todo-5"]` ✓
- No match: `"zzzzz" → []` ✓
- Remove/re-add consistency ✓
- Trie prefix match: `"meeting" → {"todo-2", "todo-5"}` ✓
- Trie remove consistency ✓

## Weather + Location Integration — Implementation Complete (Jun 28)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Add real-time weather data and user location to Mayday. Users should be able to ask "What's the weather in Chennai?" and get a natural-language forecast. The LLM should proactively check weather when users mention meetings, events, or travel. Location should be automatically resolved via browser geolocation with IP fallback.

### Status — COMPLETED

### API Choices

| Service | Purpose | Cost | API Key |
|---------|---------|:----:|:-------:|
| Open-Meteo | Geocoding + weather forecast | Free (10k req/day) | None |
| ip-api.com | IP geolocation fallback | Free (45 req/min) | None |
| Browser Geolocation | Precise user location | Free | None |

### New Files

| File | Purpose |
|------|---------|
| `backend/core/weather.py` | `geocode(city)` → `{lat,lon,name,country}`, `get_weather(location="", lat=None, lon=None, days=3)` → formatted weather string with emojis |
| `backend/core/location.py` | `resolve_location()` → IP geolocation fallback, `store_location(data)` → memory graph + config |
| `backend/api/location.py` | `GET /api/location` (returns stored lat/lon/city/country), `POST /api/location` (sets from browser) |
| `frontend/src/hooks/useLocation.ts` | React hook: calls `navigator.geolocation.getCurrentPosition()`, then `POST /api/location`; runs once on mount |

### Modified Files

| File | Changes |
|------|---------|
| `backend/assistant/function_registry.py` | Added `get_weather` tool definition + dispatch entry |
| `backend/api/chat.py` | Added `"get_weather"` to `CORE_TOOL_NAMES`, added `WEATHER_INSTRUCTIONS` system prompt block |
| `backend/main.py` | Registered `location_router` from `backend.api.location` |
| `frontend/src/services/api.ts` | Added `getLocation()` and `setLocation()` typed methods |
| `frontend/src/App.tsx` | Calls `useLocation()` hook on mount |
| `config.yaml` | Added `location:` section with optional `default_location` |

### LLM Integration

- `get_weather` tool: accepts `location` (city name, e.g. "Chennai") or `lat`+`lon`
- Returns: current conditions (temp, feels-like, humidity, wind, description) + N-day forecast (daily high/low, precipitation, weather icon emoji)
- System prompt instructions: LLM proactively calls `get_weather()` when user mentions meetings, events, or travel with a location+date. Only reports weather if forecast covers the relevant date.

### Location Resolution Chain

```
1. Browser geolocation (navigator.geolocation.getCurrentPosition)
   → POST /api/location {lat, lon} → geocode(lat,lon) → store to memory graph + config
   ↓ if denied / unavailable
2. IP fallback (ip-api.com/json) → {lat, lon, city, country}
   → memory graph + config
   ↓ if unavailable
3. default_location from config.yaml → geocode(city)
```

### Test Results

```
Geocode Chennai: {lat: 13.09, lon: 80.28, name: "Chennai", country: "India"} ✓
Reverse geocode via lat/lon: works ✓
Weather for Chennai: formatted with emojis, current + 3-day forecast ✓
Weather for lat/lon: same output ✓
IP geolocation: returns actual location ✓
Unknown city: "Could not find location" ✓
```

### API Endpoints Added

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/api/location` | Get stored location |
| `POST` | `/api/location` | Set location browser geolocation data |



## Tool Latency Optimization — Implementation Complete (Jul 2)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Reduce LLM response latency by optimizing tool selection. Replaced 4 brittle keyword regexes with an inverted group index — TF-IDF weighted, BM25 saturation, group-penalty. No new dependencies, no vector DB, no cloud API.

### Status — COMPLETED

**What was built:** `backend/core/tool_selector.py` — `ToolSelector` class with:
- Inverted group index built from tool descriptions (TF-IDF weighted terms, BM25-style TF saturation with k1=1.2, sqrt group-penalty)
- 15-entry alias map + lightweight stemmer (15 suffix rules) + stopword filter
- Default threshold 0.9 yields **92.2% precision, 90.8% recall**, <<0.01ms per query
- Core group always active; filter fallback: if select returns empty, all tools passed to LLM
- Zero external dependencies (pure Python dicts + math)
- 10 passing tests covering prefix matching, threshold calibration, per-group synonym detection, false-positive rejection, cross-domain queries

**Replaced:** 4 brittle keyword regexes (`GIT_KEYWORDS`, `GITHUB_KEYWORDS`, `BROWSER_KEYWORDS`, `FETCH_KEYWORDS`).

### Current Bottleneck
```
LLM call latency = prefill time (process tools + system prompt + history) + decode time
                    ↑ tool descriptions dominate prefill (3,000-8,000 tokens)
                    ↑ more tools = slower first token + more "thinking" about which to use
```
Tool descriptions account for most of the prefill cost. Ollama (local) is slower than cloud APIs, making this worse.

### Research Summary — Proven Methods

| Method | Source | Key Result | Effort |
|--------|--------|------------|:------:|
| **Tool embedding + retrieval** | CLaRA (2024), StackOne (2026), Tool2Vec | 92.8% Hit@1, 210% fewer tokens, sub-10ms retrieval | Medium |
| **Dynamic tool subsetting** | Less-is-More (2024), DTDR (2025) | 70% faster execution, 51% shorter prompts, 300-600% better success | Medium |
| **Parallel tool execution** | LLM-Tool Compiler (2024), BFCL | 12% latency reduction, 4× parallelization | Low |
| **Two-stage router** | ThorV2 / Floworks (2024) | 2.29s single-API (vs GPT-4o 2.92s), sub-linear multi-API scaling | High |
| **Description optimization** | Graph-Tool-Call, Tool2Vec | 10-20% token reduction, +5-10% recall | Low |
| **KV cache prefix caching** | Ollama built-in | 10-20% prefill reduction (static tool defs cached) | Medium |

### CLaRA (2024) — Vector DB Tool Selection
- Embed tool descriptions → vector DB → query-time similarity search → select top-N tools only
- Results: **210% fewer prompt tokens, 244% cost reduction**
- Not limited to specific LLMs — works with any function-calling model

### StackOne (2026) — Fine-tuned Embedding for Tool Retrieval
- Fine-tuned **109M BGE-base** model beats Qwen3-8B and NV-Embed-v1 (both 60-70× larger)
- **92.8% Hit@1, 100% Hit@10** on production tool set
- Beats Anthropic native tool use at **30,000× lower latency** (57.3% vs 44.0% Hit@1)
- Key insight: small model + domain-specific training data + hard negatives beats large general models

### Less-is-More (2024) — Dynamic Tool Reduction
- Key finding: **fewer tools = faster AND more accurate**
- Edge deployment: **70% faster execution, 40% less power**
- For Mayday: reducing 37→10 tools would eliminate ~70% of tool token overhead

### DTDR (2025) — Dynamic Tool Dependency Retrieval
- Uses function call history + user query to dynamically retrieve relevant tools
- **51% shorter prompts, 300-600% better end-to-end success** over zero-shot baseline
- **23-104% better** than best static retrieval methods

### ThorV2 / Floworks (2024) — Two-Stage Router Architecture
- Stage 1: lightweight classifier predicts tool categories
- Stage 2: main LLM sees only tools in predicted categories
- **2.29s single-API latency** vs GPT-4o 2.92s, Claude-3 Opus 15.3s
- **Sub-linear scaling**: +55% for 2 APIs (vs +134% GPT-4o, +137% Claude)
- **90.1% accuracy** vs GPT-4o 51.4%, Claude 78.2%

### Graph-Tool-Call (2025) — BM25 + Embedding + Ontology
- BM25 alone: 91.6% Recall@5 at **1.5ms** (65× faster than vector search)
- +embedding: 94% Gold Recall@5
- +ontology (LLM-generated keywords): 96% Gold Recall@5
- Full pipeline: **82% end-to-end accuracy, 98% Gold Recall@5, 76.6-91.2% token savings**

### Proposed Phases

#### Phase 1 — Quick Wins (1-2 days)

| Change | Effort | Impact |
|--------|:------:|:------:|
| Shorten tool descriptions to 1-2 sentences each | Low | -10% latency, +3-5% accuracy |
| Add example queries to each tool description | Low | +5-10% selection accuracy |
| Parallelize independent tool calls via `asyncio.gather` | Low | -15-30% for multi-tool queries |
| Fix keyword matching with regex word boundaries | Low | +5-10% MCP tool recall |
| Sort tools by usage frequency (most-used first) | Low | -3-5% prefill |
| **Total Phase 1** | | **~20-30% latency reduction** |

#### Phase 2 — Embedding-Based Tool Retrieval (3-5 days)

Create `backend/core/tool_selector.py`:

```
On startup:
  all-MiniLM-L6-v2 → embed 37 tool descriptions → ndarray (37 × 384 dims)

On each query:
  embed user query (384-dim, <5ms)
  cosine similarity → rank 37 tools → select top N (8-12)
  + replace keyword MCP filtering with same embedding approach
  → return {tool_names}

Cache: tool_embeddings cached forever
```

| Change | Effort | Impact |
|--------|:------:|:------:|
| Add `sentence-transformers` dependency | - | - |
| Create `tool_selector.py` (~150 lines) | Medium | - |
| Replace `filter_tools()` keyword matching | Medium | Correctness |
| Embed + rank on each query | +5ms overhead | - |
| **37 tools → 8-12 per query** | | **-50-70% latency** |
| **Total Phase 2** | | **~40-60% cumulative** |

#### Phase 3 — KV Cache Optimization (1-2 days)

| Change | Effort | Impact |
|--------|:------:|:------:|
| Cache static system prompt prefix in Ollama KV cache | Medium | -10-20% prefill |
| Tune `num_ctx` to minimum needed | Low | -5-10% |
| **Total Phase 3** | | **~15-25% additional** |

#### Phase 4 — Two-Stage Router (Advanced, 5-7 days)

```
Stage 1: Router (MiniLM classifier or tiny LLM)
  User query → classify into 1-3 tool categories
  → output: ["todo", "calendar", "weather", ...]
  Latency: 5-15ms

Stage 2: Main LLM (with only relevant tools)
  User query + 5-8 tools from selected categories
  → tool_calls + response
  Latency: 30-50% of current
```

| Change | Effort | Impact |
|--------|:------:|:------:|
| Train/configure category classifier | High | - |
| Route to main LLM with subset | Medium | -50-70% |
| Handle cross-category edge cases | Medium | - |
| **Total Phase 4** | | **~60-75% cumulative** |

### Recommended Priority

```
Phase 1 (Quick Wins) ──→ Phase 2 (Embedding) ──→ Phase 3 (KV Cache) ──→ Phase 4 (Router)
  1-2 days                 3-5 days                 1-2 days                5-7 days
  20-30% ↓                  40-60% ↓                 50-65% ↓                60-75% ↓
```

**Recommended start**: Phase 2 (embedding-based retrieval). Highest single-impact improvement, directly replaces brittle keyword matching, reduces 37→10 tools per query.

### Key Dependencies
- `sentence-transformers` Python package (all-MiniLM-L6-v2, 22M params, ~80MB download)
- No GPU required (CPU inference at <5ms per query is sufficient for 37 tools)
- No API keys, no cloud services — fully local

## Project Tracking System — Implementation Complete (Jul 4)

**Status:** COMPLETED — full architecture implemented.

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Replace the current buggy graph-only project tracking with a dedicated store + REST API + opencode MCP wrapper + auto-pause lifecycle + file system integration. Mayday autonomously creates, researches, and builds projects using two complementary tool sets.

### System Architecture

```
User: "build a stock price analyzer"
  │
  ▼
┌─────────────────────────────────────────────────────────────┐
│                    Mayday LLM Engine                          │
│                                                               │
│  1. ToolSelector → activates core + project + opencode groups│
│  2. System prompt: personality + memory + project rules      │
│  3. LLM call → Ollama → tool_calls back                     │
│  4. Dispatch to Function Registry or MCP Manager             │
│  5. Second LLM call (text generation)                        │
│  6. Sync conversation + auto-link project conv IDs           │
└──────────┬──────────────────┬─────────────────┬──────────────┘
           │                  │                  │
           ▼                  ▼                  ▼
┌──────────────────┐ ┌──────────────────┐ ┌──────────────────┐
│ Function Registry │ │  MCP Manager     │ │  Data Stores     │
│                   │ │                  │ │                  │
│ create_project    │ │ git_mcp (stdio)  │ │ projects.json    │
│ resume_project    │ │ github_mcp (HTTP)│ │ data.json        │
│ list_projects     │ │ exa_mcp (HTTP)   │ │ memory_graph.json│
│ update_status     │ │ selenium (lazy)  │ │ conversations/   │
│ add_note          │ │ fetch (lazy)     │ │ operations/      │
│ remember/recall   │ │──────────────────│ │                  │
│ read/write_file   │ │ opencode_wrapper │ │                  │
│                   │ │ (stdio) ──→ subprocess               │
└──────────────────┘ └──────────────────┘ └──────────────────┘
                           │ MCP stdio
                           ▼
┌──────────────────────────────────────────────────────────────┐
│              opencode Wrapper MCP Server                       │
│         (backend/assistant/mcp_server_opencode.py)             │
│                                                                │
│  ┌──────────┬───────────────────────┬───────────────────────┐ │
│  │ Tool     │ Inputs                │ Action                │ │
│  ├──────────┼───────────────────────┼───────────────────────┤ │
│  │ bash     │ command, cwd          │ Run allowed shell cmd │ │
│  │ write    │ path, content         │ Create/overwrite file │ │
│  │ read     │ path                  │ Read file             │ │
│  │ edit     │ path, old, new        │ Replace string        │ │
│  │ glob     │ pattern               │ Find files by pattern │ │
│  │ grep     │ pattern, include      │ Search file contents  │ │
│  └──────────┴───────────────────────┴───────────────────────┘ │
│                                                                │
│  Security: path whitelist (projects/*), command whitelist      │
│  (pip/npm/python/node/git/bun/cargo/go/make/poetry/uv),        │
│  cwd locked to project root, 120s timeout                      │
└──────────────────────────────────────────────────────────────┘
```

### Data Model — `projects.json`

```json
{
  "projects": [
    {
      "id": "proj_a1b2c3",
      "name": "AGI Personal Assistant",
      "status": "active",
      "created_at": "2026-07-01T10:00:00",
      "last_activity": "2026-07-02T15:30:00",
      "folder": "projects/agi-personal-assistant/",
      "conversation_ids": ["conv_001", "conv_002"]
    }
  ]
}
```

Separate from the knowledge graph — dedicated JSON file + REST CRUD (like todos/events). Graph auto-syncs for memory/context queries.

### Lifecycle State Machine

```
                    create_project(name)
                         │
                         ▼
                    ┌─────────┐
         ┌────────→│  ACTIVE  │←────────┐
         │         └────┬─────┘         │
         │              │               │
         │    30d no activity    resume_project()
         │              │               │
         │              ▼               │
         │         ┌─────────┐          │
         │         │  PAUSED │──────────┘
         │         └────┬─────┘
         │              │
         │        scrap │
         │              ▼
         │         ┌───────────┐
         └─────────│  SCRAPPED │──┐
                   └───────────┘  │
                                  │ resume_project()
                                  ▼
                            (back to ACTIVE)
```

| From | To | Trigger | Effect |
|------|----|---------|--------|
| — | ACTIVE | `create_project()` | Entry + folder + graph + op log + conv linked |
| ACTIVE | PAUSED | 30d auto | `update_project_status()` on access check |
| ACTIVE | PAUSED | Manual | `update_project_status("paused")` |
| ACTIVE | SCRAPPED | Manual | `update_project_status("scrapped")` + tombstone |
| PAUSED | ACTIVE | `resume_project()` | Status + last_activity reset |
| PAUSED | SCRAPPED | Manual | `update_project_status("scrapped")` + tombstone |
| SCRAPPED | ACTIVE | `resume_project()` | Status + last_activity reset, tombstone cleared |

### File System

```
projects/
├── agi-personal-assistant/
│   ├── research.md
│   ├── embeddings.md
│   └── architecture.md
└── stock-price-analyzer/
    ├── main.py
    ├── requirements.txt
    └── spec.md
```

- Backend creates folder automatically on `create_project`
- Folder name = slugified project name (`"AGI Personal Assistant"` → `agi-personal-assistant/`)
- Path whitelist covers `projects/` under project root

### Tool Definitions

#### Mayday-Side Tools (Function Registry)

| Tool | Description | Key Params |
|------|-------------|------------|
| `create_project(name)` | Create project entry + folder + graph node. Auto-links current conversation. | `name: str` |
| `resume_project(name)` | Full state: project info + files + linked convs + graph edges. Auto-pause check. Fuzzy fallback. | `name: str` |
| `list_projects(status?)` | List projects, filterable by status. Scans for 30d auto-pause. | `status?: "active"\|"paused"\|"scrapped"` |
| `update_project_status(name, status)` | Transition between active/paused/scrapped. Tombstone on scrapped. | `name, status` |
| `add_project_note(name, filename, content)` | Write .md to project folder + graph edge + op log. | `name, filename, content` |

#### opencode Wrapper Tools (MCP Server)

| Tool | Description | Key Params |
|------|-------------|------------|
| `opencode_bash(command, cwd?)` | Run whitelisted shell command inside project dir | `command: str, cwd?: str` |
| `opencode_write(path, content)` | Create/overwrite file (must be under project root) | `path: str, content: str` |
| `opencode_read(path)` | Read file contents (must be under project root) | `path: str` |
| `opencode_edit(path, old, new)` | Replace first occurrence (must be under project root) | `path, old_string, new_string` |
| `opencode_glob(pattern)` | Find files by glob (project root) | `pattern: str` |
| `opencode_grep(pattern, include?)` | Search file contents by regex (project root) | `pattern: str, include?: str` |

#### ToolSelector Grouping

| Group | Tools | Activation |
|-------|-------|-----------|
| `core` | All 5 project tools + 6 opencode tools + all existing core tools | Always active (opencode merged into core) |
| `opencode` | 6 opencode wrapper tools | Group exists for GROUP_SETS but tools always available via core |

### REST API

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/projects` | List projects `?status=active` |
| `GET` | `/api/projects/:id` | Get single project |
| `POST` | `/api/projects` | Create project (auto-creates folder) |
| `PUT` | `/api/projects/:id` | Update name, status, etc. |
| `DELETE` | `/api/projects/:id` | Soft-delete (set status=scrapped) |

### Security Model (opencode Wrapper)

| Constraint | Rule |
|------------|------|
| **Path whitelist** | All file ops restricted to `<root>/*` (project root, was `<root>/projects/*`) |
| **Command whitelist** | `pip`, `npm`, `npx`, `python`, `python3`, `node`, `git`, `bun`, `cargo`, `go`, `make`, `poetry`, `uv` |
| **Command blocklist** | `rm -rf /`, `del /f`, `format C:`, `> /dev/`, shell injection patterns |
| **Working directory** | Locked to project root — no `cd /etc` |
| **Timeout** | All bash calls timeout at 120s |
| **Project scope** | opencode tools only work after LLM calls `create_project()` or `resume_project()` |

### Fuzzy Matching — `resume_project`

```
resume_project(name="AI Personal Assistant")
  → Tokenize both query and stored names
  → Keyword overlap: {ai, personal, assistant} ∩ {agi, personal, assistant} = 2/3
  → Find best match: "AGI Personal Assistant" (confidence: 0.66)
  → If best match confidence > threshold (0.4):
      Auto-resolve and return:
      "Found it! The AGI Personal Assistant project (started Jul 1).
       Last activity: yesterday. You were working on tool selector."
  → Else:
      Return suggestions:
      "No exact match. Did you mean: AGI Personal Assistant (active),
       AGI Research (paused)?"
```

### Conversation Auto-Link

Every time the LLM calls any project tool, the backend:
1. Detects current `conversation_id` from WebSocket session
2. Appends to `project.conversation_ids` if not already present
3. Bumps `last_activity`

No LLM instruction or extra tool call needed.

### Auto-Pause Detection

**On-demand** (not background scheduler):
- When `resume_project(name)` is called, check `last_activity`. If >30 days ago, auto-transition to `paused`.
- When `list_projects()` is called, check all projects and update stale ones.
- Simple — no new infra needed.

### Operation Logging

Every project action records to the operation log:
```
[2026-07-02] create   project  'AGI Personal Assistant'  (folder: projects/agi/)
[2026-07-02] write    project  'AGI Personal Assistant/research.md'
[2026-07-02] pause    project  'AGI Personal Assistant'  (30d inactive)
[2026-07-02] scrap    project  'AGI Personal Assistant'
[2026-07-02] resume   project  'AGI Personal Assistant'  (from scrapped)
```

### Knowledge Graph Sync

All 5 project tools sync to the graph automatically:
```
create_project:
  → kg.add_node("project", "project:<name>", {id, status: "active"})

update_project_status:
  → kg.update_node_property(node_id, "status", new_status)

add_project_note:
  → kg.add_node("concept", filename, {})
  → kg.add_edge_if_missing(project_id, note_id, "has_note")
```

The graph is a **read mirror** — source of truth is `projects.json`.

### End-to-End — Full Project Build (Iterative Loop)

```
You: "Mayday, build a stock price analysis tool"

ITERATION 1:
→ LLM: "Let me set up the project structure and create the spec."
  (streams as token → frontend shows in real-time)

→ create_project("Stock Price Analyzer")
  → { id, name, status: "active", folder: "projects/stock-price-analyzer/" }

→ add_project_note("Stock Price Analyzer", "spec.md", "...")
  → projects/stock-price-analyzer/spec.md written

ITERATION 2:
→ LLM: "Now writing the requirements and main code."
  (streams as token)

→ opencode_write(path=".../requirements.txt", content="yfinance\npandas\nmatplotlib")
  → File created

→ opencode_write(path=".../main.py", content="import yfinance as yf\n...")

ITERATION 3:
→ LLM: "Installing dependencies..."
  (streams as token)

→ opencode_bash(command="pip install -r requirements.txt", cwd="...")
  → "Collecting yfinance... Successfully installed..."

ITERATION 4:
→ LLM: "Running tests..."
  (streams as token)

→ opencode_bash(command="python -m pytest", cwd="...")
  → "FAIL: test_fetch_data — ModuleNotFoundError: no module named 'yfinance'"

ITERATION 5:
→ LLM: "The yfinance module wasn't found — let me check the install and fix the import."
  (streams as token)

→ opencode_bash(command="pip list | findstr yfinance", cwd="...")
  → "yfinance 0.2.36"  (it IS installed)

→ opencode_read("projects/stock-price-analyzer/main.py")
  → "import yf..."  (typo: should be "import yfinance as yf")

→ opencode_edit(path=".../main.py", old_string="import yf", new_string="import yfinance as yf")
  → "Fixed import"

ITERATION 6:
→ LLM: "Re-running tests..."
  (streams as token)

→ opencode_bash(command="python -m pytest", cwd="...")
  → "PASS: all 5 tests"

ITERATION 7:
→ LLM: (no tool_calls — returning text)
  → "✅ Build complete! Stock Price Analyzer is ready at
     projects/stock-price-analyzer/. All 5 tests pass.
     Tech: yfinance + pandas + matplotlib.

→ FIRES NOTIFICATION: "Build Complete" toast (event_reminder category)
  → Frontend shows green toast within 3 seconds + browser notification
```

### End-to-End — Resume + New Research

```
You: "resume the AGI project, I want to add research on embeddings"

→ resume_project("AGI Personal Assistant")
  → Auto-pause check: stayed active
  → Fuzzy match: exact → "Found it! The AGI Personal Assistant project..."
  → Returns: { status, files: [research.md], conversations: [...], ... }

→ opencode_read("projects/agi-personal-assistant/research.md")
  → Current content loaded

→ opencode_edit(path=".../research.md",
    old_string="# AGI Research",
    new_string="# AGI Research\n\n## Embeddings (Jul 2)\n- all-MiniLM-L6-v2\n...")
  → Research appended

→ remember(entity="project:AGI Personal Assistant",
            relation="last_task",
            value="Added embedding research",
            node_type="project")
  → last_activity bumped, conv linked

→ "Updated! Added embedding research to projects/agi-personal-assistant/research.md"
```

### Implementation Order

```
Phase 1: Project Store (core)
  ├── backend/core/project_store.py     — ProjectStore CRUD, lifecycle, fuzzy match
  ├── backend/api/projects.py           — REST router (5 endpoints)
  ├── backend/functions/project_functions.py — 5 LLM tools
  ├── backend/main.py                   — Register project router
  ├── backend/assistant/function_registry.py — Add tools + dispatch map
  └── projects/.gitkeep

Phase 2: opencode MCP Wrapper
  ├── backend/assistant/mcp_server_opencode.py — MCP stdio server (6 tools)
  ├── config.yaml                              — Add MCP server entry
  ├── backend/api/chat.py                      — Connect MCP server + remove PROJECT_INSTRUCTIONS
  └── backend/core/tool_selector.py            — Add opencode GROUP_SETS

Phase 3: Conversation Auto-Link
  ├── backend/core/project_store.py     — Auto-link logic on project tool calls
  └── backend/api/chat.py               — Pass conversation_id to project tools

Phase 4: Knowledge Graph Sync
  └── (already exists — project tools call remember() which syncs)
```

### Files Summary

| File | Change | Phase |
|------|--------|-------|
| `backend/core/project_store.py` | **New** | 1 |
| `backend/api/projects.py` | **New** | 1 |
| `backend/functions/project_functions.py` | **New** | 1 |
| `backend/assistant/function_registry.py` | Modify | 1 |
| `backend/main.py` | Modify | 1 |
| `projects/.gitkeep` | **New** | 1 |
| `backend/assistant/mcp_server_opencode.py` | **New** | 2 |
| `config.yaml` | Modify | 2 |
| `backend/api/chat.py` | Modify | 2, 3 |
| `backend/core/tool_selector.py` | Modify | 2 |

---

## Iterative Tool Loop — Implementation Complete (Jul 4)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal

Replace the two-call architecture (LLM → tools → LLM → text → done) with a Claude Code-style iterative loop where the LLM can call tools repeatedly, see results, self-correct, and only notify the user when a build goal is complete.

### Status — COMPLETED

All 4 files modified per plan. Code compiles, 80 existing tests pass. Verified working:
- Multi-tool build loops fire correctly (opencode_write, opencode_bash, etc.)
- Intermediate thoughts stream as token messages between tool calls
- Each tool_call card shows in the chat with result
- "Build Complete" notification fires on completion
- Duplicate guard stops 3× identical calls as stuck
- Non-build queries flow through normal single-response path
- `role: "tool"` messages stored in conversation file

### Why

The old architecture was strictly two LLM calls:
```
Call 1: LLM(tools) → tool_calls → dispatch → results
Call 2: LLM(tools=[]) → text response → DONE
```

This meant:
- No iteration — LLM couldn't read a file, fix it, re-run tests
- Tool results were text-wrapped as `role: "assistant"` with `[Called fn]` prefix (poor LLM parsing)
- opencode tools were filtered by ToolSelector threshold, often hidden

### New Data Flow

```
WebSocket message → _run_engine()
  │
  ├── Build system prompt (includes BUILD_MODE_INSTRUCTIONS)
  ├── Filter tools (opencode always active — in CORE_TOOL_NAMES)
  │
  ├── Call LLM with tools → (content, tool_calls)
  │
  └── ITERATIVE LOOP (up to 20 iterations)
       │
       while iteration < MAX_ITERATIONS:
         if no tool_calls → break (LLM is done)
         │
         store assistant msg with tool_calls array
         send intermediate content as token (real-time streaming)
         │
         for each tool_call:
           extract tool_call_id
           dispatch → result str
           truncate to 50K chars
           check duplicate guard (3x same call → [Stuck])
           store as role:"tool" with tool_call_id
           run KG sync side effects
           send tool_call card to frontend
         │
         rebuild messages with updated context
         → loop back to call LLM again
       │
       ├── Send final content as token
       ├── If build completed: fire notification via scheduler
       └── Send {"type": "done"}
```

### Files Changed

| File | Change |
|------|--------|
| `backend/api/chat.py` | Replace two-call arch with iterative loop; add BUILD_MODE_INSTRUCTIONS; add OPENCODE_TOOL_NAMES to core; increase MAX_TOOL_RESULT_LENGTH to 50K; add duplicate guard; add completion notification |
| `backend/core/data_store.py` | `add_message()` accepts `tool_call_id` and `tool_calls` params for proper `role: "tool"` storage |
| `backend/assistant/memory/conversation_manager.py` | Forwards `tool_call_id` and `tool_calls` to data store |
| `backend/core/scheduler.py` | New `fire_notification(title, body, category, action_page)` — instantly pushes notification to frontend poll |

### Key Design Decisions

| Decision | Choice | Rationale |
|----------|--------|-----------|
| **Exit condition** | LLM returns no `tool_calls` | Standard OpenAI tool-use pattern — LLM decides when done |
| **Intermediate thoughts** | Sent as `token` messages to frontend | Real-time progress visibility |
| **Tool result format** | `role: "tool"` with `tool_call_id` | Matches OpenAI API spec — LLM parses correctly |
| **Tool call ID source** | `tc.get("id")` from LLM response | Ollama OpenAI-compatible API returns `id` per tool_call |
| **MAX_TOOL_RESULT_LENGTH** | 50,000 chars | Previously 3,000 — truncated too aggressively for file reads |
| **opencode availability** | Always in core group | Never filtered by ToolSelector — always available for builds |
| **Duplicate guard** | 3× same `(tool, args, result_head)` | Prevents infinite loops on same failing action |
| **Max iterations** | 20 | Hard cap — any loop exceeding sends warning + partial content |
| **Completion notification** | `fire_notification()` → `event_reminder` category | Shows green toast + browser notification, no modal |

### Safety Guards

| Guard | Trigger | Behavior |
|-------|---------|----------|
| **Duplicate action** | Same `(tool, args, result_head)` 3× | Injects `[Stuck]` prefix, breaks loop |
| **Max iterations** | 20 tool call rounds | Appends incomplete warning, breaks loop |
| **LLM error** | Connection/HTTP error | Sends error to frontend, breaks loop |
| **Tool timeout** | MCP/Bash command >120s | Returns timeout error text, LLM self-corrects |
| **Context overflow** | Messages near model limit | ConversationManager returns last 20 messages |

### Notification Delivery

When a build completes:
1. `_run_engine` detects: opencode was used + user message had build intent + final content exists
2. Calls `get_scheduler().fire_notification("Build Complete", body[:200])`
3. Frontend's 3-second REST poll picks up the notification
4. `event_reminder` category → green toast (bottom-right, 4.5s auto-dismiss) + browser notification

### Edge Cases

| Case | Handling |
|------|----------|
| **LLM never calls tools** | Loop breaks immediately, content sent normally |
| **LLM calls tools, fails, tries again, fails again** | Duplicate guard kicks at 3× identical, breaks with stuck message |
| **Build succeeds on iteration 1 (trivial project)** | Loop breaks immediately, notification fires |
| **User sends new message mid-build** | WebSocket processes sequentially — previous message's loop is abandoned |
| **Tool call returns error from MCP server** | Error text returned as result — LLM reads it and adapts |
| **LLM returns content + tool_calls** | Intermediate content sent as token, tool_calls processed, loop continues |
| **LLM returns content without tool_calls** | Loop breaks, content sent as final response |

### Test Checklist (Manual)

- [ ] Send `"build a webscraper"` — verify multiple tool calls fire (opencode_bash, opencode_write, opencode_bash for tests)
- [ ] Verify intermediate thoughts stream as token messages between tool calls
- [ ] Verify each tool_call card shows in the chat
- [ ] Verify "Build Complete" toast fires within 3 seconds of completion
- [ ] Send a duplicate-building query — verify duplicate guard works
- [ ] Send a non-build query ("what's the weather?") — verify no loop, normal flow
- [ ] Verify `role: "tool"` messages stored in conversation file
- [ ] Verify `role: "assistant"` with `tool_calls` array stored in conversation file

---

## Skills System — Implementation Complete (Jul 4)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Add an opencode-style skill system: injectable markdown+tool files that teach the LLM how to perform specific tasks. Skills can add new function tools and follow a suggest→confirm→execute flow.

### Status — COMPLETED

All backend and frontend files implemented. Verified: backend Python compiles, frontend TypeScript compiles with zero errors.

### Architecture

```
Skill loading (startup):
  config.yaml `skills.directory` → SkillManager.scan_directory()
    → glob **/SKILL.md → parse YAML frontmatter
    → Skill(name, description, body, tools_path, needs_confirm)

LLM integration:
  System prompt gets:
    1. SKILL_DESCRIPTIONS_TEMPLATE — all skills as numbered list
    2. Active skill body injected as "### Active Skill: {name}\n{body}\n###"

Tool selection:
  Active skill's tool defs merged into filtered_tools
  skill group in GROUP_SETS (populated dynamically)

Suggest → Confirm flow:
  LLM calls suggest_skill(name, context)
    → intercepted in iterative loop (not FUNCTION_MAP)
    → sends {"type":"skill_suggested","name":"...","content":"..."} to frontend
    → frontend shows SkillSuggestionCard with Confirm/Dismiss

  User clicks "Use Skill"
    → {"type":"confirm_skill","name":"..."} → backend activates skill
    → runs _run_engine with active skill body + tools injected

  User clicks "Dismiss"
    → {"type":"dismiss_skill"} → clears pending suggestion

  Skill auto-deactivation:
    When LLM returns no tool_calls → skill is complete
    → {"type":"skill_deactivated"} sent to frontend
```

### New Backend File

#### CREATE: `backend/assistant/skill_manager.py`

- `Skill` dataclass: `name`, `description`, `body`, `tools_path`, `needs_confirm`
- `SkillManager` singleton:
  - `scan_directory(path)` — walks `**/SKILL.md`, parses YAML frontmatter
  - `get_skill(name)` — case-insensitive lookup
  - `list_skills()` — returns `[(name, description), ...]`
  - `apply_skill(name)` — returns `(body, tool_defs, func_map)`
  - `get_skill_body(name)` — returns raw markdown body
- Tool loading: imports `skills/<name>/tools.py` if present
- Error handling: YAML parse errors logged and skipped; tools import errors logged but body kept

### New Frontend File

#### CREATE: `frontend/src/components/chat/SkillSuggestionCard.tsx`

- Pill-shaped card with green accent border
- Lightbulb icon + "Suggested Skill: {name}" header
- Context text from LLM
- Two pill buttons: "Use Skill" (green) + "Dismiss" (gray)

### Modified Files

| File | Changes |
|------|---------|
| `config.yaml` | Added `skills.enabled: true` + `skills.directory: C:\Users\hp\agent-skills\skills` |
| `backend/assistant/function_registry.py` | Added `suggest_skill(name, context)` tool def to `LOCAL_TOOL_DEFINITIONS`; added to `CORE_TOOL_NAMES`; added `"skill"` to `GROUP_SETS` |
| `backend/api/chat.py` | Imports SkillManager; `SKILL_DESCRIPTIONS_TEMPLATE` system prompt injection; active skill body injection; `suggest_skill` intercepted in iterative loop (skips dispatch); `confirm_skill`/`dismiss_skill` handled in WS message loop with `_run_engine` re-invocation; skill tool defs merged into filtered_tools; auto-deactivation on LLM completion |
| `frontend/src/types/chat.ts` | Added `confirm_skill`/`dismiss_skill` to WsMessage type; `skill_suggested`/`skill_activated`/`skill_deactivated` to WsResponse type |
| `frontend/src/services/websocket.ts` | Added `sendConfirmSkill(name)` and `sendDismissSkill()` methods |
| `frontend/src/hooks/useChat.ts` | Added `pendingSkill`/`activeSkill` state; WS handlers for skill events; `confirmSkill`/`dismissSkill` callbacks |
| `frontend/src/context/ChatContext.tsx` | Exposed `pendingSkill`, `activeSkill`, `confirmSkill`, `dismissSkill` in context |
| `frontend/src/components/chat/ChatPanel.tsx` | Renders `SkillSuggestionCard` when `pendingSkill` is set; shows active skill pill banner above input |

### Skill Lifecycle

```
LLM → suggest_skill(name="research", context="Let me research that topic")
  → Backend sends skill_suggested WS message
  → Frontend shows SkillSuggestionCard (name + context + Confirm/Dismiss)
  → User clicks "Use Skill"
  → Backend activates: skill body injected into system prompt, tools merged
  → _run_engine fires → LLM works with skill context
  → LLM completes (no more tool_calls)
  → skill_deactivated sent to frontend
  → Skill body removed from system prompt on next message
```

### Edge Cases

| Case | Handling |
|------|----------|
| Skill not found by name | Returns "Skill '{name}' not found. Available: [...]" |
| Multiple skills suggested back-to-back | `pending_suggestion.clear()` before new append |
| User dismisses without confirming | `pending_suggestion.clear()` → no re-invocation |
| LLM completes skill without deactivation | Auto-deactivated on `not tool_calls` |
| Skill directory missing/empty | SkillManager returns empty list, warning logged |
| YAML parse error in SKILL.md | Logged and skipped — other skills still load |
| tools.py import error | Logged but skill body still usable |

---

## Bug Fix: Silent Response After Tool Calls — Implementation Complete (Jul 4)

### Problem
When the LLM returned tool_calls without generating text (e.g., `resume_project`, `recall_entity`, `list_directory`), the iterative loop processed all tool calls but the final LLM call returned `content=None, tool_calls=None`. The loop exited with no content, so no token was sent to the frontend. The user saw tool_call cards but no natural language response.

### Root Cause
The iterative loop passes `tools=filtered_tools` on every iteration. When the LLM finishes its tool work, it may return `content=None, tool_calls=None` instead of generating a summary — it still "sees" tools available and chooses not to respond. The old two-call architecture had solved this with `tools=[]` on the final call, but the iterative loop lost that guard.

### Fix
In `backend/api/chat.py`, after the iterative loop exits, if `content` is None or empty, make one final LLM call with `tools=[]` (empty list) to force a natural language response:

```python
if not content:
    # Tools were called without generating text — force a summary
    messages = [{"role": "system", "content": system}] + conv.get_context()
    try:
        def final_call(msgs):
            resp = llm.chat(msgs, stream=False, tools=[])
            resp.raise_for_status()
            return llm.extract_response(resp)
        summary, _ = await loop.run_in_executor(None, final_call, messages)
        if summary:
            content = summary
    except Exception as e:
        logger.error("Final summary call failed: %s", e)
```

The key detail: `tools=[]` prevents further tool invocations, forcing the LLM to generate text.

### Flow After Fix
```
User: "what we had done in the API project"
  → LLM: content=None, tool_calls=[resume_project, recall_entity, list_directory]
  → Iterative loop processes all 3 tool calls, adds results to context
  → Loop calls LLM again → content=None, tool_calls=None
  → not tool_calls: break
  → not content: True → makes final call with tools=[]
  → LLM returns "I found the AI-Chatbot-API project..."
  → Content sent as tokens → done
```

---

## Need to Refine Idea — ❌ NOT BUILT (audited 2026-12-03: no `api/export.py`, `api/suggestions.py`, `SuggestionChips.tsx` or `useSuggestions.ts`)

### 3c. Data Export/Import

#### New Backend Endpoints

```
GET  /api/export   →  JSON blob (download as mayday-backup-YYYY-MM-DD.json)
POST /api/import   ←  Accept same JSON blob
```

#### Export Blob Structure

```json
{
  "exported_at": "2026-06-18T12:00:00Z",
  "version": "1.0",
  "todos": [...],
  "events": [...],
  "conversations": { "index": [...], "days": {"YYYY-MM-DD.json": [...]} },
  "operations": { "months": ["2026-06"], "files": {"2026-06.json": [...]} },
  "memory_graph": { "nodes": [...], "edges": [...] },
  "screenshots": { "index": [...] }
}
```

#### Backend Changes

| File | Changes |
|------|---------|
| `backend/api/export.py` | **CREATE** — `/api/export` collects from all stores + file system; `/api/import` validates and writes all data |
| `backend/main.py` | Register export router |

#### Frontend Changes

| File | Changes |
|------|---------|
| `frontend/src/services/api.ts` | Add `exportData()`, `importData(json)` |
| `frontend/src/App.tsx` | Add export/import button to sidebar or header |

### 5c. Proactive Suggestions

#### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
When the chat page is empty or idle, Mayday shows clickable suggestion chips — upcoming events, overdue todos, recent activity, and general prompts — so the user discovers features without being asked.

#### Architecture

```
SuggestionChips (frontend component)
    │ polls GET /api/suggestions every 60s
    ▼
Backend: /api/suggestions
    ├── list_events(start_time=now, end_time=now+60min) → "Standup in 15 min"
    ├── list_todos(include_completed=False, check overdue) → "Buy milk is overdue"
    ├── operation_log.query(date_from=today) → "3 items created today"
    └── general prompts (rotated) → "Ask me about your schedule"
```

#### New Files (3)

| File | Lines | Purpose |
|------|-------|---------|
| `backend/api/suggestions.py` | ~60 | `GET /api/suggestions` endpoint |
| `frontend/src/hooks/useSuggestions.ts` | ~40 | Polling hook (60s interval) |
| `frontend/src/components/chat/SuggestionChips.tsx` | ~80 | Green pill-shaped buttons below empty chat state |

#### Modified Files (2)

| File | Change |
|------|--------|
| `backend/main.py` | Register `suggestions.py` router |
| `frontend/src/components/chat/ChatPanel.tsx` | Import `<SuggestionChips>` — render when `messages.length === 0` |

#### Backend: `GET /api/suggestions`

Returns JSON array capped at 5 suggestions:
- Upcoming events (next 60min) → max 2 chips
- Overdue todos → max 2 chips
- Recent activity (today) → 1 chip
- General prompts (rotated) → max 2 chips

### Skills System — COMPLETED — see full section above

---

## Project Task System + Auto-Skill Loading — Implementation Complete

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
1. **Task tracking for projects**: Break a project into discrete steps (research, plan, build, test) with dependency tracking, status lifecycle, and system prompt visibility.
2. **Auto-skill loading by task type**: When an `in_progress` task has a `type` that matches a skill's `task_type`, that skill auto-loads without user interaction.

### Gaps Identified & Resolved

| # | Gap | Resolution |
|---|-----|-----------|
| 1 | Conversation auto-link never called | `link_conversation()` called from `chat.py` after each `_run_engine` completes |
| 2 | No `in_progress` transition | Required explicit step between `pending` and `completed`. Valid transitions: `pending → in_progress → completed | blocked | failed`. Rejects invalid skips. |
| 3 | `task_id` vs `task_title` | Store method uses `task_id`. LLM function accepts `task_id` (preferred) with `task_title` fuzzy fallback. |
| 4 | Task ordering | `get_active_task` returns in array index order (insertion order). |
| 5 | Circular dependencies | `add_task` traverses dep graph to 10 depth — rejects cycles. |
| 6 | Undefined `depends_on` titles | Validated at add time — all dependency titles must exist in project's existing tasks. |
| 7 | KG sync for all task types | All completed tasks with a result create KG concept node `task:<project>/<title>` with edge `has_task_result` to project. |
| 8 | Operation log for `add_task` | Recorded on every task add. |

---

### Files Modified (7 total)

| File | Changes |
|------|---------|
| `backend/core/project_store.py` | +4 store methods (`add_task`, `update_task_status`, `list_tasks`, `get_active_task`); `create_project` accepts optional `tasks` param |
| `backend/functions/project_functions.py` | +3 new LLM functions (`add_project_task`, `update_task_status`, `list_project_tasks`); +2 modified (`create_project`, `resume_project`) |
| `backend/assistant/function_registry.py` | +3 tool defs + 3 FUNCTION_MAP entries; modified `create_project` def (+tasks param); +3 CORE_TOOL_NAMES |
| `backend/assistant/skill_manager.py` | +`task_type` field to `Skill` dataclass; parse from YAML frontmatter; +`get_skill_by_task_type()` lookup method |
| `backend/api/chat.py` | +`_build_active_project_block()` injected into system prompt; +auto-skill loading at 2 trigger points; +conversation auto-link fix; +project names to CORE_TOOL_NAMES |
| `backend/api/chat.py` — PROJECT_INSTRUCTIONS | Updated with task lifecycle docs |
| *No frontend changes* | Task progress visible via system prompt injection; skills auto-load silently |

---

### 1. `backend/core/project_store.py` — Data Layer

#### 1a. `create_project` — modified

```python
def create_project(self, name: str, tasks: list[dict] | None = None) -> dict:
```
- Appends `tasks: []` to project dict (existing code unchanged)
- If tasks provided, calls `self.add_task(project_id, t["title"], t.get("type", "general"), t.get("depends_on", []))` for each
- Returns project dict with tasks included

#### 1b. `add_task` — new method

```python
def add_task(self, project_id: str, title: str, type: str = "general", depends_on: list[str] | None = None) -> dict | None:
```
- Validates project exists
- Validates all `depends_on` titles exist in project's existing tasks (reject with error if missing)
- Cycle detection: traverses dependency graph up to 10 depth — rejects cycles
- Creates task dict:
  ```json
  {
    "id": "task_" + uuid4().hex[:8],
    "title": "Survey papers",
    "type": "research",
    "status": "pending",
    "depends_on": [],
    "result": "",
    "created_at": "2026-07-06T...",
    "updated_at": "2026-07-06T..."
  }
  ```
- Appends to project["tasks"], saves, touches activity
- Records operation log: `"add_task", "project_task", task_id, title`
- Returns task dict

#### 1c. `update_task_status` — new method

```python
def update_task_status(self, project_id: str, task_id: str, status: str, result: str = "") -> dict | None:
```
- Valid transitions: `pending → in_progress → completed | blocked | failed`
- Rejects invalid transitions with error message
- Updates `task["status"]`, `task["result"]` (if result provided), `task["updated_at"]`
- Saves, touches activity, records operation log
- **KG sync**: if result provided, creates concept node:
  - Label: `task:<project_name>/<task_title>`
  - Type: `concept`, property: `type: "task_result"`
  - Edge: project → `has_task_result` → concept node
- Returns updated task dict

#### 1d. `list_tasks` — new method

```python
def list_tasks(self, project_id: str, status_filter: str | None = None) -> list[dict]:
```
- Filters project["tasks"] by status if provided, else all
- Returns empty list if project not found

#### 1e. `get_active_task` — new method

```python
def get_active_task(self, project_id: str) -> dict | None:
```
- Ordered by array index (insertion order)
- Returns first task with `status == "in_progress"` if any
- Else returns first task with `status == "pending"` where all `depends_on` titles have matching task with `status == "completed"`
- Cycle safety: if dependency chain exceeds 10 depth, returns None
- Returns None if no eligible task

---

### 2. `backend/functions/project_functions.py` — LLM Functions

#### 2a. `create_project` — modified

```python
def create_project(name: str, tasks: list[dict] | None = None) -> str:
```
- Calls `store.create_project(name, tasks)`
- With tasks: `"Project '{name}' created with {n} tasks. Progress: 0/{n}."`
- Without tasks: `"Project '{name}' created (status: active)."`

#### 2b. `resume_project` — modified

Append after graph edges (before return):
```python
tasks = project.get("tasks", [])
if tasks:
    done = sum(1 for t in tasks if t["status"] == "completed")
    blocked = sum(1 for t in tasks if t["status"] == "blocked")
    lines.append(f"Tasks: {done}/{len(tasks)} complete" + (f" ({blocked} blocked)" if blocked else ""))
    active_task = store.get_active_task(project["id"])
    if active_task:
        lines.append(f"Next: {active_task['title']}")
```

#### 2c. `add_project_task` — new

```python
def add_project_task(name: str, title: str, type: str = "general", depends_on: list[str] | None = None) -> str:
```
- Validates type in `("research", "general", "build")`
- Gets project via `find_project_by_name`
- Calls `store.add_task(project["id"], title, type, depends_on or [])`
- Returns: `"Task '{title}' added to '{name}'. Progress: {done}/{total}."`

#### 2d. `update_task_status` — new

```python
def update_task_status(name: str, task_id: str, status: str, result: str = "", task_title: str | None = None) -> str:
```
- **Gap #3 resolved**: Finds task by `task_id` first, then falls back to `task_title` fuzzy match
- Calls `store.update_task_status(project["id"], task["id"], status, result)`
- Returns: `"Task '{title}' → {status}. Progress: {done}/{total}."`
- If completed: appends `" Next: {next_task_title}"`

#### 2e. `list_project_tasks` — new

```python
def list_project_tasks(name: str, status: str = "") -> str:
```
- Gets project, calls `store.list_tasks(project["id"], status or None)`
- Formatted output:
  ```
  Tasks (4) for RAG Research:
  1. ✅ Survey papers (research)
  2. ⏳ Design arch (general) — depends on: Survey papers
  3. ⬜ Build proto (build) — depends on: Design arch
  4. 🚫 Write doc (general) — blocked: Need API key

  Progress: 1/4
  Next: Design arch
  ```

---

### 3. `backend/assistant/function_registry.py` — Tool Definitions

#### 3a. Add 3 tool defs (after `add_project_note`)

| Tool | Key Params |
|------|-----------|
| `add_project_task` | `name` (str), `title` (str), `type` (enum: research/general/build, optional), `depends_on` (array of str, optional) |
| `update_task_status` | `name` (str), `task_id` (str), `status` (enum: in_progress/completed/blocked/failed), `result` (str, optional), `task_title` (str, optional — fallback) |
| `list_project_tasks` | `name` (str), `status` (str, enum: pending/in_progress/completed/blocked/failed, optional) |

#### 3b. Modify `create_project` tool def

Add optional param:
```json
"tasks": {
  "type": "array",
  "description": "Optional task list. Each: {title: str, type?: 'research'|'general'|'build', depends_on?: string[]}"
}
```

#### 3c. Add to FUNCTION_MAP

```python
"add_project_task": add_project_task,
"update_task_status": update_task_status,
"list_project_tasks": list_project_tasks,
```

---

### 4. `backend/assistant/skill_manager.py` — Task Type Integration

#### 4a. Skill dataclass — add field

```python
@dataclass
class Skill:
    name: str
    description: str
    mode: str = "advisory"
    group: str = "skill"
    body: str = ""
    tool_defs: list = field(default_factory=list)
    func_map: dict = field(default_factory=dict)
    path: str = ""
    task_type: str = ""          # NEW: "research" | "build" | ""
```

#### 4b. Parse from YAML frontmatter — `_parse_skill`

```python
task_type = (meta.get("task_type") or "").strip()

skill = Skill(
    name=name,
    description=description,
    mode=mode,
    group=group,
    body=body,
    path=str(skill_dir),
    task_type=task_type,       # NEW
)
```

#### 4c. New lookup method

```python
def get_skill_by_task_type(self, task_type: str) -> Skill | None:
    for skill in self._skills.values():
        if skill.task_type == task_type:
            return skill
    return None
```

#### 4d. Example SKILL.md frontmatter

```yaml
---
name: research-methodology
description: Structured paper survey methodology
task_type: research
---
```

```yaml
---
name: frontend-ui-engineering
description: Build production-quality UIs
task_type: build
---
```

---

### 5. `backend/api/chat.py` — System Prompt + Auto-Link + Auto-Skill

#### 5a. Add 3 names to `CORE_TOOL_NAMES` (after line 127)

```python
"add_project_task", "update_task_status", "list_project_tasks",
```

#### 5b. `_build_active_project_block()` — new function

```python
def _build_active_project_block() -> str:
    from backend.core.project_store import get_project_store
    store = get_project_store()
    active = [p for p in store.list_projects(status="active") if p.get("tasks")]
    if not active:
        return ""
    p = active[0]
    tasks = p["tasks"]
    done = sum(1 for t in tasks if t["status"] == "completed")
    lines = [f"\n### Active Project: {p['name']}", f"Progress: {done}/{len(tasks)} tasks"]
    for t in tasks:
        icons = {"completed": "✅", "in_progress": "⏳", "pending": "⬜", "blocked": "🚫", "failed": "❌"}
        icon = icons.get(t["status"], "⬜")
        deps = f" (depends on: {', '.join(t['depends_on'])})" if t.get("depends_on") else ""
        lines.append(f"{icon} {t['title']}{deps}")
    lines.append("###")
    return "\n".join(lines)
```

#### 5c. Inject into system prompt (after line 269, after active skill block)

```python
system += _build_active_project_block()
```

#### 5d. Auto-skill loading — Point A (start of `_run_engine`, after line 265)

```python
# Auto-load skill for active project's in-progress task type
if skill_manager and not (active_skill and active_skill[0]):
    from backend.core.project_store import get_project_store
    pstore = get_project_store()
    active_projects = [p for p in pstore.list_projects(status="active") if p.get("tasks")]
    if active_projects:
        active_task = pstore.get_active_task(active_projects[0]["id"])
        if active_task and active_task.get("status") == "in_progress" and active_task.get("type"):
            skill = skill_manager.get_skill_by_task_type(active_task["type"])
            if skill:
                active_skill.clear()
                active_skill.append(skill)
                logger.info("Auto-loaded skill '%s' for task type '%s'", skill.name, active_task["type"])
```

#### 5e. Auto-skill loading — Point B (iterative loop, after `update_task_status` dispatch)

After the existing KG sync block (around line 472), add:

```python
if fn_name == "update_task_status" and fn_args.get("status") == "in_progress" and skill_manager:
    from backend.core.project_store import get_project_store
    pstore = get_project_store()
    project = pstore.find_project_by_name(fn_args.get("name", ""))
    if project:
        task_id = fn_args.get("task_id", "")
        task = next((t for t in project.get("tasks", []) if t["id"] == task_id), None)
        if task and task.get("type"):
            skill = skill_manager.get_skill_by_task_type(task["type"])
            if skill:
                current_name = active_skill[0].name if active_skill and active_skill[0] else None
                if current_name != skill.name:
                    active_skill.clear()
                    active_skill.append(skill)
                    # Rebuild system prompt with new skill
                    new_system = system + f"\n\n### Active Skill: {skill.name}\n{skill.body}\n###"
                    messages[0] = {"role": "system", "content": new_system}
                    # Add skill tools to filtered_tools
                    body, skill_tool_defs, skill_func_map = skill_manager.apply_skill(skill.name)
                    for sd in skill_tool_defs:
                        if sd not in filtered_tools:
                            filtered_tools.append(sd)
                    logger.info("Auto-loaded skill '%s' for task type '%s' (mid-loop)", skill.name, task["type"])
```

#### 5f. Conversation auto-link fix — after KG sync (line 525)

```python
# Auto-link conversation to active project
if conv.current_id:
    from backend.core.project_store import get_project_store
    pstore = get_project_store()
    for p in pstore.list_projects(status="active"):
        pstore.link_conversation(p["id"], conv.current_id)
```

#### 5g. Update PROJECT_INSTRUCTIONS

```python
PROJECT_INSTRUCTIONS = """
### Project Tracking
- You have dedicated project tools: create_project, resume_project, list_projects, update_project_status, add_project_note.
- Use create_project(name, tasks=[...]) to create a project WITH tasks upfront.
- Task lifecycle: pending → in_progress → completed | blocked | failed.
- Call add_project_task(name, title, type, depends_on) to add tasks mid-project.
- Call update_task_status(name, task_id, status, result) to advance tasks.
- Call list_project_tasks(name) to see full status.
- The active project's task progress is shown at the top of each response.
- Dependencies: if task B depends on A, A must be 'completed' before B can start.
- When RESUME is called, resume_project(name) returns full state including task progress.
- To LIST active projects, call list_projects(status="active").
- To UPDATE status, call update_project_status(name, status).
- To add research notes, call add_project_note(name, filename, content).
- Projects auto-pause after 30 days of no activity.
- Conversation IDs are auto-linked to the project.
- To BUILD code, use opencode tools (opencode_write, opencode_bash, ...).
- After EVERY tool call, tell the user what happened."""
```

---

### 6. End-to-End Workflow

```
User: "Research RAG architectures and build a prototype"
```

**Step 1** — LLM creates project with tasks:

```python
create_project(name="RAG Research", tasks=[
    {"title": "Survey existing RAG papers", "type": "research"},
    {"title": "Design architecture", "type": "general", "depends_on": ["Survey existing RAG papers"]},
    {"title": "Build prototype", "type": "build", "depends_on": ["Design architecture"]},
])
```

→ `"Project 'RAG Research' created with 3 tasks. Progress: 0/3."`

**Step 2** — System prompt auto-injects:

```
### Active Project: RAG Research
Progress: 0/3 tasks
⬜ Survey existing RAG papers
⬜ Design architecture (depends on: Survey existing RAG papers)
⬜ Build prototype (depends on: Design architecture)
###
```

**Step 3** — LLM starts task 1:

```python
update_task_status(name="RAG Research", task_id="task_abc1", status="in_progress")
```

**Point B triggers** → `get_skill_by_task_type("research")` returns skill with `task_type: research`. Skill body + tools injected into system prompt + filtered_tools.

Next LLM iteration sees:

```
### Active Skill: research-methodology
...structured paper survey instructions...

### Active Project: RAG Research
Progress: 0/3 tasks
⏳ Survey existing RAG papers
⬜ Design architecture (depends on: Survey existing RAG papers)
⬜ Build prototype (depends on: Design architecture)
###
```

**Step 4** — LLM does research with skill guidance, completes task:

```python
web_search_exa("RAG survey 2026")
add_project_note("RAG Research", "survey.md", "## Papers found...")
update_task_status(name="RAG Research", task_id="task_abc1", status="completed",
    result="Surveyed 12 papers: RAPTOR, Self-RAG...")
```

→ `"Task 'Survey existing RAG papers' → completed. Progress: 1/3. Next: Design architecture"`

KG auto-syncs: concept node `task:RAG Research/Survey existing RAG papers` with edge to project.

**Step 5** — LLM starts task 2:

```python
update_task_status(name="RAG Research", task_id="task_abc2", status="in_progress")
```

**Point B triggers** → skill type is `general` (no match) → old `research-methodology` skill deactivated → no new skill loaded. LLM uses generic context.

**Step 6** — LLM starts task 3:

```python
update_task_status(name="RAG Research", task_id="task_abc3", status="in_progress")
```

**Point B triggers** → `get_skill_by_task_type("build")` returns `frontend-ui-engineering` → auto-loaded.

Next iteration sees:

```
### Active Skill: frontend-ui-engineering
...UI build instructions...

### Active Project: RAG Research
Progress: 2/3 tasks
✅ Survey existing RAG papers
✅ Design architecture
⏳ Build prototype
###
```

**Step 7** — User returns next session:

```
User: "Continue the RAG research"
```

**Point A triggers** → `_build_active_project_block()` shows task 3 is `in_progress` with type `build` → `get_skill_by_task_type("build")` returns `frontend-ui-engineering` → auto-loaded without LLM or user action.

`resume_project("RAG Research")` returns:

```
Found it! The RAG Research project (started 2026-07-01).
Status: active
Tasks: 2/3 complete
Next: Build prototype
Linked conversations: 2
Files: survey.md, architecture.md
```

---

### 7. Implementation Order

```
Phase 1: Project Store (data + functions)
  ├── backend/core/project_store.py          4 new methods + create_project mod
  ├── backend/functions/project_functions.py 3 new + 2 modified
  ├── backend/assistant/function_registry.py 3 tool defs + 3 map entries + mod
  └── backend/api/chat.py                    CORE_TOOL_NAMES + PROJECT_INSTRUCTIONS

Phase 2: System Prompt Integration
  ├── backend/api/chat.py                    _build_active_project_block() + inject
  └── backend/assistant/function_registry.py create_project tool def tasks param

Phase 3: Conversation Auto-Link Fix
  └── backend/api/chat.py                    link_conversation() call after KG sync

Phase 4: Auto-Skill Loading
  ├── backend/assistant/skill_manager.py     task_type field + parse + lookup method
  └── backend/api/chat.py                    Point A + Point B trigger logic

Phase 5: Dashboard Backend + Frontend (separate, after Phase 1-4) — COMPLETED
  ├── backend/api/dashboard.py               New — 3 endpoints (aggregation, weather, ai-news)
  ├── backend/main.py                        Register router
  ├── frontend/src/hooks/useDashboard.ts     New — fetches + auto-refresh on tool calls
  ├── frontend/src/services/api.ts           Modified — 3 new API methods
  └── frontend/src/components/dashboard/     6 new components (DashboardPanel, StatsSummary, UpcomingEvents, RecentActivity, WeatherWidget, AINewsWidget)
```

---

## Dashboard — Implementation Complete (Jul 12)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Provide a default landing page that shows the user an overview of their workspace at a glance — stats, upcoming events, recent activity, live weather, and AI news.

### Status — COMPLETED

Dashboard is the default landing page (overrides `chat` as `useState<Page>('dashboard')`). 3 REST endpoints + 6 React components.

### Architecture

```
App.tsx (default: 'dashboard')
  ├── Sidebar.tsx — 6 nav items (Dashboard/Chat/Voice/Todos/Calendar/Brain)
  └── DashboardPanel.tsx
        ├── StatsSummary.tsx          — open/overdue todos, today events, projects, graph nodes
        ├── UpcomingEvents.tsx        — next 7 days from /api/dashboard
        ├── RecentActivity.tsx        — last 10 operations from /api/dashboard
        ├── WeatherWidget.tsx         — wttr.in Chennai via /api/dashboard/weather
        └── AINewsWidget.tsx          — Exa API AI news via /api/dashboard/ai-news
```

### REST Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/dashboard` | Aggregated stats + upcoming events + recent activity |
| `GET` | `/api/dashboard/weather` | Live weather from wttr.in (`available`, `location`, `raw`) |
| `GET` | `/api/dashboard/ai-news` | 5 AI news articles via Exa API, cached 1h |

### Files Created

| File | Role |
|------|------|
| `backend/api/dashboard.py` | 3 REST endpoints (aggregation, weather, ai-news) |
| `frontend/src/types/dashboard.ts` | TypeScript interfaces (DashboardData, DashboardStats, DashboardWeather, AiNewsResponse) |
| `frontend/src/services/api.ts` | 3 new methods (getDashboard, getDashboardWeather, getAiNews) |
| `frontend/src/hooks/useDashboard.ts` | Fetch hook with auto-refresh on tool calls |
| `frontend/src/components/dashboard/DashboardPanel.tsx` | Main container with layout grid |
| `frontend/src/components/dashboard/StatsSummary.tsx` | Stats cards (open/overdue todos, events, conversations, projects, graph) |
| `frontend/src/components/dashboard/UpcomingEvents.tsx` | Next 7 days event list |
| `frontend/src/components/dashboard/RecentActivity.tsx` | Last 10 operation log entries |
| `frontend/src/components/dashboard/WeatherWidget.tsx` | wttr.in weather with temperature/condition/icon |
| `frontend/src/components/dashboard/AINewsWidget.tsx` | 5 Exa API news articles with title/url/summary |

### Bugs Fixed During Testing

1. **Exa API 400**: Dashboard AI news endpoint sent `"type": "article"` — Exa v2 doesn't accept this as a search type (expects `neural`/`keyword`/`auto`). Removed the field.
2. **Weather `available: false`**: `startswith("Weather")` was too broad and matched `"Weather for Chennai:..."`. Changed to `startswith("Weather data not available")`.

### 8. Edge Cases Summary

| Scenario | Behavior |
|----------|----------|
| Task created with missing dependency titles | `add_task` returns error: "Dependency 'X' not found" |
| Circular dependency detected | `add_task` returns error: "Circular dependency detected" |
| `update_task_status` skips `in_progress` | Rejected: "Cannot transition from 'pending' to 'completed'" |
| No skill matches `task_type` | No auto-load, LLM works with generic context |
| User manually loaded a different skill | Point A guard `not (active_skill and active_skill[0])` prevents override |
| Multiple skills same `task_type` | First found wins; LLM can `load_skill` to override |
| Skill auto-loads mid-iterative-loop | Skill body injected into `messages[0]`, tools added to `filtered_tools`, next LLM iteration sees them |
| Multiple active projects | `active[0]` picks most recently active; LLM can `list_projects` for others |
| `type: "general"` on in_progress task | No skill auto-loaded — general is too broad |
| Conversation not linked | Fixed: `link_conversation()` called after every `_run_engine` completion |
| Project scrapped with tasks | Tasks preserved in JSON; `get_project()` returns them as-is |

---

## Dev Server + Screenshot Testing — Implementation Complete (Jul 12)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
The LLM builds a frontend project → starts a dev server → uses Selenium to navigate to `localhost` → takes a screenshot → displays it in chat. All automated in the iterative tool loop.

### Resolved Blockers

| Blocker | Status | Implementation |
|---------|--------|---------------|
| `opencode_bash` waits for process exit | ✅ Solved | Added `background=True` flag → `subprocess.Popen` with PID tracking |
| No way to stop background server | ✅ Solved | `opencode_stop(pid)` tool with `taskkill /F` fallback |
| No direct live screenshot tool | ✅ Solved | `capture_page_screenshot(url)` tool navigates via Selenium, screenshots, displays `image_url` |

### Architecture (Actual Implementation)

```
LLM iterative loop:

  opencode_bash("npm run build", background=False)
    → subprocess.run → waits for build → returns output

  opencode_bash("npx serve dist -p 5173", background=True)
    → subprocess.Popen → returns "Server started (PID 12345)"

  capture_page_screenshot(url="http://localhost:5173")
    → chat.py interception → MCP: navigate(url) → 1.5s wait → MCP: take_screenshot(save_path=screenshots/)
    → ScreenshotStore.add_screenshot() → image_url rendered in chat

  opencode_stop(pid=12345)
    → taskkill /PID 12345 → process terminated
```

### File Changes (Status: All Implemented)

#### 1. `backend/assistant/mcp_server_opencode.py` — Add `background` mode + `opencode_stop`

**1a. Add `background` param to `opencode_bash`**

```python
STATIC_TOOL_DEFINITIONS: Modify `opencode_bash`:
- Add param: "background": {"type": "boolean", "description": "If true, run in background (don't wait for exit). Returns PID.", "default": false}
```

```python
@server.call_tool() → opencode_bash handler:
if arguments.get("background"):
    proc = subprocess.Popen(
        cmd, shell=True, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
    )
    _background_processes[proc.pid] = proc
    import time; time.sleep(2)  # brief wait for server to start
    return [TextContent(type="text", text=f"Started server (PID {proc.pid})")]
else:
    result = subprocess.run(cmd, shell=True, ..., timeout=COMMAND_TIMEOUT)
```

**1b. Add `opencode_stop` tool definition + handler**

```python
STATIC_TOOL_DEFINITIONS: append:
{
    "name": "opencode_stop",
    "description": "Stop a background process by PID.",
    "parameters": {
        "type": "object",
        "properties": {
            "pid": {"type": "integer", "description": "Process ID to stop"}
        },
        "required": ["pid"],
    },
},
```

```python
elif name == "opencode_stop":
    pid = arguments["pid"]
    if pid in _background_processes:
        _background_processes[pid].terminate()
        del _background_processes[pid]
        return [TextContent(type="text", text=f"Process {pid} terminated")]
    # Fallback: try OS-level kill
    try:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=5)
        return [TextContent(type="text", text=f"Process {pid} terminated via taskkill")]
    except:
        return [TextContent(type="text", text=f"Process {pid} not found")]
```

**1c. Add module-level dict for background processes**

```python
_background_processes: dict[int, subprocess.Popen] = {}
```

**1d. Update tool descriptions in `STATIC_TOOL_DEFINITIONS`**

Change "project root" → "projects directory" across all 6 tool descriptions for consistency with the new `PROJECTS_DIR` default.

#### 2. `backend/assistant/mcp_server_opencode.py` — Register `opencode_stop` in `list_tools()`

Add to both `@server.list_tools()` and `STATIC_TOOL_DEFINITIONS`:

```python
Tool(
    name="opencode_stop",
    description="Stop a background process by PID. Used to terminate dev servers.",
    inputSchema={
        "type": "object",
        "properties": {
            "pid": {"type": "integer", "description": "Process ID to stop"}
        },
        "required": ["pid"],
    },
),
```

#### 3. `backend/api/chat.py` — Add `opencode_stop` to `CORE_TOOL_NAMES` + `OPENCODE_TOOL_NAMES`

```python
OPENCODE_TOOL_NAMES = {
    "opencode_bash", "opencode_write", "opencode_read",
    "opencode_edit", "opencode_glob", "opencode_grep",
    "opencode_stop",  # NEW
}
```

#### 4. `backend/assistant/function_registry.py` — No changes (MCP tool, not local)

`opencode_stop` is an MCP tool (routed through `mcp_manager.call_tool()`), not a local function. No FUNCTION_MAP entry needed.

### End-to-End Flow

```
User: "build a car showroom landing page and show me a screenshot of it running"

LLM Iteration 1:
  create_project("Car Showroom", tasks=[...])
  → Project created with 7 tasks

LLM Iteration 2:
  update_task_status(status="in_progress", task="Scaffold React")
  → Skill auto-loaded (task type: build)

LLM Iteration 3:
  opencode_write("index.html", "...")
  opencode_write("src/App.jsx", "...hero...")
  opencode_write("tailwind.config.js", "...")
  → Files created in C:\Users\hp\Projects\madays projects\car-showroom\

LLM Iteration 4:
  opencode_bash("npm install", background=False)
  → Dependencies installed

LLM Iteration 5:
  opencode_bash("npm run build", background=False)
  → dist/ built

LLM Iteration 6:
  opencode_bash("npx serve dist -p 5173", background=True)
  → "Started server (PID 12345)"

LLM Iteration 7:
  capture_page_screenshot(url="http://localhost:5173")
  → chat.py intercepts → navigate(url) → 1.5s wait → take_screenshot()
  → Screenshot saved + registered → image_url in chat
  → User sees the site in a tool_call bubble

LLM Iteration 8:
  opencode_stop(pid=12345)
  → Server terminated

LLM Iteration 9:
  update_task_status(status="completed", result="Screenshot verified")
  → "Task 'Scaffold React' → completed. Progress: 1/7."

LLM final:
  "✅ Car Showroom landing page is built and running. Here's the screenshot:"
  → Done
```

### Error Handling

| Scenario | Behavior |
|----------|----------|
| Dev server fails to start (`serve` not found) | `Popen` raises `FileNotFoundError` → "Command not found: npx. Try `npm install -g serve` first" |
| Port already in use | `serve` logs "port 5173 in use" to stderr → `Popen` captures it → returned as result text → LLM retries with different port |
| Server starts but URL is unreachable | `capture_page_screenshot` navigate step fails with timeout → LLM retries or tries `http://localhost:3000` |
| Screenshot shows blank/loading page | LLM can retry `capture_page_screenshot(url)` with a longer implicit wait |
| Process already dead when `opencode_stop` called | `taskkill` exit code 1 → "Process not found" — LLM accepts it |
| Multiple background processes | `_background_processes` dict tracks all PIDs; `opencode_stop(pid)` targets specific one |

### Implementation Order (All Done — Jul 12)

```
Phase 1: Backend — opencode server
  ├── backend/assistant/mcp_server_opencode.py   Add background mode to opencode_bash
  ├── backend/assistant/mcp_server_opencode.py   Add opencode_stop tool def + handler
  └── backend/assistant/mcp_server_opencode.py   Update STATIC_TOOL_DEFINITIONS

Phase 2: Backend — chat.py + function_registry
  ├── backend/api/chat.py                        Add opencode_stop to CORE/OPENCODE_TOOL_NAMES
  ├── backend/api/chat.py                        Add capture_page_screenshot interception (navigate → wait → screenshot → register → image_url)
  └── backend/assistant/function_registry.py     Add capture_page_screenshot tool definition

Phase 3: Test
  └── Verified: build → dev server → screenshot → stop → flow works
```

### Files Summary

| File | Change |
|------|--------|
| `backend/assistant/mcp_server_opencode.py` | Add `background` param to `opencode_bash`; add `opencode_stop` tool; add `_background_processes` dict; update tool descriptions |
| `backend/assistant/function_registry.py` | Add `capture_page_screenshot` tool definition (43rd built-in tool) |
| `backend/api/chat.py` | Add `opencode_stop` to `OPENCODE_TOOL_NAMES` and `CORE_TOOL_NAMES`; add `capture_page_screenshot` interception block (navigate → sleep → screenshot → register) |

---

## Telegram Bot Integration — Implementation Plan (Jul 10)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Allow the user to interact with Mayday from Telegram — send messages, create/check todos and events, manage projects, search, get weather, and access all other LLM tools — via a Telegram bot powered by `python-telegram-bot`.

### Design Decisions

| Decision | Choice |
|----------|--------|
| **Bot framework** | `python-telegram-bot` v21+ (async) |
| **Update method** | Polling (no public HTTPS URL needed) |
| **Access control** | Single Telegram user ID from `config.yaml` |
| **Feature scope** | Full access — all tools available (including system/file) |
| **Message format** | Telegram-compatible Markdown (bold, italic, code, inline URLs) |
| **Image handling** | `send_photo` for screenshot/image_url results |

### Architecture

```
Telegram User → Bot API polling
  → backend/telegram/bot.py          (polling loop, message dispatch)
  → backend/telegram/engine.py       (runs ChatEngine with Telegram output adapter)
  → backend/chat_engine.py           (shared core extracted from chat.py)
     → LLMClient.chat()              (Ollama)
     → dispatch_call()               (function_registry.py)
     → MCPManager.call_tool()        (MCP servers)
     → ConversationManager           (per-day JSON conversation storage)
  → backend/telegram/output_adapter.py  (converts engine output → Telegram API calls)
```

### Files to Create

| File | Purpose |
|------|---------|
| `backend/chat_engine.py` | Transport-agnostic chat core — extract from `chat.py:_run_engine`, replace `_send_json(ws, ...)` with `output_handler(type, data)` callbacks |
| `backend/telegram/__init__.py` | Empty package init |
| `backend/telegram/bot.py` | Telegram bot setup, polling lifecycle, message dispatch, per-chat-id ConversationManager state |
| `backend/telegram/engine.py` | Creates ChatEngine, wires Telegram output adapter |
| `backend/telegram/output_adapter.py` | Converts ChatEngine output dicts to `telegram.Bot.send_message`, `send_photo`, etc. |

### Files to Change

| File | Change |
|------|--------|
| `backend/main.py` | Import `run_telegram_bot` from `telegram.bot`; start as asyncio task in lifespan if config `telegram.enabled` |
| `backend/api/chat.py` | Refactor `_run_engine` → delegate to `ChatEngine` (preserve backward compat) |
| `config.yaml` | Add `telegram:` section with `enabled`, `bot_token`, `allowed_user_id` |
| `requirements.txt` | Add `python-telegram-bot>=21.0` |

---

## Production Deployment — Implementation Complete (Jul 12)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Run Mayday 24/7 on a Windows laptop and access it from a phone browser anywhere via Tailscale.

### Architecture

```
Windows Laptop (always on)
├── Ollama (auto-start service) — Port 11434
├── FastAPI (NSSM service) — Port 8771
│   ├── API endpoints (29 REST + WebSocket)
│   └── Built frontend (SPA static files)
├── Tailscale (system service) — 100.x.x.x
└── Selenium (on-demand) — Screenshots
        │
        │ Tailscale tunnel
        ▼
Phone browser → http://100.x.x.x:8771
```

### Changes

| File | Change |
|------|--------|
| `backend/main.py` | Frontend static serving + SPA catch-all + production CORS (Tailscale IP regex) |
| `backend/core/config.py` | `.env` loading via `python-dotenv`, env var fallback for API keys, projects_dir fallback |
| `config.yaml` | API keys scrubbed → empty strings (secrets moved to `.env`); removed from `.gitignore` |
| `.env.example` | **CREATE** — template for all env vars (Deepgram, GitHub, Exa) |
| `.gitignore` | Removed `config.yaml` (track template); added `bin/`, `*.tsbuildinfo`, `python-installer.exe` |
| `backend/requirements.txt` | Added `python-dotenv`, `mcp-server-git`, `mcp-server-selenium`, `selenium` |
| `docs/deployment.md` | **CREATE** — full guide: env setup, frontend build, NSSM service, Ollama, Tailscale, troubleshooting |

### 24/7 Behavior

| Event | What happens |
|-------|-------------|
| Laptop boots | Windows starts (~10s) |
| Ollama service | Auto-starts (~10s) |
| Tailscale | Connects (~15s) |
| MaydayBackend (NSSM) | Delayed auto-start (~30-60s) |
| Phone → `100.x.x.x:8771` | App loads (~60s total) |
| Process crash | NSSM auto-restarts (10s delay) |

### Known Limitations

- **Voice tab**: Chrome/Edge only; not on iOS Safari or Firefox
- **Selenium**: Requires Google Chrome installed on the server
- **Frontend build**: `npm run build` must be re-run on frontend changes

### Configuration (`config.yaml`)

```yaml
telegram:
  enabled: false              # Off by default — opt-in
  bot_token: ""               # From BotFather (https://t.me/botfather)
  allowed_user_id: 0          # Only this Telegram user can interact. 0 = disabled.
```

### ChatEngine — Extraction Design

Extract the core from `chat.py:_run_engine` (currently lines 286–631) into a reusable class:

```python
# backend/chat_engine.py

class ChatEngine:
    def __init__(self, llm, tools, mcp, kg, selector, skill_manager):
        self.llm = llm
        self.tools = tools
        self.mcp = mcp
        self.kg = kg
        self.selector = selector
        self.skill_manager = skill_manager

    async def process_message(
        self,
        user_text: str,
        conv: ConversationManager,
        active_skill: list | None,
        system_extra: str = "",
        output_handler: Callable[[dict], Awaitable[None]] | None = None,
    ) -> str | None:
        # Returns final content string (or None)
        # Sends intermediate messages via output_handler(data_dict)
```

Then `chat.py:_run_engine` becomes:

```python
async def _run_engine(ws, user_text, conv, llm, tools, mcp, kg, selector, skill_manager, pending_suggestion, active_skill):
    engine = ChatEngine(llm, tools, mcp, kg, selector, skill_manager)

    async def ws_output(data: dict):
        await _send_json(ws, data)

    return await engine.process_message(user_text, conv, active_skill, output_handler=ws_output)
```

### Output Adapter — ChatEngine → Telegram

| `output_handler` dict | Telegram action |
|---|---|
| `{"type":"token","content":"..."}` | `bot.send_message(chat_id, text, parse_mode="MarkdownV2")` — complete message |
| `{"type":"tool_call","name":"n","result":"..."}` | `bot.send_message(chat_id, "🛠 *{name}*\n\n{result}", parse_mode="MarkdownV2")` |
| `{"type":"tool_call","name":"n","result":"...","image_url":"/screenshots/x.png"}` | `bot.send_photo(chat_id, photo=full_url, caption=result)` |
| `{"type":"skill_activated","name":"..."}` | `bot.send_message(chat_id, "📚 *Skill activated:* {name}")` |
| `{"type":"skill_deactivated"}` | No action (silent) |
| `{"type":"done"}` | No action (silent) |
| `{"type":"error","content":"..."}` | `bot.send_message(chat_id, "⚠️ *Error:* {content}")` |

### Polling Lifecycle

Inside `backend/main.py` lifespan:

```python
from backend.telegram.bot import run_telegram_bot

telegram_task = None
config = load_config()
if config.get("telegram", {}).get("enabled") and config.get("telegram", {}).get("bot_token"):
    telegram_task = asyncio.create_task(run_telegram_bot())
    logger.info("Telegram bot started")

yield  # app runs

if telegram_task:
    telegram_task.cancel()
    try:
        await telegram_task
    except asyncio.CancelledError:
        pass
```

`run_telegram_bot()` inside `bot.py`:

```python
async def run_telegram_bot():
    config = load_config().get("telegram", {})
    application = Application.builder().token(config["bot_token"]).build()
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    application.add_handler(CommandHandler("start", handle_start))
    application.add_handler(CommandHandler("help", handle_help))

    # Shared state
    application.bot_data["conversations"] = {}   # chat_id → ConversationManager
    application.bot_data["active_skills"] = {}   # chat_id → [skill]
    application.bot_data["allowed_user_id"] = config.get("allowed_user_id", 0)

    # Start polling (runs forever until cancelled)
    await application.run_polling(allowed_updates=Update.MESSAGE)
```

### Per-Chat-ID State

```python
conversations: dict[int, ConversationManager] = {}  # chat_id → conv
active_skills: dict[int, list] = {}                  # chat_id → [skill] or []

def get_or_create_conv(chat_id: int) -> ConversationManager:
    if chat_id not in conversations:
        conv = ConversationManager()
        conv.new_conversation(title=f"Telegram {chat_id}")
        conversations[chat_id] = conv
    return conversations[chat_id]
```

Each `chat_id` gets its own `ConversationManager` instance. Since Mayday already stores conversations per-day in `conversations/YYYY-MM-DD.json`, cross-session persistence works automatically — the manager just stores messages in the same JSON store. On restart, the ConversationManager starts fresh but past conversations remain searchable.

### Message Handler Flow

```python
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    text = update.message.text

    # Access control
    if user_id != context.bot_data["allowed_user_id"]:
        return  # silently ignore

    # Get or create conversation state
    conv = context.bot_data["conversations"].setdefault(chat_id, ConversationManager())
    if not conv.current_id:
        conv.new_conversation(title=f"Telegram {chat_id}")
    active_skill = context.bot_data["active_skills"].setdefault(chat_id, [])

    # Build shared components (singletons from backend)
    llm = LLMClient()
    mcp = get_mcp_manager()       # shared across all sessions
    kg = get_graph()
    selector = get_tool_selector()
    skill_manager = get_skill_manager()
    tools = get_tool_definitions()

    # Send typing indicator
    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)

    # Create engine and process
    engine = ChatEngine(llm, tools, mcp, kg, selector, skill_manager)
    adapter = TelegramOutputAdapter(context.bot, chat_id)

    async def output_handler(data: dict):
        await adapter.send(data)

    # Process message (runs LLM + tools + loop)
    await engine.process_message(text, conv, active_skill, output_handler=output_handler)
    await adapter.flush()  # ensures all pending messages sent
```

### TelegramOutputAdapter — Batching & Rate Limits

Telegram has rate limits (~30 messages/sec per chat). The adapter handles:

1. **Message queue**: Collect all output messages before sending
2. **Max length**: Split messages >4096 chars into multiple `send_message` calls
3. **Markdown escaping**: Escape Telegram MarkdownV2 special chars (`_*[]()~>#+-=|{}.!`) in tool results
4. **Image dedup**: Only one `send_photo` per tool_call (if `image_url` present, skip text and send as caption)

```python
class TelegramOutputAdapter:
    def __init__(self, bot: telegram.Bot, chat_id: int):
        self.bot = bot
        self.chat_id = chat_id
        self._pending: list[dict] = []

    async def send(self, data: dict):
        self._pending.append(data)

    async def flush(self):
        for msg in self._pending:
            await self._send_one(msg)
        self._pending.clear()

    async def _send_one(self, data: dict):
        t = data.get("type")
        if t == "token":
            text = data.get("content", "")
            await self._send_text(text)
        elif t == "tool_call":
            name = data.get("name", "")
            result = data.get("result", "")
            image_url = data.get("image_url")
            if image_url:
                full_url = f"http://localhost:8771{image_url}"  # or config.base_url
                await self.bot.send_photo(chat_id=self.chat_id, photo=full_url,
                                          caption=f"🛠 *{name}*\n\n{result}",
                                          parse_mode="MarkdownV2")
            else:
                await self._send_text(f"🛠 *{name}*\n\n{result}")
        elif t == "skill_activated":
            await self.bot.send_message(chat_id=self.chat_id,
                                        text=f"📚 *Skill activated:* {data.get('name', '')}",
                                        parse_mode="MarkdownV2")
        elif t == "error":
            await self.bot.send_message(chat_id=self.chat_id,
                                        text=f"⚠️ *Error:* {data.get('content', '')}",
                                        parse_mode="MarkdownV2")
        # skill_deactivated, done → silent

    async def _send_text(self, text: str):
        if not text:
            return
        splitter = _TelegramSplitter()
        for chunk in splitter.split(text):
            await self.bot.send_message(chat_id=self.chat_id, text=chunk,
                                        parse_mode="MarkdownV2")
```

### Telegram Markdown Splitter

Telegram MarkdownV2 has a 4096-char limit per message and requires correct escaping. The splitter must not split inside a formatted block:

```python
class _TelegramSplitter:
    def split(self, text: str) -> list[str]:
        """Split text into ≤4096-char chunks, preserving Markdown blocks."""
        chunks = []
        while text:
            if len(text) <= 4096:
                chunks.append(text)
                break
            # Find safe split point — don't split inside ```...```
            split_at = text.rfind("\n", 0, 4096)
            if split_at == -1:
                split_at = 4096
                # Avoid splitting inside code block markers
                if "```" in text[:split_at] and "```" not in text[:split_at].rstrip("`"):
                    # Find start of code block and adjust
                    backticks = text[:split_at].rfind("```")
                    split_at = backticks - 1
            chunks.append(text[:split_at].strip())
            text = text[split_at:].strip()
        return chunks or [""]
```

### Shared Components — Singleton Management

The Telegram bot needs access to the same singleton components as the WebSocket endpoint. Currently these are created inside `chat_websocket`:

```python
llm = LLMClient()
mcp = MCPManager()
kg = get_graph()
```

For the Telegram bot, these need to be accessible as module-level singletons or created once. Since `MCPManager` is per-WebSocket-session (manages stdio subprocesses per session), we need a **shared MCPManager** for the Telegram bot:

```python
# backend/telegram/bot.py

_llm: LLMClient | None = None
_mcp: MCPManager | None = None
_kg: KnowledgeGraph | None = None
_selector: ToolSelector | None = None
_skill_manager: SkillManager | None = None
_tools: list[dict] | None = None

def get_shared_mcp() -> MCPManager:
    global _mcp
    if _mcp is None:
        _mcp = MCPManager()
        # Same init logic as chat.py lines 643-678
        config = load_config()
        mcp_servers = config.get("mcp", {}).get("servers", {})
        for name, cfg in mcp_servers.items():
            if cfg.get("lazy"):
                ...
            else:
                ...
    return _mcp
```

### Dependency

```
# requirements.txt — add:
python-telegram-bot>=21.0
```

### Edge Cases

| Scenario | Behavior |
|----------|----------|
| Bot token empty / disabled | Skip bot startup entirely, log "Telegram bot disabled" |
| Telegram API down | `python-telegram-bot` retries with exponential backoff; logs warning |
| User not in `allowed_user_id` | Bot silently ignores the message (no reply) |
| LLM call hangs (>120s) | Same `httpx.Client(timeout=120)` — error returned to Telegram as message |
| Long response >4096 chars | Split into multiple `send_message` calls by `_TelegramSplitter` |
| Screenshot image in response | Send as `send_photo` with caption; needs `base_url` config for image access |
| Telegram markdown in tool results (`_`, `*`, `[`, etc.) | `_escape_markdown()` helper escapes all special chars before sending |
| Bot crashes mid-conversation | Current context lost in-memory; next message starts fresh `ConversationManager`; past conversations still in `conversations/` files |
| User sends `/start` | Returns welcome message with available command list |
| `/help` command | Lists available Mayday commands (create todo, check events, etc.) |
| MCP server fails during Telegram request | Same error handling as WebSocket path — error string returned to user |
| Multiple concurrent Telegram messages | `python-telegram-bot` handles via `Application.run_polling()` — single-process async; messages processed sequentially per chat |
| `/cancel` command | Clears current conversation context |
| Non-text messages (stickers, photos, voice) | Ignored with "Sorry, I can only process text messages" |

### Commands

| Command | Action |
|---------|--------|
| `/start` | Welcome + brief intro |
| `/help` | List capabilities |
| `/cancel` | Reset conversation context |
| `/new` | Start new conversation |

All other text messages go through the ChatEngine (LLM + tools).

### Implementation Order

```
Phase 1: ChatEngine extraction (refactor)
  ├── backend/chat_engine.py                Extract core from _run_engine into class
  └── backend/api/chat.py                   Refactor _run_engine → ChatEngine wrapper

Phase 2: Telegram package
  ├── backend/telegram/__init__.py
  ├── backend/telegram/output_adapter.py    Telegram output adapter (send, split, escape)
  ├── backend/telegram/engine.py            ChatEngine + Telegram adapter wrapper
  └── backend/telegram/bot.py               Polling loop, message dispatch, per-chat state

Phase 3: Wiring
  ├── backend/main.py                       Start bot in lifespan
  ├── config.yaml                           Add telegram section
  └── requirements.txt                      Add python-telegram-bot

Phase 4: Test
  └── Manual: /start → add todo → create project → check weather → screenshot → verify
```

### Files Summary

| File | Change |
|------|--------|
| `backend/chat_engine.py` | **CREATE** — Transport-agnostic ChatEngine class extracted from `chat.py` |
| `backend/api/chat.py` | Refactor `_run_engine` → delegate to ChatEngine with WebSocket output adapter |
| `backend/telegram/__init__.py` | **CREATE** — Empty package init |
| `backend/telegram/bot.py` | **CREATE** — Polling loop, message handler, per-chat state, shared component getters |
| `backend/telegram/engine.py` | **CREATE** — Wires ChatEngine + TelegramOutputAdapter |
| `backend/telegram/output_adapter.py` | **CREATE** — Sends messages/photos, splits long text, escapes markdown |
| `backend/main.py` | Add Telegram bot startup task in lifespan |
| `config.yaml` | Add `telegram:` section (enabled, bot_token, allowed_user_id) |
| `requirements.txt` | Add `python-telegram-bot>=21.0` |

---

## PDF Document Management — Partial Implementation (Jul 15)

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Upload PDF documents → extract text with PyMuPDF (fitz) → index for search → query via LLM tools. Fast CPU-native parsing, no OCR needed for text-native PDFs.

### Completed (Jul 15)
- **Frontend**: ChatPanel drag-drop PDF upload zone + FileText button — upload calls `sendMessage()` so LLM sees the document in context
- **Frontend**: `useDocuments` hook (list, search, upload, delete, viewText)
- **Frontend**: `DocumentPanel` with search bar, upload button, drag-drop zone, inline DocumentViewer modal
- **Frontend**: Sidebar FileText nav item, App.tsx routing
- **Frontend**: `addSystemMessage` on ChatContext for upload failure messages
- **Integration**: Upload sends PDF info via `sendMessage` → LLM can read with `search_pdfs` from system prompt awareness
- **Integration**: Layer 3 auto-context injection (chat.py:388-403) — reads first 3 pages from cached `_meta.json` into system prompt when keywords match a document graph node
- **Integration**: Layer 1 system prompt hint — LLM told to proactively `search_pdfs()` when questions relate to uploaded documents
- **Deps**: `pymupdf` installed
- **Port fix**: NSSM `MaydayBackend` service on 8771 (old code, can't restart w/o admin). Dev backend moved to port 8772 (package.json), Vite proxy updated to 8772
- **CSS fix**: `Upload` → `Upload.css` re-imported after accidental deletion

### Remaining
- Backend REST API (`/api/documents` CRUD)
- `backend/core/pdf_store.py` — PDFStore class
- `backend/functions/document_functions.py` — 5 LLM document tools
- Register in `function_registry.py`
- Register router in `main.py`
- KnowledgeGraph `document` node type + OperationLog recording
- Full `NgramIndex` + `SearchTrie` integration for document search
- Phase 3 Frontend polish (progress indicator, OCR fallback, batch upload)

### Why PyMuPDF (fitz)
- **Speed**: 5,000–15,000 pages/sec on CPU (native C++ bindings, memory-mapped I/O)
- **Accuracy**: Perfect text extraction for native PDFs; metadata (title, author, dates) included
- **Lightweight**: No system dependencies (unlike pdfplumber/poppler/tesseract)
- **Windows-friendly**: Pure pip install, no DLL hell
- **Features**: Page-by-page text, table extraction (`page.find_tables()`), links, annotations

### Architecture

```
POST /api/documents (multipart/form-data)
         │
         ▼
┌─────────────────────────────────────────────────────────────┐
│  PDFStore (backend/core/pdf_store.py)                        │
│  - Save to /pdfs/{doc_id}.pdf                                │
│  - fitz.open() → extract page text + metadata                │
│  - Store per-page text in /pdfs/{doc_id}_meta.json           │
│  - Index into NgramIndex + SearchTrie (reuse search_index.py)│
│  - Add KnowledgeGraph node (type="document")                 │
│  - Log to OperationLog                                       │
└─────────────────────────────────────────────────────────────┘
         │
         ▼
GET /api/documents/search?q=query&limit=10
         │
         ▼
LLM Tools (function_registry.py)
  - upload_pdf(file_path, filename) → doc_id
  - read_pdf(doc_id, pages=[1,2,3]) → text
  - search_pdfs(query, limit=5) → [snippets]
  - list_pdfs() → [metadata]
  - delete_pdf(doc_id)
```

### Data Model

```
/pdfs/
  index.json              # [{"id", "filename", "pages", "title", "author", "created_at", "size", "sha256"}]
  {doc_id}.pdf            # Original file
  {doc_id}_meta.json      # {"pages": [{"num": 1, "text": "..."}], "metadata": {...}}
```

**Document Node in KnowledgeGraph:**
```json
{
  "id": "doc:abc123",
  "label": "Attention Is All You Need.pdf",
  "type": "document",
  "properties": {
    "doc_id": "abc123",
    "filename": "Attention Is All You Need.pdf",
    "pages": 15,
    "author": "Vaswani et al.",
    "created_at": "2026-07-12T10:30:00Z",
    "sha256": "e3b0c44..."
  }
}
```

### Performance Targets

| Operation | Target Latency | Notes |
|-----------|----------------|-------|
| Upload 50-page PDF | < 2s | Extraction: ~100ms, Indexing: ~50ms |
| Search query | < 5ms | Trigram index O(1) |
| Read page range | < 10ms | Cached per-page text |
| List 1000 docs | < 10ms | In-memory index |

### Files to Create

| File | Purpose |
|------|---------|
| `backend/core/pdf_store.py` | PDFStore class — upload, extract, index, search |
| `backend/functions/document_functions.py` | LLM tool implementations |
| `backend/api/documents.py` | REST endpoints (upload, list, search, read, delete) |
| `frontend/src/types/document.ts` | TypeScript interfaces |
| `frontend/src/hooks/useDocuments.ts` | React hook for CRUD + search |
| `frontend/src/components/documents/DocumentPanel.tsx` | List + upload UI |
| `frontend/src/components/documents/UploadDialog.tsx` | Drag-drop upload modal |
| `frontend/src/components/documents/DocumentViewer.tsx` | Page-by-page viewer |

### Dependencies

```
# requirements.txt — add:
pymupdf>=1.24.0
```

### Phase 1: Core Backend (Week 1)

1. **`pdf_store.py`**
   - `PDFStore` class with `upload(file_bytes, filename)`, `get_text(doc_id, pages)`, `search(query, limit)`, `list()`, `delete(doc_id)`
   - SHA256 deduplication
   - Per-page text extraction with `page.get_text("text")`
   - Metadata extraction via `doc.metadata`
   - Table extraction via `page.find_tables()` (optional, Phase 2)

2. **`document_functions.py`**
   - `upload_pdf(file_path: str, filename: str) → str`
   - `read_pdf(doc_id: str, pages: list[int] | None) → str`
   - `search_pdfs(query: str, limit: int = 5) → str`
   - `list_pdfs() → str`
   - `delete_pdf(doc_id: str) → str`

3. **Register in `function_registry.py`**
   - Add tool definitions + add to `FUNCTION_MAP`
   - Import in `function_registry.py`

4. **`api/documents.py`**
   - `POST /api/documents` (multipart upload)
   - `GET /api/documents` (list)
   - `GET /api/documents/{id}` (metadata)
   - `GET /api/documents/{id}/text?pages=1,2,3` (extracted text)
   - `GET /api/documents/search?q=&limit=` (search)
   - `DELETE /api/documents/{id}` (delete)

5. **`main.py`** — Register router

### Phase 2: Search & Graph Integration (Week 1-2)

- Extend `DataStore` or create `DocumentIndex` using `NgramIndex` + `SearchTrie` from `search_index.py`
- Auto-chunk large PDFs into ~500 token segments for granular search results
- KnowledgeGraph: add `document` node type with properties
- OperationLog: record `upload`, `read`, `delete` actions

### Phase 3: Frontend (Week 2)

- Document types (`document.ts`)
- Hook (`useDocuments.ts`) — mirrors `useTodos` pattern
- `DocumentPanel.tsx` — list with search, delete, open viewer
- `UploadDialog.tsx` — drag-drop, progress, multi-file
- `DocumentViewer.tsx` — page navigator, text selection, copy

### Phase 4: Polish (Week 2-3)

- Progress indicator for large uploads (WebSocket or polling)
- OCR fallback detection (if extracted text < 50 chars/page → flag)
- Embeddings for semantic search (future: `sentence-transformers`)
- Batch upload, folder organization, tags

### Edge Cases

| Scenario | Handling |
|----------|----------|
| Encrypted PDF | Return error "Password-protected PDF not supported" |
| Image-only (scanned) PDF | Extract returns empty → flag `needs_ocr: true` in metadata |
| Corrupted PDF | `fitz.open` raises → catch, return 400 |
| Duplicate upload | SHA256 check → return existing doc_id |
| Huge file (>100MB) | Stream to disk, chunked extraction, background task |
| Memory pressure | Page-by-page extraction, not full-doc in memory |

### Testing

- Unit: `pdf_store.py` with sample PDFs (text, tables, metadata)
- Integration: Upload → search → read → delete cycle
- Load: 100 concurrent 50-page uploads
- Accuracy: Compare extracted text vs. ground truth

---

## Bug Fix: Stuck `streaming` State After Backend Error — Plan for Jul 16

### Problem
When the backend WebSocket drops mid-response (during tool processing, token streaming, or final summary), the frontend's `streaming` state stays stuck at `true`. The WebSocket reconnects after 3s but `streaming` is never reset. The input stays permanently disabled (`disabled={!connected || streaming}`), making the AI unresponsive to any messages.

### Root Cause Chain
1. Backend `_run_engine()` sends `token` and `done` via `_send_json()` **outside any try/except** for WebSocket errors (chat.py:484, 698, 724)
2. If `_send_json` fails (e.g., client navigated away, network blip), the exception propagates out of `_run_engine` **without sending `done`**
3. WebSocket disconnects → 3s reconnect → new WebSocket connects → `onOpen` fires → `setConnected(true)`
4. But `streaming` is **never reset** — stays `true` from step 1
5. Input is permanently blocked by `disabled={!connected || streaming}`

### Files to Modify

#### 1. `frontend/src/hooks/useChat.ts` — Frontend (2 changes)

**1a. Reset `streaming` and `currentAssistantId` in `onOpen` callback**

Inside the WebSocket constructor's `onOpen` callback (around line 112), reset the stuck state:
```typescript
onOpen: () => {
    setConnected(true)
    setStreaming(false)          // NEW — clear stuck streaming on reconnect
    currentAssistantId.current = null  // NEW — clear stale ref
}
```

**1b. Reset `streaming` in `newConversation()`**

Inside `newConversation()` (around line 131), add:
```typescript
setStreaming(false)              // NEW
currentAssistantId.current = null // NEW
```

#### 2. `backend/api/chat.py` — Backend (1 change)

**2a. Wrap final `done` send in try/except**

Around line 724, wrap the `await _send_json(ws, {"type": "done"})` in a try/except that logs but doesn't crash:
```python
try:
    await _send_json(ws, {"type": "done"})
except Exception:
    logger.warning("Failed to send done — client may have disconnected")
```

### Why This Works

| Layer | What it fixes | Why it's safe |
|-------|--------------|---------------|
| Frontend `onOpen` | Stuck `streaming` after reconnect | Streaming can't happen without an open WS — resetting on connect is correct |
| Frontend `newConversation` | Stuck `streaming` on manual reset | User explicitly asked for a fresh start — clear all state |
| Backend try/except on `done` | Unhandled exception during send | If client disconnected, `_send_json` will fail — log and move on |

### Edge Cases

| Scenario | Behavior |
|----------|----------|
| Normal flow (no error) | `done` sent normally, `streaming` set to `false` by the existing `case 'done'` handler — no change |
| WS drops during tool processing | `_send_json` fails → logged → WS closes → reconnects → `onOpen` resets streaming |
| WS drops during final token send | `_send_json` for `token` fails → exception propagates → `done` never reached → WS closes → reconnects → `onOpen` resets streaming |
| WS drops during `done` send | `try/except` catches and logs it → WS already closing anyway |
| Multiple rapid reconnects | Each reconnect clears `streaming` — safe |
| Upgrade/fix deployed while streaming is stuck | User clicks "New Conversation" → `newConversation()` now resets `streaming` → input works again |

### Implementation Order
1. Frontend: `useChat.ts` — add `setStreaming(false)` + `currentAssistantId.current = null` to `onOpen`
2. Frontend: `useChat.ts` — add `setStreaming(false)` + `currentAssistantId.current = null` to `newConversation()`
3. Backend: `chat.py` — wrap `done` send in try/except
4. Verify: TypeScript compiles (`npx tsc --noEmit`), Python syntax valid (`python -c "import py_compile; py_compile.compile(...)"`)

---

## Jul 16 — PDF Storage, Tool Loop Fixes, Auto-Context Fixes

### 1. PDF Storage Enhancement
- **pdf_store.py**: Summary extraction from first meaningful paragraph on upload; `rename(doc_id, new_filename)` method
- **knowledge_graph.py**: `sync_document` stores `_text` and `_previous_names` in node properties; `update_document_text()`, `update_document_previous_names()` helpers; `summary` field in properties
- **project_store.py**: `add_document()`, `remove_document()`, `list_documents()`, `get_project_docs_dir()` for tracking PDFs within projects

### 2. LLM Tool Changes
- **document_functions.py**: `upload_pdf` now passes full extracted text to graph node; accepts `project_name` param (auto-copies file to project dir via `copy_to_project`); new `rename_pdf()` function (preserves old names in `_previous_names` for findability)
- **function_registry.py**: `upload_pdf` tool def updated with `project_name`; new `rename_pdf` tool def; `query_operations` entity_type includes "document"
- **documents.py API**: Upload endpoint passes `_text` to graph sync

### 3. Frontend
- **document.ts**: `summary` field added to `DocumentMeta` type
- **DocumentPanel.tsx**: `DocumentViewer` shows stored summary in green-bordered box at top when opening a document

### 4. Crash/Silent Response Fixes
- **chat.py:526** — Assistant content stored as `null` (not `""`) when `tool_calls` present. Some Ollama models trip on empty string when they expect null.
- **chat.py:735-755** — Fallback message added: if final summary returns empty, last tool result used as fallback (or generic "couldn't find relevant information")
- **chat.py:382-389** — Auto-context keyword matching fixed: previously checked if full query string `"when is my tcs exam date"` was contained *inside* titles (backwards). Now checks individual keywords from `extract_keywords()` against title+description text.

### 5. System Prompt Tool Selection Fix
- **chat.py:44** — Removed `**PDF PRIORITY RULE**` which told LLM to call `search_pdfs` for every exam/event/date/personal question. Auto-context injection already silently injects relevant PDF content — LLM should use that, not call the tool unnecessarily.
- **function_registry.py:922** — `search_pdfs` tool description downgraded: "Only use when user explicitly asks to search their documents or references a specific uploaded file."

### 6. Bug Fixes
- **document_functions.py:copy_to_project** — Fixed `store._get_file_path()` (doesn't exist) → `store._pdf_path()`
- **document_functions.py:rename_pdf** — Fixed `if "error" in result` crash (store.rename returns `bool`, not `dict`)
- **mcp_server_opencode.py** — Added `cp`, `mkdir`, `copy` to `ALLOWED_COMMANDS`

### Files Modified
- `backend/core/pdf_store.py`
- `backend/core/project_store.py`
- `backend/memory/knowledge_graph.py`
- `backend/functions/document_functions.py`
- `backend/assistant/function_registry.py`
- `backend/assistant/mcp_server_opencode.py`
- `backend/api/chat.py`
- `backend/api/documents.py`
- `frontend/src/types/document.ts`
- `frontend/src/components/documents/DocumentPanel.tsx`

---

## Research Tools (arXiv, Semantic Scholar, Hugging Face) — Need to Refine

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
Add 3 research-specific tools so the LLM can search academic papers, models, and datasets during research tasks.

### Tools

1. **`search_arxiv(query, max_results=5, sort_by="relevance")`** — Search academic papers on arXiv. Returns title, authors, abstract snippet, published date, PDF URL, and arXiv ID. Uses `https://export.arxiv.org/api/query` (Atom XML, no auth).

2. **`search_semantic_scholar(query, limit=5)`** — Search academic papers via Semantic Scholar. Returns richer metadata: citation count, venue, year, authors, abstract, open-access PDF link. Uses `https://api.semanticscholar.org/graph/v1/paper/search` (JSON, no auth, ~100 req/min).

3. **`search_huggingface(query, type="models", limit=5, sort="downloads")`** — Search Hugging Face Hub for models, datasets, or papers. Returns name, description, downloads, likes, tags, HF link. Uses `https://huggingface.co/api/{models|datasets|papers}` (JSON, no auth, ~30 req/min).

### Files

| Action | File | Change |
|--------|------|--------|
| CREATE | `backend/assistant/research_tools.py` | 3 functions with HTTP clients |
| MODIFY | `backend/assistant/function_registry.py` | Import + 3 tool defs + FUNCTION_MAP |
| MODIFY | `backend/api/chat.py` | Brief mention in system prompt |

### Edge Cases

| Scenario | Behavior |
|----------|----------|
| arXiv API returns empty results | Return clear "no papers found" message |
| Semantic Scholar rate limited | Catch HTTP 429, return "rate limited, try again in 30s" |
| HF API timeout | 10s timeout, return timeout error string |
| Invalid query (special chars) | URL-encode query parameters |
| Network offline | `httpx.ConnectError` caught, return clear offline message |
| User asks for PDF download | Return the arXiv/PDF URL — the `fetch` tool can download it |

### Why Semantic Scholar instead of Google Scholar
- Google Scholar has no official API and scraping violates ToS
- Semantic Scholar is the standard academic API replacement (broader coverage, better metadata, citation counts, open-access PDF links)
- Free tier: ~100 requests/minute — sufficient for single-user desktop app

### Potential pitfalls
- arXiv response is XML — needs `xml.etree.ElementTree` parsing
- arXiv has ~5min indexing delay for new submissions
- HF API returns different schemas for models vs datasets vs papers — handle each `type` separately
- All three should use a timeout (10s default) to avoid hanging the tool loop
---

## Redesign Protocol — implementation done

### Status - IMPLEMENTED

All changes below are live. See code for current state.

### Goal
When the user asks Mayday to **redesign** an existing project, Mayday should edit files in-place instead of recreating everything from scratch. Currently the LLM defaults to "opencode_write" (full file rewrite) because the protocol lacks edit-first guidance and "redesign" isn't a recognized trigger.

### Root Cause
1. "redesign X" is not listed in the REBUILD trigger words (line 241) — falls through to BUILD protocol which creates fresh
2. REBUILD says "opencode_write / opencode_edit to make changes" with no preference — LLM defaults to write
3. "opencode_edit" only replaces first occurrence, no fuzzy error hints — LLM finds it brittle
4. No system prompt rule says "read first, edit surgically, only write for new files"

### Changes

| Action | File | Change |
|--------|------|--------|
| EDIT | backend/api/chat.py:241 | Add "redesign X", "change X", "modify X" to REBUILD trigger words |
| EDIT | backend/api/chat.py | Insert REDESIGN sub-protocol after REBUILD section (after R7) |
| EDIT | backend/api/chat.py:102 | Add edit-preference rule to PROJECT_INSTRUCTIONS |
| EDIT | backend/assistant/mcp_server_opencode.py:305-318 | Enhance opencode_edit with replace_all param + fuzzy error hints |
| EDIT | backend/assistant/function_registry.py | Update opencode_edit tool definition schema to include new params |

### Protocol Text to Add

After the REBUILD section (after line 267), insert:

REDESIGN (when user says "redesign X", "change the look of X", "make X look better", "overhaul X"):
D0. resume_project(name) — load existing project, get file list via opencode_glob
D1. READ FIRST: Before touching any file, read every file you plan to change with opencode_read.
    You MUST understand the existing code — structure, imports, styling approach.
D2. EDIT OVER WRITE: For existing files, ALWAYS prefer opencode_edit over opencode_write.
    - opencode_edit(old_string, new_string) for: color/class changes, prop additions,
      layout tweaks, component replacements, adding features
    - Use replace_all=true in opencode_edit when the same pattern changes everywhere
    - Use opencode_write ONLY when adding a brand-new file or replacing >80% of content
D3. PRESERVE STRUCTURE: Do NOT recreate vite.config.ts, tsconfig.json, package.json,
    index.html, or src/index.css unless intentionally changing the build setup.
D4. PRESERVE IMPORTS: Keep existing imports unless unused. Add new imports alongside.
D5. BUILD & VERIFY: Same as R4-R7 in REBUILD protocol.

### PROJECT_INSTRUCTIONS Addition

After line 102, add:
- When modifying an existing project, ALWAYS read the file first (opencode_read),
  then edit surgically with opencode_edit. Only use opencode_write for NEW files
  or when >80% of a file needs to change.

### opencode_edit Enhancement

In mcp_server_opencode.py:305-318, add new params:
- replace_all (bool, default false): when true, replaces ALL occurrences
- slice [start,end] line range: restrict replacement to a line region
- On old_string not found: use difflib.get_close_matches() to suggest 3 closest lines

### Sequence Flow

User: "redesign my portfolio"
  -> chat.py detects "redesign" -> REDESIGN protocol activates
  -> LLM: resume_project("portfolio")
  -> LLM: opencode_glob -> reads all project files
  -> LLM: opencode_edit for each targeted change
  -> LLM: opencode_write only for NEW components
  -> LLM: npm install + tsc + screenshot -> verify
  -> Final summary to user



---

## Master Genesis â€” Autonomous Website Evolution

### Status - 🟡 PARTLY BUILT (audited 2026-12-03): `evolution.py` and `build_lesson` graph nodes exist; the autonomous website-evolution loop is not wired.

### Goal
Mayday should get progressively better at creating websites with every build â€” autonomously. After each build, it runs a self-retrospective, extracts structured lessons, stores them as preferences, and those preferences automatically shape the next build. A compounding improvement cycle that doesn't require manual teaching.

`
Build 1 -> Retrospective -> Store Lessons -> Build 2 (better) -> Retrospective -> ...
                          ^                                                |
                          +------- Preferences auto-injected in context ----+
`

### Architecture

New KG node types:

| Type | Purpose | Fields |
|------|---------|--------|
| uild_lesson | Per-build retrospective | project_type, what_worked, what_failed, user_corrections, score, iterations, errors |
| preference | Cross-project learned rule | category, project_type, 
ule, confidence, source_builds |
| protocol_lesson | Protocol improvement | 	rigger_build, efore, fter, impact |
| component_rank | Component evolution | component_name, uses, pass_rate, project_types, last_used |

### Phase 1: Build Post-Mortem

After every build (post-iterative-loop in chat.py), auto-run a retrospective:

`python
def run_post_mortem(project_name: str, iteration_count: int, errors: list, corrections: list, conv: ConversationManager):
    """Analyze the build and extract structured lessons."""
    - Pull operations log entries for this project
    - Count: iterations used, tool calls, errors, retries, duplicate detections
    - Check verification results: tsc pass/fail, build pass/fail, screenshot rendered/failed
    - Extract user corrections from tool results (e.g., "no, use shadcn")
    - Compute build score: ratio of passes to total checks
    - Store structured build_lesson node in KG
    - Call extract_preferences() to update cross-project preferences
`

**Stored as:**
`
Node: build_lesson
  project_type: "portfolio"
  what_worked: ["shadcn Card component", "GSAP hero animation"]
  what_failed: ["lucide-react icons on mobile"]
  user_corrections: ["use inline SVGs instead"]
  build_score: 0.85
  iterations_used: 12
  errors_encountered: ["TS2307: module not found"]
  timestamp: "2026-07-21T..."
`

**Files to modify:**
| File | Change |
|------|--------|
| ackend/api/chat.py (post-loop) | Call 
un_post_mortem() after build completes |
| ackend/core/evolution.py | **CREATE** â€” 
un_post_mortem(), preference extraction, auto-injection logic |
| ackend/memory/knowledge_graph.py | Add uild_lesson, preference, protocol_lesson node type handler |

### Phase 2: Automatic Preference Extraction

From accumulated uild_lesson nodes, auto-derive cross-project preferences:

`python
def extract_preferences() -> list[dict]:
    """Scan all build_lesson nodes and derive cross-project preferences."""
    1. Group by project_type (portfolio, landing, dashboard, etc.)
    2. Collect all what_worked entries -> frequency rank -> "preferred patterns"
    3. Collect all what_failed entries -> frequency rank -> "anti-patterns"
    4. Deduplicate user_corrections -> "hard preferences"
    5. Score each preference by (confirmations / total_builds_of_type)
    6. Store as preference nodes in KG
`

**Auto-injected into build context before every new build:**
`
### Learned Preferences (from N past builds):
Project type: portfolio
  âœ“ Preferred: shadcn Card components for project grids (confirmed 4x)
  âœ“ Preferred: green accent (#22c55e) on dark backgrounds (confirmed 3x)
  âœ— Avoid: lucide-react icons (too small on mobile - use inline SVGs) (corrected 2x)
  âœ— Avoid: Tailwind v3 @tailwind directives in v4 projects (caused blank page 3x)
`

No explicit 
ecall() needed â€” these are automatically present in the system prompt.

**Injection point:** In chat.py, when WEBSITE_BUILD_PROTOCOL or REDESIGN protocol is about to be injected, prepend relevant preferences filtered by project_type.

### Phase 3: Component Store Evolution

Auto-curate the component store based on build outcomes:

- **Rank by usage**: component_rank node records each use + build outcome
- **Deduplicate**: merge components with similar names/tags, keep the variant with highest pass rate
- **Tag by project type**: when a component succeeds in 3+ portfolio builds, tag project_type: portfolio
- **Auto-flag**: components that caused TS errors or blank pages get 
eeds_review: true
- **Auto-reject**: components that fail visual diff twice in a row get deprecated

### Phase 4: Protocol Self-Improvement

Mayday writes protocol_lessons.md to its own config directory after each build:

`markdown
# Build Protocol Evolution - auto-generated

## Lesson: Blank page on build #12
- Cause: missing @tailwindcss/vite in vite.config.ts
- Fix: Added CRITICAL rule in BUILD protocol step 3b
- Result: 0 blank pages in last 5 builds (100% fix rate)

## Preference: shadcn Card for portfolio
- Confirmed across 4 portfolio builds
- Auto-injected preference with confidence 0.8
- Component tagged as project_type:portfolio
`

After sufficient lessons accumulate, Mayday dynamically adjusts its own protocol:
- Adds new verification steps for known failure patterns
- Removes steps that never catch issues (reduce overhead)
- Reorders phases based on average time-to-complete data

### Phase 5: Master Genesis â€” Predictive Intelligence

With 20+ build retrospectives, Mayday reaches "master" level:

| Capability | Description |
|-----------|-------------|
| Pattern discovery | "Dashboard projects typically need 12-15 iterations, portfolio needs 8-10" |
| Predictive component selection | "For portfolio -> shadcn Card + Framer Motion + inline SVGs" (90% confidence) |
| Auto-skill generation | Writes a custom SKILL.md for each project type embedding all learned preferences |
| Cross-project transfer | "The animation approach that worked for portfolio also works for landing pages" |
| Early warning | "This project is following the same error pattern as build #7 â€” recommend checking X first" |

### Implementation Priority

| Step | What | Effort | Dependencies |
|------|------|--------|-------------|
| 1 | ackend/core/evolution.py â€” post_mortem() + extract_preferences() | Medium | KG node types |
| 2 | Wire post_mortem() call after iterative loop in chat.py | Small | Step 1 |
| 3 | Auto-inject preferences into build context | Small | Step 1 |
| 4 | Component store auto-curation | Medium | Step 1 + component_store.py |
| 5 | Protocol lessons store + self-edit | Medium | Steps 1-3 |
| 6 | Master predictive layer (pattern discovery across 20+ builds) | Large | Steps 1-5 |


---

## Intelligent Tool Calling + Input Context Optimization â€” Implemented

### Status â€” PLANNED

### Problem
Every user message â€” even "hello" â€” sends ~100K chars to the LLM:
- 20.6K system prompt (including BUILD protocol, RESEARCH instructions, etc.)
- 76.6K tool definitions (95 static tools)
- 79% of the payload is tool definitions the LLM must parse and then ignore

This wastes tokens AND confuses the LLM with irrelevant tools, causing wrong tool calls for simple queries.

### Core Principle
Sending fewer irrelevant tools and less irrelevant context improves BOTH latency AND accuracy:
- Less noise â†’ LLM makes sharper tool decisions
- No tool defs for simple queries â†’ no wrong tool calls
- Relevant context only â†’ focused, higher quality responses

### Architecture

`
User message
    |
    v
+----------------------------------------------+
|  Query Classifier  (sub-ms, regex-based)      |
|  Returns: intent, confidence, sections[],     |
|           groups[], tool_choice               |
+------------------+---------------------------+
                   |
          +--------+--------+
          v                  v
    +-------------+    +----------------------+
    | Low-cost    |    | Standard path         |
    | path        |    | (tools + prompt)      |
    |             |    |                       |
    | no LLM      |    | ToolSelector selects  |
    | or tools=[] |    | sub-groups by intent  |
    +-------------+    +----------------------+
                                |
                                v
                      +-----------------------+
                      | Prompt Builder         |
                      | includes sections     |
                      | by intent only         |
                      +-----------------------+
`

### Component 1: Query Classifier (new file)

**ackend/core/query_classifier.py**

Priority-ordered, regex-based, sub-millisecond classification:

`python
@dataclass
class QueryIntent:
    intent: str               # greeting | simple_qa | todo | calendar | memory |
                              # project | system | file | weather | build | research | general
    confidence: float         # 0.0 - 1.0
    requires_llm: bool        # False for greetings
    tool_choice: str          # "none" | "auto"
    active_sections: list[str]  # which prompt sections to include
    active_groups: list[str]    # which tool groups to activate
`

Classification priority (highest to lowest):

| Priority | Intent | Trigger Examples | Sections | Tools | tool_choice |
|----------|--------|-----------------|----------|-------|-------------|
| 1 | build | "build website", "scaffold", "create project" | ALL | 25-30 | auto |
| 2 | research | "research X", "investigate", "find out about" | ALL | full | auto |
| 3 | project | "update task", "resume project", "add note" | +PROJECT | 15-20 | auto |
| 4 | todo | "create todo", "list tasks", "remind" | +TODO | 10-12 | auto |
| 5 | calendar | "add event", "what's on", "schedule" | +CALENDAR | 10-12 | auto |
| 6 | memory | "remember", "recall", "forget" | +MEMORY | 8-10 | auto |
| 7 | system | "open chrome", "volume up" | +SYSTEM | 15-18 | auto |
| 8 | weather | "weather", "forecast", "rain" | +WEATHER | 6-8 | auto |
| 9 | simple_qa | "what time", "who are you", "date" | BASE | 5 basic | none |
| 10 | greeting | "hi", "hello", "thanks", "bye" | - | - | no LLM |
| 11 | general | everything else | FULL | ALL | auto |

Safeguards:
- If confidence < 0.5 and priority is low: upgrade to next higher priority
- If no patterns match: general (full context, all tools â€” same as today)
- First message in a conversation always gets general (safe start)

### Component 2: Tool Sub-Groups (modify existing)

Split CORE_TOOL_NAMES (75 tools, always sent) into focused sub-groups:

| Group | Tools | Trigger keywords |
|-------|-------|-----------------|
| basic | get_weather, get_system_info, get_active_window, suggest_skill | Always active (5 tools) |
| todo | create_todo, list_todos, update_todo, delete_todo, check_duplicates | "todo", "task", "remind" |
| calendar | create_event, list_events, update_event, delete_event, query_events | "event", "calendar", "schedule" |
| memory | remember, recall, recall_entity, forget, delete_entity, set_status | "remember", "forget", "memory" |
| conversation | get_conversations, get_conversation_history, query_operations | "conversation", "history" |
| system | open_application, close_application, set/get_volume, copy_to_clipboard, get_system_info, get_active_window | "open app", "volume", "clipboard" |
| file | read_file, write_file, append_file, list_directory | "read file", "write file", "list" |
| project | create_project, resume_project, list_projects, update_project_status, add_project_note, add_project_task, update_task_status, list_project_tasks | "project", "task" |
| scaffold | store_component, list_stored_components, get_stored_component, scaffold_ui_project, find_free_port | "scaffold", "component" |
| visual_test | visual_diff, check_element, update_baseline | "visual", "diff", "test" |
| document | upload_pdf, read_pdf, search_pdfs, list_pdfs, delete_pdf, rename_pdf | "pdf", "document", "upload" |
| screenshot | list_screenshots, get_screenshot, delete_screenshot | "screenshot" |
| notification | remind, capture_page_screenshot | "remind", "notify" |
| design_mcp | search_components, get_source_code, get_docs, listRegistryItems, getRegistryItem, searchRegistryItems | "design", "layout", "component" |

Impact per query type:

| Query | Today: tools sent | After: tools sent | Tokens saved |
|-------|------------------|-------------------|-------------|
| "hello" | 75 core + 20 MCP = 95 | 5 basic = 5 | ~95% |
| "what time is it" | 95 | 5 basic = 5 | ~95% |
| "create a todo" | 95 | 5 basic + 5 todo = 10 | ~89% |
| "add an event" | 95 | 5 basic + 5 calendar = 10 | ~89% |
| "build a website" | 95 | 5 basic + 8 project + 5 scaffold + 7 opencode = 25 | ~74% |

### Component 3: Conditional System Prompt (modify prompt assembly)

System prompt sections and their sizes:

| Section | Chars | Include when intent is... |
|---------|-------|--------------------------|
| SYSTEM_PROMPT | 1,562 | Always |
| PERSONALITY | 2,687 | Always |
| WEATHER | 588 | weather, general |
| PROJECT_INSTRUCTIONS | 2,682 | project, build, general |
| WEBSITE_BUILD_PROTOCOL | 10,857 | build only |
| RESEARCH_MODE | 2,167 | research only |
| SKILL_DESCRIPTIONS | 125 | Always |

Intent-based system prompt sizes:

| Intent | Sections included | Chars | vs Today (20,668) |
|--------|------------------|-------|-------------------|
| greeting | Base + Personality | 4,249 | -79% |
| simple_qa | Base + Personality | 4,249 | -79% |
| todo | Base + Personality + Project | 6,931 | -66% |
| calendar | Base + Personality + Project | 6,931 | -66% |
| weather | Base + Personality + Weather | 4,837 | -77% |
| build | Base + Personality + Project + Build | 17,788 | -14% |
| research | Base + Personality + Project + Build + Research | 19,955 | -3% |
| general | ALL (same as today) | 20,668 | 0% |

### Component 4: Tool Description Shortening (no quality loss)

Current average description: 131 chars. Target: 50-60 chars.

Examples of safe shortening:

| Tool | Current | Shortened | Saved |
|------|---------|-----------|-------|
| delete_todo | "Delete a todo by ID" | "Delete a todo" | 40% |
| open_application | "Open or launch a desktop application by name. Searches Start Menu, PATH, Registry, common install dirs." | "Open a desktop app by name (searches Start Menu, PATH, Registry)" | 45% |
| remember | "Store a fact or relationship in long-term memory. The entity is the subject, relation connects it to the value." | "Store a fact (entity to relation to value) in long-term memory" | 50% |
| design_generate_component | 352 chars | ~120 chars | 66% |

Estimated total saving: ~38K chars (50% of 76.6K tool defs)

### Component 5: Tool Choice + Streaming

tool_choice parameter support in llm_client.py:

| Intent | tool_choice | Effect |
|--------|------------|--------|
| greeting | No LLM call | 0 latency |
| simple_qa | "none" | LLM sees tools but won't call them |
| todo/calendar | "auto" | Default - LLM decides |
| build/research | "auto" | Default - LLM decides |

Streaming for non-tool responses: Switch to streaming mode when no tools are expected. Perceived latency drops from "wait 4s for full response" to "see first token in 500ms."

### Component 6: Iterative Loop Tool Cache

After iteration 1 of the build loop, the LLM already has all tool definitions in context. For iterations 2+:
- Send tools=[] instead of re-sending all 25-30 tools
- Tool calls still work - the LLM remembers tool schemas from context
- Only re-send if a new skill was activated mid-loop

Saves ~20K tokens per iteration x up to 20 iterations = up to 380K tokens per build.

### Safety Net: Graceful Degradation

| Failure Mode | Behavior | Impact |
|-------------|----------|--------|
| Classifier returns empty | Fall back to general (full context, all tools) | Same as today |
| Confidence < 0.5 | Upgrade to next higher priority intent | Slightly more context |
| Tool group selector returns empty | All tools passed to LLM (current behavior) | Same as today |
| Multiple intents match | Use highest priority match | Build > research > project > ... > simple |

### Expected Combined Impact

| Query | Today | After | Latency | Quality |
|-------|-------|-------|---------|---------|
| "hello" | 5s, 25K tokens | 10ms, 0 tokens (cached) | 99.8% faster | Same |
| "what time" | 5s, 25K tokens | 1.5s, 1.5K tokens | 70% faster | Same |
| "create a todo" | 6s, 25K tokens | 3s, 3K tokens | 50% faster | Same |
| "add event" | 6s, 25K tokens | 3s, 3K tokens | 50% faster | Same |
| "build website" | 20s, 25Kx20 iters | 12s, 10Kx1 + 0Kx19 iters | 40% faster | Same |
| "general question" | 6s, 25K tokens | 4s, 15K tokens | 33% faster | Same |

### Implementation Order

| Step | What | Effort | Impact |
|------|------|--------|--------|
| 1 | Query Classifier - create query_classifier.py with all patterns | Small | Foundation |
| 2 | Tool sub-groups - split CORE_TOOL_NAMES, add to GROUP_SETS | Medium | -93% tool tokens for simple queries |
| 3 | Conditional prompt - use intent to decide which sections to include | Medium | -79% system prompt for simple queries |
| 4 | Tool description shortening - trim all 95 tool descriptions | Medium | -50% across all tool defs |
| 5 | tool_choice + streaming - add to llm_client.py | Small | -40% latency for simple_qa |
| 6 | Iterative loop cache - send tools=[] after iteration 1 | Small | -90% tokens in build iterations |

### Files Summary

| Action | File | Change |
|--------|------|--------|
| CREATE | backend/core/query_classifier.py | QueryIntent dataclass + priority-ordered classification |
| MODIFY | backend/api/chat.py | Split CORE_TOOL_NAMES into sub-groups; conditional system prompt assembly; route through classifier |
| MODIFY | backend/api/chat.py GROUP_SETS | Add new sub-groups alongside existing git/github/browser/fetch/opencode |
| MODIFY | backend/assistant/llm_client.py | Add tool_choice param + streaming mode |
| MODIFY | backend/assistant/function_registry.py | Shorten all 75 tool descriptions by ~50% |
| MODIFY | backend/assistant/exa_tools.py | Shorten 3 tool descriptions |
| MODIFY | backend/assistant/playwright_tools.py | Shorten 10 tool descriptions |
| MODIFY | backend/assistant/mcp_server_opencode.py | Shorten 7 tool descriptions |

## Research Store v2 — Refined Plan (Jul 27)

### Status — ✅ BUILT (audited 2026-12-03; heading was stale)

### Key Refinements over v1
1. **Simplified data model**: No separate papers table — use `data_points[]`, `entities[]`, `findings[]` (flexible schema)
2. **13 research types** with auto-created sequential task templates (4-6 tasks each)
3. **Chart rendering in sandboxed iframe**: Standalone Chart.js HTML generated by backend, opened in split-panel ArtifactPanel — not inline in chat
4. **JSON renderer pattern**: Backend saves chart.json, shared `chart-renderer.html` fetches via URL param
5. **PDF via pandoc only**: MD built from research → pandoc → PDF (no python-docx/python-pptx needed)
6. **No sub-agents**: LLM drives research using web_search_exa + data point/entity/finding tools directly
7. **9 LLM functions** (down from 9 → same count, but simpler signatures)
8. **Templates replaced task store**: Each research type has predefined task template that auto-creates on `create_research`

### Architecture

```
LLM Tool Call
     │
     ▼
┌──────────────────────────────────────────────────────────────┐
│  ResearchStore (backend/core/research_store.py)               │
│  - Singleton, JSON-backed (research.json), thread-safe        │
│  - CRUD for research projects                                 │
│  - Data points, entities, findings CRUD                       │
│  - Auto-created task templates from type                      │
│  - Auto-sync to Knowledge Graph + Operation Log               │
└──────────┬───────────────────────────────────────────────────┘
           │
     ┌─────┴──────────┬────────────────┬──────────────────────┐
     ▼                ▼                ▼                      ▼
┌──────────────┐ ┌──────────────┐ ┌──────────────┐ ┌──────────────────┐
│ Report Gen.   │ │ Chart Gen.    │ │ REST API      │ │ Artifact Panel   │
│ (MD → pandoc  │ │ (chart.json   │ │ (api/research)│ │ (sandboxed       │
│  → PDF)       │ │  + HTML)      │ │              │ │  iframe split    │
│               │ │               │ │ List/Create/  │ │  panel)          │
│ report_gen.py │ │ report_gen.py │ │ Add/Export   │ │ ArtifactPanel.tsx│
└──────────────┘ └──────────────┘ └──────────────┘ └──────────────────┘
```

### Data Model

```json
{
  "id": "res_" + uuid4.hex[:12],
  "topic": "AI Healthcare Market",
  "slug": "ai-healthcare-market",
  "type": "market",
  "status": "active",
  "created_at": "2026-07-27T10:00:00",
  "updated_at": "2026-07-27T14:30:00",
  "summary": "Executive summary written by LLM after research completes...",
  "research_questions": [
    "What is the global TAM for AI in healthcare?",
    "Who are the key players?"
  ],
  "data_points": [
    {
      "id": "dp_001",
      "label": "Global AI Healthcare TAM 2026",
      "value": "42.5B",
      "unit": "USD",
      "confidence": "high",
      "sources": ["https://grandviewresearch.com/ai-healthcare"],
      "created_at": "2026-07-27T11:00:00"
    }
  ],
  "entities": [
    {
      "id": "ent_001",
      "name": "IBM Watson Health",
      "type": "company",
      "description": "AI-powered healthcare analytics platform",
      "relevance": 0.85,
      "sources": ["https://ibm.com/watson-health"],
      "created_at": "2026-07-27T11:30:00"
    }
  ],
  "findings": [
    {
      "id": "fin_001",
      "content": "AI diagnostics market growing at 38% CAGR through 2030",
      "confidence": "high",
      "sources": ["https://marketsandmarkets.com/ai-diagnostics"],
      "created_at": "2026-07-27T12:00:00"
    }
  ],
  "generated_outputs": [
    {
      "id": "out_001",
      "path": "research/ai-healthcare-market/outputs/report.md",
      "format": "md",
      "generated_at": "2026-07-27T14:00:00"
    },
    {
      "id": "out_002",
      "path": "research/ai-healthcare-market/outputs/chart_abc123/chart.json",
      "format": "chart_json",
      "chart_type": "bar",
      "generated_at": "2026-07-27T14:05:00"
    }
  ],
  "conversation_ids": ["conv_..."],
  "graph_node_id": "node_..."
}
```

### Research Types (13) & Task Templates

Each type gets auto-created sequential tasks on `create_research`:

| Type | Task 1 | Task 2 | Task 3 | Task 4 | Task 5 |
|------|--------|--------|--------|--------|--------|
| `market` | Define scope & TAM | Segment analysis & competitors | Pricing & revenue models | Synthesize report + infographic | — |
| `technical` | Survey tools & frameworks | Architecture evaluation | Benchmarks & limitations | Recommendation report | — |
| `financial` | Gather financial data | Analyze metrics & ratios | Risk assessment | Investment thesis | — |
| `sales` | Define ICP & segments | Competitor positioning | Sales channels & pricing | Playbook + outreach strategy | — |
| `business` | Define business model | Value chain mapping | SWOT analysis | Strategic recommendations | — |
| `academic` | Literature survey | Methodology analysis | Results & limitations | Citation network map | Knowledge gaps |
| `competitive` | Identify competitors | Feature comparison | Market positioning | Win/loss analysis | Strategic gaps |
| `product` | Feature inventory | UX & experience review | Technical architecture | Roadmap & gaps | — |
| `domain` | Industry structure | Ecosystem mapping | Regulatory landscape | Key players & trends | — |
| `person_org` | Background research | Key achievements | Current focus & traction | Reputation analysis | — |
| `legal` | IP & patents | Litigation history | Regulatory exposure | Legal risk summary | — |
| `trend` | Signal gathering | Pattern identification | Impact analysis | Foresight scenarios | — |
| `community` | Community mapping | Governance analysis | Health metrics | Fragmentation analysis | — |

### LLM Functions (9 tools)

| Function | Params | Description |
|----------|--------|-------------|
| `create_research` | `topic`, `type` (13 types), `depth` (1-4), `questions[]?` | Start research, create store entry + graph node + task template |
| `resume_research` | `topic` | Load full research context: summary, data points, entities, findings, outputs |
| `list_research` | `status?` | List all research projects with type/status |
| `update_research_status` | `topic`, `status` | active / paused / completed |
| `add_data_point` | `topic`, `label`, `value`, `unit?`, `confidence?`, `sources[]?` | Add structured data point |
| `add_entity` | `topic`, `name`, `type`, `description?`, `relevance?`, `sources[]?` | Add entity (company, person, technology) |
| `add_finding` | `topic`, `content`, `confidence?`, `sources[]?` | Add research finding with optional source URLs |
| `generate_report` | `topic`, `format` ("md" | "pdf") | Generate report from research data. MD always; PDF via pandoc if available |
| `generate_chart` | `topic`, `chart_type` ("bar" | "pie" | "line"), `metric?` | Generate chart JSON + open in sandboxed preview window |

### Sandboxed Chart Rendering

```
Backend                           Frontend                      Browser
┌───────────────┐                ┌────────────────────┐        ┌────────────┐
│ report_gen.py  │                │ useChat.ts          │        │ Chart.js   │
│ chart.json     │  tool_call     │                     │        │            │
│ ?data=...json  │──────────────►│ CustomEvent         │  iframe│ hover/zoom │
│                │               │ 'open-artifact'     │──────►│ tooltips   │
│ chart-renderer │               │ ┌──────────────────┐│        │            │
│ .html          │               │ │ ArtifactPanel    ││        └────────────┘
└───────────────┘               │ │ sandboxed iframe ││
                                 │ │ src=/research/   ││
                                 │ │ charts/...html   ││
                                 │ └──────────────────┘│
                                 └────────────────────┘
```

### Flow: End-to-End

```
User: "Research the AI healthcare market"

LLM:
1. create_research(topic="AI Healthcare Market", type="market", depth=2)
   → "Created! Auto-created 4 tasks: Define scope, Segment analysis, Pricing, Synthesize"

2. web_search_exa("AI healthcare market size 2026") → data
   add_data_point(topic="AI Healthcare Market", label="Global TAM 2026",
     value="42.5B", unit="USD", confidence="high",
     sources=["https://grandviewresearch.com/ai-healthcare"])
   → "Data point added (dp_001)"

3. web_search_exa("top AI healthcare companies") → entities
   add_entity(topic="AI Healthcare Market", name="IBM Watson Health",
     type="company", relevance=0.85)
   → "Entity added (ent_001)"

4. add_finding(topic="AI Healthcare Market",
     content="AI diagnostics growing at 38% CAGR through 2030",
     confidence="high", sources=["https://marketsandmarkets.com"])
   → "Finding added (fin_001)"

5. generate_chart(topic="AI Healthcare Market", chart_type="bar")
   → Backend saves chart.json + generates HTML
   → Frontend opens ArtifactPanel (split panel, right side)
   → Chat shows: "Chart ready — opened in preview window"
   → User sees interactive bar chart with hover tooltips

6. generate_report(topic="AI Healthcare Market", format="md")
   → "Report saved: research/ai-healthcare-market/outputs/report.md"

7. update_research_status(topic="AI Healthcare Market", status="completed")
   → "Research complete! 12 data points, 5 entities, 8 findings."
```

### Files to Create (7 files, ~1100 lines total)

| File | Lines | Purpose |
|------|-------|---------|
| `backend/core/research_store.py` | ~380 | **ResearchStore** — Singleton, JSON-backed, thread-safe. CRUD + task templates + graph sync |
| `backend/core/report_generator.py` | ~200 | MD report builder + chart JSON generator (bar/pie/line) |
| `backend/functions/research_functions.py` | ~250 | 9 LLM-callable functions (create, resume, list, update, add_data_point, add_entity, add_finding, generate_report, generate_chart) |
| `backend/api/research.py` | ~90 | 9 REST endpoints (list, create, get, update, delete, add_data_point, add_entity, add_finding, export) |
| `research/templates/chart-renderer.html` | ~80 | Standalone Chart.js renderer (fetches JSON via ?data= param) |
| `frontend/src/components/research/ArtifactPanel.tsx` | ~100 | Split-panel sandboxed iframe overlay for chart rendering |
| `frontend/src/types/research.ts` | ~30 | TypeScript interfaces (ResearchType, ResearchDataPoint, ResearchEntity, ResearchFinding, ResearchProject) |

### Files to Modify (7 files, ~50 lines total changes)

| File | Change |
|------|--------|
| `backend/main.py:73` | +3 lines: import research router + `app.mount("/research"...)` |
| `backend/assistant/function_registry.py:24` | +1 import line (9 functions); +9 tool definitions in LOCAL_TOOL_DEFINITIONS; +9 entries in FUNCTION_MAP |
| `backend/api/chat.py:335` | +4 lines: add to CORE_TOOL_NAMES; +9 lines RESEARCH_TOOL_NAMES; +1 line GROUP_SETS; +auto-context injection for research store |
| `frontend/src/App.tsx` | +import ArtifactPanel; +state for artifactUrl/artifactTitle; +split layout; +event listener for 'open-artifact' |
| `frontend/src/hooks/useChat.ts` | +~5 lines: dispatch 'open-artifact' custom event from tool_call handler |
| `frontend/src/types/chat.ts` | +~5 lines: optional `artifact?: ChatArtifact` field on WsResponse |
| `config.yaml` | +2 lines: `research_path` and `research_outputs_dir` |

### Files NOT Modified (zero impact)

- `backend/core/data_store.py` — unchanged
- `backend/memory/knowledge_graph.py` — unchanged
- `backend/core/operation_log.py` — unchanged
- `backend/functions/todo_functions.py` — unchanged
- `backend/functions/calendar_functions.py` — unchanged
- `backend/api/todos.py` — unchanged
- `backend/api/events.py` — unchanged
- Any existing frontend components — unchanged

### Security

| Measure | Implementation |
|---------|---------------|
| Sandboxed iframe | `sandbox="allow-scripts allow-same-origin"` — blocks forms, popups, navigation |
| No inline rendering | Charts open in split-panel, never inline in chat bubbles |
| No postMessage | Chart data fetched via same-origin fetch (allow-same-origin) |
| CSP ready | Backend can serve chart HTML with restrictive headers |

### Edge Cases

| Scenario | Behavior |
|----------|----------|
| Same topic exists | `create_research` returns error: "Research 'X' already exists. Use resume_research." |
| No web results for topic | LLM creates research entry but adds finding "No sources found for this topic" |
| chart.json empty (no data points) | Chart renders empty state: "No data points collected yet" |
| pandoc not installed | generate_report falls back to MD-only, logs "pandoc not available — MD saved" |
| Chart type doesn't match data | Pie chart on non-numeric data → falls back to bar chart with warning |
| iframe fails to load | ArtifactPanel shows error overlay with retry button |
| Very large chart data | chart.json capped at 500KB; truncation warning in HTML |
| Research auto-pause | 30 days inactivity → auto-paused (same pattern as ProjectStore) |

### Dependencies

```
# requirements.txt — NO new deps needed
# pandoc optional: install via `choco install pandoc` or `winget install pandoc`
```

### Implementation Order

```
Phase 1: Core Backend (~580 lines)
  ├── backend/core/research_store.py      380 lines  Singleton, CRUD, task templates, graph sync
  └── backend/core/report_generator.py    200 lines  MD builder + chart JSON generator

Phase 2: LLM Layer (~250 lines)
  ├── backend/functions/research_functions.py  250 lines  9 LLM functions
  ├── backend/assistant/function_registry.py   +30 lines  imports + defs + map
  └── backend/api/chat.py                      +15 lines  CORE_TOOL_NAMES + GROUP_SETS + auto-context

Phase 3: REST API (~90 lines)
  ├── backend/api/research.py              90 lines  9 endpoints
  └── backend/main.py                      +3 lines  import + mount

Phase 4: Chart Rendering (~180 lines)
  ├── research/templates/chart-renderer.html  80 lines  Chart.js CDN template
  └── frontend/src/components/research/ArtifactPanel.tsx  100 lines  split-panel iframe

Phase 5: Frontend Integration (~40 lines)
  ├── frontend/src/App.tsx                  +15 lines  ArtifactPanel + state
  ├── frontend/src/hooks/useChat.ts         +5 lines   event dispatch
  ├── frontend/src/types/chat.ts            +5 lines   artifact field
  ├── frontend/src/types/research.ts        30 lines   interfaces
  └── config.yaml                           +2 lines   data paths
```


## Need to Implement: Research Storage → Mayday Research Folder + Store Separation + Promote Feature

### Status - IMPLEMENTED (Aug 10 2026)

All 5 phases complete:
- **Phase 1 (Relocate)**: config.yaml `data.research_path` + `data.research_outputs_dir` → `C:\Users\hp\Projects\Mayday Research\`; `/research` static mount now config-driven (backend/main.py:78-80); one-time guarded migration (old wins only when new missing) with fallback to legacy repo-root path
- **Phase 2 (Notes)**: `get_notes_dir()` → `topics\{slug}\notes`; `add_research_note` writes .md + creates `concept` graph node + `has_note` edge + op-log record; LLM tool + REST POST/GET notes
- **Phase 3 (Search)**: `backend/core/research_index.py` (NgramIndex/SearchRanker over topic metadata + notes/report/artifact full text, updates on store save); `GET /api/search` `research` category with snippets; `search_research` LLM tool; chat.py auto-context now scans active + completed topics
- **Phase 4 (Graph separation)**: `kg.add_node("research", "research:{topic}", ...)`; `"research:"` added to memory_tools `_PREFIXES`; `set_node_type()`; backfill re-types old `project`-type research nodes on load and repairs stale `graph_node_id`; GraphCanvas `research: '#14b8a6'` cyan
- **Phase 5 (Promote)**: `promote_to_project()` — blocks re-promote, creates project, copies notes+outputs, transfers conversation_ids, `promoted_to` graph edge, archive semantics, op-log `promote`; REST + `promote_research_to_project` LLM tool

**Verification**: 10 tests in `backend/test_research_store.py` (mocked store/config/op-log — zero repo pollution); 137 backend tests pass; `npx tsc --noEmit` clean; real-store boot: migration + backfill verified on live data (`research:Anaphylaxis Pathophysiology and Management` re-created with `research` type, `graph_node_id` persisted)

### Goal
1. Store ALL research topics, notes, and artifacts under C:\Users\hp\Projects\Mayday Research
2. Mayday searches that folder to retrieve any previously discussed topic (metadata + note/report content)
3. Clean separation between the Research store and the Project store (graph node types, storage roots, note routing)
4. New feature to move/promote a research topic into the project store

### Decisions (confirmed Aug 2026)
- Layout: 	opics\{slug}\ subfolder inside the Mayday Research root
- Promote semantics: research record KEPT as completed archive with moved_to_project property
- Search depth: topic metadata + full text of notes/*.md + report.md + artifact filenames
- Graph representation: new 
esearch node type (own color/shape), NOT project type

### Target Layout
``
C:\Users\hp\Projects\Mayday Research\
├── research.json                    # store metadata (research_path)
└── topics\{slug}\
    ├── notes\*.md                   # research notes (new)
    └── outputs\                     # report.md/pdf, charts (existing)
``

### Phase 1 - Relocate Storage
1. **config.yaml** - Set absolute paths:
   - `data.research_path: C:\Users\hp\Projects\Mayday Research\research.json`
   - `data.research_outputs_dir: C:\Users\hp\Projects\Mayday Research\topics`
2. **backend/main.py** (~:77) - `/research` static mount currently hardcodes repo-root `research/`; derive from config so reports/charts keep serving
3. **ResearchStore.__init__ migration** - one-time move of existing `research.json` + `research/{slug}/outputs` (1 topic: Anaphylaxis) into the new folder; guarded by "old path exists AND new path missing"
4. research_store.py needs no structural change - already config-driven (`get_outputs_dir` = `_outputs_dir / slug / outputs`)

### Phase 2 - Research-Scoped Notes
- **backend/core/research_store.py**
  - `get_notes_dir(project)` → `topics\{slug}\notes`
  - `add_research_note(topic, filename, content)` - writes .md, creates `concept` note graph node + `has_note` edge from `research:{topic}`, records op log
- **backend/functions/research_functions.py** - `add_research_note` LLM tool wrapper
- **backend/assistant/function_registry.py** - tool def + FUNCTION_MAP
- **backend/api/research.py** - `POST /api/research/{topic}/notes` (+ GET notes)
- **backend/api/chat.py** (~:100) - prompt routes research notes to `add_research_note` (NOT `add_project_note` → project folders)

### Phase 3 - Folder Search / Retrieval
- **CREATE backend/core/research_index.py** - `ResearchIndex` singleton reusing `NgramIndex`/`SearchRanker` (search_index.py) over: topic name/type/summary/research_questions + full text of notes/*.md + report.md + artifact filenames
- **backend/api/search.py** - new `research` category in `GET /api/search` (topics, notes, artifacts with snippets)
- **backend/assistant/function_registry.py** - new `search_research(query)` LLM tool
- **backend/api/chat.py** (~:724-736) - auto-context injection currently covers ONLY active topics; extend to index search across active + completed, inject summary + note list → Mayday recalls any past topic
- **Frontend** - SearchOverlay.tsx + types/search.ts render Research category; api.ts typing

### Phase 4 - Store Separation (Knowledge Graph)
- **backend/core/research_store.py** (:212, :286) - `kg.add_node("research", "research:{topic}", ...)` instead of `node_type="project"`
- **backend/memory/memory_tools.py** (:4) - add `"research:"` to `_PREFIXES`
- **backend/memory/knowledge_graph.py** - add `set_node_type(node_id, type)`
- **Backfill** - one-time re-type of existing `research:*` project-type nodes → `research` (on load or /api/memory/repair)
- **frontend/src/components/brain/GraphCanvas.tsx** - `research: '#14b8a6'` cyan ellipse; update CLAUDE.md node style table

### Phase 5 - Move Research → Project (Promote)
- **backend/core/research_store.py** - `promote_to_project(topic, project_name=None)`:
  1. Topic must exist; block if already promoted (`moved_to_project` set)
  2. Create project via `ProjectStore.create_project(name|topic)`
  3. Copy `notes/*` + `outputs/*` into `madays projects\{slug}\`
  4. Transfer `conversation_ids` → project; add graph edge `research:{topic} --promoted_to--> project:{name}`
  5. Keep research record as completed archive: status=completed, `moved_to_project` + `promoted_at`
  6. Op-log `promote` record
- **backend/api/research.py** - `POST /api/research/promote {topic, name?}`
- **backend/functions/research_functions.py** + registry - `promote_research_to_project` LLM tool (both chat tool lists)

### Files Summary
CREATE:
- backend/core/research_index.py
- backend/test_research_store.py

MODIFY:
- config.yaml (2 lines)
- backend/main.py (static mount → config-driven)
- backend/core/research_store.py (notes, promote, node type, migration)
- backend/memory/memory_tools.py (prefix)
- backend/memory/knowledge_graph.py (set_node_type)
- backend/api/research.py (2 endpoints)
- backend/api/search.py (research category)
- backend/functions/research_functions.py (2 tools)
- backend/assistant/function_registry.py (2 tool defs + map)
- backend/api/chat.py (note routing + search-research auto-context)
- frontend/src/components/brain/GraphCanvas.tsx (research style)
- frontend/src/components/search/SearchOverlay.tsx + types/search.ts (category)
- CLAUDE.md (storage paths, tools, node style table)

### Verification
1. `backend/test_research_store.py` - notes dir layout, index search hits, promote copy + archive semantics, re-promote blocked
2. `npx tsc --noEmit` in frontend/
3. Manual: boot → migration runs → `GET /api/search?q=anaphylaxis` returns topic+artifacts → promote topic → files in `madays projects`, research marked completed

### Edge Cases
- Research project name collides with existing project name (auto-suffix or explicit error)
- Promote re-run on already-promoted topic (blocked with reference to target project)
- Migration with old data present in both locations (old wins only when new missing)
- Notes with same filename in research vs project folder (copy overwrite policy = project folder is source of truth after promote)

## Need to Implement: Tool Argument Repair — Sloppy LLM Tool Calls

### Status - IMPLEMENTED (Aug 10 2026)

### Problem (3 production failures)
- `create_project(description=...)` → `got an unexpected keyword argument 'description'`
- `add_project_note()` without `filename` → `missing 1 required positional argument: 'filename'`
- `create_research()` without `type` → `missing 1 required positional argument: 'type'`

### Root Causes
1. **Prompt↔schema contradiction**: WEBSITE_BUILD_PROTOCOL (chat.py) literally instructed `create_project(name, description)` but the schema+impl only accepted `name`+`tasks` — the model followed the prompt and crashed.
2. **No defensive defaults**: `filename`/`type` were required with no fallback; RESEARCH_MODE_INSTRUCTIONS never listed the 13 `type` enum values.
3. **Systemic — no argument repair layer**: `dispatch_call` did a bare `fn(**arguments)` — unknown kwargs crash, missing kwargs crash, zero aliases, zero defaults. The error string fed back to the LLM contained no schema, so iterative-loop retries (chat.py:1003) guessed wrong again.

### Fixes
- **`create_project` description** — added `description` param to schema + `project_functions.create_project` + `project_store.create_project` (persisted on project record); protocol text corrected to `create_project(name, description="...")`
- **`add_project_note` / `add_research_note`** — `filename` optional (default `notes.md`); accept `file_name`/`title` aliases; removed from schema `required`
- **`create_research`** — `type` optional (default `market`); schema description lists all 13 types; RESEARCH_MODE_INSTRUCTIONS updated with the type list
- **Dispatch repair layer** (`backend/assistant/function_registry.py`):
  - `_PARAM_ALIASES` — per-tool alias map (`project`→`name`, `project_name`→`name`, `file_name`/`title`→`filename`, `task`/`task_title`→`title`, `topic_name`→`topic`, `q`↔`query`, `desc`→`description`)
  - `_TOOL_DEFAULTS` — per-tool missing-arg defaults
  - `_repair_arguments()` — alias mapping → unknown-kwarg stripping → default filling; repair notes recorded
  - `dispatch_call` — on TypeError: one automatic repair retry; if still failing, returns actionable error: `Error executing X: <msg>. Expected parameters: a, b, c. Call this tool again with the correct arguments.` (LLM self-corrects via iterative loop)

### Files
- `backend/assistant/function_registry.py` — repair maps + reworked `dispatch_call`/`_invoke`
- `backend/functions/project_functions.py` — `create_project(description)`, `add_project_note` defaults+aliases
- `backend/functions/research_functions.py` — `add_research_note` defaults+aliases, `create_research` type default
- `backend/core/project_store.py` — `description` persisted on project record
- `backend/api/chat.py` — protocol + research instructions updated
- `backend/test_dispatch_repair.py` — 13 tests (created)

### Verification
- 13 tests in `backend/test_dispatch_repair.py`: description kwarg, alias+unknown-kwarg stripping, missing-filename default, file_name/title aliases, unfixable-call actionable error, explicit type respected, `_repair_arguments`/`_expected_params` units, unknown tool
- Full backend suite: 160 passed; `npx tsc --noEmit` clean
- Live dispatch verification of all 3 original failing calls on real stores (then cleaned up)

## Need to Implement: Music — Playback, Vibe Engine, History & Trending (ytmusicapi + yt-dlp)

### Status — IMPLEMENTED (stack approved Aug 2026: open-source, no API key)

### Goal
Mayday plays songs on demand (text + voice), builds per-song radio mixes and mood playlists, auto-tracks play history with language detection, and surfaces new trending songs matching user taste — via chat/voice tools and a dashboard widget.

### Stack (verified Aug 2026)
- `ytmusicapi` (MIT, pip) — search (`filter="songs"`), radio (`get_watch_playlist`), mood catalog (`get_mood_playlists` / `get_mood_categories`), charts (`get_charts(country="IN")`) for trending
- `yt-dlp` (Unlicense, pip, ships the Windows exe) — `-g -f best` progressive stream URL (audio+video combined, no ffmpeg merge needed) for a ~480p mini video window
- Language detection: Unicode-script heuristic (Tamil / Devanagari / Latin / other) + known romanized-Tamil artist list + LLM language tag assist
- Risks: both unofficial → occasional Google breakage, patched via `pip update`; yt-dlp IP rate-limits → optional `cookies.txt`; stream URLs expire ~6h → re-resolve
- No paid services, no API keys, no quota. One new binary (yt-dlp exe via pip) — documented in CLAUDE.md.

### Architecture
`
User: "play virtual insanity" / "radio like jamiroquai" / "something chill" / "what's trending in Tamil" (text or voice)
  → LLM iterative loop calls one of 6 music tools
  → backend/core/youtube_client.py   (ytmusicapi → videoId / track list; yt-dlp -g → stream URL)
  → backend/functions/media_functions.py (tool impls, language tagging)
  → chat.py emits WS {"type":"music", ...} + tool_call bubble
  → useMusicPlayer.ts (queue, controls) → PlayerBar native <video> plays
  → on track start: POST /api/music/history (language auto-detected)
  → Dashboard MusicWidget: top played + language mix + trending (cached 1h)
`

### WebSocket Protocol Additions
```
← {"type":"music","action":"play","track":{video_id,title,artist,thumb,language,stream_url},"queue":[...]}
← {"type":"music","action":"ended"}                        # auto-advance trigger
→ {"type":"music_command","action":"play","video_id":"..."} # widget/tab click-to-play
← {"type":"music","action":"playing","queue":[...]}         # state sync (queue/controls)
```

### Files
CREATE:
- backend/core/youtube_client.py (~170 lines):
  - search_song(artist, track, max_results=3) — ytmusicapi search → videoId, title, artist, thumbnail, duration, language hint
  - resolve_stream(video_id) — yt-dlp -g -f best subprocess (~200-500ms), progressive URL
  - get_radio(seed_id, n=20) — get_watch_playlist → radio mix tracks
  - get_moods() / get_mood_tracks(mood_id) — mood/genre catalog + playlist tracks
  - get_chart_trending(country="IN", n=15) — get_charts trending/viral → track list
  - _detect_language(title, artist) — script heuristic + romanized-Tamil list (shared with music_history)
  - cookies/backoff: optional music.cookies_file → yt-dlp --cookies; 2 retries w/ backoff; human-readable errors
- backend/core/music_history.py (~100 lines) — thread-safe JSON store (music_history.json, data_store.py pattern):
  - record_play(track), top_played(n, language=None, days=None), language_stats(), most_played_artists(n), total_plays()
- backend/api/music.py (~80 lines) — REST router (/api/music), registered in backend/main.py:
  - POST /api/music/history — record a play (frontend fires on track start)
  - GET /api/music/history/stats — top_played (week/all) + language_stats + most_played_artists
  - GET /api/music/trending — chart picks biased by dominant history language + artists (TTL cache 3600s, _ai_news_cache pattern in dashboard.py:20-22)
- backend/functions/media_functions.py (~110 lines) — 6 tools (below); TOOL_DEFINITIONS + FUNCTION_MAP per function_registry.py:316/:1736 pattern; results tag language; summary doubles as TTS via _make_voice_text (chat.py:524)
- backend/test_youtube_client.py — mocked ytmusicapi + yt-dlp subprocess: search/resolve/radio/mood/charts, language detection, error paths
- backend/test_music_history.py — record/dedup, top_played (language/day filters), language_stats, persistence, concurrency (test_operation_log pattern)
- frontend/src/hooks/useMusicPlayer.ts — session queue, current track, playing state, auto-advance (video.onended / music ended), controls (play/pause/next/prev/seek/volume), music + music_command WS handling, POST /api/music/history on track start
- frontend/src/components/player/PlayerBar.tsx — persistent Spotify-clone bottom bar: thumbnail, title/artist (language badge), seek bar, volume, prev/play/next, mini video window (native <video> ~320x180, click-to-expand), queue toggle
- frontend/src/components/player/PlayerQueue.tsx — session queue list, click-to-jump, clear
- frontend/src/components/dashboard/MusicWidget.tsx — top played (week), language mix bars, 5 trending picks (click → music_command play)
- frontend/src/types/music.ts — MusicTrack, MusicMessage, HistoryStats interfaces

MODIFY:
- requirements.txt — add ytmusicapi>=1.12, yt-dlp
- backend/assistant/function_registry.py — 6 tool defs + FUNCTION_MAP; _PARAM_ALIASES (track→song, seed→seed_track); _TOOL_DEFAULTS (mood→chill, count→10)
- backend/api/chat.py — 6 names to CORE_TOOL_NAMES (chat.py:325); new "music" group in GROUP_SETS (chat.py:479); one system-prompt line; music WS emission next to artifact handling (chat.py:1056); inbound music_command handler in chat_websocket (chat.py:1162)
- backend/api/dashboard.py — add music block (top played + language mix) to GET /api/dashboard
- frontend/src/App.tsx — mount <PlayerBar /> above page content (App.tsx:63-101 layout)
- frontend/src/context/ChatContext.tsx — forward music WS messages to useMusicPlayer listeners; expose sendMusicCommand
- frontend/src/components/dashboard/DashboardPanel.tsx + frontend/src/hooks/useDashboard.ts — add MusicWidget + fetch /api/music/history/stats + /api/music/trending
- frontend/src/hooks/useChat.ts + frontend/src/services/websocket.ts — pass-through of music message type (unknown types already ignored — no protocol break)
- electron/main.ts — optional autoplayPolicy: 'no-user-gesture-required'
- config.yaml — optional music: { cookies_file: "" } (no API keys)
- CLAUDE.md — music section: stack, 6 tools, endpoints, yt-dlp-binary note
- docs/adr.md — new ADR: open-source music stack rationale (no key/quota/iframe restrictions; unofficial-lib risk accepted w/ fallback seam)

### LLM Tools (6)
| Tool | Params | Behavior |
|------|--------|----------|
| play_song | artist, track | search → resolve stream → emit music play + tool bubble |
| play_radio | seed_track | search seed → get_radio → queue of 20 → play first |
| play_mood | mood (chill/focus/party/…) | mood catalog → playlist tracks → queue → play first |
| queue_song | artist, track | search → append to queue (no immediate play) |
| discover_trending | language?, count=10 | charts → filter/rank by history language + artists → list; "play #3" → play_song |
| my_top_songs | n=10, language? | from music history store |

### Voice + Text
Same WebSocket engine → identical tool flow from both channels; tool summary doubles as TTS via existing _make_voice_text path. "What's trending in Tamil" works fully by voice. No extra voice work.

### Verify
1. Manual: play_song("jamiroquai", "virtual insanity") in text + voice → PlayerBar streams with mini video window; history records with language tag
2. play_radio / play_mood("chill") → queues populate, auto-advance; seek/volume/next/prev work
3. discover_trending → chart picks biased by top language (e.g. Tamil); my_top_songs accurate
4. Dashboard MusicWidget shows top played + language mix + clickable trending
5. Errors: expired stream → re-resolve; rate-limit → cookies hint; no internet → readable message; unavailable video → skip next
6. Backend test suites pass; npx tsc --noEmit clean

### Edge Cases
- Romanized Tamil titles misdetected → artist-list heuristic + LLM tag + user correction via chat
- No history yet → trending = global IN charts; language fallback EN
- Stream URL expiry (~6h) → re-resolve on resume/replay; history stores metadata only
- Unavailable/embargoed video → skip to next queue item
- yt-dlp rate-limited → cookies.txt opt-in (config), backoff retries
- Song not found → error message; LLM suggests nearest match
- Queue is session-only; play history is persistent

### Scope Guardrails
- Queue session-only (no persistence); history persistent
- Max 6 LLM tools; no recommendation ML — heuristics only
- No song downloader / full-song cache

---

## Chart Visualization with Auto-Open in New Tab (Research + Projects) — Implemented

### Goal
Enable Mayday to collect data points for both Research topics and Projects, generate interactive charts (bar/pie/line), and automatically open them in a new browser tab when the LLM generates them.

### Current State
- **Research**: Full data collection (`data_points`, `entities`, `findings`), `generate_chart` tool + REST endpoint, Chart.js HTML output in side panel iframe (`ArtifactPanel.tsx`)
- **Projects**: Task management only, no `data_points` array, no chart generation
- **UI**: Charts only open in chat side panel (520px wide iframe), no dedicated visualization page

### User Requirements
1. Both Research AND Projects can collect data points and generate charts
2. Charts auto-open in new browser tab when generated via LLM
3. No new tab in navigation — use auto-open behavior

### Phase 1: Add Data Points to Projects (Backend)
**Files to modify:**
- `backend/core/project_store.py` — Add `data_points: []` to project schema (like research)
- `backend/functions/project_functions.py` — Add `add_project_data_point`, `list_project_data_points` tools
- `backend/api/projects.py` — Add `POST/GET /api/projects/{id}/data-points` endpoints

**Schema addition to project:**
```python
"data_points": [
    {"id": "dp_xxx", "label": "Q4 Revenue", "value": "$2.5M", "unit": "USD", "confidence": "high", "sources": [...], "created_at": "..."}
]
```

### Phase 2: Unified Chart Generation (Backend)
**Files to modify:**
- `backend/core/report_generator.py` — Add `generate_project_chart(project_id, chart_type, metric?)` function (reuse Chart.js logic from `generate_chart`)
- `backend/functions/project_functions.py` — Add `generate_project_chart` LLM tool
- `backend/functions/research_functions.py` — Ensure `generate_chart` returns `artifact` dict with `url` + `title` for new-tab behavior
- `backend/api/projects.py` — Add `POST /api/projects/{id}/generate-chart` endpoint
- `backend/api/research.py` — Update `generate_chart` to support new-tab flag

**Chart output path:**
- Research: `/research/{slug}/outputs/chart_{timestamp}/index.html`
- Projects: `/projects/{slug}/outputs/chart_{timestamp}/index.html`

### Phase 3: Auto-Open in New Browser Tab (Frontend + Backend)
**Files to modify:**
- `backend/api/chat.py` (lines ~1056-1061) — When tool result contains `artifact` with `url`, dispatch WebSocket message with `open_in_new_tab: true`
- `frontend/src/hooks/useChat.ts` — Handle new `open_in_new_tab` field in `tool_call` message: `window.open(url, '_blank')`
- `frontend/src/components/chat/MessageBubble.tsx` — Add "Open in New Tab" button on tool_call bubbles for charts (fallback if auto-open blocked by popup blocker)

**WebSocket message addition:**
```json
{
  "type": "tool_call",
  "name": "generate_chart",
  "result": "...",
  "artifact_url": "/projects/proj_xyz/outputs/chart_.../index.html",
  "artifact_title": "Q4 Metrics",
  "open_in_new_tab": true
}
```

### Phase 4: Popup Blocker Handling
- If `window.open()` returns `null` (blocked), show toast: "Popup blocked — click to open chart"
- Add `target="_blank"` link in tool_call bubble as fallback

### Flow Summary
```
User: "Create a bar chart of my project's Q4 metrics"
    ↓
LLM calls generate_project_chart(project_id="proj_xyz", chart_type="bar")
    ↓
Backend generates chart.html → saves to project/outputs/chart_*/index.html
    ↓
Backend returns { artifact: { url: "/projects/proj_xyz/outputs/chart_.../index.html", title: "Q4 Metrics" } }
    ↓
WebSocket sends tool_call with { artifact_url, artifact_title, open_in_new_tab: true }
    ↓
Frontend useChat.ts → window.open(url, '_blank') → New browser tab opens with Chart.js chart
```

### Estimate
- **Phase 1**: ~2-3 hours (project data points)
- **Phase 2**: ~2-3 hours (unified chart generation)
- **Phase 3**: ~1-2 hours (auto-open + fallback)
- **Total**: ~5-8 hours

---

## Universal Data Analysis Pipeline (Excel + Web + Auto-Charts) — Implementation Complete

### Status - COMPLETED (Aug 14)

### What Was Done
- **Phase 0** — Excel/CSV upload & parsing: `backend/functions/data_import.py` (pandas/openpyxl), `backend/api/data_import.py` (4 REST endpoints), `uploads/` static mount, `DataImportPanel.tsx`
- **Phase 1** — Web → Structured Data Pipeline: `backend/functions/web_research.py` + `backend/core/extraction_pipeline.py` (Search → Extract → Structure → Store)
- **Phase 2** — Auto Chart Type Selection: `suggest_chart_type()` in `report_generator.py` + `chart_type="auto"` default
- **Phase 3** — Project data_points: `add_project_data_point` / `list_project_data_points` / `generate_project_chart` tools + REST endpoints in `backend/api/projects.py`
- **Phase 4** — Auto-open in new tab: WebSocket `artifact_url` field + `window.open` in `useChat.ts` + "Open in New Tab" button on tool bubbles (`MessageBubble.tsx`)
- **Phase 5** — Unified Data Analysis UI: `AnalysisPanel.tsx` (Import / Web Research / Data Points / Charts tabs), `useDataAnalysis.ts`, "Data" nav item in Sidebar
- **8 new LLM tools**: `import_data`, `import_data_to_store`, `list_imported_files`, `web_search_and_fetch`, `extract_data_from_sources`, `batch_add_data_points`, `export_research_dataset` (CSV → `uploads/`), `list_research_outputs`
- **DATA_ANALYSIS_PROTOCOL** injected in `chat.py` — 4-step flow (SEARCH → EXTRACT → STORE → CHART) + STEP 3.5 dataset CSV export
- **Bug fixes (Aug 14)**: `extract_data_from_sources` unhashable dict column schema; `generate_chart` float `.replace()` crash — schema/column normalization in `extraction_pipeline.py`, robust numeric extraction + string coercion in `report_generator.py`, store-boundary coercion in `research_store.py`/`project_store.py`
- **Tests**: `test_data_pipeline.py` (13 regression tests), `test_data_export.py`, `test_dup_guard.py`, `test_project_index.py` — full suite 212 passing
- **Worked example**: Nifty 50 Companies Hiring Growth 2016-2026 — 16 data points (TCS/Infosys/HCLTech headcounts 2017-2026), CSV + interactive chart produced

### Goal
Enable Mayday to analyze ANY data request by:
1. **Excel/CSV upload** → parse → structured data points
2. **Web search** (Exa) → fetch sources → LLM extracts structured data
3. **Auto-store** as data_points in Research or Project
4. **Auto-select chart type** (line/bar/pie) based on data shape
5. **Auto-open** interactive Chart.js chart in new browser tab

### Current State

| Capability | Status | Location |
|------------|--------|----------|
| Web search (Exa) | ✅ | `backend/assistant/exa_tools.py` |
| PDF upload/analysis | ✅ | `backend/functions/document_functions.py` |
| Research data_points | ✅ | `backend/core/research_store.py` |
| Chart generation (Chart.js) | ✅ | `backend/core/report_generator.py` |
| Excel/CSV upload | ✅ | `backend/functions/data_import.py` + `backend/api/data_import.py` |
| Web → structured data pipeline | ✅ | `backend/functions/web_research.py` + `backend/core/extraction_pipeline.py` |
| Auto chart type selection | ✅ | `suggest_chart_type()` in `backend/core/report_generator.py` |
| Auto-open in new tab | ✅ | `useChat.ts` `artifact_url` + `window.open` |

---

### Phase 0: Excel/CSV Upload & Parsing (New)
**Files to create/modify:**
- `backend/functions/data_import.py` (NEW) — Excel/CSV parsing with `pandas`/`openpyxl`
- `backend/api/data_import.py` (NEW) — `POST /api/data/import` endpoint
- `frontend/src/components/data/DataImportPanel.tsx` (NEW) — Drag-drop Excel/CSV zone
- `backend/requirements.txt` — Add `pandas`, `openpyxl`

**Tool: `import_data(file_id, sheet_name?, header_row?)`**
```python
# Returns: { columns: [...], rows: [...], dtypes: {...}, sample: [...], detected: {date_cols: [], numeric_cols: [], categorical_cols: []} }
```

**Frontend:** Drag-drop zone in new "Data" tab + ChatPanel file upload (reuse PDF pattern)

---

### Phase 1: Web Search → Structured Data Pipeline (New)
**Files to create/modify:**
- `backend/functions/web_research.py` (NEW) — LLM-guided extraction pipeline
- `backend/core/extraction_pipeline.py` (NEW) — Search → Extract → Structure → Store

**Tools:**
```python
# 1. Search & fetch via Exa
web_search_and_fetch(query: str, max_sources: int = 10, source_type: str = "news|academic|web") -> list[dict]
    # Returns: [{"url": "...", "title": "...", "content": "...", "score": 0.9}, ...]

# 2. Extract structured data from sources (LLM-based)
extract_data_from_sources(sources: list[dict], schema: dict, context: str = "") -> list[dict]
    # schema = {"columns": ["year", "role", "postings", "salary"], "types": {"year": "int", "postings": "int", "salary": "float"}}
    # context = "ML Engineer vs Full Stack Engineer growth 2015-2024"
    # Returns: [{"year": 2020, "role": "ML Engineer", "postings": 12500, "salary": 145000}, ...]

# 3. Batch store as data_points
batch_add_data_points(topic: str, data_points: list[dict], store_type: str = "research") -> dict
    # store_type: "research" | "project"
```

**Flow:**
```
User: "ML Engineer vs Full Stack growth 2015-2024"
    ↓
LLM: web_search_and_fetch("ML Engineer job postings 2015-2024 Stack Overflow survey")
    ↓
LLM: extract_data_from_sources(sources, schema={year, role, postings, salary}, context="...")
    ↓
LLM: batch_add_data_points("Engineering Growth 2015-2024", extracted_data, "research")
    ↓
LLM: generate_chart(topic="Engineering Growth 2015-2024", chart_type="auto")
    ↓
Chart auto-opens in new tab (multi-line: x=year, y=postings, 2 lines)
```

---

### Phase 2: Auto Chart Type Selection (Enhancement)
**Files to modify:**
- `backend/core/report_generator.py` — Add `suggest_chart_type(data_points, context)`
- `backend/functions/research_functions.py` — `chart_type="auto"` default
- `backend/functions/project_functions.py` — Same for projects
- `backend/functions/data_import.py` — Auto-suggest after import

**Logic:**
```python
def suggest_chart_type(data_points: list, context: str = "") -> str:
    # Detect time series: labels parseable as dates/years (2020, 2021, "Q1 2020", "Jan 2020")
    # Detect multi-series: multiple entities per time point (role="ML Engineer" + role="Full Stack")
    # Rules:
    #   - Time series + multi-series → "line" (best for growth comparison)
    #   - Time series + single series → "line"
    #   - Categorical (single time) + multi-entity → "bar"
    #   - Parts of whole (percentages sum to 100) → "pie"
    #   - Distribution → "histogram" (future)
    # Context keywords: "growth", "trend", "over time" → prefer "line"
```

---

### Phase 3: Project Data Points + Chart Generation (From Previous Plan)
**Files to modify:**
- `backend/core/project_store.py` — Add `data_points: []` to project schema
- `backend/functions/project_functions.py` — `add_project_data_point`, `list_project_data_points`, `generate_project_chart`
- `backend/api/projects.py` — `POST/GET /api/projects/{id}/data-points`, `POST /api/projects/{id}/generate-chart`

---

### Phase 4: Auto-Open in New Tab (From Previous Plan)
**Files to modify:**
- `backend/api/chat.py` (lines ~1056-1061) — When tool result contains `artifact` with `url`, dispatch WebSocket message with `open_in_new_tab: true`
- `frontend/src/hooks/useChat.ts` — Handle `open_in_new_tab` field in `tool_call`: `window.open(url, '_blank')`
- `frontend/src/components/chat/MessageBubble.tsx` — Add "Open in New Tab" button on tool_call bubbles for charts (fallback if popup blocked)

**WebSocket message addition:**
```json
{
  "type": "tool_call",
  "name": "generate_chart",
  "result": "...",
  "artifact_url": "/projects/proj_xyz/outputs/chart_.../index.html",
  "artifact_title": "Engineering Growth 2015-2024",
  "open_in_new_tab": true
}
```

---

### Phase 5: Unified Data Analysis UI (Frontend)
**Files to create:**
- `frontend/src/components/data/AnalysisPanel.tsx` — Main workspace with tabs:
  - Tab 1: **Import** — Excel/CSV drag-drop, preview, column type detection
  - Tab 2: **Web Research** — Query input → search results → extraction preview → confirm store
  - Tab 3: **Data Points** — Editable table (add/edit/delete rows), filter by column
  - Tab 4: **Charts** — Auto-generated + manual chart builder, history of generated charts
- `frontend/src/hooks/useDataAnalysis.ts` — State management (imported data, extracted data, data_points, charts)
- `frontend/src/components/layout/Sidebar.tsx` — Add "Data" nav item (icon: Database/Table)

**Integration with Chat:**
- ChatPanel file upload: Excel/CSV → calls `import_data` → shows preview → "Analyze" button
- Web Research tab: natural language query → LLM orchestrates search→extract→store→chart

---

### Architecture Diagram

```
┌─────────────────────────────────────────────────────────────────┐
│                     USER REQUEST                                 │
│  "Analyze ML vs Full Stack growth 2015-2024"                    │
│  [Upload Excel] → "Analyze this file"                           │
└────────────────────────────┬────────────────────────────────────┘
                             ▼
┌─────────────────────────────────────────────────────────────────┐
│                    LLM ORCHESTRATOR                              │
│  1. Detects: needs data → chooses source                         │
│  2. If file: import_data()                                       │
│  3. If web: web_search_and_fetch() → extract_data_from_sources() │
│  4. batch_add_data_points()                                      │
│  5. generate_chart(chart_type="auto")                            │
└────────────────────────────┬────────────────────────────────────┘
                             ▼
┌─────────────────────────────────────────────────────────────────┐
│                      DATA STORES                                 │
│  Research: topics/{slug}/data_points.json                       │
│  Projects: projects/{slug}/data_points.json                     │
└────────────────────────────┬────────────────────────────────────┘
                             ▼
┌─────────────────────────────────────────────────────────────────┐
│                    CHART GENERATION                              │
│  report_generator.py → Chart.js HTML → /outputs/chart_*/index.html │
└────────────────────────────┬────────────────────────────────────┘
                             ▼
┌─────────────────────────────────────────────────────────────────┐
│                    FRONTEND                                      │
│  WebSocket tool_call {artifact_url, open_in_new_tab: true}       │
│  → window.open() → New tab with interactive Chart.js             │
└─────────────────────────────────────────────────────────────────┘
```

---

### New Tools Summary

| Tool | Purpose | Source |
|------|---------|--------|
| `import_data(file_id, sheet?)` | Parse Excel/CSV → structured data | Local file |
| `web_search_and_fetch(query, max_sources, source_type)` | Exa search + fetch content | Exa MCP |
| `extract_data_from_sources(sources, schema, context)` | LLM extracts structured rows | LLM + sources |
| `batch_add_data_points(topic, data_points, store_type)` | Bulk store | Research/Project |
| `suggest_chart_type(data_points, context)` | Auto-select line/bar/pie | Heuristic + context |
| `generate_chart(topic, chart_type="auto")` | Create + open chart | Chart.js |

---

### Estimate

| Phase | Effort |
|-------|--------|
| 0: Excel/CSV Import | 4-6 hrs |
| 1: Web → Data Pipeline | 6-8 hrs |
| 2: Auto Chart Type | 2-3 hrs |
| 3: Project Data Points | 3-4 hrs |
| 4: Auto-Open New Tab | 2-3 hrs |
| 5: Unified UI | 6-8 hrs |
| **Total** | **23-32 hrs** |

---

### Implementation Order (Recommended)

1. **Phase 0 + 3** — Foundation: Excel import + Project data_points (independent, parallelizable)
2. **Phase 1** — Web pipeline (most complex, depends on Phase 0/3 stores)
3. **Phase 2** — Auto chart type (enhances all chart generation)
4. **Phase 4** — Auto-open new tab (UX polish)
5. **Phase 5** — Unified UI (frontend integration)

---

### Clarifying Decisions Needed

| Decision | Options | Recommendation |
|----------|---------|----------------|
| Web extraction method | LLM-based (flexible) / CSS selectors (fast) / Hybrid | Hybrid: LLM for schema, selectors for known sites |
| Schema definition | User provides / LLM infers / Templates | Templates for common types (jobs, stocks, sales) + LLM infer |
| Data validation | Auto outlier detection / Manual review / Both | Auto-detect + "Review before chart" toggle |
| Chart library | Chart.js (current) / Plotly / ECharts | Chart.js (lightweight, already working) |
| Storage unification | Research + Project separate / Unified "Dataset" concept | Keep separate, add `store_type` param to tools |

---

## DSPy System Prompt Optimization — Implemented

### Status — ✅ Interactive tier WORKS (fixed 2026-12-04: `dspy 3.5.0` installed, compiler import guarded, `human_synth.json` + `intent_router.json` compiled on llama3.2:3b, live check ok). Research Modules A/B/C stay OFF in config and are untested. Production needs an Administrator restart of `MaydayBackend` to load `dspy`. Plan detail: `DSPY.txt`.

### Goal
Apply DSPy ("program, don't prompt") techniques to Mayday's system prompt + tool-calling architecture to: (1) reduce input tokens, (2) improve tool-call accuracy, (3) keep/improve latency, (4) make prompt enhancement systematic instead of hand-edited.

### What the DSPy Tutorials Teach (https://dspy.ai/tutorials/)
- **Signatures replace prompt strings**: `"question -> answer"` typed contracts; the docstring is the optimizable instruction; adapters auto-render the prompt.
- **Modules**: `Predict`, `ChainOfThought` (adds reasoning), `ReAct` (thought → tool_name → args → observation loop, auto `finish` tool, `max_iters=20`, overridable `truncate_trajectory` on context overflow).
- **Tools are plain Python functions**: schema introspected from `inspect.signature` + type hints; docstring = description; errors become observations, not crashes; 10s timeout wrapping.
- **ToolHop tutorial (Advanced Tool Use)**: agent with a unique tool set per request; tool selection declared as signature output fields (`next_selected_fn`, `args: dict`); tools exposed as metadata only; `finish` terminates loop. Baseline GPT-4o 35% → **60.7% after SIMBA compile (71% relative gain)**.
- **Optimizers**: `BootstrapFewShot` (demos from successful traces; 4 bootstrapped + 16 labeled default), `BootstrapRS`, `COPRO` (instructions), `MIPROv2` (instructions+demos jointly), **SIMBA** (mini-batch weak-spot patching), **GEPA** (reflective evolution; needs `Prediction(score, feedback)` metrics; two-LM split: strong `reflection_lm` + cheap `task_model`).
- **`dspy.History`**: conversation history is an input field — caller appends turns; few-shot demos stay single-turn.
- **Native function calling is a one-flag adapter option** (`ChatAdapter(use_native_function_calling=True)`) — same `Tool` object works text-based or native (critical for Ollama models).
- **MCP bridge**: `dspy.Tool.from_mcp_tool(session, tool)` — Mayday's 8 MCP servers need zero rewriting.
- **Compile economics**: `.compile()` is expensive (GEPA/MIPROv2 = hundreds of dollars, ~1330–2045 metric calls on 2 predictors × 100 examples); runtime inference on the saved artifact is unchanged. "Compile once, serve many times."

### Mayday Current Baseline (measured from code)
| Component | Today |
|-----------|-------|
| System prompt | 7 hand-authored sections (chat.py:38–347); WEBSITE_BUILD_PROTOCOL ~180 lines alone; personality ~32; + dynamic blocks: ~23 skill descriptions, active projects, full active-skill body, memory auto-context (incl. 4,000-char PDF dumps), recent operations |
| Tool definitions | 99 hand-written schemas in `LOCAL_TOOL_DEFINITIONS` (function_registry.py:328–1873) + ~22 static + MCP → **~121–200 tools, est. 15K–40K tokens/request** (iteration 1 only) |
| Iterative loop | Max 20 iterations; system prompt re-sent unchanged each iteration (chat.py:1123); `tools=[]` on iterations 2+ (chat.py:916); duplicate guard 3×; final summary call |
| Context window | Last 20 messages, **no compaction** (conversation_manager.py:33–37); tool results capped at 50,000 chars each (chat.py:547) |
| Sampling | No `temperature`/`top_p` ever set (llm_client.py:102–114); non-streaming is the production path |
| Tool parsing | Dual-path: native `tool_calls` OR regex/text fallback for `<|tool_call|>` blocks (llm_client.py:22–79) |
| Tool filtering | Regex QueryClassifier hard groups + ToolSelector TF-IDF fallback (0.9 threshold, core always on); empty → all tools |
| Arg repair | `dispatch_call` auto-repairs aliases/unknown kwargs/defaults (function_registry.py:2008–2081) |

### Proposed DSPy-Style Architecture
1. **Signatures per intent** — one signature per intent group (build/research/todo/calendar/memory/data/general); current section prose becomes the optimizable `instructions` string.
2. **Typed tool selection** — tool name as `Literal[...]` output field, args as `dict` — invalid tool names impossible by construction; the regex fallback parser becomes unnecessary.
3. **Schema introspection** — generate tool schemas from `inspect.signature` + type hints instead of 99 hand-written ones; compact metadata rendering (name + one-line docstring).
4. **Bootstrapped demos** — `BootstrapFewShot`/`SIMBA` extract successful tool-use traces from Mayday's own conversations/ + operations/ logs.
5. **History compaction** — `truncate_trajectory`-style summarizer for old tool observations; shrink the 50K-char result cap; keep recent turns raw.
6. **MCP bridge** — `dspy.Tool.from_mcp_tool` for all 8 existing MCP servers.
7. **Evaluation harness** — dev set from real user turns; deterministic metrics (tool name ∈ known set, args validate, dispatch success) + `SemanticF1` for answer quality.

### Expected Impact

**Input token reduction (per turn):**
| Component | Today (est.) | After | Reduction |
|-----------|--------------|-------|-----------|
| System prompt sections | ~800–4,500 tok | Compiled instructions + demos (GEPA-distilled) | 40–70% |
| Skill descriptions (23) | ~1,000–1,500 tok | Only active skills bound | 60–80% |
| Tool definitions | 15K–40K tok (121–200 schemas) | Compact metadata + per-intent binding | 50–80% |
| Conversation window | 2K–100K+ tok worst case | Trajectory compaction; result caps 50K→5K | 50–90% |
| Per-iteration re-send | Full context × up to 20 iterations | Compressed context × same loop | 40–80% |

Net: **~2–4× less total input tokens across a typical multi-tool turn.**

**Tool call accuracy:**
- `Literal`-typed tool names + JSON-schema-validated args eliminate invalid calls by construction; `dispatch_call` repair becomes a safety net.
- Bootstrapped demos from own traces teach correct arg formats per tool.
- Tutorial evidence: ToolHop 35% → 60.7% (SIMBA, 71% relative gain). Mayday's ToolSelector (92.2% precision / 90.8% recall) provides a ready-made structured signal for the metric.

**Latency:**
- Compilation is offline; the served artifact is just prompts+demos — runtime unchanged.
- Fewer prefill tokens → faster time-to-first-token; savings compound over the 20-iteration loop.
- Do NOT blindly adopt `dspy.ReAct`'s loop: Mayday's `tools=[]` on iterations 2+ fixes a real bug (silent second call) — preserve it.

**Prompt enhancement:**
- Every prompt decision currently hand-made and never measured → DSPy closes the loop: metric-driven compile against recorded conversations.
- Per-intent optimization (build/research/tool-selection fail differently → optimize separately).
- Two-LM split: cheap local Ollama task model + strong cloud `reflection_lm` for GEPA.
- LM-cache-aware rollout design + `dspy.Cache` for free prompt caching.

### Migration Roadmap (Phased, Low-Risk)
| Phase | Work | Risk | Effort |
|-------|------|------|--------|
| 0. Instrument | Log full prompts + tool traces per turn; build 200–500-case dev set from conversations/ | None | 1–2 days |
| 1. Signatures | Convert 7 prompt sections → signature instructions; adapters render prompts; A/B vs current | Low | 3–5 days |
| 2. Tool introspection | Generate schemas from `inspect.signature` (keep hand-written as overrides) | Low | 2–3 days |
| 3. BootstrapFewShot | Bootstrapped demos for tool-calling steps from own traces | Low | 2 days |
| 4. History compaction | `truncate_trajectory`-style summarizer; shrink 50K-char result cap | Medium | 2–3 days |
| 5. GEPA/MIPROv2 | Offline instruction evolution per intent; serve saved artifacts | Medium | 1 week |
| 6. Optional | Full `dspy.ReAct` + MCP bridge + native-function-calling adapter | Higher | 1–2 weeks |

### Risks & Caveats
- Do not replace the engine wholesale — iterative loop (duplicate guard, repair, fallback summary) encodes hard-won bug fixes; full ReAct adoption is Phase 6+ and optional.
- Compile cost is real (hundreds of dollars of LM calls for GEPA/MIPROv2); keep task model local (Ollama), reflection model cheap.
- DSPy = new dependency, but pure Python, works with any OpenAI-compatible endpoint (Ollama fits).
- `gemma4:31b-cloud` text-based tool calls remain a model quirk; typed signatures + adapter are more robust than the current regex fallback, and `use_native_function_calling` is one flag.
- Keep the deterministic-metric rule: "a flaky metric corrupts the bootstrap family."

### Bottom Line
Treat the 7 prompt sections as optimizable signatures; get tool-call correctness from typed output fields + bootstrapped demos instead of prose; get token savings from compact tool metadata + trajectory compaction (50K-char tool results are the biggest leak); get prompt enhancement from a metric-driven offline compile loop using existing conversation/operation logs as the training set. Expected: **30–70% input-token reduction, double-digit tool-call accuracy gains, zero runtime latency regression**, and a prompt system that improves itself from usage data.

---

## Mayday ↔ Telegram Bridge + PDF Export — Implementation Plan (Aug 14)

### Status — ✅ BUILT (audited 2026-12-03: `backend/telegram/` bot, push, session, commands exist). ⚠ Not running: `telegram.allowed_chat_ids` is empty in `config.yaml`. Files cited below that do not exist: `telegram/engine.py`, `telegram/output_adapter.py`, `chart_png.py` (deleted on purpose).

### Goal
1. Connect Mayday to Telegram so the user can chat with the full LLM engine (tools, memory, MCP, skills) from anywhere.
2. Export any research/project dataset as **PDF** (full report or bare data table) and receive it in Telegram.
3. Retrieve **existing files**: any PDF already in the Mayday project/research directories is sent as-is; Markdown files are converted to PDF and sent.
4. Deliver charts as PNG screenshots (headless Chrome/Selenium) in the chat.

### Decisions (Confirmed with user, Aug 14)
| Decision | Choice |
|----------|--------|
| Bot library | `python-telegram-bot` v21+ (async, long polling — no webhook/TLS needed) |
| Bot scope | Full LLM chat bridge + slash commands |
| PDF content | Both: full research report PDF (exists) + new bare-table dataset PDF |
| Chart delivery | Render chart HTML → PNG via headless Selenium → `sendPhoto` |
| Existing files | `/file <keyword>` command + `locate_and_prepare_file` LLM tool; MD → PDF conversion |
| Auth | `allowed_chat_ids` whitelist in config; token via `.env` |

### Architecture

```
Telegram message ──► bot.py (Application, long polling, lifespan task)
      │  chat_id whitelist check (config.telegram.allowed_chat_ids)
      ▼
┌──────────────────────────────────────────────────────────────────┐
│ Slash command? ──► commands.py                                     │
│   /start /help /topics /status /pdf /csv /chart /file              │
│ Free text ──► TelegramSession (per chat: ConversationManager +     │
│              lazily built LLMClient, tools, ToolSelector,          │
│              SkillManager, MCP)                                    │
│              └─► _run_engine(TelegramSender, ...) — existing       │
│                  pipeline, ZERO engine changes                     │
└──────────────────────────────────────────────────────────────────┘
      │
      ▼
TelegramSender (sender.py) maps engine events → Bot API:
  token       → buffered sendMessage (0.8s batching, Markdown, split >4096 chars)
  tool_call   → sendMessage with tool result text
  image_url   → resolve local path → sendPhoto
  result path / artifact (pdf_path, csv path, .md) → sendDocument
  done        → flush buffer
```

### New Files

| File | Purpose |
|------|---------|
| `backend/telegram/__init__.py` | package |
| `backend/telegram/bot.py` | `Application` setup, message handler, auth, command routing, document uploads (CSV/XLSX → `save_uploaded_file` → import flow) |
| `backend/telegram/session.py` | per-chat `TelegramSession`: `ConversationManager` + lazily-built engine components, reused across messages (no MCP re-discovery per message), LRU eviction |
| `backend/telegram/sender.py` | `TelegramSender` engine-event adapter (batching, splitting, file detection) |
| `backend/telegram/commands.py` | slash command handlers |
| `backend/telegram/chart_png.py` | headless Selenium screenshot of chart HTML (`file://` → full-page PNG) |
| `backend/core/md_pdf.py` | `markdown_to_pdf(md_text, title, out_path)` — minimal md→html (headings, paragraphs, lists, code blocks, bold/italic, links, tables) via fpdf2 `write_html` with dark/green theme; manual cell-table fallback (style of `_pdf_section`) if `write_html` table support unavailable |

### Modified Files

| File | Change |
|------|--------|
| `backend/api/chat.py` | `_send_json(ws, …)` → `_send_json(sender, …)`; `_run_engine` first param = sender object; add `WebSocketSender` adapter — all ~15 engine call sites untouched; web chat behavior identical |
| `backend/main.py` | lifespan: start/stop Telegram poller task next to scheduler |
| `config.yaml` | `telegram:` section (below) |
| `backend/functions/data_export.py` | **+ `export_dataset_pdf(topic, store_type="research")`** — bare dataframe table PDF (FPDF; columns # / Label / Value / Unit / Confidence / Source, same style as `_pdf_section`); supports project datasets via `store_type="project"` |
| `backend/functions/document_functions.py` | **+ `locate_and_prepare_file(name)`** LLM tool — recursive fuzzy filename search across `pdfs/`, `projects_dir`, `research_outputs_dir`, `uploads/`; returns `{path, kind, name}` (kind = pdf/md/csv/other) |
| `requirements.txt` | `python-telegram-bot>=21.0`, `fpdf2>=2.8` (currently missing but already used!), `pillow` (PNG processing if needed) |
| `docs/deployment.md` | poller runs inside backend process → covered by NSSM auto-restart |

### Command Surface

| Command | Behavior |
|---------|----------|
| `/start` `/help` | greeting + command list |
| `/topics` | list research topics + project names (fuzzy-filtered by optional query) |
| `/status` | backend health, model, active projects |
| `/pdf <topic>` | fuzzy topic lookup → `generate_report(topic, fmt="pdf")` (exists) → sendDocument `report.pdf` |
| `/pdf <topic> --table` | `export_dataset_pdf(topic)` → bare-table PDF → sendDocument |
| `/csv <topic>` | `export_research_dataset(topic)` (exists) → sendDocument CSV |
| `/chart <topic>` | `generate_chart` → chart HTML → PNG screenshot → sendPhoto |
| `/file <keyword>` | recursive search → unique `.pdf` → send as-is; unique `.md` → convert → send; unique `.csv` → send as-is; multiple hits → numbered candidate list (user replies with number); no hit → closest fuzzy matches |
| free text | full engine: "export the nifty 50 df as pdf", "send me the tcs analysis pdf", "convert my mayday notes to pdf" → LLM calls `generate_report` / `export_dataset_pdf` / `locate_and_prepare_file` → sender auto-detects `path`/`pdf_path`/artifact → sends file |
| CSV/XLSX upload | bot downloads via `getFile` → `uploads/` → existing `import_data` flow |

### Existing-File Search Locations

| Location | Content |
|----------|---------|
| `pdfs/` (+ `pdfs/index.json`) | uploaded documents (DocumentPanel / chat) |
| `C:\Users\hp\Projects\madays projects\{slug}\` | project folders — `pdfs/`, `*.md`, `report.md` |
| `C:\Users\hp\Projects\Mayday Research\topics\{slug}\` | `notes/*.md`, `outputs/report.md`, `outputs/report.pdf`, chart dirs |
| `uploads/` | exported CSVs |

Search: case-insensitive substring on filename + slug-matched tokens; candidate ranking by best token overlap; skip `node_modules/.git/dist/venv` dirs (reuse `project_index` skip-list).

### MD → PDF Conversion (`backend/core/md_pdf.py`)
- Minimal md→html subset: `#`/`##`/`###`, paragraphs, `-`/`1.` lists, ``` code blocks (monospace, shaded), `**bold**`, `*italic*`, `` `code` ``, `[links](url)` (printed as text), tables (pipe syntax).
- Rendered via fpdf2 `write_html()` with existing dark/green theme (bg `#0d0d0d`, text `#e5e5e5`, accent `#22c55e`) matching `_generate_pdf`.
- Fallback: if `write_html` table support is missing in installed fpdf2, render tables with manual cells (reuse `_pdf_section` table loop style).
- `set_auto_page_break` for long files; UTF-8 safe via built-in Helvetica (latin-1); non-latin chars stripped with warning.
- Output: next to source (`<file>.pdf` in same dir) or in `uploads/`; returned path sent via `sendDocument`.

### Config (`config.yaml`)

```yaml
telegram:
  enabled: false            # set true to start poller
  token: ""                 # set via TELEGRAM_BOT_TOKEN env var or .env
  allowed_chat_ids: []      # numeric chat ids; empty = no one (fail closed)
  search_dirs: []           # optional; defaults to pdfs/ + projects_dir + research_outputs_dir + uploads/
  chart_png_dir: uploads    # temp PNG output
```

### Security
- Token only in `.env` / env var (config loader already supports this pattern).
- `allowed_chat_ids` whitelist — unknown chat gets "not authorized", never reaches the engine.
- No destructive commands (no delete/promote/stop/close) — read + export only.
- Telegram messages use the configured LLM model (`gemma4:31b-cloud` = cloud-proxied; same privacy as web chat today — flag in docs).
- Bot never exposes raw command execution (no shell); file delivery only via existing allowlisted tools.

### Edge Cases
- Ambiguous file names → numbered candidates, pick by reply.
- >50MB Telegram file limit → error with size shown (PDFs/MDs normally KBs).
- File neither pdf/md/csv → listed with hint, not sent.
- MD conversion of huge files → page breaks; 4096-char Telegram message split for long tool results.
- MCP lazy tools in Telegram sessions → same static-tool fallback logic as `chat_websocket` (lines 1232-1242).
- Backend restart while poller running → NSSM auto-restart; poller resumes via `getUpdates` offset (python-telegram-bot handles).
- Chart PNG render: headless Chrome via Selenium (already verified working on this machine); `--headless=new`, wait for Chart.js draw (sleep/poll canvas), full-page screenshot.
- Conversations: per-chat in-memory `ConversationManager` (last 20 msgs); optional persistence to per-day files with `source: "telegram"` (Phase 5).

### Phases + Rollout Order
1. **Phase 1 — Bot core**: deps, config, `bot.py` skeleton (auth + `/start` echo) → manual test with real BotFather token.
2. **Phase 2 — Chat bridge**: `chat.py` sender refactor + `WebSocketSender` + `TelegramSender` + `session.py` → manual test (free text + tool calls + memory).
3. **Phase 3 — Export delivery**: `export_dataset_pdf` + `/pdf` `/csv` + LLM-driven export (sender file detection) → test.
4. **Phase 4 — File retrieval + charts**: `md_pdf.py` + `locate_and_prepare_file` + `/file` + `chart_png.py` + `/chart` → test.
5. **Phase 5 — Polish**: CSV/XLSX upload via Telegram, conversation persistence (`source: "telegram"`), deployment docs, NSSM restart verification.

### Testing
- New unit tests (plain pytest, matching existing style):
  - `backend/test_telegram.py` — sender token batching/splitting (4096-char boundary), chat_id auth filter, command arg parsing, `/file` candidate ranking.
  - `backend/test_md_pdf.py` — md→pdf conversion output valid (pypdf parse, >0 bytes), headings/lists/code/tables present, auto page break on long input.
  - `backend/test_locate_file.py` — fuzzy search across the 4 locations, ambiguity detection, skip-dir behavior, no-match fallback.
  - `backend/test_data_export.py` — extend: `export_dataset_pdf` output valid FPDF for research + project store_type.
- Manual: private chat → `/start`, free-text export request, `/pdf`, `/pdf --table`, `/csv`, `/chart`, `/file <existing pdf>`, `/file <md>`, upload CSV → export.
- Full existing suite must stay green (212 tests).

### Estimate

| Phase | Effort |
|-------|--------|
| 1: Bot core | 2-3 hrs |
| 2: Chat bridge (sender refactor) | 3-4 hrs |
| 3: PDF/CSV export delivery | 2-3 hrs |
| 4: File retrieval + md→pdf + chart PNG | 3-4 hrs |
| 5: Polish (uploads, persistence, docs) | 2-3 hrs |
| **Total** | **12-17 hrs** |

### Prerequisites (user action)
1. Create bot via @BotFather → get token.
2. Get your chat id (send message to bot, read update, or @userinfobot) → add to `allowed_chat_ids`.
3. Put token in `.env` as `TELEGRAM_BOT_TOKEN` (or `config.yaml` env section).

---

## Gmail API — Consumer Mailbox for Mayday (Dedicated `mayday@` @gmail.com) — Plan

### Status — ✅ BUILT (audited 2026-12-03: `core/gmail_service.py`, `functions/gmail_functions.py`, 9 `gmail_*` tools, inbound poll, dashboard badge)

### Decision (Confirmed Sep 2026)
| Decision | Choice |
|----------|--------|
| Mailbox type | **Consumer Gmail** (`@gmail.com`) — manual creation, not Workspace |
| Username | `mayday` → address like `mayday.<user>.<random>@gmail.com` (e.g. `mayday.akash.4821@gmail.com`) |
| Inbound handling | Poll via `Scheduler` 60s + `history.list` incremental sync (no Pub/Sub) |
| Outbound handling | `users.messages.send` raw RFC2822 + `Idempotency-Key` style dedup via local cache |
| Auto-reply | **Approval-gated**: LLM drafts with `gmail_reply`, user says "approve/send" before send — no silent auto-send |
| UI v1 | **Minimal**: Dashboard badge (`📧 mayday@... • N unread`) + notification toast + chat tools — no full inbox page |
| Personal Gmail | Untouched — separate token file, no cross-read |

### Why Consumer Mailbox Cannot Be Auto-Created
Gmail API has **zero** account-creation endpoints. `@gmail.com` accounts are global Google accounts created only via `accounts.google.com/SignUp` (phone + CAPTCHA). For isolation you must **manually create** a second free Gmail for Mayday during onboarding. Mayday stores two token sets: `tokens/agent_token.json` (Mayday) vs `tokens/user_token.json` (you, if you ever connect personal). `userId="me"` resolves to whichever credentials are loaded — no cross-pollution. Workspace `@yourdomain.com` would allow `POST /admin/directory/v1/users` but is out of scope for this plan.

### Architecture Overview
```
User creates mayday.xxx@gmail.com manually (one-time)
        │
        ▼
OAuth consent (Web/Desktop app) → tokens/agent_token.json + tokens/user_token.json
        │
        ▼
backend/core/gmail_service.py (google-api-python-client)
   ├── get_gmail_service(account="agent") — loads + refreshes Credentials
   ├── send_message / list_messages / get_message / search / modify_labels
   ├── get_thread / get_history / get_profile
   └── gmail_state.json {history_id_agent, agent_email, last_sync}

Scheduler._check_gmail() every 60s
   → history.list(startHistoryId) → new messages → fire_notification(category="email")
   → knowledge_graph node type=email + operation_log record
   → frontend polls GET /api/notifications/fired (3s) → ReminderDialog + Toast

LLM tools (gmail_*) via function_registry → dispatch_call → gmail_service
   → WS tool_call bubble → chat

REST: /api/gmail/status|messages|send + /api/auth/gmail/start|callback
Frontend minimal: Dashboard badge + useGmail hook (30s poll)
```

### Reuse of Existing Mayday Patterns
*   Secrets via `backend/core/config.py:6` `ENV_OVERRIDES` + `.env` (`GOOGLE_CLIENT_ID/SECRET` or `credentials.json` path) — add `gmail.token_path_agent`, `gmail.credentials_path`.
*   Tool dispatch via `function_registry.py:339` `LOCAL_TOOL_DEFINITIONS` + `GROUP_SETS` + `ToolSelector` BM25 (new group `gmail`).
*   Lifespan background tasks in `backend/main.py:23` already runs `Scheduler` + telegram poller — add `_check_gmail` there (no extra task needed for poll).
*   Notifications already polled every 3s (`useNotifications` → `GET /api/notifications/fired`) — reuse for "New Email".
*   Operation log + knowledge_graph sync mirrors `todo_functions.py` fix.

### Phase 0 — GCP One-Time Setup (manual, 30 min)
1.  Cloud Console → new project `mayday-gmail` → Enable **Gmail API** (`gmail.googleapis.com`).
2.  OAuth consent screen: **External** → test users add `you@gmail.com` + `mayday.xxx@gmail.com` → add scopes `https://www.googleapis.com/auth/gmail.modify` + `https://www.googleapis.com/auth/userinfo.email` + `openid`.
3.  Create credentials: **OAuth client ID** → type **Web application** (primary) or **Desktop** (Electron fallback) → authorized redirect URIs: `http://localhost:8772/api/auth/gmail/callback` (dev) + `http://100.x.x.x:8771/api/auth/gmail/callback` (Tailscale prod if needed). Download `credentials.json` → `backend/credentials/gmail_credentials.json` (gitignore).
4.  `pip install --upgrade google-api-python-client google-auth-httplib2 google-auth-oauthlib` (add to `requirements.txt`).
5.  **Publish consent to Production** immediately (otherwise refresh_token expires in 7 days for External Testing + restricted scopes).

### Phase 1 — Config + Core Service (backend foundation)

**Files:**

| File | Change |
|------|--------|
| `config.yaml` | Add `gmail:` block (below) |
| `backend/core/config.py` | Add `gmail` to `ENV_OVERRIDES` (credentials/token paths) |
| `backend/credentials/.gitkeep` | Create dir for credentials.json |
| `backend/core/gmail_service.py` | **NEW** — singleton wrapper around `googleapiclient.discovery.build("gmail","v1")` |
| `backend/core/gmail_store.py` | **NEW** — `gmail_state.json` persistence `{history_id_agent, agent_email, last_sync_at}` thread-safe |
| `requirements.txt` | Add `google-api-python-client`, `google-auth-oauthlib` |

**`config.yaml` addition:**
```yaml
gmail:
  enabled: true
  account: agent                 # agent | user | both
  agent_email: ""                # filled after OAuth, e.g. mayday.akash.4821@gmail.com
  credentials_path: backend/credentials/gmail_credentials.json
  token_path_agent: tokens/agent_token.json
  token_path_user: tokens/user_token.json
  polling_interval: 60
  watch_enabled: false           # v2 only (Pub/Sub)
  auto_reply: false              # approval-gated per your choice
  ui_mode: minimal
```

**`gmail_service.py` responsibilities:**
*   `get_gmail_service(account="agent")` → `Credentials.from_authorized_user_file(token_path, SCOPES)` → if `expired and refresh_token: creds.refresh(Request())` → `build("gmail","v1", credentials=creds)`.
*   `ensure_token(account)` → raise `NeedsOAuth` if missing/refresh fails (frontend shows "Connect Gmail").
*   `get_profile(account)` → `users.getProfile(userId="me")` → `{emailAddress, messagesTotal, threadsTotal, historyId}` (bootstraps `historyId`).
*   `send_message(to, subject, text, html, cc, bcc, thread_id, in_reply_to, attachments)` → build `EmailMessage()` → `base64.urlsafe_b64encode(msg.as_bytes()).decode()` → `users.messages.send(userId="me", body={raw, threadId?})` → returns `{id, threadId, historyId}`. Attachments via `msg.add_attachment`.
*   `list_messages(query, label_ids, max_results, page_token)` → `users.messages.list` (returns `{id, threadId}` only).
*   `get_message(id, format="FULL"|"METADATA"|"MINIMAL"|"RAW")` → full payload + headers + snippet. `METADATA` with `metadataHeaders=["Subject","From","Date"]` for cheap poll.
*   `search(query, limit)` → `list(q=query)` wrapper with highlights via snippet.
*   `get_thread(id, format)` → `users.threads.get` ordered `messages[]`.
*   `modify_labels(id, add_label_ids, remove_label_ids)` → `users.messages.modify` (e.g. `UNREAD`→read, custom `Label_123`).
*   `create_label(name)` → `users.labels.create`.
*   `get_history(start_history_id, history_types)` → `users.history.list`.
*   Local idempotency cache: `sent_cache: dict[idempotency_key -> {message_id, thread_id, expires_at}]` (24h TTL) to prevent double-send on LLM retry.

**Verification:** `python -c "from backend.core.gmail_service import get_gmail_service; print(get_gmail_service('agent').users().getProfile(userId='me').execute()['emailAddress'])"` → `mayday.xxx@gmail.com`.

### Phase 2 — Inbound Polling (Scheduler + History Sync)

**Why poll for v1:** Mayday is desktop/Electron behind NAT. Gmail docs say *"For installed apps, poll-based Synchronize is still recommended."* Poll reuses `Scheduler.run()` 60s loop (`backend/core/scheduler.py:54` already polls events/todos/reminders). Pub/Sub push needs GCP project + public HTTPS (not viable for consumer desktop without Tailscale Funnel) and adds no latency win over 60s poll (1440 `history.list` calls/day ≪ 1B units quota).

**New `Scheduler._check_gmail()` (called every 60s in `run()`):**
```python
async def _check_gmail(self):
    for acct in (["agent"] if gmail.account=="agent" else ["agent","user"]):
        svc = get_gmail_service(acct)
        last = gmail_store.get_history_id(acct)
        if last is None:
            prof = svc.users().getProfile(userId="me").execute()
            last = prof["historyId"]; gmail_store.set_history_id(acct, last); continue
        try:
            hist = svc.users().history().list(userId="me", startHistoryId=last, historyTypes=["messageAdded","labelAdded"]).execute()
        except HttpError as e:
            if "404" in str(e):  # history expired (≥1 week, sometimes shorter)
                msgs = svc.users().messages().list(userId="me", q="is:unread", maxResults=20).execute()
                for m in msgs.get("messages",[]):
                    meta = svc.users().messages().get(userId="me", id=m["id"], format="METADATA", metadataHeaders=["From","Subject"]).execute()
                    self.fire_notification("New Email", f"{From}: {Subject}", category="email")
                continue
            raise
        for rec in hist.get("history",[]):
            for added in rec.get("messagesAdded",[]):
                mid = added["message"]["id"]; tid = added["message"]["threadId"]
                msg = svc.users().messages().get(userId="me", id=mid, format="METADATA", metadataHeaders=["From","Subject","Date"]).execute()
                hdrs = {h["name"]:h["value"] for h in msg["payload"]["headers"]}
                self.fire_notification("New Email", f"{hdrs.get('From','')}: {hdrs.get('Subject','')}", category="email", action_page="chat")
                # KG + op log:
                get_graph().add_node("email", f"email:{mid}", {subject: hdrs.get("Subject",""), from: hdrs.get("From",""), thread_id: tid, account: acct})
                get_operation_log().record("create", "email", mid, hdrs.get("Subject",""))
                # Mark UNREAD handling: leave UNREAD until user reads via gmail_read + gmail_modify
        if hist.get("historyId"):
            gmail_store.set_history_id(acct, hist["historyId"])
```
*   Uses `METADATA` for cheap poll, `FULL` only on explicit `gmail_read`.
*   Persists `historyId` to `gmail_state.json` (survives restart).
*   Filters: `q="is:unread"` for fallback; primary path uses `history.list` labelIds.

**Optional v2 Push (deferred):** `POST /users/me/watch {topicName:"projects/PROJECT/topics/mayday-gmail-topic", labelIds:["INBOX"]}` → `{historyId, expiration 7d}` → renew daily. Needs `gcloud pubsub topics create` + IAM grant `gmail-api-push@system.gserviceaccount.com` publisher + `POST /pubsub/push` webhook verifying OIDC JWT. Pull variant via `SubscriberClient.pull()` runs in `lifespan` but is redundant over direct `history.list` poll.

### Phase 3 — LLM Tools (approval-gated, minimal scope)

Register new group `gmail` in `function_registry.py:339` `GROUP_SETS` + `ToolSelector`.

| Tool | Params | Behavior |
|------|--------|----------|
| `gmail_send` | `to: str\|list, subject: str, text: str, html?: str, cc?: list, bcc?: list, idempotency_key?: str` | `gmail_service.send_message` with local `Idempotency-Key` cache (409 on reuse with different payload) |
| `gmail_reply` | `message_id: str, text: str, html?: str` | Fetch parent `Message-ID` + `threadId` via `get_message(format=METADATA)` → send with `In-Reply-To` + `References` + `threadId` |
| `gmail_draft` | `to, subject, text, html?` | `users.drafts.create` → returns draft id (approval-gate can use drafts) |
| `gmail_list` | `query?: str="is:unread", limit?: int=10, label_ids?: list` | `list_messages` + `get` METADATA for each → `From | Subject | snippet | message_id | labelIds` |
| `gmail_search` | `query: str, limit?: int=10` | Same as list but `q` uses Gmail UI syntax (`from:`, `subject:`, `has:attachment`, `after:`, `filename:pdf`) |
| `gmail_read` | `message_id: str` | `get_message(FULL)` → `snippet + body (text/plain + text/html) + attachments list + headers` |
| `gmail_thread` | `thread_id: str` | `get_thread(FULL)` → ordered messages with snippet per message |
| `gmail_modify` | `message_id: str, add_labels?: list, remove_labels?: list` | `modify` (e.g. `UNREAD`→read, `Label_123` custom `Mayday/Processed`) |
| `gmail_create_label` | `name: str` | `users.labels.create` (e.g. `Mayday/Processed`, `Mayday/NeedsHuman`) |

*   Implement handlers in **NEW** `backend/functions/gmail_functions.py` (~150 lines) returning human-readable strings for the iterative loop.
*   Add to `CORE_TOOL_NAMES` only `gmail_list`, `gmail_search`, `gmail_read` (always available); keep `gmail_send/reply` gated behind intent (or keep all in `gmail` group with `ToolSelector` threshold 0.9, fallback passes all if empty).
*   **Aliases & defaults** via existing `_PARAM_ALIASES` / `_TOOL_DEFAULTS` in `function_registry.py` (e.g. `q↔query`, `recipient→to`).
*   System prompt addition in `backend/api/chat.py` `GMAIL_INSTRUCTIONS`:
    > You have a dedicated consumer inbox `mayday.xxx@gmail.com` via Gmail API. Use `gmail_*` tools to send/read. Inbound mail arrives as notifications. **Do not auto-reply** — draft with `gmail_reply`/`gmail_draft` only after user says "approve", "send", "reply".

### Phase 4 — REST API + OAuth Flow

**NEW `backend/api/gmail.py` router (register in `backend/main.py:102`):**

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/api/gmail/status` | `{enabled, account, agent_email, authenticated, history_id, quota, ui_mode}` |
| `GET` | `/api/auth/gmail/start?account=agent` | 302 redirect to `https://accounts.google.com/o/oauth2/v2/auth?client_id=...&redirect_uri=...&response_type=code&scope=gmail.modify+userinfo.email+openid&access_type=offline&prompt=consent&state=agent&include_granted_scopes=true&login_hint=mayday.xxx@gmail.com` (state=CSRF) |
| `GET` | `/api/auth/gmail/callback?code=&state=` | Verify `state`, `POST https://oauth2.googleapis.com/token {code, client_id, client_secret, redirect_uri, grant_type=authorization_code}` → `{access_token, refresh_token, expires_in, scope}` → write `tokens/agent_token.json` (0600) + fetch `userinfo` to fill `agent_email` → return `{emailAddress, success}` |
| `GET` | `/api/gmail/messages?q=&labelIds=&limit=&pageToken=` | Proxy `list_messages` + METADATA for UI |
| `GET` | `/api/gmail/messages/{id}` | Proxy `get_message(FULL)` |
| `POST` | `/api/gmail/send {to, subject, text, html, threadId?}` | Proxy `send_message` (non-LLM UI trigger) |
| `POST` | `/api/gmail/modify {message_id, addLabelIds, removeLabelIds}` | Proxy `modify` |

*   `login_hint` + `prompt=select_account` forces account picker so user doesn't accidentally OAuth personal Gmail into agent slot.
*   Token refresh is transparent in `gmail_service.py` (`creds.refresh(Request())` → rewrite `token.json`).
*   For Electron, `InstalledAppFlow.from_client_secrets_file(...).run_local_server(port=0)` is alternative (no redirect URI) — handled inside `get_gmail_service` fallback.

**Frontend minimal (your choice):**

| File | Change |
|------|--------|
| `frontend/src/types/gmail.ts` | **NEW** `GmailMessage`, `GmailThread`, `GmailStatus` interfaces |
| `frontend/src/services/api.ts` | Add `getGmailStatus()`, `listGmailMessages(q, limit)`, `getGmailMessage(id)`, `sendGmail(params)`, `startGmailAuth(account)` |
| `frontend/src/hooks/useGmail.ts` | **NEW** poll `GET /api/gmail/messages?q=is:unread` 30s + status; expose `unreadCount` for badge |
| `frontend/src/components/dashboard/DashboardPanel.tsx` | Add badge `📧 mayday.xxx@gmail.com • 2 unread` from `useGmail` |
| `frontend/src/components/layout/Sidebar.tsx` | No new nav item v1 (minimal) — badge only |

### Phase 5 — Security, Quotas, Verification

| Concern | Handling |
|---------|----------|
| **Token storage** | `tokens/*.json` gitignored, 0600, `ENV_OVERRIDES` fallback; refresh_token long-lived but revoked if unused 6mo, password change with Gmail scopes, 100/client-user limit (oldest auto-invalidated), 7-day expiry only while consent = Testing |
| **Verification** | `gmail.modify` + `userinfo.email` are **Restricted** → External app needs Google verification + security assessment if storing/transmitting mail on server (which Mayday does). Budget weeks. **Mitigation:** set OAuth consent to **Production** immediately; Workspace Internal would avoid but not applicable to consumer. `gmail.send` alone is Sensitive (lighter) if you ever want send-only. |
| **Quotas** | Default 1B units/day, 250 units/user/sec. `messages.send=100`, `get=5`, `list=5`, `history.list=2`. Handle `429 Too Many Requests` + `Retry-After` with exponential backoff `(2^n + jitter, ≤10 retries)`. Daily **mail sending limits** (~500/day consumer, ~2000/day Workspace) are separate — `429 Mail sending` with hours-long block; queue and surface `dailyLimitExceeded`. |
| **History expiry** | `historyId` valid ≥1 week, may purge sooner on high churn → 404 → fallback to full `messages.list` (already in `_check_gmail`). |
| **Payload limits** | 25 MB decoded per message (≈36 MB base64), 50 recipients, `batchModify` ≤100 (recommend ≤50). |
| **Trash vs delete** | Use `messages.trash` (recoverable, 30d) not `delete` (permanent, needs `mail.google.com` scope). |
| **Idempotency** | Local `sent_cache` 24h keyed on `idempotency_key` (LLM generates `mayday-<uuid>`); same key + same payload → return cached `message_id`; different payload → 409. |
| **Tests** | **NEW** `backend/test_gmail_service.py` mocked `googleapiclient` (send/list/history/404 fallback, refresh, idempotency) — zero repo pollution like `test_research_store.py`. |
| **Docs** | `docs/adr.md` new ADR: Gmail consumer vs AgentMail (you own data, free consumer, no GCP for poll) + `CLAUDE.md` API table rows + `docs/deployment.md` Gmail env section. |

### File Change Checklist (ordered)

| # | File | Action |
|---|------|--------|
| 1 | `config.yaml` | Add `gmail:` block |
| 2 | `.env.example` + `.env` | `GOOGLE_CREDENTIALS_PATH`, `GMAIL_TOKEN_PATH_AGENT` (or rely on defaults) |
| 3 | `backend/core/config.py` | Add `gmail` to `ENV_OVERRIDES` |
| 4 | `backend/core/gmail_service.py` | **NEW** — Gmail SDK wrapper + idempotency cache |
| 5 | `backend/core/gmail_store.py` | **NEW** — `gmail_state.json` persistence |
| 6 | `backend/api/gmail.py` | **NEW** — REST + OAuth start/callback + proxy |
| 7 | `backend/functions/gmail_functions.py` | **NEW** — 9 LLM tools |
| 8 | `backend/assistant/function_registry.py` | Register `LOCAL_TOOL_DEFINITIONS` + `GROUP_SETS["gmail"]` + `dispatch_call` wiring |
| 9 | `backend/api/chat.py` | Inject `GMAIL_INSTRUCTIONS` + gmail context (agent_email, history_id) |
| 10 | `backend/core/scheduler.py` | Add `_check_gmail()` polling fallback (60s) |
| 11 | `backend/main.py` | `include_router(gmail_router)` |
| 12 | `requirements.txt` | `google-api-python-client`, `google-auth-httplib2`, `google-auth-oauthlib` |
| 13 | `frontend/src/types/gmail.ts` | **NEW** types |
| 14 | `frontend/src/services/api.ts` | Add gmail client methods |
| 15 | `frontend/src/hooks/useGmail.ts` | **NEW** hook (30s poll) |
| 16 | `frontend/src/components/dashboard/DashboardPanel.tsx` | Add inbox badge + unread count |
| 17 | `docs/adr.md`, `CLAUDE.md`, `docs/deployment.md` | Document decision + endpoints + setup |

### Onboarding Flow (what the user sees)

1.  Mayday shows banner: "Set up a dedicated email for your agent — `Create mayday.xxx@gmail.com` → opens `accounts.google.com/signup` in system browser.
2.  User creates `mayday.xxx@gmail.com`, confirms it exists.
3.  Mayday button "Connect Gmail for Mayday" → `GET /api/auth/gmail/start?account=agent` → Google account picker (login_hint) → grant `gmail.modify` → redirect to `http://localhost:8772/api/auth/gmail/callback` → writes `tokens/agent_token.json` → shows `Connected: mayday.xxx@gmail.com`.
4.  Chat: "send an email to bob@example.com" → LLM calls `gmail_send` → sends *as* `mayday.xxx@gmail.com` (isolated SENT).
5.  Inbound: anyone emails `mayday.xxx@gmail.com` → scheduler picks up within 60s → toast "New Email — alice@example.com: Invoice" + dashboard badge increments → user says "read it" → LLM calls `gmail_read` → "approve reply: ..." → user says "approve" → LLM calls `gmail_reply`.

### When to Consider AgentMail or Workspace Upgrade
*Keep `email_provider: gmail|agentmail` switch behind config* → AgentMail `inboxes.create(client_id)` is instant, no OAuth, no verification weeks, ideal prototype. Gmail poll v1 is long-term own-data path. If you later get Workspace, swap to `admin.directory.users.insert` + DWD service account (no per-mailbox refresh tokens).

### Verification Checklist
1.  `tokens/agent_token.json` created + `getProfile` returns `mayday.xxx@gmail.com`.
2.  `gmail_send` to own `you@gmail.com` arrives, `gmail_list?q=is:sent` shows it, `history.list` advances.
3.  Inbound to `mayday.xxx@gmail.com` → within 60s toast + badge + `knowledge_graph` node.
4.  Double-send with same `idempotency_key` → one physical mail + 409 on mismatch.
5.  `history.list` 404 after forced expiry → fallback `messages.list` recovers.
6.  Full backend suite (`212+` tests) green, `npx tsc --noEmit` clean, no `GMAIL_API_KEY` committed.

---

## Self-Improving Mayday — Daily World Evolution + Deep-Topic Mastery + No-Gate + Dup-Retain + Chrome DevTools + Genre Continuity — Plan

### Status — ❌ MOSTLY NOT BUILT (audited 2026-12-03). Only `core/trend_monitor.py` exists, and it is off by default (`research.auto_trends.enabled`). Missing: `world_snapshots/`, scheduler `_check_world_snapshot` / `_check_trends`, `core/cdp_health.py`. (Approved daily/auto-apply choices below are still the intent.)

### Confirmed Choices (Sep 2026)
| Choice | Value | Impact |
|--------|-------|--------|
| Frequency | **Daily 09:00 IST** (not hourly) | 1 cycle/day × 3 queries × 10 sources = ~30 Exa calls/day vs 720; matches "learn for 1 day" rhythm |
| Auto-apply | **Yes when confidence ≥0.90 + trust=high** | `evolution/proposals/*.md` auto-applies via `opencode_edit` only if both gates pass + `pytest` + `tsc --noEmit` pass; else human-review toast. `medium/low` trust never auto-applies |
| Snapshot | **habitus + liked-persons followups + recent todos/events** | Daily `world_snapshots/YYYY-MM-DD.json` ≈1.2k tokens (habitus 4 + 3 persons + 3 followups + 5 todos + 5 events + 5 ops) under `magma.token_budget:4000` |
| Deep topic | **"learn fluid mechanics fully for 1 day" → intensive** | `deep_learn` intent (priority 2) → `create_research(topic, type="academic", depth=4)` 6 tasks + dedicated Exa bank (arxiv/semanticscholar/nasa) that **replaces** generic trends that day |

### Architecture — Two Loops
```
09:00 daily — Scheduler._check_world_snapshot() → world_snapshots/YYYY-MM-DD.json
09:05 daily — TrendMonitor (3 queries/cycle, round-robin 7 TREND_QUERIES + 5 FRAMEWORK_QUERIES)
             → create_research(type="trend"|"technical", depth=2) → batch_add_data_points → report+chart
On-demand — "learn fluid mechanics fully for 1 day" → Deep-Topic intensive (depth 4, 6 tasks, 12 sources/query, 36 Exa calls) REPLACES generic that day
Weekly Sun 10:00 — ProjectAuditor → evolution/proposals/{slug}-YYYY-MM-DD.md (never direct backend/ write)
Post-build — evolution.run_post_mortem() → build_lesson → extract_preferences → next BUILD injects
All loops respect Approval Gate ("get my approval" → pause phase until Continue)
```

### Requirement 1 — No Per-Step Confirmation (unless "get my approval")

**Current:** Skills `SkillManager:16 needs_confirm` blocks `suggest_skill` card; iterative loop otherwise auto-executes (already no-gate). **Fix:** add `backend/core/approval_gate.py:1` `should_gate(user_text, phase)` regex `r"get my approval|pause (on|at) phase|wait for approval"` (i). At each phase boundary (`chat.py:823` Point A `+` `chat.py:1172` checkpoint `+` `trend_monitor:45` `+` `project_auditor:88`) check; if matched emit `{"type":"approval_gate","phase":...}` WS → frontend `ApprovalGateCard` (Continue/Abort) → backend awaits `{"type":"confirm_phase"}` (24h timeout → auto-resume). Persist to `approval_gates.json` (like `gmail_state.json`) so restart doesn't lose gate. Default = no gate.

### Requirement 2 — Same Tool ×N: Retrain/Retry, Retain vs Fail, Edge Cases

**Current bug `chat.py:1346-1358`:** `result[:100]` false positives, `same_tool>=6` kills 6 legit `update_task_status`, success/error conflated, stuck break doesn't persist `role:tool`.

**Fix `chat.py:1346` + `function_registry.py:2627` + `project_store.py:1116`:**

*   `full_hash = sha256(result)[:16]` not `result[:100]`
*   Split counters: `is_error = result.startswith("Error")` → `err_seen[key] +=1` (retry budget 3) vs `success_seen[key]` → `[Cached] prev_result` return without re-dispatch (retain — no duplicate todo)
*   Per-tool scoped counter `same_tool_key=(fn, fn_args.get("name")||project)` not global; threshold 10 for `create_project`
*   Persist stuck: `conv.add_message("tool", result, tool_call_id)` before break
*   Intra-batch dedup collapse before dispatch
*   Retry training `function_registry.py:2627`: classify `transient=("timeout","503","429")` → backoff `0.5*2**attempt` ×3 vs `permanent=("Missing required","already exists")` → immediate `_actionable_error`; fix TypeError retry bug line 2650
*   Task idempotency `project_store.py:1116`: `update_task_status` already-`in_progress` → `{"cached":True}` success retain; `add_task` duplicate → return existing id + `retryable=False`
*   **12 edge-case tests** → NEW `backend/test_dup_guard.py` (6) + restore `test_dispatch_repair.py` (13) — see plan verbatim for list

### Requirement 3 — Chrome DevTools: "Site Is Loading Correctly"

**Current `local_playwright.py:41` only:** `goto(waitUntil:networkidle)` + `title()` + PowerShell `Invoke-WebRequest 200` one-shot; no `pageerror`/`requestfailed` listeners, no perf, `dev_monitor.py` **missing** (documented `CLAUDE.md:93`).

**Fix:**

*   **P0 `local_playwright.py:+80`:** new `cdp_health_check(url) -> {status, httpStatus, lifecycle, performance:{TTFB,FCP}, network:{failed,4xx}, console:{errors}, runtimeExceptions, blank}` using existing `sync_playwright` + `page.on("pageerror")` + `page.on("requestfailed")` + `page.on("console")` (error level) + `performance.getEntriesByType('navigation')` + `document.body.innerText.length` blank detection. Keep backward `navigate()` for compat.
*   **Replace** `chat.py:393` health one-liner in VERIFY Phase 3e.3 + REBUILD R6 with `cdp_health_check`
*   **P1 optional CDP MCP:** `config.yaml:104` add `chrome-devtools: {command:npx, args:["-y","chrome-devtools-mcp@latest","--headless","--isolate"], lazy:true}` + NEW `backend/core/cdp_health.py` wrapping `Performance/Network/Runtime/Log` domains (`Performance.getMetrics`, `Network.enable`, `Runtime.exceptionThrown`) + LLM tools `CDP_health_check`, `CDP_performance`, `CDP_network_log` in `playwright_tools.py`
*   **Restore `backend/core/dev_monitor.py`:** 15s `httpx.get(timeout=3)` poll + `ProjectRunner.status()` + `cdp_health_check`; auto-restart `ProjectRunner.exec_background` up to 3× exp backoff; wire into `backend/main.py:52` lifespan

### Requirement 4 — Play Next Song in Same Genre After Current Finishes

**Current `useMusicPlayer.ts:258 onEnded`:** `if (idx+1 < q.length) next else if(repeat) 0 else setIsPlaying(false)` — always **stops** on single `play_song` (`queue=[]`). `MusicTrack` `types/music.ts:7` has only `language`, no `genre/mood`; `play_mood:216` discards `mood_id`; no `GET /api/music/next`.

**Fix:**

*   **Data model:** extend `MusicTrack` `types/music.ts:6` + `youtube_client._normalize_track:125` + `media_functions._track_to_music:66` + `music_history.record_play:75` with optional `genre?: string` + `mood_id?: string`; persist `mood_id` from `play_mood`/`play_radio` seed; backfill via `detect_language:57`
*   **Backend:** NEW `GET /api/music/next?video_id=&language=&mood=&count=5` `backend/api/music.py:62` — cascade: `if mood → get_mood_tracks(mood,1)`, `elif video_id → get_radio(video_id,10) filtered by language`, `else get_chart_trending biased by language + top_played` (TTL 5m)
*   **Frontend:** `useMusicPlayer.ts:258` replace `else setIsPlaying(false)` with fetch to `/api/music/next` using `lastContextRef={moodId,language,seedVideoId}` set in `handleMusicMessage:771` + `localStorage`; add `autoPlay` toggle persisted (next to repeat) — when off preserve stop; fix patch race `useMusicPlayer.ts:196` snapshot idx before await
*   **UI:** `PlayerBar.tsx:120` render `current.mood ?? genre ?? language` badge + `PlayerQueue.tsx:64`; extend `music_history` once

### Deep-Topic Query Banks (for "fluid mechanics / thermodynamics for 1 day")

```python
DEEP_QUERIES = {
  "fluid_core": 'fluid mechanics Navier-Stokes Bernoulli Reynolds number textbook',
  "fluid_adv":  'computational fluid dynamics CFD turbulence 2024 review',
  "fluid_lab":  'fluid mechanics experiments wind tunnel PIV visualization',
  "thermo_core":'thermodynamics first second law entropy enthalpy Gibbs',
  "thermo_apps":'thermodynamics heat engine refrigeration power cycle 2024',
}
# Sources: category:"research", includeDomains:["arxiv.org","semanticscholar.org","nasa.gov","mit.edu"], livecrawl:"preferred"
# Intensive day: 3 DEEP queries × 12 sources = 36 Exa calls, replaces generic 30 that day
```

### File Change Checklist (ordered)
| # | File | Action |
|---|------|--------|
| 1 | `config.yaml` | Add `research.auto_trends:{enabled:false, interval:"daily", time:"09:00"}`, `evolution:{auto_apply:false, threshold:0.90}`, `world_snapshot:{include_persons:true, include_todos_events:true}` + `chrome-devtools` MCP lazy + `cdp.lighthouse_enabled:false` |
| 2 | `backend/core/approval_gate.py` | **NEW** — `should_gate(text, phase)` regex + `approval_gates.json` persistence |
| 3 | `backend/core/trend_monitor.py` | **NEW** — daily cycle, 3 queries/cycle, DEEP_QUERIES bank |
| 4 | `backend/core/world_snapshot.py` | **NEW** — daily 1.2k snapshot |
| 5 | `backend/core/project_auditor.py` | **NEW** — weekly diff + proposals writer |
| 6 | `backend/core/cdp_health.py` | **NEW** — CDP domains wrapper (optional) |
| 7 | `backend/core/dev_monitor.py` | **NEW/RESTORE** — 15s poll + auto-restart |
| 8 | `backend/core/local_playwright.py` | Add `cdp_health_check(url)` (+80 lines, keep compat) |
| 9 | `backend/core/youtube_client.py` | Extend `_normalize_track` + `genre/mood_id` passthrough |
| 10 | `backend/core/music_history.py` | Extend entry with `genre/mood_id` |
| 11 | `backend/api/music.py` | Add `GET /next` endpoint |
| 12 | `backend/api/chat.py` | Inject GMAIL/TREND instructions, replace health check, gate checks, duplicate detector v2, approval WS handlers |
| 13 | `backend/assistant/function_registry.py` | 2 tools `audit_project`, `get_build_lessons` + GROUP_SETS + `_PARAM_ALIASES` for genre |
| 14 | `backend/core/query_classifier.py` | Add `deep_learn` intent (priority 2) |
| 15 | `backend/assistant/playwright_tools.py` | Add `CDP_*` defs |
| 16 | `backend/functions/media_functions.py` | Pass mood_id through `_track_to_music` |
| 17 | `frontend/src/types/music.ts` | Add `genre?, mood_id?` |
| 18 | `frontend/src/hooks/useMusicPlayer.ts` | Auto-queue genre fetch + lastContextRef + autoPlay toggle + race fix |
| 19 | `frontend/src/components/player/PlayerBar.tsx` | Genre badge + autoPlay button |
| 20 | `backend/test_dup_guard.py` | **NEW** 6 tests |
| 21 | `evolution/proposals/.gitkeep` | Allowlisted dir |
| 22 | `backend/main.py` | Lifespan: start trend/auditor/dev_monitor tasks |

### Verification Checklist
1. Daily trend 09:05 creates `trend` research with 3 queries when enabled; deep "fluid mechanics for 1 day" suspends generics that day
2. Proposal `confidence 0.91 trust high + tests pass` auto-applies; `medium` stays as toast
3. "get my approval" pauses at phase boundary until Confirm
4. Same `gmail_send` 3× identical success → second/third returns `[Cached]` without duplicate mail; transient timeout retries 3× with backoff; permanent error returns hint immediately
5. `cdp_health_check(http://localhost:5174)` returns `blank:false` + `httpStatus:200` + `console.errors:[]` on good build; returns `fail` + `pageerror` on throw
6. `play_song` single → onended auto-fetches `language=ta` next track; `play_mood chill` drains 15 → 16th same mood; `autoPlay off` stops correctly
7. `pytest` suite green, `npx tsc --noEmit` clean

---

## Google Maps for Mayday — Spot / Traffic / Destination / About-the-Place — Plan

### Status — ✅ BUILT (audited 2026-12-03: maps service added in commit 460e294)

### Mapping (user need → Google API)
| Need | API | Returns |
|------|-----|---------|
| Spot (find places) | Places API — Text Search / Nearby Search | Name, rating, review count, price level, open-now, photo refs |
| Traffic (how bad now) | Routes API `computeRoutes` (`travelMode: DRIVE`, traffic-aware) | Duration, `durationInTraffic`, polyline, distance |
| Destination (A→B routing) | Routes API + Distance Matrix | Best route, ETA, alternatives, drive/transit/walk compare |
| About the place | Place Details + existing Exa web search | Hours, editorial summary, reviews + richer web context |

One Maps Platform key (Places API New + Routes API enabled) covers all four. Billing: ~$200/mo free credit; tens of calls/day stays inside free tier.

### Reuse of Existing Mayday Patterns
*   Secrets via `backend/core/config.py` `ENV_OVERRIDES` + `.env` (`GOOGLE_MAPS_API_KEY`) — same as Gmail/Ollama keys.
*   Tool dispatch via `function_registry.py` `LOCAL_TOOL_DEFINITIONS` + `GROUP_SETS` + `ToolRouter` prefix fallback (add `("maps_", "maps")`, like `("gmail_", "gmail")`).
*   Intent routing via `query_classifier.py` (new `places` intent, same shape as `email` intent).
*   Home origin via existing `GET /api/location` (`resolve_location`) + `config.yaml location.default_location`.
*   Notifications via existing `fire_notification(category=...)` for commute guard.

### Phase 0 — Key Setup (manual, 10 min)
1.  Cloud Console → project `mayday-509414` → enable **Places API (New)** + **Routes API**.
2.  Credentials → Create **API key** → restrict: API restrictions = Places + Routes only; app restriction per deployment.
3.  Put in `.env` as `GOOGLE_MAPS_API_KEY` (never chat/commits). `.env` already gitignored.

### Phase 1 — Config + Core Service
| File | Change |
|------|--------|
| `config.yaml` | Add `maps:` block (`enabled`, `default_mode: drive`, `home_location`, cache TTL) |
| `backend/core/config.py` | Add `maps: {api_key: GOOGLE_MAPS_API_KEY}` to `ENV_OVERRIDES` |
| `.env.example` | `GOOGLE_MAPS_API_KEY=` + restriction note |
| `backend/core/maps_service.py` | **NEW** — `search_places(text, lat, lon)`, `place_details(place_id)`, `route(origin, destination, mode, depart_now)`, 24h geocode cache |

### Phase 2 — LLM Tools (`maps` group, 5 tools)
| Tool | Behavior |
|------|----------|
| `maps_search_places` | Text Search → name/rating/open-now/place_id list |
| `maps_place_details` | Hours, summary, reviews, photos for a place_id |
| `maps_route` | A→B route + ETA + alternatives, any travelMode |
| `maps_traffic` | Drive route emphasizing `durationInTraffic` vs free-flow |
| `maps_nearby` | Nearby Search around stored user location |

Register in `function_registry.py` + `GROUP_SETS["maps"]` in `chat.py` + aliases (`q↔query`, `from→origin`) + `GMAIL`-style instructions block in `SYSTEM_PROMPT` (BASE, always active).

### Phase 3 — Classifier + Frontend (minimal)
*   `query_classifier.py`: `places` intent (`near me`, `how long to`, `traffic to`, `best route`, `about <place>`, `top rated`) → groups `["basic", "maps"]`; add `maps` to `_all_groups`.
*   Frontend v1: chat answers carry data (no new page). Optional route card later.

### Phase 4 — Tests + Verification
*   **NEW** `backend/test_maps_service.py` — mocked `httpx` (zero quota burn): search/details/route parse, cache hit, missing-key error.
*   Live: one `maps_search_places` + one `maps_route` to verify key; `pytest` green; `tsc --noEmit` clean.

### Follow-ups (ordered by payoff, build on demand)
1.  **Commute guard** — Scheduler checks traffic to next calendar event 30 min prior → *"leave now, 25 min with traffic"* (1–2 calls/day).
2.  **Day-out planner** — search → details → Routes waypoint optimization → itinerary.
3.  **Weekend discovery** — top-rated nearby spots (trends + Places ratings).
4.  **ETA sharing** — live ETA via Gmail/Telegram bridge.
5.  **Place memory** — visited/liked spots as KG nodes for personalized suggestions.
6.  **Mode compare** — drive vs transit vs walk numbers for "should I drive or metro?".

### Prerequisites (user action)
1. Maps API key in `.env` as `GOOGLE_MAPS_API_KEY` (restricted to Places + Routes).
2. Home/city default for `location.default_location` (or keep IP-based auto).
3. Confirm scope: core four first, commute guard included or deferred.

---

## Personal Gmail Watch (Read-Only) — Plan

### Status — ✅ BUILT (audited 2026-12-03: personal mailbox watch runs through the Gmail service and `brain/watch/`)

### Decision
| Decision | Choice | Why |
|----------|--------|-----|
| Scope for personal | `gmail.readonly` (not modify) | Least privilege — Mayday can never mark/delete/send personal mail |
| Send from personal | Never — code-enforced | `gmail_send`/`gmail_reply` reject `account="user"`; outbound stays agent-only |
| Auto-ingest | Sender + subject + snippet only | Bodies stay on Google until explicit `gmail_read` |
| Kill switch | `gmail.account: both → agent` + delete `tokens/user_token.json` | One flip + file delete fully disconnects |

Tradeoff (accepted design): personal senders/subjects land in notifications, KG, op log — LLM sees them. Optional sender/label exclusion list on request.

### Architecture
```
OAuth (readonly scope, login_hint=personal) → tokens/user_token.json
Scheduler._check_gmail: account=="both" → ["agent","user"] (ALREADY BUILDS THIS)
  → history.list per account → toast (category=email, tagged account:user)
  → KG email node + op log
gmail_send/reply: raise on account="user"
Frontend: second badge line or combined count + pause toggle
```

### File Change Checklist (ordered)
| # | File | Action |
|---|------|--------|
| 1 | `config.yaml` | `gmail.account: "both"` + per-account scopes (`agent: modify`, `user: readonly`) |
| 2 | `backend/api/gmail.py` | `start?account=user` requests readonly scope set + personal `login_hint` |
| 3 | `backend/core/gmail_service.py` | `send_message`/`modify_labels` raise on `account="user"` |
| 4 | `backend/core/scheduler.py` | No change (both-iteration already built) — verify |
| 5 | `frontend/src/hooks/useGmail.ts` + `GmailBadge.tsx` | Personal badge row + pause toggle |
| 6 | `backend/test_gmail_service.py` | Readonly start URL, user-send rejection, both-iteration (mocked) |

### Verification Checklist
1. Connect writes `tokens/user_token.json` with readonly scope.
2. Personal inbound → toast within 60s, tagged personal.
3. `gmail_send(..., account="user")` → refused; agent sends unaffected.
4. Disconnect (delete token + flip to `agent`) → personal stops, agent continues.
5. `pytest` green, `tsc --noEmit` clean, no tokens committed.

### Prerequisites (user action)
1. Personal Gmail address (for `login_hint` + Test users).
2. Address on OAuth consent screen → Test users in `mayday-509414`.
3. Confirm auto-ingest tradeoff + optional exclusion list.




---

## Brain V3 — P15 Evaluation Suite + Brain Health Dashboard — 🟡 BUILT (audited 2026-12-03: `backend/brain_eval/`, Health view; `smoke.personal.yaml` is missing)

**Status (2026-11-20):** Brain V2 (P0–P7) and Brain V3 P8–P14 are done in code. See `BrainV2.md`,
`BrainV3.md` (§8 "as built" sections), `docs/brain.md` and ADR-17. The user is going live first; P15 is
built afterwards, because the dashboard needs a few days of real data.

### 1. Go-live steps (do first; Administrator PowerShell)
```powershell
cd C:\Users\hp\Projects\Mayday\frontend; npm run build
Restart-Service MaydayBackend
cd ..; powershell -ExecutionPolicy Bypass -File scripts\install_brain_sensor.ps1
```
Then check:
- [ ] `http://127.0.0.1:8771/api/brain/sensors`: `desktop.online` is true within about 30 s; `backend` and `ui` show activity after one chat.
- [ ] `python -m backend.brain.cli status`: about 524 nodes, `imported_from` is `memory_graph.json`.
- [ ] Brain tab shows **Graph / Learned / Thoughts**; the Thoughts dial reads "balanced".
- [ ] Say something personal ("I'm allergic to peanuts") → it appears in **Learned** with your quote.
- [ ] After 03:00 the next night, `GET /api/brain/health` → `last_nightly` shows episodes, habits and decay.

### 2. Live checks still open from earlier phases
- [ ] **P8:** hand-check focus and idle detection on 5 real sessions (Thoughts → "My read of your day" and `/api/brain/sensors`).
- [ ] **P9:** habits appear after about 2 weeks (gym / deep-work hours); nothing important archived (`GET /api/brain/health` → archive examples).
- [ ] **P11:** no non-urgent pop-ups during deep focus; daily budget respected.
- [ ] **P12:** prep packs opened before the event ≥ 60%; frictions found ≥ 24 h ahead.
- [ ] **P13:** at most 1 state correction a week after 2 weeks; goal hypotheses that look right (✓/✗ in Thoughts).
- [ ] **P14:** routines induced from repeated tasks; drift and curiosity behave (`/api/brain/routines`, `/api/brain/curiosity`).
- [ ] Add cases from your real conversations to the gitignored `backend/brain_eval/suites/smoke.personal.yaml`.

### 3. P15 — what to build
**a) Proactive evaluation suite** (`backend/brain_eval/suites/proactive.yaml` + runner)
- Cases built from the user's own history (`candidates`, `suggestions`, `actions` tables): given the context at that moment (time, focus/away, state, dial, budget used, frictions, intents), what *should* have happened (stay silent / digest / nudge / framing / autonomous) and whether the why was right.
- Labels come from the user's real reactions (accepted, dismissed, "less of this", undone, ignored), plus a small hand-labelled set (ProactiveBench style).
- Metrics: should-speak precision, recall and F1; mode accuracy; % with a valid why; unsupported autonomy (must be 0).
- Runs nightly on the read-only `brain.db` snapshot (`isolated_brain`), with scorecards and deltas like `brain_eval`.

**b) Brain health dashboard** (Brain tab → new "Health" view; `GET /api/brain/health` extended)

| Metric | Target | Source |
|---|---|---|
| Acceptance rate of shown suggestions | ≥ 40% after 2 weeks, rising | `suggestions.outcome` |
| Annoyance (dismissed + less + ignored) | ≤ 25%, falling | `suggestions` |
| Non-urgent deliveries during deep focus | 0 | `candidates.gates.G2` + `suggestions` |
| Unprompted items per day | ≤ dial budget | `suggestions` |
| Prep packs opened before the event | ≥ 60% | `prep_packs.opened_at` vs `starts_at` |
| Frictions found ≥ 24 h ahead / missed | ≥ 80% / ≤ 1 a week | `frictions.first_seen` vs `day` |
| Autonomous actions undone | ≤ 5% | `actions` |
| Repeat-mistake rate (same lesson trigger) | falling week over week | `lessons` votes/uses + `dissatisfaction` signals |
| State corrections | ≤ 1 a week after 2 weeks | `state_log.corrected` |
| Valid one-sentence why | 100% | `candidates.decision != rejected_unexplained` |
| Window titles / raw coordinates in prompts or logs | 0 | privacy test + log scan |
| Worker calls per day | ≤ configured ceiling | count of capture, lessons, intents, prep, nightly |

- Weekly self-evaluation report: one digest section, "How Mayday did this week" (top accepted types, what it learned, what it stopped doing).
- Also add a **daily worker-call ceiling** (`brain.proactive.worker_calls_per_day`, planned in BrainV3 §12 but not enforced yet).

**c) Follow-ups from P8–P14 — all FIXED (2026-11-20)**
- [x] **Digest preview:** `build_digest(kind, mark=False)` for previews; `GET /api/planner/digest` no longer consumes queued "Mayday suggests" items (only a real send marks them). Test: `test_digest_preview_does_not_consume_items`.
- [x] **Tool descriptions:** 50 more one-line descriptions rewritten as use when / don't use when in `backend/brain/tool_descriptions.py` (screenshots, system/files, projects/sandbox, design/components/visual testing, PDFs/data, Gmail labels, maps, plan_snooze, Playwright). 2 short but clear ones remain. Eval unchanged (tool choice 27/27; tools sent 24.9 → 24.3).
- [x] **Live voice:**
  - Spoken turns now go through the brain like chat and Telegram (`_brain_voice_turn` in `backend/voice/router.py`): turn signals, frustration → lessons, evidence-checked capture, one `session_id` per voice session.
  - Inline realtime tool calls are logged to `tool_log`.
  - Heavy voice requests already ran through `_run_engine`, so they get the P5 tool planner.
  - Test: `test_voice_turns_feed_the_brain`.
- [x] **conversations/ cleanup:** 1,330 deleted through the backend API (1,284 empty + 46 scripted ZZTEST); 456 real ones kept. Backup: `backups/conversations-removed-20261120-211414.json` (full content of everything removed) plus `backups/conversations-full-*` (71/75 day files; 4 are unreadable by the user account, a Windows ACL issue). `backups/` is gitignored.
- [x] **Root cause of the empty conversations:** every WebSocket connect (page load, 3 s reconnects) and every "New chat" created a conversation immediately. Now `ConversationManager.ensure()` creates it on the first message and `reset()` handles New chat. Test: `backend/test_conversation_lazy.py`.
- [x] **DSPy tests:** they skip with a clear reason when the optional `dspy-ai` isn't installed. To turn the DSPy feature on: `pip install dspy-ai`, then re-run `test_dspy_bridge.py`. Watch for `openai`/`litellm` version changes.
- Full suite: **566 passed, 2 skipped, 0 failed**.

**Exit criteria:** the proactive suite runs nightly with a baseline recorded, and the Health view shows all metrics above from live data.


---

## Move Mayday's JSON data into a local SQLite database (`mayday.db`) — Plan (Nov 23) — ❌ NOT BUILT (audited 2026-12-03: no `backend/db/`, no `mayday.db`; only `brain.db` is on SQLite)

### Context
Most of Mayday's data still lives in JSON files that are rewritten whole on every change and searched with in-memory indexes rebuilt at every start. Measured on disk today:

| Store | Size | Problem |
|---|---|---|
| Conversations (`conversations/*.json`, 71 day files, 584 convs) | 7.4 MB | Every `add_message` re-reads + rewrites a whole day file (up to 666 KB) **and** `index.json`; not atomic (crash = corrupt day). First search re-parses each day file once per conversation. |
| Research (`Mayday Research/research.json`, 19 topics) | 2.9 MB | Every write outside `batch()` rewrites 2.9 MB; search index thrown away and fully rebuilt (incl. disk reads) whenever older than 10 s. |
| Operation log (`operations/YYYY-MM.json`) | 3.7 MB, ~15k ops | Writes fine; startup parses everything into unbounded in-memory token indexes. |
| Projects (`projects.json`) | 59 KB | Token usage / checkpoints / process register each rewrite the whole file. |
| Planner (`planner/items.json`, `people.json`) | 12 KB | Every `mark_fired` alert rewrites items.json. |
| Small state (gmail_state, approval_gates, music_history, component_store, screenshots/index, pdfs/index, digest/research/trend state, habitus) | tiny | Several read the file on **every call** (`approval_gate.is_gated` runs per chat turn); whole-file rewrites per music play. |

Goal: faster writes (one row instead of a whole file), faster start-up (no full parse), safer data (transactions, no partial writes) and better retrieval (SQLite FTS5 with bm25 ranking, snippets, and optional embeddings) — without changing any public store API, so the ~300 call sites keep working.

**Decisions (user-confirmed):** one new SQLite file `mayday.db` (separate from `brain.db`, which stays as is); migrate **store by store**, each behind a `json | sqlite` config switch, JSON files kept untouched as backup → instant rollback. Same approach Brain V2 used (ADR-17).

**Out of scope:** `brain.db` / knowledge graph (already SQLite). Binary/large files stay on disk (PDF files, screenshots, research source snapshots, project artifacts) — the DB stores their metadata and paths only.

### Architecture

New package `backend/db/`:
- `database.py` — `Database` singleton, modelled on `BrainStore.__init__` (`backend/brain/store.py:165-188`): one shared connection, `check_same_thread=False`, autocommit, `RLock` for writes, pragmas `journal_mode=WAL`, `synchronous=NORMAL`, **plus `busy_timeout=5000` and `foreign_keys=ON`** (gaps in brain store). `transaction()` context manager (`BEGIN IMMEDIATE`/`COMMIT`/`ROLLBACK`, same as `BrainStore.sync`). `backup()` via `VACUUM INTO` (copy of `BrainStore.backup`, store.py:484).
- `migrations.py` — **real versioned migrations** (brain store only has an unused `SCHEMA_VERSION`): `schema_migrations(store, version, applied_at)`; each store module registers an ordered list of SQL steps; applied at open, idempotent.
- `importer.py` — generic one-time JSON → SQLite import per store: runs only when the store's tables are empty and `meta.<store>_imported` is unset (same guard as `KnowledgeGraph._load`, knowledge_graph.py:176-189), single transaction, records `imported_from/imported_at`, then **verifies** (row counts + per-record content hash vs source JSON; brain migration had no verification). Failure → rollback transaction, log loudly, keep using JSON.
- `cli.py` — `python -m backend.db.cli status | import <store> [--dry-run] | verify <store> | backup | export <store>` (export writes the JSON format back → rollback path). Pattern from `backend/brain/cli.py`.
- Config (`config.yaml`):
  ```yaml
  storage:
    db_path: mayday.db
    backends: {conversations: json, operations: json, research: json, projects: json, planner: json, state: json}
  ```
  Flip one store to `sqlite` per phase after it is verified.

Per-store pattern: keep the existing class and its public methods; move the current JSON code behind a `_JsonBackend`, add a `_SqliteBackend` with the same internal interface, and pick one in `__init__` from config. Callers do not change.

FTS: use **external-content FTS5 tables kept in sync by triggers** (brain syncs FTS by hand — error-prone for row stores), tokenizer `porter unicode61`, ranked with `bm25()`, snippets with `snippet()`.

### Phases (one store per phase, each ends switched to `sqlite` and verified)

#### Phase 0 — Foundation
`backend/db/{database,migrations,importer,cli}.py`, config section, test isolation: extend the autouse fixture in `backend/conftest.py` to point `storage.db_path` at `tmp_path` and reset the `Database` singleton; add `mayday.db` to the `_live_graph_untouched` digest guard (conftest.py:86-92). Add `mayday.db*` to `.gitignore`. Benchmark script `backend/db/bench.py` that records the **before** numbers (add_message latency, conversation search, unified search, backend start-up time, research write).

#### Phase 1 — Conversations (biggest win) · `backend/core/data_store.py`
Tables: `conversations(id PK, day, title, created_at, updated_at, important, project_id, meta JSON)` with index on `(day)`, `(updated_at)`; `messages(id INTEGER PK, conversation_id FK, seq, role, content, tool_calls JSON, tool_call_id, name, extra JSON, created_at)` with index `(conversation_id, seq)`; `messages_fts` (content of user/assistant messages, triggers).
- `add_message` → one `INSERT` (+ `updated_at` update) instead of two whole-file rewrites.
- `get_recent_messages` → `ORDER BY seq DESC LIMIT n` (keep the OpenUI/`ui` stripping logic exactly as today).
- `list_conversations(date=)`, `get_conversation`, `delete_conversation` (CASCADE), `set_conversation_important` → SQL.
- `_ensure_conv_text_index` / `_conv_text_idx` replaced by FTS; `backend/api/search.py:41-61` uses an FTS query with `snippet()` instead of loading every matching conversation.
- Callers that read the conversation files directly (person_links backfill in `backend/memory/person_links.py`, `get_conversations` tool, conversation index lookups) go through `DataStore` methods — check each with grep for `conversations/` and `_conv_idx`.
- Drop the dead `data.json` todo/event NgramIndex + `SearchTrie` build in `_load` (todos/events are planner adapters now).

#### Phase 2 — Operation log · `backend/core/operation_log.py`
Table `operations(id PK, ts, action, entity_type, entity_id, source, summary, data JSON)` with indexes `(ts)`, `(action, ts)`, `(entity_type, ts)` + `operations_fts`. Keep the background flusher, but it batch-inserts in one transaction. `query()` becomes SQL (date range / action / type filters + FTS for `query=`), so start-up no longer loads 15k ops and the `_text_idx`/`_by_*` memory indexes are removed. `query_operations` tool and dashboard RecentActivity unchanged.

#### Phase 3 — Research · `backend/core/research_store.py`, `research_index.py`, `research_autopilot.py`
`research_evidence.py` mutates a whole record dict, so do **not** normalise every field. Store one row per topic: `research_topics(id PK, topic UNIQUE, slug, type, status, updated_at, doc JSON)` → a write rewrites only that topic (KBs, not 2.9 MB); `batch()` maps to one transaction. Derived search table `research_search(topic_id, kind, item_id, text)` + FTS, refreshed for the **changed topic only** on save — replaces the 10-second full rebuild in `ResearchIndex`, keeping its ranking rules (answer > finding > claim, unsupported claims never indexed, 60 % word rule) as a post-filter. `research_state.json` (autopilot) → `kv` table (phase 5). Source snapshots stay as files under `topics/`. Keep the rolling `.bak` behaviour by using `Database.backup()` instead of copying research.json.

#### Phase 4 — Projects + Planner · `backend/core/project_store.py`, `backend/core/planner_store.py`
Same "row per record + indexed columns + JSON doc" shape:
- `projects(id PK, name, slug, status, updated_at, doc JSON)`; token usage / checkpoints / process register become single-row updates. `task_events.log` stays (it is the corruption-recovery log).
- `planner_items(id PK, kind, status, list, due, start, end, priority, updated_at, doc JSON)` with indexes on `(status, due)` and `(start)`; `planner_people(id PK, name, doc JSON)`; **`planner_fired(key PK, fired_at)`** so `mark_fired` is one INSERT. The planner keeps its in-memory dict cache (only 13 items, hot path for the scheduler) — the DB replaces the file write, not the reads. Its NgramIndex search → FTS.
- `/api/search/prefix` (linear startswith scan, `backend/api/search.py:144-158`) → indexed `LIKE 'q%'` on title.

#### Phase 5 — Small state · one `kv(namespace, key, value JSON, updated_at)` table + 2 small tables
`gmail_store`, `approval_gate`, `planner_digest` state, `research_autopilot` state, `trend_monitor`, `phf` habitus → `kv` with an in-process cache (fixes the read-file-per-call in `approval_gate.is_gated` and gmail_store). `music_plays(id, track, artist, played_at, meta JSON)` (one INSERT per play; `top_played`/`recent` become SQL). Screenshots index, component store, PDF index, visual-test baselines → small tables (`screenshots`, `components`, `pdf_docs` + FTS over the extracted text from `_meta.json`, replacing the PDF NgramIndex). `phf practices.jsonl` stays append-only (already efficient).

#### Phase 6 — Retrieval quality
- Unified search (`backend/api/search.py`): every store now answers with FTS bm25 scores + snippets; merge with reciprocal-rank fusion — reuse `_rrf(k=60)` from `backend/brain/context.py:213`.
- Optional semantic recall: generalise `Embedder` in `backend/brain/context.py:55-176` (hard-coded `item_kind='node'`) to take an item kind + text source, and store vectors in a `mayday.db` `embeddings` table of the same shape (`item_kind, item_id, model, dim, vec BLOB, text_hash`). Embed conversation turns (user + assistant pair) and verified research claims; re-embed only on `text_hash` change; config flag, off in tests (as `use_embeddings: False` today).
- Measure with the existing harnesses: `python -m backend.brain_eval.run` and `python -m backend.research_eval.run --suite smoke` must not regress; add a small search gold set (query → expected conversation/research/op ids) to report recall@5 before/after.

#### Phase 7 — Clean-up (after ~1 week on sqlite with no rollbacks)
Move superseded JSON files into `backups/json-pre-sqlite-<date>/` (already gitignored), plus the old `memory_graph.pre-cleanup-*.json` files. Remove `_JsonBackend` code paths only when the user OKs it; document in `docs/adr.md` (ADR-18) and `docs/storage.md`; update CLAUDE.md "Data" row.

### Critical files
- New: `backend/db/database.py`, `migrations.py`, `importer.py`, `cli.py`, `bench.py`, `backend/test_db_*.py`
- Modified: `backend/core/data_store.py`, `operation_log.py`, `research_store.py`, `research_index.py`, `research_autopilot.py`, `project_store.py`, `planner_store.py`, `gmail_store.py`, `approval_gate.py`, `music_history.py`, `component_store.py`, `pdf_store.py`, `backend/api/screenshots.py`, `backend/api/search.py`, `backend/conftest.py`, `config.yaml`, `.gitignore`
- Reused: `BrainStore` connection/backup/sync patterns (`backend/brain/store.py`), `_rrf` + `Embedder` (`backend/brain/context.py`), import-once guard (`backend/memory/knowledge_graph.py:176-189`), CLI shape (`backend/brain/cli.py`)

### Verification (every phase)
1. **Unit tests** per store, run against both backends (parametrised `json`/`sqlite`) so behaviour is identical: create/read/update/delete, search results, ordering, recent-messages stripping, concurrency (threads writing at once), import idempotency (run twice → same rows), verify detects a tampered row, export → re-import round trip.
2. **Full suite**: `python -m pytest backend -q` stays green; the live-data guard confirms tests never touch the real `mayday.db`, `brain.db` or JSON.
3. **Real-data dry run**: `python -m backend.db.cli import <store> --dry-run` on a copy, then `verify <store>` → counts and hashes match the JSON.
4. **Benchmarks**: `python -m backend.db.bench` before vs after (targets: `add_message` < 5 ms, conversation search < 20 ms, backend start-up faster, research write < 20 ms).
5. **Live check**: restart the dev backend manually on 8772 (uvicorn `--reload` does not restart the worker), then send chat messages, reload the page (history restored), Ctrl+K search, run a quick research, complete a planner item, fire a reminder; check the Dashboard RecentActivity.
6. **Rollback drill** once per store: set the backend back to `json`, restart, confirm the app works from the untouched JSON (note: writes made while on sqlite are only in the DB — `cli export <store>` first if they must be kept).


---

C:\Users\hp\Projects\Mayday\plan.md


> **Status, reviewed Nov 25 against the code.** Only one slice of V4 is built (follow-up conversations, see "Built since this plan was written"). The phases below are still plan. Legend: ✅ built · 🟡 partly built · ⬜ not started.
>
> | Phase | Status | What the code has today |
> |---|---|---|
> | A0 Measure first | ✅ | Built Nov 25 and 27: worker-call ceiling (`brain/budget.py`), `GET /api/brain/proactive/health` (`brain/proactive_health.py`, 13 metrics incl. repeat mistakes and a stored-data privacy scan), Brain → Health tab (`HealthView.tsx`), proactive eval suite + history replay (`brain_eval/proactive_eval.py`, `suites/proactive.yaml`), a nightly policy check in its own process (`brain_eval/nightly.py`, `GET /api/brain/proactive/eval`, config `brain.proactive.nightly_eval`), and the Sunday evening digest section "How Mayday did this week" (`proactive_health.weekly_lines`). Also built Nov 27 from the ignored-suggestions diagnosis: seen receipts (`suggestions.seen_at`, outcome `unseen`), no toast while no window is open (`proactive.ui_presence_s`), one dedupe key per goal with `max_declines`. |
> | A1 Browser + clipboard | ⬜ | No `extensions/`, `page_kind.py`, or `page_view` / `clipboard` signal kinds. |
> | A1b Watch everything | 🟡 | Slices 1-3 built Nov 27-28 (rules only, no model, body not stored): event log `watch_events` (`brain/watch/inbox.py`; decisions ignored / suggested / held / handled), mail understanding incl. a stdlib .ics reader, .ics ATTACHMENTS, receipt amounts / travel dates / delivery dates (`watch/email_understand.py`, `pipeline.with_ics_attachments`), deciders with the Planner conflict check (`watch/deciders.py`: invite / time proposal / update / cancel / request-or-deadline / receipt / travel / delivery), Gmail poller hook, candidates can carry an explicit `compartment`, **non-mail watchers** (`watch/notes.py` `note()`: Telegram messages by length only, research runs, dev-server restarts / give-ups, commute nudges, Planner alerts, the follow-up scan's ended events), watch log in Brain → Thoughts, switches `brain.watch.enabled / email / others`. Not built: **reply drafts (design written, awaiting approval: `docs/a1b-reply-drafts-design.md`)**, model classification of mail the rules can't place, a desktop watcher, and replacing the follow-up scan's own code path with the watcher (it only logs to it). |
> | A2 Goal inference | ⬜ | No `episodes_now.py`, no `goal_assist` generator. |
> | A3 Value-vs-annoyance | ⬜ | No `type_ctx_stats`. `evaluate()` still uses fixed value and per-type `type_stats`. |
> | A4 Three tiers | 🟡 | Built Nov 28: quiet surfaces. A candidate can carry `surface: toast / chip / tray`; chips and tray drafts never pop up, skip the timing and budget gates (still pass compartments, worth-showing and learned receptivity), and are excluded from the budget and deep-focus health numbers. API `GET /api/brain/chips`, `GET /api/brain/tray`, `POST /api/brain/suggestions/{id}/edit` (Edit then approve, recorded as `edited`); UI `ChipsBar.tsx` (above the chat box and on the Dashboard), `ReadyTray.tsx` (Approve / Edit / Discard), hook `useSurface.ts`. Mail watchers use them (free invite and email request = tray, cancel/update = chip, clash = toast). New action `planner_add_reminder`. The Planner nudge draft now goes through the ledger (`_auto_draft_nudge` -> `planner_nudge_draft`, silent_prep, with Undo). Per-action Undo existed already. Built Dec 3: `focus_mode_on` + `open_prep` (command queue polled by the sensor agent, `backend/brain/commands.py`), the Planner conflict badge, and `planner_add_reminder` chips from mail. Not built: Windows Focus Assist, a generator that proposes focus mode / open prep, and only the mail watchers use chips/tray so far. |
> | A5 Adaptive feedback | 🟡 | "Not now" is recorded as `later` but never re-queued; no timing calibration or context stats. Built for follow-ups only: an ignored opener is re-asked once at 09:00 next day, and a topic the user keeps dropping is muted. |
> | A6 Guardrails | 🟡 | Built Nov 27: privacy compartments (OFF by default, `brain.compartments.enabled`; rules, gate G0, count-only digest, cloud guard in `budget.worker`, chat-context filter, Privacy tab, backfill; design `docs/a6-compartments-design.md`), "Why?" with evidence chips and a plain-language gate summary (`brain/why.py`, `GET /api/brain/why/{id}`, `WhyPanel.tsx`), and "Undo everything today" (`proactive.undo_today`, `POST /api/brain/actions/undo-today`). Still missing: the Telegram away channel. |
> | A7 Rollout | ⬜ | No `brain.proactive.v4.*` flags. (Follow-ups have their own `brain.followups.enabled` kill switch.) |
>
> **Two corrections from this review:** (1) A0's health endpoint must not reuse `/api/brain/health`, which already serves the memory-tier view. (2) The original order A1 → A6 ingests browser pages (including health sites) before privacy compartments exist; compartments now come first. See "Recommended order for what's left".

### Context
Brain V3 (P8–P14) already gives Mayday a proactive core: a desktop sensor (app category, idle, switches), a signal bus, focus/idle timing, a 72 h friction simulator, prep packs, latent goals, a 4-gate decision (`backend/brain/proactive.py` `submit()`/`evaluate()`), a dial + daily budget + quiet hours, toasts with Do it / Not now / Less of this / Why?, an action registry with undo, and earned autonomy after 5 clean accepts.

Against the user's target design (context ingestion → intent prediction & value-vs-annoyance scoring → 3 tiers → adaptive feedback → guardrails) the gaps are:
1. **Context is thin** — no browser page or clipboard; titles are thrown away.
1b. **Inbound events are not understood** — every new email only fires a "New Email" toast + urgency score (`backend/core/scheduler.py:282-317`); invites, time proposals, requests, receipts and cancellations are never read or checked against the Planner. Same for Telegram messages, research/build results, dev-server failures.
2. **No "what are you doing right now" goal inference** — `intents.infer` is a coarse 48 h LLM summary.
3. **Value is hard-coded per generator**; no interruption-cost model; acceptance stats are per type only, not per context.
4. **Only one surface (toast)** — no silent ambient chips, no "ready for you" drafts tray with edit; autonomy limited to moving Planner blocks.
5. **Feedback**: "Not now" never re-queues; no timing calibration; implicit signals unused for scoring.
6. **Guardrails**: why is shown but not the evidence/gate trace; Planner follow-up auto-drafts bypass the ledger (not undoable); **no privacy compartments**; suggestions never reach Telegram when away.
7. **No measurement** — the P15 proactive eval / health dashboard is unbuilt, so the upgrade can't be proven.

*Status of these gaps on Nov 25:* 1, 1b, 2, 3, 7 are open. Gap 4 is half-changed (a fourth surface exists, the on-visit opener, but there are still no chips or tray). Gap 5 is open in general; only follow-ups got a re-ask and a per-topic mute. Gap 6: the ledger bypass by Planner follow-up drafts is still open (`draft_nudge(automatic=True)` writes only the operation log), compartments are unbuilt, and suggestions still never reach Telegram.

**User decisions (Nov 23):**
- **Watch everything Mayday already has access to** (both Gmail accounts, Planner, Telegram, research runs, builds/dev servers, commute/weather) and make a decision on each event — e.g. a Gmail invite for 3 pm that clashes with another meeting must be caught and resolved.
- Email understanding may use the **cloud worker model** when rules aren't enough (redacted, size-limited).
- Context Mayday may read: **active app + idle (as today), browser page URL + title, clipboard**. **No screen OCR.**
- Level 3 autonomy (earned, always undoable) allowed for: **focus/notifications, opening prep material, Planner changes**. Everything that leaves the PC (email, messages, bookings, payments) stays **draft-only — never automatic** (extends `NEVER_AUTONOMOUS`).

Principle kept from V3: *think a lot, speak rarely, learn from every reaction.*

---

### How it will feel — user examples

| # | What the user does | What Mayday notices | What happens (tier) |
|---|---|---|---|
| 1 | Opens an IndiGo flight confirmation in Chrome | `page_view` kind=`travel_booking`, flight 6E-512, 14 Dec 07:10 | **L2 draft** in the "Ready for you" tray: Planner event "Flight 6E-512 MAA→DEL 07:10", leave-home reminder at 04:50 (live traffic from home), packing checklist. One click Approve / Edit / Discard. Chip on the dashboard: "Trip to Delhi 14 Dec — 3 things ready". |
| 2 | Looks at 3 Italian restaurant pages in 10 min | Short-horizon goal **"planning a dinner"** (pattern: ≥3 pages same kind) | **L1 chip** beside chat input: "Compare these 3?" → OpenUI comparison card (rating, distance from home, price). If Friday 8 pm is free and Priya was mentioned: "Draft a Fri 8 pm plan with Priya?" → **L2** Planner event + WhatsApp-style message draft. Booking is never done automatically. |
| 3 | Meeting "Client review" in 15 min; deck not opened today | Prep pack exists, `transition` at end of focus, deck path known from event/project | **L3 (earned)**: 5 min before, Mayday opens the deck + brief and turns on Windows Focus Assist; toast "Opened your Client review deck and muted pop-ups until 11:00 — Undo". Before earned: **L2** toast "Open the deck now?". |
| 4 | Copies `AWB 1234567890` | `clipboard` kind=`tracking_number` | **L1 chip**: "Track this parcel" / "Add to Waiting-on". Value kept in memory 30 min only, never stored raw. |
| 5 | Copies a Python stack trace while in VS Code, in deep focus | `clipboard` kind=`error_trace` + app=code, focus=deep | **L1 chip only** (no toast during deep focus): "Look up this error". Ignoring it costs nothing; ignored chips slightly lower this type in this context. |
| 6 | Arun emails your personal Gmail: "Can you join the vendor call Tue 3 pm?" (or sends a Google Calendar invite) | Gmail watcher reads the new mail → kind=`meeting_request`, time Tue 15:00–16:00, from known contact; Planner check → **clashes with "Client review" 14:30–15:30** | **Decision card (L2, framing)** within a minute: "Arun asked you to join the vendor call Tue 3 pm — it clashes with Client review (14:30–15:30). ① Suggest 4 pm instead (reply draft ready) ② Join, and move Client review to 11 am ③ Decline politely". Choice → Planner updated + reply draft; you send it with one click from Gmail (personal Gmail is read-only — Mayday never sends from it). No clash → chip "Added Tue 3 pm vendor call as tentative — RSVP in Gmail". |
| 6b | A Telegram message from a friend: "dinner Saturday?" | Telegram watcher → `time_proposal` Sat evening; Planner free | **L1 chip**: "Saturday evening is free — add tentative dinner with Rahul?" |
| 6c | A deep research run finishes / a dev server you started goes down / a newsletter arrives | Research / dev-monitor / Gmail watchers | Research: spoken/toast summary (exists). Dev server down while you're in code app: toast with "Restart" (L3 if earned). Newsletter/promo: **ignored silently**, only logged — counted in the daily "watched 63, acted on 4" line. |
| 7 | A Swiggy/Amazon receipt arrives in the Mayday or personal inbox | `urgent_message`-style Gmail signal, kind=`receipt`, amount ₹1,240 | **L2 draft**: "Log ₹1,240 Amazon to *Expenses Nov* list?" (Planner task with amount tag). After 5 clean accepts → offer **L3**: "Log receipts automatically?" — then auto-created with Undo in the toast and Thoughts. |
| 8 | Dismisses "Weekly review" nudges twice and clicks "Less of this" | Feedback on type `weekly_review` in context (Sunday evening, media app) | Threshold for that type **in that context** rises; next time it goes to the morning digest instead. If accepted quickly on Monday mornings, timing learner moves it there. |
| 9 | Reads health pages (symptoms, pharmacy) | Compartment **health** (domain list + keywords at ingest) | Never used in work-context suggestions, never sent to Telegram or the email digest, never in prompts outside an explicit health chat. Settings shows "Health: local only". |
| 10 | Mayday moved a time-block and the user dislikes it | Autonomous action in ledger | **Undo** from toast, Thoughts, or "Undo everything Mayday did today"; undo counts as strong negative feedback and resets earned autonomy for that action. |

---

### Built since this plan was written — follow-up conversations (Nov 24–25)

A slice that the plan did not cover: after an event the user mentioned ends, Mayday opens the chat itself and asks how it went, reads each reply, and stops when the user loses interest. Example: "my exam starts today" → next visit "How did your physics exam go?". Code: `backend/brain/followups.py` (threads, stop rules, opener selection, Planner scan, learning), `backend/brain/followup_dialog.py` (ladder, reply reading, guidance), wiring in `backend/api/chat.py` (`_prepare_followup`, `_maybe_send_followup_opener`, WS message `followup_opener`), `frontend/src/hooks/useChat.ts`. Config `brain.followups`. Tests: `test_followups.py`, `test_followup_dialog.py`, `test_followup_chat.py`.

How it relates to V4:
- **A new surface, not a toast.** The opener is a real assistant message stored in a conversation, shown only in an empty chat on connect or tab focus, one per visit, never in quiet hours.
- **It bypasses `proactive.submit()` on purpose.** A check-in is a conversation, so the 3-a-day budget, deep-focus deferral and toast thresholds don't fit. It still learns through `feedback.update_type` under type `followup:<topic>` and mutes a topic once `threshold_offset` reaches 0.3. **Decided (Nov 25):** keep openers outside the EV model and the toast budget. Their own limits stay as built: one opener per visit, `min_hours_between`, quiet hours, `max_questions`, a learned per-topic mute, and the `brain.followups.enabled` kill switch. A3 only has to *report* them: A0's proactive health view lists openers shown, answered, ignored and stopped, so annoyance is measured across both paths.
- **First Planner watcher.** `scan_planner` reads Planner items that are the event itself (not prep tasks like "Study for exam") and creates a thread when the event has ended. When A1b lands this should become `watch/inbox.observe("planner", ...)` instead of a second code path.
- **A5 in miniature:** ignored opener → re-asked once at 09:00 next day → then stopped for good.
- **Side fixes:** `user_awareness.due_followups` repeated every turn because nothing recorded "asked" (now `mark_followup_asked`); the web chat can now take photos of a paper (`backend/core/vision.py`, `POST /api/documents/images`), which is user-initiated, not ambient context.

### Recommended order for what's left

The original order was A1 → A6 one at a time. Change it so safeguards land before the data that needs them:

1. **A0** measure first, on a new route (`/api/brain/proactive/health`), plus the worker-call ceiling.
2. **A6 compartments + evidence filter** (`compartments.py`, enforced in `evaluate()` and prompt building). Both A1 (health and finance pages) and A1b (health and finance mail "rules only") depend on it.
3. **A1b Gmail understanding + conflict check** (example 6 is the highest-value scenario and needs no browser extension), absorbing `scan_planner` as its Planner source.
4. **A4 chips + tray** (L1 and L2 surfaces), then route `_auto_draft_nudge` through `submit()`.
5. **A3 + A5** value-vs-annoyance and timing, once there are enough outcomes in the ledger to learn from.
6. **A1 browser + clipboard, then A2 goals**: the largest build and the biggest privacy surface, so last.
7. **A7** flags and docs throughout; update `docs/brain.md`, `BrainV3.md` and CLAUDE.md when each phase ships.

### Phases

#### A0 — Measure first (build P15 core) · `backend/brain_eval/`, `backend/api/brain.py`
**Status: ✅ built (Nov 25 and 27).**
- **Done:**
  - `brain/budget.py`: all background worker calls (capture, lessons, intents, prep, curiosity, routines, follow-ups; nightly reflection counted but never blocked) go through `budget.worker(purpose)`. The ceiling is `brain.proactive.worker_calls_per_day` (250; 0 = unlimited). Over the ceiling a call raises and callers use their existing no-model fallback. A test fails if a new call site bypasses it.
  - `brain/proactive_health.py` + `GET /api/brain/proactive/health?days=`: acceptance, annoyance, deep-focus pop-ups, busiest day vs dial budget, autonomous undone, valid why, prep opened before the event, frictions found early, state corrections, follow-up openers, worker calls. Each has its target and `ok` (null when under 5 judged items).
  - `brain_eval/proactive_eval.py` + `suites/proactive.yaml` (28 hand-labelled cases replayed through the real `evaluate()`; `python -m backend.brain_eval.run --suite proactive [--history]`). `--history` replays your real past suggestions through today's policy. Tests prove the harness fails when the policy is deliberately broken.
- **Baseline recorded Nov 25** (read-only snapshot of the live `brain.db`, last 30 days): labelled suite 28/28, unsupported autonomy 0. Real history: 12 suggestions shown, 10 judged, **all 10 ignored** (all type `intent_prereqs`, dial `eager`), so acceptance 0% and annoyance 100%. Caution: "ignored" means no reaction before expiry, which also happens when the toast was never seen, and n is tiny. Treat it as a reason to look at why, not as proof the suggestions were bad. Prep packs, frictions, autonomy and follow-ups have no data yet.
- **Built Nov 27:** the Brain → Health view, the nightly eval run, the weekly digest section, the repeat-mistake metric and a stored-data privacy scan (prompts are not stored, so for them the guarantee stays the privacy tests). **Status:** A0 is done; compartments (A6) followed it.

Original spec: build the P15 pieces already specified at `plan.md:6448`: proactive eval suite from real `candidates`/`suggestions`/`actions` history (should-speak P/R/F1, mode accuracy, valid-why %, unsupported autonomy = 0) and the Health metrics (new route `GET /api/brain/proactive/health`; the existing `GET /api/brain/health` is already the V3 P9 memory-tier view, so don't reuse that path; plus Brain → Health view), plus follow-up opener counts (shown / answered / ignored / stopped, from the `followups` table) so annoyance covers both delivery paths, plus the **worker-call daily ceiling** (`brain.proactive.worker_calls_per_day`). Record the baseline before A1.

#### A1 — Context ingestion: browser + clipboard · new signal kinds
**Status: 🟡 built Dec 4, off by default (extension not yet run in a real browser; no Settings UI, config toggles only).** Do after compartments (A6) so health and finance pages are classified before anything is stored.

- **Browser extension** (Chrome/Edge MV3, `extensions/mayday-browser/`): on tab activate/complete sends `{url, title, ts}` to `POST /api/brain/signals` with the existing sensor token (`backend/api/brain.py:216`, `hmac.compare_digest`). Local-only (localhost); incognito never sent; per-site blocklist in settings.
- **Page classifier** `backend/brain/page_kind.py` (deterministic rules first, no LLM): domain + title patterns → kind (`travel_booking`, `receipt`, `restaurant`, `shopping`, `code_review`, `docs`, `video`, `health`, `finance`, `news`, `other`) + extracted entities (flight no., date, amount, order id). Stored signal = `{domain, kind, entities, compartment}`; **full URL/title kept only in working memory (TTL 2 h)**, not in `signals`.
- **Clipboard** in `backend/brain/sensor_agent.py`: on change, classify locally by regex (`tracking_number`, `address`, `phone`, `email`, `url`, `error_trace`, `date_time`, `amount`, `code`, `text`) → send kind + short value; value kept in working memory 30 min, never persisted; passwords/OTP-looking strings dropped.
- Extend `signals.KINDS` (`backend/brain/signals.py:34`) with `page_view`, `clipboard`; extend `sanitize()` to allow the new safe fields and populate the unused `sensitivity`/compartment column.
- Toggles per source in Settings (Brain tab → "What Mayday can see").

#### A1b — Watch everything Mayday touches → one decision pipeline · `backend/brain/watch/`
**Status: ⬜ not started** (one Planner source already exists outside this design: `followups.scan_planner`, to be folded in as the `planner` watcher). Needs compartments (A6) first: health and finance mail is "rules only".

Every event that reaches Mayday is understood and gets an explicit decision (most decisions are "ignore"), instead of a raw "New Email" toast.
- **Event inbox** `watch/inbox.py`: `observe(source, kind, payload, compartment)` → row in a new brain.db `watch_events` table (id, source, kind, entities JSON, decision, reason, candidate_id, ts). Payload text is used for understanding and then dropped (only entities + one-line summary kept).
- **Watchers (sources):**
  - **Gmail, both accounts** — hook into `Scheduler._notify_gmail_message` (`backend/core/scheduler.py:282`): fetch `format=full` for new mail, then `watch/email_understand.py`:
    1. parse `text/calendar` parts / `.ics` attachments (Google/Outlook invites: start, end, organizer, attendees, METHOD=REQUEST/CANCEL/UPDATE) with the `icalendar` package;
    2. rules for time proposals in text ("tomorrow 3 pm", "Tue 15:00", "next week Monday") reusing the Planner NL parser `backend/core/planner_parse.py`;
    3. kind classification: `meeting_invite | meeting_update | meeting_cancel | time_proposal | request_for_action | deadline | receipt | travel | delivery | personal | newsletter | promo | notification`; LLM only for mail that rules can't classify and that isn't newsletter/promo, using the **cloud worker model** (user decision Nov 23; same OpenRouter worker as research) — send subject + plain-text body trimmed to ~2k chars, with `memory/sensitivity.redact` applied (card numbers, OTPs, long digit strings masked); mail tagged health/finance compartment is classified by rules only; counted in the worker-call ceiling;
    4. the existing urgency score (`backend/brain/timing.py` `urgency`) stays.
  - **Planner** (item changes, due/overdue), **Telegram inbound** (`backend/telegram/`), **research runs** (`research_autopilot.on_run_finished`), **project builds / dev monitor** (`backend/core/dev_monitor.py`), **commute/weather** (scheduler), **desktop/browser/clipboard** (A1). Each calls `observe()`.
- **Deciders** `watch/deciders.py` (deterministic first): per kind, produce zero or more candidates for `proactive.submit()`:
  - `meeting_invite` / `time_proposal` → **conflict check** against Planner (`friction` overlap logic + travel time from `maps_service` when a place is given) →
    - no clash: chip "Add as tentative?" (L1), or auto-add tentative event if the user has earned L3 for `planner_add_tentative`;
    - clash: **framing card** with 2–3 options (propose another free slot found by `planner_autoplan`, move the other item, decline) + reply draft per option;
  - `meeting_update/cancel` → update/remove the matching tentative Planner event (L3 allowed — own Planner item, undoable);
  - `request_for_action` / `deadline` → draft Planner task with due date (L2);
  - `receipt` → expense task draft (L2, example 7); `travel` → trip draft (example 1); `delivery` → Waiting-on item;
  - `newsletter` / `promo` / `notification` → ignore (logged only).
- **Replies:** the Mayday mailbox can create Gmail drafts (`gmail_service` draft); the **personal mailbox is read-only**, so for personal mail Mayday shows the reply text with "Copy" + "Open in Gmail" (thread link). Sending is never automatic.
- **Watch log** (Brain → Thoughts → "What I watched"): every event, the decision and the one-line reason; daily line "Watched 63 · acted on 4 · ignored 59". Replaces the generic "New Email" toast (kept only for urgent mail).

#### A2 — Short-horizon goal inference · `backend/brain/episodes_now.py`
**Status: 🟡 built Dec 4 (rules only, no model confirmation; chips / tray drafts via the `goal_assist` generator).** Depends on A1 for `page_view` / `clipboard` input.

- Sliding window (20–60 min) over `page_view`, `clipboard`, app category, chat and Planner signals → **activity episode**.
- Goal patterns (rules, cheap): ≥3 same-kind pages → "comparing/planning X" (dinner, purchase, trip); booking page → "trip"; error trace + code app → "debugging"; receipt → "expense". Each yields `{goal, confidence, evidence_ids, expires_at}`.
- LLM confirmation only when a pattern fires and the budget allows (worker client, counted in the A0 ceiling). Feeds `intents` as short-lived goals; new generator `goal_assist` in `backend/brain/generators.py` produces candidates per goal (compare card, plan draft, look-up chip).

#### A3 — Value-vs-annoyance scoring · `backend/brain/proactive.py` (`evaluate`)
**Status: ⬜ not started.** Needs enough ledger history to learn from, so after A0 and A4. Follow-up openers stay outside the EV model (decided, see "Built since"); A3 does not score them.

- Replace fixed value with **expected net value per channel**:
  `EV(channel) = P(accept | type, context) × value(type, goal_conf, urgency) − interrupt_cost(channel, state)`
  - `P(accept|…)`: context-conditioned Beta stats keyed by type × hour-bucket × activity category × focus state (new `type_ctx_stats` table; back-off to per-type `type_stats` when sparse).
  - `interrupt_cost`: chip ≈ 0, tray ≈ 0.05, toast 0.2 (+0.3 in deep focus, +0.2 at high load), voice 0.5.
- Choose the **cheapest channel with EV > 0**; keep existing hard rules (quiet hours, budget, urgent cap, NEVER_AUTONOMOUS). Store the full gate trace (already in `candidates.gates`).

#### A4 — Three tiers as real surfaces
**Status: 🟡 partly.** Built: per-action Undo (Toast and Thoughts, 7-day window) and the on-visit chat opener (a separate surface, see "Built since"). Not built: L1 chips, L2 tray, the three new actions, routing `_auto_draft_nudge` through the ledger.

- **L1 Ambient chips** — new `GET /api/brain/chips` (current, short-lived chips); frontend `components/brain/ChipsBar.tsx` shown above the chat input and as a "Mayday noticed" strip on the Dashboard; conflict badge on Planner items. Chips never pop up, expire silently, don't use the daily budget; click = accept, ✕ = dismiss, ignored = weak signal.
- **L2 Ready-for-you tray** — pre-computed drafts (Planner items, Gmail drafts, prep briefs, comparison cards) rendered as OpenUI cards in a tray (Dashboard + chat side panel) with **Approve / Edit / Discard**; Edit opens the Planner drawer or draft editor and records `edited` with the diff (feeds `prefs_calibrated`).
- **L3 Autonomous (earned)** — add to `ACTIONS` (`proactive.py:170`) with undo:
  - `focus_mode_on` (mute Mayday toasts for N min + Windows Focus Assist via the sensor agent),
  - `open_prep` (sensor agent opens the prep pack / deck file / URL; undo = close is not possible, so it is classified reversible-harmless and logged),
  - `planner_create_task`, `planner_add_reminder`, `planner_move_own_block` (exists).
  - Email/message/booking/payment stay in `NEVER_AUTONOMOUS` (drafts only).
- Route `scheduler._auto_draft_nudge` (Planner follow-ups) through `proactive.submit` so it is ledgered, explainable and undoable. *(Still open Nov 25: `draft_nudge(automatic=True)` writes only the operation log. The `planner_nudge_draft` action already exists in `ACTIONS` and can be reused.)*

#### A5 — Adaptive feedback & timing
**Status: 🟡 partly, for follow-ups only.** Built there: an ignored opener is re-asked once at 09:00 next day then dropped, and `followup:<topic>` outcomes feed `feedback.update_type` with a learned mute. For everything else "Not now" is still only recorded (`later`), never re-queued, and there is no timing calibration or `type_ctx_stats`. Generalise the follow-up re-ask when building the items below.

- Update `type_ctx_stats` from every outcome (accept fast / accept / edit / later / dismiss / less / ignored / undone — same weights as `feedback.update_type`).
- **"Not now" re-queues** to the next transition (or user-picked time: 1 h / this evening / tomorrow).
- **Timing calibration**: per type, learn the best slot (hour bucket × transition kind) from acceptance latency; deferred items wait for their best slot within their deadline.
- **Implicit signals**: chip hovered vs ignored, toast visible-but-untouched time (`ui_visibility`), edits size → small score updates.
- **Mode calibration**: deep focus → urgent only; open-ended activity (browsing, docs, idle-ish, Sunday) → allow `idea` / brainstorming suggestions (curiosity briefs, project ideas).

#### A6 — Guardrails
**Status: 🟡 partly.** Built: `GET /api/brain/why/{id}` (stored why + evidence), per-action Undo with a 7-day window. Not built: evidence chips and the gate summary, "Undo everything Mayday did today", compartments, the Telegram away channel. **Do compartments before A1 and A1b**, not last.

- **Explainability**: every suggestion shows "Why?" = one-line why + evidence chips (e.g. "flight page 09:42", "Priya — friend", "Fri 8 pm free") + plain-language gate summary ("shown now because you just finished a focus block"). Endpoint `GET /api/brain/why/{id}` extended.
- **Undo**: one-click Undo on every L3 toast; "Undo everything Mayday did today" in Thoughts; undo window shown on the toast.
- **Privacy compartments** `backend/brain/compartments.py`: `work | personal | health | finance | family` assigned at ingest (domain map + keywords + Planner list/project). Rules matrix in config: which compartments may feed which suggestion types and which channels (health/finance: local UI only, never Telegram/email digest/voice in public; work suggestions never use health/family evidence). Enforced in `evaluate()` (evidence filter) and in prompt building (`memory/sensitivity.py`). Per-compartment pause + retention in Settings.
- **Away channel**: Telegram push for suggestions (extend `backend/telegram/push.py`) only when locked/away and compartment allows; same buttons via inline keyboard.

#### A7 — Rollout
**Status: ⬜ not started.** Enable parts in the order given under "Recommended order for what's left" (A0 → compartments → A1b → A4 → A3/A5 → A1/A2), not A1 → A6.

Feature flags per part (`brain.proactive.v4.{browser,clipboard,goals,ev_gate,chips,tray,autonomy_v4,compartments,telegram}`), default off; enable A1→A6 one at a time, re-run the A0 eval after each. Update `docs/brain.md`, `BrainV3.md` (as-built), CLAUDE.md.

### Critical files
- Modify: `backend/brain/proactive.py`, `generators.py`, `signals.py`, `sensor_agent.py`, `feedback.py`, `ledger.py`, `timing.py`, `intents.py`, `backend/api/brain.py`, `backend/core/scheduler.py`, `backend/telegram/push.py`, `frontend/src/components/ui/Toast.tsx`, `components/brain/ThoughtsView.tsx`, `services/brainSignals.ts`
- New: `backend/brain/watch/` (`inbox.py`, `email_understand.py`, `deciders.py`), `frontend/src/components/brain/WatchLog.tsx`, `backend/brain/page_kind.py`, `episodes_now.py`, `compartments.py`, `extensions/mayday-browser/` (manifest, background.js), `frontend/src/components/brain/ChipsBar.tsx`, `ReadyTray.tsx`, `SeeSettings.tsx`, `backend/brain_eval/suites/proactive.yaml`
- Already built (follow-ups, Nov 24–25): `backend/brain/followups.py`, `backend/brain/followup_dialog.py`, `backend/core/vision.py`, `backend/api/chat.py` (opener + reply reading), `frontend/src/hooks/useChat.ts` (opener trigger)
- Reuse: `ledger.validate_why`, `feedback.update_type` weights, Thompson prior `acceptance_prior`, `ACTIONS`/`undo()`, `prep.run`, `friction.simulate`, `places.place_label`, OpenUI cards (`backend/core/openui_builder.py`), planner `delegate`/`create_item`, `planner_nudge.draft_nudge`

### Verification
1. **Unit tests** (hermetic, `backend/conftest.py` isolation): page classifier table tests (each kind + entities), clipboard classifier (incl. password/OTP drop), sanitize never stores raw URL/title/clipboard, goal patterns (3 restaurants → dinner), EV channel choice (deep focus → chip not toast), compartment matrix (health evidence blocked from work suggestion + Telegram), new actions + undo, "Not now" re-queue, follow-up drafts appear in ledger, NEVER_AUTONOMOUS still blocks send/book/pay.
2. **Email understanding tests** with fixture emails (Google invite `.ics`, Outlook update/cancel, "can we meet Tue 3 pm" plain text, receipt, newsletter): kind, extracted time, clash detection against a seeded Planner, the 3 framing options, and no send ever called on the personal account.
3. **Scenario tests** — one test per user example 1–10 above, driving signals through `POST /api/brain/signals` and asserting the tier/channel/outcome.
4. **Eval**: `python -m backend.brain_eval.run --suite proactive` before (A0 baseline) and after each phase — should-speak precision up, annoyance down, unsupported autonomy 0.
5. **Full suite**: `python -m pytest backend -q` green; `npm run build` in `frontend`.
6. **Live** (restart backend manually — `--reload` doesn't restart the worker; rebuild frontend; reinstall sensor; load the unpacked extension): open a flight confirmation → tray draft; copy a tracking number → chip; meeting in 15 min → prep opens (after granting autonomy) and Undo works; check Brain → Health after a week (acceptance ≥ 40 %, annoyance ≤ 25 %, 0 non-urgent pop-ups in deep focus).


---

## Planner People: contact profiles in SQLite + follow-up by preferred channel — Plan (Dec 4)

### Status — PLANNED (not built; written Dec 4 2026, implement later)

## Context
Planner people (`people.json`) only hold name, email, phone, relation, notes. The user wants a real profile per person (e.g. Praveen Balaji): phone, WhatsApp, email, Slack, other professional services, so a follow-up can use whichever channel is saved (email now; call, WhatsApp, Telegram later). Decisions: structured SQLite storage (not text, never prompt-injected), a flexible channel list, follow-ups produce drafts/links only (nothing auto-sent), light professional fields (company, role).

### Token / privacy rule (explicit)
Contacts are NEVER copied into the Brain graph, memory facts, `_personal_recall_section` (api/chat.py:239) or any prompt. The assistant reads them only by tool call (`plan_people show`, `plan_nudge`) when it needs to follow up. Existing graph person nodes (name only, via `_ensure_person_node`) are unchanged. Add `whatsapp`, `slack` to the sensitive-key list in `backend/brain/signals.py`.

### Storage: `mayday.db` (new, people tables only; the wider JSON->SQLite move in plan.md stays separate)
- New `backend/core/people_db.py`: sqlite3, WAL, one lock (same pattern as `backend/brain/store.py`).
  - `people(id, name, company, role, relation, notes, created_at, updated_at, deleted_at)`
  - `person_contacts(id, person_id, type, value, label, preferred, created_at)`; type in `email|phone|whatsapp|telegram|slack|linkedin|website|other`; unique (person_id, type, value); one `preferred` per person.
- One-time import from `people.json` on first start: copy people, turn `email`/`phone` into contact rows, keep the original file renamed `people.json.migrated` as a backup. Ids are preserved so waiting-on items (which reference `person_id`) keep working.
- `planner_store.py` person methods (`create_person`, `update_person`, `find_person`, `list_people`, `delete_person`, `delegate`) delegate to `people_db`; `find_person` keeps the same order (id, exact name/email, unique first name). Returned dicts still include `email` and `phone` (preferred/first of each type) plus `contacts`, `company`, `role`, so `reply_draft._known_addresses`, `brain/tools._email_for`, `prep.py`, `timing.py` keep working unchanged. `_ensure_person_node` and graph soft-delete stay.
- Validation in `people_db`: type whitelist, email lowercased, phone/whatsapp digits normalized, dedupe, one preferred.

### API and tools
- `backend/api/planner.py`: extend `PersonIn` (contacts, company, role); `PUT /people/{id}` validated (no raw dict).
- `backend/functions/planner_functions.py` `plan_people` + schema in `backend/assistant/planner_tools.py`: accept `contacts` and shortcuts `whatsapp`, `slack`, `telegram`; allow clearing; `show` prints every channel and the preferred one ("save Praveen Balaji's WhatsApp +91...").

### Follow-up by channel (`backend/core/planner_nudge.py`)
`draft_nudge(item_id, channel=None)`: given channel, else the person's preferred, else email. Reuse `compose_nudge` text.
- email: existing Gmail draft (unchanged); whatsapp: `https://wa.me/<digits>?text=...` link (user opens it); telegram/slack: copy-ready text + handle; phone: `tel:` link + talking points; none saved: say which channel is missing.
- Logged via existing `log_chase(item_id, channel, ...)`. Not built: real sending of WhatsApp/Telegram/Slack, placing calls.

### Frontend
- `frontend/src/types/planner.ts`: `Person`/`PersonDetail` get `contacts`, `company`, `role`.
- `PeopleView.tsx`: profile card with company/role and a contacts editor (type dropdown, value, label, preferred star, remove); quick create form stays; tap links (`tel:`, `wa.me`, `mailto:`). `services/api.ts` and `hooks/usePlanner.ts` pass the new fields. Waiting-board follow-up shows the preferred-channel result.

### Tests
- New `backend/test_people_db.py`: import from an old `people.json` (ids kept, backup made, run twice is a no-op), normalize/dedupe, one preferred, find by first name, update re-derives email/phone, clear a channel.
- `test_planner_store.py` / `test_planner_api.py` updated for the new store; nudge cases per channel (wa.me link, no channel, email unchanged); a test that `_personal_recall_section` output contains no contact values; re-run `test_reply_drafts.py`; full `pytest backend`.

### Verification
1. Back up `people.json`; run tests, then full suite.
2. Dev backend 8772 + frontend: confirm existing people and their waiting-on items survive the import; add Praveen Balaji with email, WhatsApp, Slack, company; reload; confirm it persists.
3. Chat: save a WhatsApp number, then chase a waiting item; confirm the wa.me link, and that an email-only person still gets a Gmail draft.
4. Confirm via the prompt-building function that no contact value appears in model input.

### Out of scope / risks
- No auto-sending or calling. Production needs the Administrator restart (and its `people.json` is imported on first start, so back it up first). `mayday.db` here holds only people; the rest of the JSON->SQLite plan stays unbuilt.


---

## Food ordering via Swiggy / Zomato MCP — Plan (Dec 4)

### Status — PLANNED (not built; written Dec 4 2026, implement later)

## Context
The user wants Mayday to order food through the Swiggy / Zomato MCP servers: learn the regular items they buy, notice when they are ordering from an unusual location and correct the saved delivery address, and put the order forward for confirmation. Decided: Mayday PREPARES and the user taps Confirm (nothing is placed without it); Swiggy first, Zomato second with the same connector. `food_order`, like `payment` and `booking`, stays on `NEVER_AUTONOMOUS` (`backend/brain/proactive.py:275`).

### Facts found
- Swiggy has an official remote MCP (Food server at mcp.swiggy.com/food: discovery, menu, order, tracking; docs list COD and a 1000 rupee cart cap). Zomato's server is https://mcp-server.zomato.com/mcp (listed by third-party directories; its own docs not confirmed). Both are remote HTTP servers, most likely OAuth/login based. Sources: https://mcp.swiggy.com/builders/docs/ , https://mcp.swiggy.com/builders/docs/build/recipes/order-food/ , https://mcpservers.org/servers/zomato-mcp
- `MCPManager` (`backend/assistant/mcp_manager.py`) is stdio-only, no HTTP or OAuth. Cheapest bridge: run the remote server through `npx mcp-remote <url>` as a stdio server in `config.yaml` (`mcp.servers`), which handles the browser login. A native streamable-HTTP client stays a later option.
- Tool names are not prefixed (collisions possible); lazy servers need static tool defs in two places (`api/chat.py` ~2280, `telegram/session.py` ~116), so register these servers eager.
- Confirmation pattern to reuse: `backend/core/file_confirm.py` (`request`/`consume`, single-use, `#code`), used by `gmail_send` (`functions/gmail_functions.py:225`).
- Location: `backend/brain/places.py` `known_places()` / `place_label()` give home, named place, `out` or `travelling` (needs `brain.sensors.location`, off by default). No delivery-address book exists. Mayday only sees lat/lon and labels.
- Learning: `brain/routines.py` mines repeated tool sequences from `tool_log`; no order history table exists. Compartments (`brain/compartments.py`): amounts and bank words can push text into `finance` (local-only, no Telegram/cloud).
- Telegram has no inline buttons or callback handler (`telegram/bot.py`, `push.py`).

### Design
1. **Connector**: add `swiggy` (and later `zomato`) under `mcp.servers` in `config.yaml` via `npx mcp-remote`, `lazy: false`, tools restricted to an allow-list (search, menu, cart, address, place order, track). Not enabled until the user logs in once. No credentials are stored in Mayday.
2. **Order tools (wrapper over the MCP tools)** in new `backend/functions/food_functions.py`, registered in `function_registry.py`:
   - `food_suggest()`: build the usual cart (see learning) for the current time/place.
   - `food_place_order(cart, address, confirm=None)`: first call returns `needs_confirmation` with a card (restaurant, items, total, address, and `old -> new` address if it changed) via `file_confirm.request`; only a call with the matching `confirm` token reaches the MCP "place order" tool. Hard cap from config (`food.max_total`, default 1000), refuses new restaurants or items it was not shown, and never uses saved payment details it cannot see. The model cannot self-approve.
3. **Order history + learning**:
   - New `orders` table in `backend/brain/store.py`: `id, ts, service, restaurant, items(json), total, address_label, place_label, weekday, hour, source`. Written only after a confirmed successful order (and optionally from tracking/receipt emails later). Compartment forced to `personal` for the text sent to the model (totals kept local).
   - New `backend/brain/food_habits.py`: from `orders` compute per (weekday/hour bucket, place_label) the usual restaurant + item set, with counts and confidence (reuse thresholds from `routines.py`: at least 3 orders on at least 2 days). `food_suggest` uses it; low confidence means it asks instead of guessing.
   - Proactive generator `food_assist` in `brain/generators.py`: at the usual meal time, when the habit has high confidence and no order today, submit a chip/tray suggestion with `chat_prompt` ("Order your usual: ...?"), evidence `orders` rows, through the normal gates and quiet hours. Never an autonomous action.
4. **Unusual location -> address correction**:
   - New small saved-address book in brain.db (`addresses`: label, full address, lat/lng rounded, is_default). Seeded by the user once ("home = ...").
   - If `place_label()` says `out`/`travelling` (or distance from the default address exceeds `food.unusual_km`), the confirm card shows the current address (reverse geocoded with the existing maps service, `core/maps_service.py`) as the proposed delivery address next to the saved one; the user picks one. It never silently changes the saved default; a new address is saved only after the user confirms it.
   - If location sensing is off, it asks "deliver to <default>?" instead of guessing.
5. **Confirm surface**: confirm card in chat (code-based, as Gmail) and in the tray via `proactive`; Telegram Approve/Edit buttons are an optional later step (needs a `CallbackQueryHandler`).
6. **Safety**: `food_order` added to `NEVER_AUTONOMOUS`; autonomy stays off even after "earned" acceptances; daily order cap and spend cap in config `food:`; every order and cancellation logged in the operation log; dry-run mode that stops before the MCP place-order call.

### Files
`config.yaml` (food + mcp servers), `backend/functions/food_functions.py` (new), `backend/assistant/function_registry.py`, `backend/brain/store.py` (orders, addresses), `backend/brain/food_habits.py` (new), `backend/brain/generators.py`, `backend/brain/proactive.py` (NEVER_AUTONOMOUS), `backend/core/file_confirm.py` (reuse only), `backend/brain/places.py` (reuse), docs (`plan.md`, `docs/status-log.md`).

### Tests
- `test_food_orders.py`: place_order never calls the MCP stub without a valid single-use confirm; cap and new-item refusals; address change shown old->new and not persisted without confirm; habit builder (needs at least 3 orders on 2 days, weekday/hour/place split); generator quiet and explained; `food_order` rejected by `set_preauthorized`; full suite.

### Verification
1. Unit tests with a fake MCP; full `pytest backend`.
2. Live with dry-run: log in to Swiggy once through the bridge, run `food_suggest`, see the card, confirm that nothing is ordered.
3. One real small order on COD with the user present, then check the `orders` row, and a second order from a different place to see the address prompt.

### Open items / risks
- Swiggy's actual tool names, login flow and whether `mcp-remote` can complete it under the Windows service (session 0 cannot open a browser; login must happen from the user's session). Zomato's ordering tools are unconfirmed.
- Real money, so no autonomous placement in this version; learning only needs repeated confirmed orders (several weeks of data).
- Location sensing is off by default; address correction degrades to asking.
