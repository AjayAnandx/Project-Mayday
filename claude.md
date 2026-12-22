# Mayday — Conversation Summary


## Goal
Desktop AI personal assistant with:
- **Planner** (V2: unified tasks, events, reminders, waiting-on/delegation, people, recurrence, time-blocking, email digest — replaced the separate Todo + Calendar apps)
- **LLM chat** (Ollama with tool calling via OpenAI-compatible API)
- **Dashboard** (default landing page with stats, upcoming events, weather, recent activity, AI news)
- **Real-time voice** (speech-in/speech-out, interruptible — functional, browser SpeechRecognition + Deepgram/SpeechSynthesis TTS)

See `FutureAdvancement.md` for planned **Hawk Eye** website monitoring feature (architecture, data model, phase plan, edge cases).


## Tech Decisions

| Decision | Choice |
|----------|--------|
| Language | Python 3.11+ (backend) + TypeScript (frontend) |
| Frontend | React 18 + TypeScript + Vite |
| Styling | Tailwind CSS (black + green custom palette) |
| Desktop | Electron (BrowserWindow + FastAPI subprocess) |
| Backend | FastAPI + uvicorn |
| Brain | Knowledge graph + Brain V2 memory in SQLite `brain.db` (WAL, FTS5, local `nomic-embed-text` embeddings) behind `backend/brain/store.py`; see `docs/brain.md` |
| Data | SQLite per store since 2026-12 (see `docs/storage.md`): conversations + operations in `mayday.db`, research/projects/planner in `.db` files beside their JSON (JSON imported once, kept as backup); research store at `data.research_path` (config.yaml) with topics under `topics\{slug}\` (notes/*.md + outputs/) |
| Chat streaming | WebSocket (`/ws/chat` — token-by-token) |
| LLM | Ollama local — `gemma4:31b-cloud` |
| STT | Web Speech API `SpeechRecognition` (frontend, on-device, primary) |
| TTS | Deepgram TTS (primary) → browser `SpeechSynthesis` (fallback) |
| VAD | Browser built-in (SpeechRecognition handles VAD internally) |
| Conv memory | Per-day files in `conversations/YYYY-MM-DD.json` + `index.json` for fast lookup |
| Icons | `lucide-react` |
| Animations | `motion` (framer-motion) |
| Markdown render | `react-markdown` + `remark-gfm` + `rehype-highlight` |
| Graph viz | `cytoscape` (force-directed, cose layout) |
| Search | Hash-based trigram inverted index (NgramIndex) + trie prefix tree (SearchTrie) + TF-IDF ranker — O(1) exact substring matching, 50–700× faster, zero accuracy regression |
| Tool selection | Inverted group index (TF-IDF weighted, BM25 saturation, group-penalty) — replaces hand-written keyword regexes; **92% precision, 91% recall, <<0.01ms** per query |


## Architecture
- **Two-process**: FastAPI backend (uvicorn) + React frontend (Vite dev / Electron)
- Vite proxies `/api` → `localhost:8772` (dev) / `localhost:8771` (NSSM production service) and `/ws` → `ws://localhost:8772` (dev) / `ws://localhost:8771` (production)
- Local JSON-backed data store for todos, events, conversations; per-month operation log under `operations/`
- **Dashboard** is the default landing page (stats summary, upcoming events, recent activity, weather widget, AI news feed)
- Ollama OpenAI-compatible API (`/v1/chat/completions`) for LLM with tool calling
- 60+ built-in function tools: 8 project/task + 5 todo/event CRUD + 2 event query + 5 memory + 2 conversation + 3 screenshot + 3 notifications/reminder + 3 misc (set_status, suggest_skill, capture_page_screenshot) + 11 system/file + query_operations + unified_search + get_weather + 11 sandbox + 5 scaffold/component + 3 visual testing + 8 browser/playwright + 8 data analysis pipeline (import_data, import_data_to_store, list_imported_files, web_search_and_fetch, extract_data_from_sources, batch_add_data_points, export_research_dataset, list_research_outputs)
- MCP tools merged alongside built-in tools: local git ops (`mcp_server_git`), GitHub API (`github-mcp-server`), Exa AI Search (`exa-mcp-server`), Selenium browser (`mcp-server-selenium`), UI design (`@ui-layouts/mcp`, `@magicuidesign/mcp`), Playwright browser (`@executeautomation/playwright-mcp-server`)
- Tool selection: Inverted group index (TF-IDF weighted, BM25 saturation, group-penalty) — replaces 4 hand-written keyword regexes; **92.2% precision, 90.8% recall**, <<0.01ms per query
- **Project code is written by Claude Code**, supervised by Mayday: `cc_task` / `cc_stop` (`backend/core/claude_worker.py`, `backend/functions/claude_code_functions.py`, config `claude_code:`). The old opencode MCP server is gone. Plan: `docs/plans/claude-code-supervisor-plan.md`
- `MCPManager` connects stdio subprocesses per WebSocket session, discovers tools, dispatches calls
- `mcp_server_git` — 12 tools for local git operations (status, log, diff, commit, branch)
- `github-mcp-server` — GitHub API tools (search repos, list commits, read files, repo info on any public repo)
- `exa-mcp-server` — 3 web search tools: `web_search_exa` (basic), `web_fetch_exa` (URL content), `web_search_advanced_exa` (filters, domains, dates, categories)
- Requires `GITHUB_PERSONAL_ACCESS_TOKEN` env var (stored in `config.yaml`)
- Requires `EXA_API_KEY` env var (stored in `config.yaml`) for Exa MCP server (get from https://dashboard.exa.ai/api-keys)
- WebSocket protocol: `token`/`tool_call`/`done`/`error` message types
- Voice pipeline: Mic → SpeechRecognition → LLM → Deepgram/SpeechSynthesis → Speakers (mic OFF during TTS, 1500ms echo cooldown after)
- Notification system: scheduler fires reminders → in-memory list + queue → REST polling (`GET /api/notifications/fired`) + optional WebSocket
- Frontend polls `/api/notifications/fired` every 3s — reliable, no WebSocket proxy dependency
- In-app `ReminderDialog` modal (DOM-based, no browser permission needed) + `Toast` component
- Browser `Notification` API used best-effort (permission requested on first user click)
- Panels auto-refresh after LLM tool calls (todos + calendar update live)
- Operation Log: per-month indexed file storage (`operations/YYYY-MM.json`), 5 in-memory indexes, `query_operations` LLM tool, auto-context injection for historical queries
- Knowledge Graph "Brain" persists todos, events, conversations, people, user facts and relationships as typed nodes + edges, stored in SQLite `brain.db` since Brain V2 (`memory_graph.json` = pre-migration backup / `memory.backend: json` rollback)
- **Brain V2** (`backend/brain/`, guide `docs/brain.md`): evidence-checked capture → `facts` (quote + confidence + supersede), hybrid recall (FTS5 + IDF + adaptive embeddings + graph, pronoun resolution) + "Now" block, tool planner (≤30 tools + `tool_search`, memory-resolved recipients, `tool_log`), nightly/weekly reflection (episodes, persona). Measure with `python -m backend.brain_eval.run`
- Memory tools: `remember`, `recall`, `recall_entity`, `forget` — available to LLM alongside built-in tools
- Auto-sync: todo/event CRUD → graph nodes; conversation CRUD → conversation nodes
- Auto-query: LLM context injection of relevant memories before each response
- 4 tools for LLM: `remember` (store fact), `recall` (search), `recall_entity` (entity detail), `forget` (remove fact)
- Conversations stored as per-day files (`conversations/2026-06-17.json`) with `index.json` for fast listing
- `get_conversations` tool: LLM can retrieve conversations from a specific date (`get_conversations(date="2026-06-17")`)
- `GET /api/conversations?date=` filter: REST API accepts `?date=YYYY-MM-DD` to filter by day


## Where the detail lives (read only when the task needs it)

| Need | File |
|------|------|
| Every feature built so far, with dates and test counts (append new entries here) | `docs/status-log.md` |
| Folder and file tree | `docs/project-structure.md` |
| One-line description per important file | `docs/relevant-files.md` |
| REST endpoints and the WebSocket protocol | `docs/api-endpoints.md` |
| Brain V2 (memory), guide | `docs/brain.md` |
| Running notes, open work, decisions, watch-outs | `SessionNotes.md` |
| Plans, per-feature designs | `plan.md`, `docs/*.md` (e.g. `a6-compartments-design.md`, `a1b-reply-drafts-design.md`) |
| LLM gateway, deployment, architecture decisions | `docs/llm-gateway.md`, `docs/deployment.md`, `docs/adr.md` |

Rules for keeping this file short: add new feature notes to `docs/status-log.md`, not here; keep this file to what every session needs (goal, stack, architecture, how to run, gotchas).

## Data Flow
```
User types → WebSocket.send()
  → FastAPI receives → Engine processes
    → LLM.chat() → Ollama
    → if tool_calls: dispatch → DataStore → WS.send({tool_call})
    → if content: LLM returns tokens → WS.send({token}) each
  → WS.send({done})
  → React ChatPanel renders tokens in real-time
  → React CalendarPanel / TodoPanel auto-refresh on tool_call
```


## Color Palette (`tailwind.config.js`)
```
crust:   '#050505'     (near-black root bg)
mantle:  '#0d0d0d'
base:    '#141414'     (dark charcoal)
surface0:'#1c1c1c'
surface1:'#262626'
surface2:'#303030'
overlay0:'#525252'
overlay1:'#737373'
overlay2:'#999999'
subtext0:'#a3a3a3'
subtext1:'#cccccc'
text:    '#e5e5e5'
accent:  '#22c55e'
green:   '#22c55e'     (single accent color everywhere)
red:     '#ef4444'
yellow:  '#eab308'
```


## How to Run

### Dev mode (two terminals)
```bash
# Terminal 1 — Backend
uvicorn backend.main:app --reload --port 8772 --reload-exclude 'projects/**' --reload-exclude 'operations/**' --reload-exclude 'conversations/**' --reload-exclude 'screenshots/**'

# Terminal 2 — Frontend
cd frontend && npm run dev
```

### Or with root package.json
```bash
npm run dev
```

### Electron (production-like)
```bash
npm run build         # Build frontend
npx electron .        # Launch Electron (spawns backend + loads frontend)
```

Set `model` in `config.yaml` to any model available in your local Ollama (`ollama list`).

Set `GITHUB_PERSONAL_ACCESS_TOKEN` in `config.yaml` `env:` section for GitHub MCP tools.

Set `EXA_API_KEY` in `config.yaml` `env:` section for Exa MCP tools.


## Known Issues
- Voice mode requires Chrome or Edge (SpeechRecognition not supported in Firefox/Safari)
- Deepgram TTS requires internet access; falls back to browser SpeechSynthesis if unavailable
- Frontend WebSocket connects on mount — reconnection logic is basic (3s retry)
- Electron dev mode requires FastAPI running separately; production mode serves built frontend from FastAPI
- Playwright MCP server available globally as `@executeautomation/playwright-mcp-server` — no npx needed, reference by direct path in config
- MCP `mcp_server_git` tools require `repo_path` — LLM may need explicit guidance to pass the correct path
- LLM model `gemma4:31b-cloud` is cloud-proxied — may have higher latency than local models. Set to any `ollama list` model for local inference
- Chat engine uses non-streaming LLM calls despite streaming infrastructure existing in `LLMClient.stream_tokens()`


## Knowledge Graph Node Visual Style

| Type | Hex | Shape |
|------|-----|-------|
| `user` | `#22c55e` (green) | Rounded rectangle |
| `todo` | `#eab308` (yellow) | Rounded rectangle |
| `event` | `#3b82f6` (blue) | Rounded rectangle |
| `concept` | `#a855f7` (purple) | Ellipse |
| `conversation` | `#737373` (gray) | Rounded rectangle |
| `tag` | `#f97316` (orange) | Diamond |
| `date` | `#525252` (dark gray) | Ellipse |
| `project` | `#f59e0b` (amber) | Rounded rectangle |
| `personality` | `#ec4899` (pink) | Ellipse |
| `research` | `#14b8a6` (cyan) | Ellipse |

