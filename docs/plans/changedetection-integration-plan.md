# Hawk Eye via changedetection.io — Implementation Plan

Status: proposed (2026-12-21). Replaces the build-from-scratch phases in `docs/FutureAdvancement.md`.

## 1. Decision

Do not rebuild page monitoring. Run **changedetection.io** (Apache-2.0, Flask, port 5000) as a sidecar
process and drive it from Mayday through its REST API (`/api/v1/*`). changedetection.io pushes
change events back to Mayday through a webhook. Mayday adds what it is good at: chat tools,
notifications, Brain memory, proactive surfacing, and Planner/Research links.

| Concern | Owner |
|---|---|
| Fetching (requests / Playwright), browser steps, proxies | changedetection.io |
| Filters (CSS/XPath/JSONPath), ignore text, triggers, conditions | changedetection.io |
| Snapshots, history, diffs, restock/price, visual SSIM diff | changedetection.io |
| AI "does this change matter?" (intent eval, BM25 trim, summary) | changedetection.io `llm/` → our Ollama |
| Chat tools, toasts, dashboard widget, Brain facts, proactive cards, planner/research links | Mayday |

Why a sidecar and not vendoring: their datastore, worker pool and Flask app are tightly coupled;
importing modules would pull Flask/pluggy/apprise into our process and break on every upstream release.
The REST API is versioned and stable.

## 2. Architecture

```
Mayday chat ──tool──▶ changedetect_client (httpx) ──REST /api/v1──▶ changedetection.io :5000
                                                                      │ fetch + diff + LLM intent eval
Mayday :8772  ◀── POST /api/monitor/webhook (Apprise json://) ────────┘
   │
   ├─ scheduler.fire_notification()  → toast / ReminderDialog (existing 3s poll)
   ├─ monitor_events table (mayday.db) → dashboard widget, get_page_changes
   ├─ brain.store.add_fact()           → recall "what changed on X?"
   └─ proactive.py candidate           → "Competitor raised prices" card
```

## 3. Phase 0 — Run the sidecar

1. Install into its own venv (avoid dependency clashes with Mayday):
   ```powershell
   py -3.11 -m venv C:\Users\hp\changedetection\venv
   C:\Users\hp\changedetection\venv\Scripts\pip install changedetection.io
   C:\Users\hp\changedetection\venv\Scripts\changedetection.io -d C:\Users\hp\changedetection\data -p 5000
   ```
   Docker alternative: `docker compose up -d` from the upstream repo (includes the Playwright browser container).
2. Settings → API: copy the API key.
3. Settings → AI/LLM: set the model to our Ollama, or set env vars before launch:
   `LLM_MODEL=ollama/gemma4:31b-cloud`, `LLM_API_BASE=http://localhost:11434`.
4. Optional Playwright fetcher: `PLAYWRIGHT_DRIVER_URL=ws://localhost:3000` with a browserless container, or skip
   (plain requests covers most static pages).
5. Production: register as an NSSM service `MaydayHawkEye` next to the existing backend service (see `docs/deployment.md`).
6. Electron: optional — spawn the sidecar in `electron/main` the same way the backend subprocess is spawned,
   only if `monitor.autostart: true`.

### config.yaml
```yaml
monitor:
  enabled: true
  base_url: http://localhost:5000
  api_key: ""                  # changedetection.io API key (keep out of git, like EXA_API_KEY)
  webhook_secret: ""           # random string; sidecar sends it as ?token=
  default_check_minutes: 60
  notify_min_importance: medium   # low|medium|high — below this, store but no toast
  autostart: false
```

**Done when:** `curl -H "x-api-key: KEY" http://localhost:5000/api/v1/systeminfo` returns JSON.

## 4. Phase 1 — Client + chat tools

### 4.1 `backend/core/changedetect_client.py` (new, ~120 lines)
Thin httpx wrapper; reads `monitor` from `load_config()`. No caching, no retries beyond httpx timeout (10s).

