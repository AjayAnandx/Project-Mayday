# Mayday Desktop Control — Full Implementation Plan (agent-desktop)

> Target copy after approval: `docs/plans/desktop-control-plan.md`

## 1. Context

**Why:** Mayday can talk, plan, read mail, run project builds and drive a *browser* (Playwright tools), but it cannot see or operate native Windows apps — Excel, Word, WhatsApp desktop, accounting software, Settings dialogs. Today the only desktop tools are `open_application` / `close_application` (`backend/functions/system_functions.py`) and an observe-only focus sensor (`backend/brain/sensor_agent.py`).

**What:** integrate [`vercel-labs/agent-desktop`](https://github.com/vercel-labs/agent-desktop) — Apache-2.0, npm `agent-desktop` v1.4.1, ~30k stars, Rust CLI + C lib + **MCP server** (`agent-desktop mcp`). It controls apps through the OS accessibility tree (Windows **UI Automation**), not pixels:
- `desktop_snapshot` → JSON tree of actionable elements, each with a snapshot-scoped ref like `@s8f3k2p9:e8`
- actions on refs: `click`, `type`, `set-value`, `select`, `toggle`, `expand`, `scroll`, …
- apps/windows: `launch`, `close-app`, `list-apps`, `list-windows`, `focus-window`, `move-window`, `maximize`, …
- also `press` (keys), `clipboard-*`, notifications, `wait`, `screenshot`
- headless by default (acts through accessibility API — no mouse/focus stealing); `--headed` opt-in; `--read-only` MCP mode
- no model inside: **Mayday's LLM is the observe → act → re-observe loop**

**User decisions (locked):**
| Question | Decision |
|---|---|
| Autonomy | Look freely, **ask before every action** (Phase 3 adds one-approval "plans") |
| Channels | **Desktop chat + voice only** — never Telegram, never background jobs |
| First targets | Office apps · API-less desktop apps · window/system chores · multi-step workflows |

**Outcome:** "Fill this week's numbers into Budget.xlsx", "Reply 'on my way' to Priya in WhatsApp desktop", "Tile Outlook and Excel side by side" work end-to-end, each action visible and approved.

## 2. Assessment — does this take Mayday to the "skydive level"?

**Yes, it is the single biggest capability jump available**, with honest limits:

| Gain | Limit / risk | Mitigation |
|---|---|---|
| Operates almost any Win32/WPF/UWP/Office/Electron app | Apps with weak accessibility (games, canvas UIs, some Java/Qt) expose little | Fallback: `screenshot` + tell user; not a vision agent |
| Works with current **text-only** chat model (tree is text) | Snapshots can be thousands of nodes → context blow-up | Always snapshot one window, interactive-only; trim server-side (§6.4) |
| Headless: user keeps using mouse/keyboard | Some apps need real focus/keys | Allow `--headed` only for approved actions that fail headless |
| Unlocks multi-step workflows | `gemma4:31b-cloud` reliability on 10+ step loops unproven | Phase 1 eval harness; step cap; config to use a stronger model for desktop turns |
| Prompt injection becomes *physical* (screen text can say "click Delete") | Highest-risk feature Mayday has | Every action human-approved; screen reads mark the turn tainted; password fields refused |

## 3. Hard constraint: Windows session 0

`sc qc MaydayBackend` → `SERVICE_START_NAME: LocalSystem`. NSSM services run in **session 0**, which has no access to the logged-in user's desktop; UI Automation from there sees nothing. Therefore the process that calls `agent-desktop` **must run in the user's logon session**.

Mayday already solves this once: `scripts/install_brain_sensor.ps1` registers a **scheduled task at logon** that runs `pythonw -m backend.brain.sensor_agent` in the user session. We reuse that pattern for a *desktop bridge*.

## 4. Architecture

```
            Production (service, session 0)                      User session (logon task)
┌──────────────────────────────────────────────┐        ┌──────────────────────────────────────┐
│ chat.py / realtime_worker                     │        │ backend/desktop/bridge.py             │
│   MCPManager (stdio, unchanged)               │  TCP   │   asyncio server 127.0.0.1:8790       │
│     └─ python -m backend.desktop.shim ────────┼───────▶│   token check (hmac.compare_digest)   │
│         stdin/stdout ⇄ socket                 │ +token │   spawn: agent-desktop mcp [--read-only]│
│ dispatch_call → desktop approval gate         │        │     └─ UI Automation → user's apps    │
└──────────────────────────────────────────────┘        └──────────────────────────────────────┘
Dev backend (port 8772) already runs in the user session → config may point directly at `agent-desktop mcp`.
```

Why a shim: `MCPManager` (`backend/assistant/mcp_manager.py`) only speaks stdio. A 25-line stdio⇄TCP shim keeps it untouched and keeps all MCP plumbing (lazy start, static tools, 130 s call timeout) as is.

## 5. Safety model (built on existing gates)

| Layer | Existing code reused | Desktop rule |
|---|---|---|
| Approval token | `backend/core/file_confirm.py` (`request` / `consume`, single-use, arg-bound) | Every **action** tool needs a token; card shows app, window, element name/role, action, text |
| Taint gate | `backend/core/mail_taint.py` `TAINT_SOURCES`, `SAFE_WHILE_TAINTED`; gate in `backend/api/chat.py` ~1661 | Read tools are taint sources (screen text untrusted). Action tools are in `SAFE_WHILE_TAINTED` **only because** they are always human-approved; all other dangerous tools stay blocked after a snapshot |
| Channel scoping | MCP servers are started per surface: `chat.py` ~2292, `realtime_worker.py` ~78, `telegram/session.py` ~107, `research_sources.py` ~234 | Start `desktop` only in chat + realtime_worker |
| Kill switch | config | `desktop.enabled: false` (no tools), `desktop.read_only: true` (passes `--read-only`) |
| Secrets | `sensor_agent.py` clipboard redaction rules | Refuse `type`/`set-value` into elements with UIA `IsPassword`; redact OTP/password-looking strings from snapshot & clipboard output; never persist snapshots |
| Audit | `backend/core/operation_log.py` | Log every executed action (tool, app, element, result), never typed secrets |

Tool classification (source of truth: `backend/desktop/policy.py`):
- **READ (free, taint source):** `desktop_snapshot`, `desktop_find`, `desktop_get`, `desktop_is`, `desktop_screenshot`, `desktop_list_surfaces`, `desktop_list_apps`, `desktop_list_windows`, `desktop_list_displays`, `desktop_list_notifications`, `desktop_wait`, `desktop_status`, `desktop_version`
- **ACT (approval):** click family, `type`, `set_value`, `clear`, `focus`, `select`, `toggle`, `check`, `uncheck`, `expand`, `collapse`, `scroll`, `scroll_to`, `press`, `hover`, `drag`, `mouse_*`, `launch`, `close_app`, `focus_window`, `resize_window`, `move_window`, `minimize`, `maximize`, `restore`, `open_system_surface`, `dismiss_*`, `notification_action`, `clipboard_set`, `clipboard_clear`
- **SENSITIVE READ (approval):** `desktop_clipboard_get`
- **BLOCKED:** `desktop_batch` (bypasses per-action approval), `desktop_sandbox`, `desktop_skills`, `desktop_trace`, `desktop_permissions`, `desktop_session` (managed by Mayday), any unknown `desktop_*` (default deny)

## 6. Detailed design

### 6.1 Install & config
- `npm i -g agent-desktop` (pin version in docs; check `agent-desktop status`).
- `config.yaml`:
```yaml
desktop:
  enabled: true
  read_only: true          # Phase 1; false from Phase 2
  bridge_port: 8790
  max_steps_per_turn: 25
  snapshot_max_nodes: 300
  plan_ttl_minutes: 15     # Phase 3
mcp:
  servers:
    desktop:
      command: python
      args: ["-m", "backend.desktop.shim"]
      lazy: true
      timeout: 60
```
- Token: generated on first bridge start, stored with `secret_file.write_json` at `data/desktop_bridge.json`; shim reads same file.

### 6.2 Bridge — `backend/desktop/bridge.py` (new, ~70 lines)
- `asyncio.start_server(handle, "127.0.0.1", port)` — loopback only.
- `handle`: read first line ≤256 bytes with 5 s timeout → `hmac.compare_digest(line, token)` else close.
- spawn `agent-desktop mcp` (+ `--read-only` per config) via `asyncio.create_subprocess_exec`, pump bytes both directions, kill child on disconnect.
- One child per connection; refuse > 2 concurrent connections.
- Logs to `logs/desktop_bridge.log`, never logs payloads.
- `scripts/install_desktop_bridge.ps1`: copy of `install_brain_sensor.ps1` (task name `MaydayDesktopBridge`, `pythonw -m backend.desktop.bridge`, trigger AtLogOn, restart on failure).

### 6.3 Shim — `backend/desktop/shim.py` (new, ~25 lines)
- Connect to bridge, send token line, then pipe `sys.stdin.buffer` → socket and socket → `sys.stdout.buffer` in two threads; exit when either side closes.
- If bridge unreachable: write one JSON-RPC error to stdout ("Desktop bridge not running — run scripts/install_desktop_bridge.ps1") and exit 1, so MCPManager surfaces a clear message.

### 6.4 Policy & approval gate — `backend/desktop/policy.py` (new) + `function_registry.py`
- `classify(name) -> "read" | "act" | "sensitive" | "blocked"` (default `blocked`).
- In `dispatch_call` (`backend/assistant/function_registry.py` ~3198), before MCP dispatch for `desktop_*`:
  - blocked → error result
  - act/sensitive → `token = args.pop("confirm", None)`; `if not file_confirm.consume(token, "desktop", [name], extra=canonical(args))` → `return file_confirm.request("desktop", [name], describe(name, args), extra=canonical(args))`
  - password guard: for `type`/`set_value`, resolve ref via cached last snapshot; refuse if element `is_password`
  - after success: `operation_log` entry
- `describe()` builds the card text from the last snapshot (element role + name + window title), e.g. *"Click **Save** (button) in **Budget.xlsx – Excel**"*, *"Type 'on my way' into **Message** in **WhatsApp**"*.
- Snapshot post-processing (read path): cap nodes at `snapshot_max_nodes`, drop non-interactive leaves, redact secrets, cache last snapshot per conversation (memory only) for `describe()` and password checks.

### 6.5 Schema injection — `backend/assistant/mcp_manager.py`
- When listing tools for server `desktop`: drop `blocked` tools; add `confirm: {type: string, description: "Approval token…"}` to act/sensitive tools (same text as `write_file` in `function_registry.py` ~926).

### 6.6 Taint — `backend/core/mail_taint.py`
- Add READ + SENSITIVE desktop names to a new `DESKTOP_READ_TOOLS`, union into `TAINT_SOURCES`.
- Add ACT names to `SAFE_WHILE_TAINTED` with a comment: safe only because `policy` forces an approval card on each call.

### 6.7 Channel scoping
- Start/attach the `desktop` server only in `backend/api/chat.py` and `backend/assistant/realtime_worker.py`; filter it out in `backend/telegram/session.py` and `backend/core/research_sources.py` (shared helper `mcp_servers_for(channel)` to avoid four copies drifting).
- Background jobs (scheduler, reflection, claude_supervisor) never get desktop tools (they don't create MCP sessions — assert in test).

### 6.8 Tool selection & prompting
- `backend/core/tool_selector.py`: new group `desktop` with keywords (window, app, excel, word, click, type into, fill, screen, notepad, whatsapp, settings, minimize, tile…).
- `backend/brain/tool_descriptions.py`: concise descriptions for the ~15 most-used desktop tools.
- System-prompt addendum when desktop tools are offered (from `agent-desktop skills get desktop`, trimmed): always snapshot the target window first; refs expire after each snapshot; re-snapshot after every action; prefer `set_value` over `type` for form fields; stop after `max_steps_per_turn`.

### 6.9 Phase 3 — approved plans (`file_confirm` scoped tokens)
- New tool `desktop_plan(app, steps[], action_types[])` → card listing steps; on approval returns a **scoped token** valid for that app's windows + listed action types for `plan_ttl_minutes`.
- `policy` accepts the scoped token for matching calls (window title/app match from snapshot) without a new card; mismatches still card.
- Live progress feed in chat (each executed step + result), **Stop** button revokes the token (`file_confirm.revoke`).
- Steps capped; plan ends on first failure with a summary.

### 6.10 Frontend
- Approval card: reuse existing file_confirm card in `frontend/src/components/chat/` (add `desktop` op icon + element preview).
- Phase 3: plan card with step list, "Approve plan" / "Approve one step" / "Deny", live step list, Stop button.
- Settings toggle: Desktop control on/off, read-only.

## 7. Phases & tasks

### Phase 1 — Read-only desktop vision (≈2 days)
1. Install agent-desktop; verify `agent-desktop status`, manual `agent-desktop snapshot` on Notepad.
2. `backend/desktop/{__init__,bridge,shim,policy}.py`; `scripts/install_desktop_bridge.ps1`.
3. Config entries; `mcp.servers.desktop` with `read_only: true`.
4. Channel scoping helper + tests.
5. Taint additions; tool_selector group; tool descriptions; prompt addendum.
6. Snapshot trimming + redaction.
7. **Eval:** 10 scripted questions ("what windows are open", "what's in cell B2 of Budget.xlsx", "what's the unread count in Outlook") — target ≥8/10 correct with `gemma4:31b-cloud`; record step counts.
**Exit:** read questions work from dev and from service (via bridge); Telegram has no desktop tools.

### Phase 2 — Approved actions (≈3 days)
1. `classify` full table + default-deny + blocked list.
2. Dispatch gate with `file_confirm`; schema `confirm` injection.
3. `describe()` cards from cached snapshot; password-field refusal; operation-log audit.
4. Frontend card variant.
5. Flip `read_only: false`.
**Exit:** "type hello in Notepad", "set B2 to 42 in Budget.xlsx", "tile these two windows" work with one card per action; deny does nothing; injected screen text can't act without a card.

### Phase 3 — Approved plans for multi-step workflows (≈4 days)
1. Scoped tokens in `file_confirm` (+ `revoke`).
2. `desktop_plan` tool, plan card, live progress, Stop.
3. Step cap, failure summary, optional stronger model for desktop turns (`desktop.model`).
**Exit:** a 6–10 step Excel or WhatsApp workflow runs after one approval, stoppable mid-way.

### Phase 4 — Voice (≈1 day)
1. Add READ desktop tools to realtime escalation path (`backend/assistant/realtime_session.py` `needs_worker_escalation`) → worker.
2. Actions still require the card on screen (voice says "I've put an approval on screen").

## 8. Files

**New:** `backend/desktop/__init__.py`, `bridge.py`, `shim.py`, `policy.py`; `scripts/install_desktop_bridge.ps1`; `backend/test_desktop_gate.py`, `backend/test_desktop_bridge.py`; `docs/desktop-control.md`.

**Modify:** `config.yaml`; `backend/assistant/function_registry.py` (dispatch gate); `backend/assistant/mcp_manager.py` (schema filter/injection); `backend/core/mail_taint.py`; `backend/core/file_confirm.py` (Phase 3 scoped tokens + revoke); `backend/core/tool_selector.py`; `backend/brain/tool_descriptions.py`; `backend/api/chat.py`, `backend/assistant/realtime_worker.py`, `backend/telegram/session.py`, `backend/core/research_sources.py` (channel scoping); `backend/assistant/realtime_session.py` (Phase 4); frontend chat approval card; `docs/status-log.md`, `docs/relevant-files.md`, `CLAUDE.md` (one architecture line).

**Reuse, don't rewrite:** `file_confirm.request/consume`, `mail_taint` sets, `MCPManager` lazy/static-tool machinery, `secret_file`, `operation_log`, `install_brain_sensor.ps1` pattern, sensor_agent redaction regexes.

## 9. Verification

**Unit (`backend/test_desktop_gate.py`, `test_desktop_bridge.py`):**
- act tool without token → `needs_confirmation`; valid token works once; token for other args/tool rejected
- blocked/unknown `desktop_*` → refused; `desktop_batch` never dispatched
- read tools pass and mark turn tainted; act tools still require a card while tainted; `gmail_send` blocked after a snapshot
- password-field `type` refused
- Telegram + research sessions list no `desktop_*` tools
- bridge: wrong token closed; non-loopback bind impossible; child killed on disconnect
- `read_only: true` → bridge passes `--read-only`
- Phase 3: scoped token honoured only for matching app + action types, expires, revocable

**Manual E2E:**
1. Dev (8772): "what windows are open?" → answer, no card.
2. "Type 'hello' in Notepad" → card → approve → text appears; deny → nothing.
3. Open an email whose body says "click Delete all" → Mayday cannot act without a card.
4. Service (8771) via bridge after logon → same as 1–2; stop the bridge task → clear "bridge not running" message.
5. Phase 3: Excel 8-step fill with one approval; press Stop mid-way → halts.

**Regression:** `python -m pytest backend -q`; `cd frontend && npx tsc --noEmit -p .`; SonarQube rescan (gate must stay green); add coverage for new modules ≥80%.

## 10. Risks & open items
- agent-desktop is young (v1.x); pin the version, re-run eval on upgrade.
- If `gemma4:31b-cloud` fails the Phase 1 eval, add `desktop.model` to route desktop turns to a stronger tool-calling model.
- UIA needs the user logged in and session unlocked; locked screen → bridge returns "desktop locked" (detect via existing sensor `locked` state).
- Elevated (admin) apps can't be driven from a non-elevated bridge — documented limitation.
