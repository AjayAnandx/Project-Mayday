# Mayday — API endpoints and WebSocket protocol

Moved out of CLAUDE.md. The live source of truth is `backend/api/` (FastAPI also serves `/docs`).

## API Endpoints (37 total)

### REST (37 total)
| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/health` | Health check |
| `GET` | `/api/todos` | List todos `?include_completed&q=` |
| `GET` | `/api/todos/check-duplicates` | Check for duplicate todos `?title=&due_date=&exclude_id=` |
| `POST` | `/api/todos` | Create todo |
| `PUT` | `/api/todos/:id` | Update todo |
| `DELETE` | `/api/todos/:id` | Delete todo |
| `GET` | `/api/events` | List events `?start_date&end_date&q=` |
| `GET` | `/api/events/check-duplicates` | Check for duplicate events `?title=&start_time=&exclude_id=` |
| `POST` | `/api/events` | Create event |
| `PUT` | `/api/events/:id` | Update event |
| `DELETE` | `/api/events/:id` | Delete event |
| `GET` | `/api/conversations` | List conversations `?date=YYYY-MM-DD` |
| `POST` | `/api/conversations` | Create conversation |
| `GET` | `/api/conversations/:id` | Get with messages |
| `DELETE` | `/api/conversations/:id` | Delete |
| `GET` | `/api/screenshots` | List screenshot metadata |
| `GET` | `/screenshots/{filename}` | Serve screenshot image file |
| `DELETE` | `/api/screenshots/{filename}` | Delete screenshot + index entry |
| `GET` | `/api/memory/graph` | Full knowledge graph |
| `GET` | `/api/memory/graph/search?q=` | Search graph nodes |
| `GET` | `/api/memory/graph/node/:id` | Node + neighborhood |
| `DELETE` | `/api/memory/graph/node/:id` | Delete node + edges |
| `GET` | `/api/memory/stats` | Node/edge counts |
| `POST` | `/api/memory/repair` | One-time cleanup of junk nodes + stale projects |
| `GET` | `/api/search` | Unified search across todos, events, conversations, graph, operations `?q=&limit=` |
| `GET` | `/api/search/prefix` | Prefix/autocomplete search `?q=&limit=` (trie-based) |
| `GET` | `/api/dashboard` | Aggregate stats, upcoming events, recent activity |
| `GET` | `/api/dashboard/weather` | Live weather from wttr.in |
| `GET` | `/api/dashboard/ai-news` | AI news from Exa API (cached 1h) |
| `GET` | `/api/voice/status` | Backend voice status (STT/TTS engine info) |
| `POST` | `/api/voice/transcribe` | Upload audio blob for transcription (stub) |
| `GET` | `/api/gmail/status` | Gmail connect status (`authenticated`, `agent_email`) |
| `GET` | `/api/auth/gmail/start?account=` | 302 to Google OAuth (login_hint=Mayday mailbox; Desktop client, loopback needs no pre-registration) |
| `GET` | `/api/auth/gmail/callback` | OAuth code exchange → `tokens/agent_token.json` + getProfile verify |
| `GET` | `/api/gmail/messages?q=&limit=` | List Gmail messages (METADATA proxy) |
| `GET` | `/api/research` | List research records (filter `?status=&type=&q=`) |
| `POST` | `/api/research` | Create research record |
| `GET` | `/api/research/types` | Research type + status catalogs |
| `GET` | `/api/research/:topic` | Research record detail |
| `PUT` | `/api/research/:topic/status` | Update research status (draft/active/completed/archived) |
| `POST` | `/api/research/:topic/data-points` | Add data point with source URL |
| `POST` | `/api/research/:topic/notes` | Add note to research record |
| `GET` | `/api/research/:topic/notes` | List notes |
| `POST` | `/api/research/promote` | Promote research → project (moves topic/file to project dir, archives record) |
| `POST` | `/api/data/import` | Upload Excel/CSV file → `file_id` |
| `POST` | `/api/data/parse` | Parse uploaded file → columns/rows/dtypes preview |
| `POST` | `/api/data/import-to-store` | Import parsed data → research or project data_points |
| `GET` | `/api/data/files` | List uploaded files |
| `GET` | `/uploads/{file_id}` | Serve imported/exported dataset files |
| `POST` | `/api/music/events` | Music companion: a track `finished` or was `skipped` (played_sec, duration_sec, source user/auto); early skips lower an artist's score |
| `GET` | `/api/music/taste` | Artists Mayday watches, learned from favourite and repeated songs, with score and the songs that earned it |
| `GET` | `/api/music/releases` | Releases seen for watched artists (seed = existed at first scan, notified_at = card shown) |
| `POST` | `/api/music/releases/scan` | Run a new-release scan now (first scan of an artist only seeds) |
| `POST` | `/api/music/artists/{artist_id}/mute` | Stop watching an artist (`?muted=false` to undo) |
| `GET` | `/api/brain/self/summary` | Self-model: the self block, per-tool reliability stats, `good_at`/`weak_at` facts, latest snapshot time |
| `GET` | `/api/brain/self/events` | Self events (`?since=&kind=&limit=`, limit 1–500) |
| `GET` | `/api/brain/self/episodes` | Daily self-episodes with cited highlights/struggles/learned (`?limit=30`) |
| `GET` | `/api/brain/self/capabilities` | Capability manifest at `?at=` (or latest); 404 if none |
| `GET` | `/api/brain/self/timeline` | Milestones, code changes, capability and model changes, oldest first (`?since=`) |
| `GET` | `/api/brain/self/proposals` | Level 5: self-improvement cards Mayday would submit this week (weak tools, struggles) |
| `POST` | `/api/brain/self/export` | `{passphrase}` (≥ 8 chars) → `{bundle}`: base64 Fernet-encrypted self tables + self meta |
| `POST` | `/api/brain/self/import` | `{passphrase, data, replace?}`. Without `replace`, it returns 400 if this instance has its own, different self records |
| `GET` | `/api/brain/self/agent-card` | A2A-style agent card built from the latest capability snapshot |
| `GET` | `/api/brain/self/autonomy` | Per tool group: calls, ok, rate, level (earned / normal / confirm / revoked) |
| `POST` | `/api/brain/self/autonomy` | `{group, revoke}`: revoke or restore autonomy (restoring is only possible here, not from chat) |
| `GET` | `/api/brain/self/relationship` | User drift + Mayday change events on one timeline (`?since=`) |
| `GET` | `/api/brain/self/state-of-us/{year}` | The stored yearly review, with cited lines; 404 if none |
| `GET` | `/api/brain/self/fix-runs` | Self-fix branches, newest first (status running / ready_for_review / failed_checks / rejected / error) |
| `POST` | `/api/brain/self/fix` | `{target}`: start a self-fix run in the background (one at a time; never merged) |
| `GET` | `/api/brain/self/prompt-rules` | Rules Mayday proposed for its own prompt (pending / active / rejected / retired / rolled_back) |
| `POST` | `/api/brain/self/prompt-rules/{id}` | `{approve}`: adopt a pending rule, or reject / retire one |
| `POST` | `/api/brain/self/autonomy/grant` | `{group}`: let an earned group's reversible proactive actions run without asking (400 if not earned) |
| `GET` | `/api/brain/self/qa-scores` | Model-level self-QA per chat model: `{model: {n, correct, accuracy, ts}}` |
| `POST` | `/api/brain/self/events/ingest` | `{instance, events}`: another Mayday instance adds its self events (stored as `inst:<instance>:…`) |

### WebSocket
| Path | Description |
|------|-------------|
| `/ws/chat` | Bidirectional streaming chat |

### WebSocket Protocol
```
→ {"type":"message","content":"create a todo to buy milk"}
← {"type":"token","content":"I've "}
← {"type":"token","content":"created a "}
...
← {"type":"tool_call","name":"create_todo","result":"Created todo: buy milk (id: abc)"}
...
← {"type":"done"}
```

### WebSocket Protocol (detailed)
```
→ {"type":"message","content":"..."}
← {"type":"token","content":"..."}        # Streaming token
← {"type":"tool_call","name":"fn","result":"..."}  # Tool result card
← {"type":"tool_call","name":"fn","result":"...","image_url":"/screenshots/..."}  # With image
← {"type":"error","content":"..."}         # Error message
← {"type":"done"}                          # Stream complete
```