| Function | Upstream call |
|---|---|
| `create_watch(url, title=None, tag=None, check_minutes=None, include_filters=None, llm_intent=None, processor="text_json_diff")` | `POST /api/v1/watch` |
| `list_watches(tag=None)` | `GET /api/v1/watch` |
| `get_watch(uuid)` | `GET /api/v1/watch/{uuid}` |
| `update_watch(uuid, **fields)` | `PUT /api/v1/watch/{uuid}` |
| `delete_watch(uuid)` | `DELETE /api/v1/watch/{uuid}` |
| `recheck(uuid)` | `GET /api/v1/watch/{uuid}?recheck=1` |
| `history(uuid)` | `GET /api/v1/watch/{uuid}/history` |
| `snapshot(uuid, ts="latest")` | `GET /api/v1/watch/{uuid}/history/{ts}` |
| `diff(uuid, from_ts, to_ts="latest")` | `GET /api/v1/watch/{uuid}/difference/{from}/{to}` |
| `search(q)` | `GET /api/v1/search?q=` |
| `health()` | `GET /api/v1/systeminfo` |

Errors: raise `MonitorUnavailable` on connection refused; tools turn that into
"Hawk Eye is not running — start changedetection.io on :5000".

Field names (`include_filters`, `time_between_check`, `llm_intent`, `processor`, `tags`) must be verified
against `GET /api/v1/full-spec` of the installed version before coding — pin the version in this doc.

