# Mayday — project structure

Moved out of CLAUDE.md to keep it short. Update here when files move.

## Project Structure
```
mayday/
├── backend/                          # Python FastAPI
│   ├── main.py                       # FastAPI app (CORS, routers, health check)
│   ├── requirements.txt
│   ├── bin/
│   │   └── github-mcp-server.exe     # GitHub MCP pre-built binary (v1.3.0)
│   ├── api/
│   │   ├── todos.py                  # Todo CRUD routes
│   │   ├── events.py                 # Event CRUD routes
│   │   ├── conversations.py          # Conversation routes
│   │   ├── search.py                 # Unified search across all stores
│   │   ├── dashboard.py              # Dashboard aggregation, weather, AI news
│   │   ├── data_import.py            # Excel/CSV upload, parse, import-to-store routes
│   │   └── chat.py                   # WebSocket endpoint (streaming)
│   ├── core/
│   │   ├── data_store.py             # JSON persistence (thread-safe)
│   │   ├── config.py                 # YAML config loader
│   │   ├── operation_log.py          # Per-month operation log (indexed, thread-safe)
│   │   ├── search_index.py           # Hash-based n-gram index + trie + TF-IDF ranker
│   │   ├── tool_selector.py          # Inverted group index for LLM tool selection
│   │   ├── project_runner.py         # Isolated subprocess sandbox per project (allowlist, PID tracking)
│   │   ├── sandbox.py                # 11 sandbox LLM tools wrapping ProjectRunner
│   │   ├── component_store.py        # Reusable UI component CRUD (JSON-backed)
│   │   ├── dev_monitor.py            # HTTP health pinger + auto-restart for dev servers
│   │   ├── evolution.py              # Post-build iteration analysis (ops log + graph)
│   │   ├── query_classifier.py       # Regex intent classifier for query routing
│   │   ├── local_playwright.py       # Direct Playwright wrapper (navigate, screenshot, interact)
│   │   ├── extraction_pipeline.py    # Web search → extract → structure → store pipeline
│   │   └── project_index.py          # Folder-level search index over project files
│   ├── memory/
│   │   ├── __init__.py
│   │   ├── knowledge_graph.py        # KnowledgeGraph singleton (JSON-backed, thread-safe)
│   │   └── memory_tools.py           # 4 LLM tools: remember, recall, recall_entity, forget
│   ├── assistant/
│   │   ├── llm_client.py             # Ollama HTTP client (streaming, tool calling)
│   │   ├── function_registry.py      # 13 tool definitions + dispatch (9 local + 4 memory)
│   │   ├── mcp_manager.py            # MCP stdio connection, tool discovery, dispatch
│   │   ├── exa_tools.py              # Static tool defs for 3 Exa search/fetch tools
│   │   ├── skill_manager.py           # SkillManager — scan SKILL.md files, registry, apply
│   │   ├── playwright_runner.py       # Thin adapter delegating to local_playwright
│   │   ├── playwright_tools.py        # Static tool defs for 7 Playwright actions
│   │   └── memory/
│   │       └── conversation_manager.py  # Context window (last 20 messages)
│   ├── functions/
│   │   ├── todo_functions.py         # Todo CRUD implementations
│   │   ├── calendar_functions.py     # Event CRUD + search implementations
│   │   ├── document_functions.py     # PDF upload/read/search/list/delete/rename + project copy
│   │   ├── system_functions.py       # System control + file access tools (11 tools)
│   │   ├── browser_functions.py      # Selenium/Playwright browser tools for LLM
│   │   ├── scaffold_functions.py     # UI scaffold + component store tools
│   │   ├── visual_testing.py         # Visual diff + element check tools
│   │   ├── research_functions.py     # Research CRUD + notes + search + promote LLM tools
│   │   ├── data_import.py            # Excel/CSV parse → structured data → data_points LLM tools
│   │   ├── data_export.py            # export_research_dataset → CSV in uploads/
│   │   └── web_research.py           # web_search_and_fetch / extract_data_from_sources tools
│   ├── core/
│   │   ├── research_store.py         # ResearchStore (config-path JSON store, topic notes/promote/graph sync)
│   │   ├── research_index.py         # Folder-level NgramIndex/SearchRanker over topics + notes + artifacts
│   │   └── report_generator.py       # Markdown report builder + chart JSON generator
│   └── voice/
│       ├── router.py                 # Voice REST + WebSocket endpoints
│       ├── deepgram_stt.py           # Deepgram STT WebSocket relay
│       └── deepgram_tts.py           # Deepgram TTS REST synthesis
│
├── frontend/                         # React + Vite + TypeScript
│   ├── index.html
│   ├── package.json
│   ├── vite.config.ts
│   ├── tailwind.config.js
│   ├── postcss.config.js
│   ├── tsconfig.json
│   └── src/
│       ├── main.tsx
│       ├── App.tsx                   # Page routing root (ChatProvider)
│       ├── index.css                 # Tailwind + black/green theme (scrollbar)
│       ├── context/
│       │   └── ChatContext.tsx        # Shared WebSocket context
│       ├── components/
│       │   ├── layout/
│       │   │   └── Sidebar.tsx       # Pill-shaped top nav bar (Chat/Todos/Calendar)
│       │   ├── chat/
│       │   │   ├── ChatPanel.tsx     # Message list, pill input, send, loading dots
│   │   │   ├── MessageBubble.tsx # User/assistant/tool pill-shaped bubbles
│   │   │   ├── MarkdownRenderer.tsx # react-markdown styled renderer for LLM output
│   │   │   └── SkillSuggestionCard.tsx # Skill suggestion card with Confirm/Dismiss
│       │   ├── todos/
│       │   │   ├── TodoPanel.tsx     # List, search, filter, add button
│       │   │   ├── TodoItem.tsx      # Single todo row with toggle/edit/delete
│       │   │   └── TodoDialog.tsx    # Create/edit form modal
│       │   ├── calendar/
│       │   │   ├── CalendarPanel.tsx # Month navigation + grid
│       │   │   ├── MonthGrid.tsx     # Calendar grid with event dots
│       │   │   ├── DayCell.tsx       # Single day cell
│       │   │   └── EventDialog.tsx   # Create/edit form modal
│       │   └── ui/                   # Shared primitives
│       │       ├── Button.tsx        # rounded-full pill buttons
│       │       ├── Input.tsx         # rounded-xl with green focus ring
│       │       ├── Select.tsx
│       │       ├── Checkbox.tsx
│       │       ├── Modal.tsx         # rounded-2xl backdrop blur
│       │       └── Badge.tsx
│       ├── brain/
│   │   ├── BrainPanel.tsx       # Main graph page with search bar
│   │   ├── GraphCanvas.tsx      # Cytoscape.js force-directed graph
│   │   └── NodeDetail.tsx       # Side panel for selected node info
│   ├── dashboard/
│   │   ├── DashboardPanel.tsx   # Main container with layout grid
│   │   ├── StatsSummary.tsx     # Open/overdue todos, events, projects
│   │   ├── UpcomingEvents.tsx   # Next 7 days of events
│   │   ├── RecentActivity.tsx   # Last 10 operation log entries
│   │   ├── WeatherWidget.tsx    # Chennai weather from wttr.in
│   │   └── AINewsWidget.tsx     # Exa API AI news feed
│   ├── data/
│       │   ├── AnalysisPanel.tsx    # Data workspace (Import / Web Research / Data Points / Charts)
│       │   └── DataImportPanel.tsx  # Excel/CSV drag-drop upload + preview
│   ├── search/
│       │   └── SearchOverlay.tsx    # Ctrl+K search modal with categorized results
│       ├── hooks/
│       │   ├── useChat.ts           # WebSocket hook (token streaming)
│       │   ├── useTodos.ts          # REST CRUD with search/filter
│       │   ├── useEvents.ts         # REST CRUD
│   │   ├── useGraph.ts          # Memory graph data fetching
│   │   ├── useDashboard.ts      # Dashboard aggregation + weather + AI news
│   │   ├── useSearch.ts         # Debounced unified search hook
│   │   ├── useVoice.ts          # Browser SpeechRecognition + SpeechSynthesis hook
│   │   ├── useBackendVoice.ts   # Voice mode hook (SpeechRecognition STT + Deepgram/SpeechSynthesis TTS)
│   │   ├── useDataAnalysis.ts   # Data import / web research / data points / charts hook
│       │   └── use-auto-resize-textarea.ts
│       ├── services/
│       │   ├── api.ts               # Typed REST client
│       │   └── websocket.ts         # WebSocket client with auto-reconnect
│       ├── lib/
│       │   └── utils.ts             # cn() utility
│       └── types/
│           ├── todo.ts
│           ├── event.ts
│           ├── conversation.ts
│           ├── chat.ts
│           ├── search.ts
│           ├── dashboard.ts
│           ├── data-import.ts
│           └── project.ts
│
├── electron/                         # Electron main process
│   ├── main.ts                      # BrowserWindow + spawn uvicorn
│   ├── preload.ts                   # Context bridge
│   └── electron-builder.yml         # Packaging config
│
├── conversations/                   # Per-day conversation files
│   ├── index.json                   # Fast lookup: id → date mapping
│   └── YYYY-MM-DD.json              # All conversations from that day
├── screenshots/                     # Screenshot images + index.json
├── operations/                      # Per-month operation log files
│   └── YYYY-MM.json                 # All operations from that month
├── uploads/                         # Imported Excel/CSV files + exported datasets (gitignored)
├── docker/
│   └── Dockerfile                   # Playwright sandbox container for project builds
├── docs/
│   └── adr.md                       # Architecture Decision Record (15 decisions)
├── plan.md                          # Implementation plans (MCP, tool latency, data pipeline, DSPy)
├── opencode.json                    # opencode permission config
├── main.py                          # Original PyQt6 entry (kept as reference)
├── ui/                              # Original PyQt6 widgets (kept as reference)
├── data_store.py                    # Original data store (kept as reference)
├── screenshots/                      # Screenshot images + index.json
├── config.yaml                      # Shared config (Ollama, voice, server)
├── package.json                     # Root scripts (dev runs backend + frontend)
├── requirements.txt                 # Python deps
└── CLAUDE.md                        # This file
```