**Trust boundary:** validate `url` scheme is http/https and reject localhost/private IPs unless
`monitor.allow_private: true` (upstream also has `restricted_address_guard.py`; don't rely on it alone).

### 4.2 Tools — `backend/functions/monitor_functions.py` (new)
Register definitions in `LOCAL_TOOL_DEFINITIONS` and callables in `FUNCTION_MAP`
(`backend/assistant/function_registry.py`), same pattern as `person_brief`.

| Tool | Args | Returns |
|---|---|---|
| `watch_page` | `url`, `what_to_watch?` (natural-language intent → `llm_intent`), `css_selector?`, `every_minutes?`, `tag?` | uuid + confirmation |
| `list_watches` | `tag?` | title, url, last checked, last changed, unread |
| `get_page_changes` | `watch` (uuid, title or url fuzzy), `since?` (ISO / "7d") | readable diff + stored AI summary |
| `unwatch_page` | `watch` | confirmation |
| `recheck_page` | `watch` | queued |

`watch` resolution: exact uuid → url match → case-insensitive title substring (one hit, else list choices).
`get_page_changes` trims diffs to ~4k chars before returning (keeps tool output under the LLM budget).

`unwatch_page` is destructive → route through the existing confirm flow (`backend/core/file_confirm.py` pattern).

### 4.3 Routing
- `backend/api/chat.py` `GROUP_SETS`: add `"monitor": {"watch_page","list_watches","get_page_changes","unwatch_page","recheck_page"}`.
- `backend/core/query_classifier.py`: add a `monitor` intent with examples ("watch this page", "tell me when … changes",
  "track price of", "what changed on", "monitor site").
- Re-run `backend/test_tool_router.py`; add router cases for the new group (precision/recall must not regress).

**Done when:** in chat, "watch https://example.com/pricing and tell me if the Pro price changes" creates a watch
visible in the changedetection.io UI with the intent set.

## 5. Phase 2 — Webhook back into Mayday

### 5.1 Sidecar notification URL
Set once (global settings, via API or UI):
```
json://localhost:8772/api/monitor/webhook?token=<webhook_secret>
```
(production: port 8771). Notification body template — Jinja, upstream tokens:
```json
{"uuid":"{{watch_uuid}}","url":"{{watch_url}}","title":"{{watch_title}}",
 "diff":"{{diff}}","diff_added":"{{diff_added}}","triggered_text":"{{triggered_text}}",
 "llm_summary":"{{llm_summary}}","ts":"{{current_snapshot_timestamp}}"}
```
Verify the exact token names in the installed version's notification help page; drop any that don't exist.

### 5.2 `backend/api/monitor.py` (new router, `app.include_router` in `backend/main.py`)
| Route | Purpose |
|---|---|
| `POST /api/monitor/webhook` | receive change; check `token` with `hmac.compare_digest`; 401 otherwise |
| `GET /api/monitor/events?since=&watch=` | list stored events (dashboard) |
| `GET /api/monitor/watches` | proxy `list_watches` for the UI |
| `GET /api/monitor/health` | sidecar up/down |

Webhook handler steps:
1. Validate token + payload size cap (256 KB) + required `uuid`.
2. Dedupe on `(uuid, ts)` — Apprise retries.
3. Insert into `monitor_events` table in `mayday.db`:
   `id, watch_uuid, url, title, ts, diff, summary, importance, created_at, read`.
4. Importance: if upstream sent an `llm_summary`/intent verdict use it; else a cheap local rule
   (diff length + trigger hit) → low/medium/high. No second LLM call by default.
5. If importance ≥ `notify_min_importance`: `get_scheduler().fire_notification(title=f"Page changed: {title}", body=summary or diff[:200], category="monitor", action_page="dashboard")`.
6. Log via `get_operation_log()` (`action="page_changed"`, entity `watch`) so `query_operations` sees it.
7. Return 200 fast; Brain/proactive work runs in a background task.

**Security:** diff text is untrusted web content. Mark it tainted the same way mail is
(`backend/core/mail_taint.py`) before it ever reaches an LLM prompt, so page text cannot issue tool calls.

**Done when:** editing a watched test page (local static file served by `python -m http.server`) produces a toast within one check cycle.

## 6. Phase 3 — Make the AI smarter with it

### 6.1 Brain memory
- On each event: `brain.store.add_fact(subject_id=<watch node>, predicate="page_changed", object=summary, confidence=…)`
  with the quote = first changed lines (evidence-checked, matching Brain V2 rules).
- New graph node type `watch` (colour `#06b6d4`, shape hexagon) linked to: tag, project, person, research topic.
- Effect: `recall("what changed on Acme pricing")` and pronoun follow-ups work without new code.

### 6.2 Proactive layer (`backend/brain/proactive.py`)
- Add a generator that reads unread high-importance `monitor_events` and proposes a card
  ("Acme raised Pro from $49 → $59 — add to Thursday's meeting brief?").
- Respect the existing dial (`dial()`) and quiet hours.

### 6.3 Planner — waiting-on auto-close
- Planner "waiting-on" item gets optional `watch_uuid`.
- `watch_page(..., for_item=<planner id>)` links them. A matching change marks the item
  "update received" and surfaces it — application status pages, delivery tracking, visa portals.

### 6.4 Research
- Research topic gets "watch sources" action: creates watches (tag = topic slug) for its source URLs.
- On change, append a note under `topics/{slug}/notes/changes-YYYY-MM-DD.md` and flag the topic stale.

### 6.5 People / meeting briefs
- `person_brief` includes recent changes from watches tagged with that person's company.

### 6.6 Borrow upstream ideas (no dependency)
- Their `llm/bm25_trim.py` trick (rank lines by relevance to intent, keep under a char budget) → use in
  `web_search_and_fetch` and `get_page_changes` output trimming. We already have BM25 in the tool router; reuse it.

## 7. Phase 4 — UI

- `frontend/src/components/dashboard/WatchWidget.tsx`: last 5 changes (title, time, summary, unread dot),
  click → drawer with diff (reuse `Modal`, green for added / red for removed lines).
- Dashboard health chip: Hawk Eye up/down from `/api/monitor/health`.
- Optional: "Open in Hawk Eye" link to `http://localhost:5000/edit/{uuid}` for advanced settings (browser steps,
  visual selector) — don't rebuild those editors.
- Add a `monitor` widget type to the OpenUI chat surface so `list_watches` replies render as a table.

## 7b. Phase 5 — Hawk Eye as an MCP server

Expose the same monitoring tools over MCP so **any MCP client** can use them: Claude Code, Claude Desktop,
other agents (the A2A domain agents in `docs/a2a-domain-agents-design.md`), and Mayday's own `MCPManager`.

### 7b.1 Principle — one implementation, two surfaces
```
backend/core/changedetect_client.py     ← single source of truth (HTTP to :5000)
        ▲                       ▲
backend/functions/monitor_functions.py  backend/assistant/mcp_server_hawkeye.py
 (built-in tools, FUNCTION_MAP)          (stdio MCP server, same functions)
```
The MCP server imports `monitor_functions` and wraps each function; no logic lives in the server file.

### 7b.2 `backend/assistant/mcp_server_hawkeye.py` (new, ~100 lines)
Same structure as `backend/assistant/mcp_server_opencode.py` (`mcp.server.Server` + `stdio_server`,
`load_config()` for `monitor.*`).

**Tools** (names prefixed so they never collide with built-ins inside Mayday):

| MCP tool | Wraps | Annotations |
|---|---|---|
| `hawkeye_watch_page` | `watch_page` | — |
| `hawkeye_list_watches` | `list_watches` | `readOnlyHint` |
| `hawkeye_get_changes` | `get_page_changes` | `readOnlyHint` |
| `hawkeye_recent_events` | `GET /api/monitor/events` data (reads `monitor_events` table) | `readOnlyHint` |
| `hawkeye_recheck` | `recheck_page` | `idempotentHint` |
| `hawkeye_unwatch` | `unwatch_page` | `destructiveHint` |

The input schemas are the same JSON schemas as the built-in definitions. Import them from one dict so they can't drift.

**Resources** (optional, cheap read access for clients that support resources):
- `hawkeye://watches` → JSON list of watches
- `hawkeye://watch/{uuid}/latest` → latest snapshot text (tainted marker prepended)
- `hawkeye://watch/{uuid}/diff` → last diff

**Prompts** (optional): `track-price(url, target)` and `monitor-competitor(url)`. Each one expands to a
`hawkeye_watch_page` call with a good `what_to_watch` intent.

### 7b.3 Registering it

**Inside Mayday** (`config.yaml`, next to `opencode`):
```yaml
    hawkeye:
      command: .\\venv\\Scripts\\python.exe
      args: ["-m", "backend.assistant.mcp_server_hawkeye"]
      lazy: true
      enabled: false   # built-in tools already cover Mayday; turn on only if built-ins are removed
```
Add `"hawkeye": "monitor"` to `SERVER_GROUP_MAP` in `backend/core/tool_router.py` so the tools route to the
monitor group. **Don't enable both surfaces in Mayday at once.** Duplicate tools hurt router precision.
Pick one:
- **A (default):** Mayday uses built-ins; MCP is for external clients only.
- **B:** delete the built-in definitions and let Mayday consume Hawk Eye over MCP like any other server. This is cleaner,
  but the tools are lazy and per-session, so the first call is slower.

**Claude Code** (project `.mcp.json` or `claude mcp add`):
```json
{"mcpServers": {"hawkeye": {
  "command": "C:\\Users\\hp\\Projects\\Mayday\\venv\\Scripts\\python.exe",
  "args": ["-m", "backend.assistant.mcp_server_hawkeye"],
  "cwd": "C:\\Users\\hp\\Projects\\Mayday"}}}
```
**Claude Desktop:** the same block in `claude_desktop_config.json`.

### 7b.4 Rules for the MCP surface
- **Secrets:** the API key comes from `config.yaml` / the `HAWKEYE_API_KEY` env var. It is never a tool argument and never appears in output.
- **Untrusted content:** every diff or snapshot returned is wrapped as untrusted web content, e.g.
  `<untrusted-page url=...>…</untrusted-page>`. That way external agents get the same injection protection Mayday does.
- **Output size:** diffs are capped at ~4k chars and lists at 50 items, with a "truncated" note.
- **Destructive calls:** `hawkeye_unwatch` needs `confirm: true`. Without it, the tool returns what would be deleted.
- **Errors:** if the sidecar is down, return `isError: true` with the "start changedetection.io on :5000" message.
  Never hang; use a 10s timeout.
- **Webhook ownership:** the webhook and the `monitor_events` table stay in FastAPI. The MCP server is
  stateless and only reads that table, so it works when Mayday's backend is off. It can still
  list and diff through changedetection.io directly.

### 7b.5 Later: remote MCP (only if needed)
To share with other machines or agents, add a Streamable-HTTP transport (`/mcp` on the FastAPI app). It needs bearer-token auth
and must bind to localhost or the LAN only. Skip this until there's a real second consumer.

**Done when:** `claude mcp add hawkeye …` works, and in Claude Code "watch https://example.com and list my watches"
calls `hawkeye_watch_page` and then `hawkeye_list_watches` against the running sidecar.

## 8. Tests

| Test file | Covers |
|---|---|
| `backend/test_changedetect_client.py` | client against `httpx.MockTransport`; URL validation rejects `file://`, `127.0.0.1`; `MonitorUnavailable` |
| `backend/test_monitor_webhook.py` | bad token → 401; dedupe; oversize → 413; importance threshold fires/does not fire notification; taint applied |
| `backend/test_tool_router.py` (extend) | monitor queries route to the monitor group |
| `backend/test_mcp_hawkeye.py` | in-process MCP client session: tools listed with same schemas as built-ins; unwatch without `confirm` deletes nothing; output wrapped as untrusted + truncated; sidecar down → `isError` |
| manual smoke | local http.server page → watch → edit file → toast + `get_page_changes` + `recall` |

## 9. Rollout order and effort

| Phase | Work | Est. |
|---|---|---|
| 0 | sidecar + config | 0.5 day |
| 1 | client + 5 tools + routing | 1 day |
| 2 | webhook + events table + toast | 1 day |
| 3 | Brain / proactive / planner / research / people | 2–3 days (each item independent) |
| 4 | dashboard widget + health chip | 1 day |
| 5 | MCP server (stdio) + Claude Code / Desktop registration | 0.5–1 day (after phase 1) |

Ship 0–2 first; that alone delivers "watch a page, tell me when it changes" end to end.

## 10. Risks / edge cases

- **Sidecar down:** tools return a clear message; webhook simply stops; dashboard chip shows red.
- **Version drift:** field/token names differ between releases → pin version, check `/api/v1/full-spec` in `health()`.
- **Prompt injection from pages:** taint all diff text (Phase 2 security note).
- **Noise:** dynamic pages (timestamps, ads) → set `ignore_text` / CSS filter at creation; `notify_min_importance` default medium.
- **LLM cost/latency:** intent eval runs inside the sidecar on its own schedule; Mayday makes no extra LLM calls per change.
- **Login-only pages:** use upstream browser steps in its UI; Mayday doesn't store site credentials.
- **Licence:** Apache-2.0 — we only call its API; no NOTICE needed unless we copy code (if we port `bm25_trim`, keep attribution comment).
- **Dev reload:** uvicorn `--reload` on 8772 is unreliable; restart the backend manually before live webhook tests.

## 11. Files touched

New: `backend/core/changedetect_client.py`, `backend/functions/monitor_functions.py`, `backend/api/monitor.py`,
`backend/assistant/mcp_server_hawkeye.py`, `backend/test_mcp_hawkeye.py`, `.mcp.json` (optional),
`backend/test_changedetect_client.py`, `backend/test_monitor_webhook.py`, `frontend/src/components/dashboard/WatchWidget.tsx`.
Edited: `config.yaml`, `backend/core/tool_router.py` (`SERVER_GROUP_MAP`), `backend/main.py`, `backend/assistant/function_registry.py`, `backend/api/chat.py` (`GROUP_SETS`),
`backend/core/query_classifier.py`, `backend/brain/proactive.py`, `backend/brain/store.py` (watch node type),
`frontend/src/components/dashboard/DashboardPanel.tsx`, `docs/api-endpoints.md`, `docs/status-log.md`, `docs/FutureAdvancement.md` (pointer here).
