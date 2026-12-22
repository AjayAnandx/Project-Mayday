# Mayday as Claude Code Supervisor — Implementation Plan

Date: 2026-12-21 · Status: built 2026-12-22 (all phases; see docs/status-log.md). Deviations: branch per task instead of worktree, no screenshot review

## Goal

Mayday acts as the **supervisor**; Claude Code is the **worker**. The user states a vision
("build a habit tracker with streaks and dark UI"). Mayday:

1. turns the vision into a spec + task list,
2. assigns each task to a headless Claude Code run,
3. reviews the result against the spec (tests, diff, screenshot),
4. sends it back with feedback until it passes, or escalates to the user,
5. reports the finished project to the user.

The user sees progress live in chat and on the project page, and can pause, approve or stop at any time.

## Why this shape

- Claude Code already does the hard part (read/edit/run/test loop). Mayday should not re-implement it — it only **plans, dispatches, judges, and remembers**.
- Mayday's LLM (Ollama/gemma) is the supervisor; Claude Code (Claude subscription/API) is the coder. Cheap model plans and judges, strong model writes code.
- Reuses what exists: `ProjectRunner` (per-project dirs, process tracking), `ProjectStore` (projects + tasks), `needs_approval` / `file_confirm` (approval gate), WebSocket `tool_call` streaming, Brain (user preferences → spec).

## Architecture

```
User vision ──► Mayday chat (LLM supervisor)
                   │  tool: cc_start_project(vision, slug)
                   ▼
            backend/core/claude_supervisor.py
     ┌───────────── loop per task ─────────────┐
     │ 1. PLAN    spec.md + tasks (ProjectStore)│
     │ 2. ASSIGN  ClaudeWorker.run(task prompt) │──► claude -p ... (subprocess,
     │ 3. REVIEW  tests + git diff + LLM judge  │     stream-json, git worktree)
     │ 4. DECIDE  pass → merge / fail → retry   │
     │            with feedback / 3 fails → ask │
     └──────────────────────────────────────────┘
                   │ events
                   ▼
     WebSocket tool_call updates + project page + operation log + Brain
```

### Components (new files kept to three)

| File | Role |
|------|------|
| `backend/core/claude_worker.py` | Runs one headless Claude Code session; parses `stream-json`; returns result, cost, session id, changed files |
| `backend/core/claude_supervisor.py` | Plan → assign → review → decide loop; state persisted in `ProjectStore` |
| `backend/functions/claude_code_functions.py` | LLM tools exposed to Mayday chat |

Plus: routes in `backend/api/projects.py` (or existing projects API), a panel section in the project UI, config block in `config.yaml`.

## Phase 1 — Worker (run Claude Code headless)

`ClaudeWorker.run(project_dir, prompt, session_id=None) -> WorkerResult`

Command:
```
claude -p "<prompt>"
  --output-format stream-json --verbose
  --permission-mode acceptEdits
  --allowedTools "Read,Edit,Write,Glob,Grep,Bash(npm *),Bash(npx *),Bash(python *),Bash(pytest *),Bash(git status),Bash(git diff *)"
  --max-turns 40
  [--resume <session_id>]        # retries continue the same session, so context is kept
```
- `cwd` = task worktree (see Safety). `stdin=DEVNULL`, `CREATE_NO_WINDOW`.
- Read stdout line by line (JSON events): forward `assistant` text/tool_use as progress events; final `result` event gives `result`, `total_cost_usd`, `session_id`, `is_error`.
- Hard timeout per run (config, default 20 min) → kill process tree.
- Register PID with `ProjectStore.register_process` like `exec_background` does, so the existing Stop button kills it.
- Locate binary: `config.yaml` `claude_code.binary`, else `shutil.which("claude")` (dev box: `C:\Users\hp\.local\bin\claude`). **NSSM service runs as another user** → binary path and Claude login (`~/.claude`) must be set for that account, or use `ANTHROPIC_API_KEY` from config `env:`.

Test: fake `claude` script that prints canned stream-json → parser yields correct result/cost/session id; timeout kills it.

## Phase 2 — Supervisor: plan

`cc_start_project(vision, slug)`:
1. Pull user context from Brain (`recall`: stack preferences, style, past projects).
2. Supervisor LLM writes `spec.md` in the project dir: goal, users, features, acceptance criteria per feature, stack, "definition of done".
3. Splits into 3–12 ordered tasks, each with **acceptance checks** (commands that must pass, e.g. `npm run build`, `pytest -q`, or a visual check). Stored as ProjectStore tasks with status `todo`.
4. **User approval gate**: show spec + task list in chat as a card; nothing runs until the user says go (or edits). Option `auto_approve_plan` in config, default false.
5. Writes `CLAUDE.md` in the project dir with spec summary + rules (stack, style, "run tests before finishing") so every worker run gets the same context for free.

## Phase 3 — Supervisor: assign + review loop

For each task (sequential for v1):

**Assign** — prompt template:
```
You are working on <project>. Spec: see spec.md and CLAUDE.md.
Task <n>/<total>: <title>
Details: <description>
Acceptance checks that must pass: <commands>
When done, reply with a short summary of what changed and how you verified it.
```

**Review** (three layers, cheapest first):
1. **Mechanical** — run each acceptance command via `ProjectRunner.exec`; any non-zero exit = fail with the output as feedback.
2. **Diff check** — `git diff --stat` + diff of the worktree: fail if nothing changed, if files outside the project changed, or if tests were deleted/skipped.
3. **LLM judge** — supervisor LLM gets: task, acceptance criteria, worker summary, diff (truncated), check output → returns JSON `{verdict: pass|fail, score 0-10, issues: [...]}`. For UI tasks, add a screenshot via existing visual testing tools (`capture_page_screenshot`) and pass it to the judge.

**Decide**
- pass → commit in worktree, merge into project main branch, task `done`, log to operation log.
- fail → `--resume` same session with: "Review failed: <issues + check output>. Fix these." Max 3 attempts (config).
- 3 fails or budget hit → task `blocked`, pause project, ask the user in chat with the issues and options (retry with hint / skip / stop).

**Final pass** — after all tasks: full build + all checks + one judge run against the whole `spec.md` ("does this meet the user's vision?"). Gaps become new tasks (max 1 extra round), then a final report to the user: what was built, how to run it, cost, open issues.

## Phase 4 — Tools for Mayday chat

| Tool | Purpose |
|------|---------|
| `cc_start_project(vision, slug?)` | Plan + show for approval |
| `cc_approve_plan(project_id, edits?)` | Start the loop |
| `cc_status(project_id)` | Current task, attempts, cost, last review |
| `cc_pause` / `cc_resume` / `cc_stop(project_id)` | Control |
| `cc_task(project_path, task)` | One-off: give Claude Code a single task in an existing repo, with review |
| `cc_feedback(project_id, text)` | User feedback → new/changed tasks |

Register in `function_registry.py`; add a tool group to `tool_router` so phrases like "build me", "have claude code", "make the project" select it. Add descriptions in `brain/tool_descriptions.py`.

## Phase 5 — UI + live progress

- Stream worker + review events over the existing WS as `tool_call` messages (`cc_progress`): task n/total, worker step, review verdict.
- Project page: task list with status, attempts, per-task diff, judge score, cost so far, Pause/Stop buttons.
- Reminder/notification when the project finishes or is blocked (existing notification system), so the user can walk away.

## Safety + limits (not optional)

- **Git worktree per task** (`git worktree add`), merge only on pass → main branch is never left broken. Project dir is `git init`-ed at plan time.
- **Only project dirs**: worker `cwd` must resolve inside `PROJECTS_DIR` or a path the user explicitly approved for `cc_task`. Never Mayday's own repo unless the user names it.
- **Tool allowlist** via `--allowedTools`; no `--dangerously-skip-permissions`. No git push, no network deploys.
- **Budget**: `max_cost_usd` per project and per task (summed from `total_cost_usd`), `max_attempts`, run timeout. Hit → pause and ask.
- **Prompt injection**: tasks are written by Mayday from the user's vision; mail/web content flagged by `mail_taint` must not flow into worker prompts.
- One active supervisor loop at a time (v1) to protect cost and the machine.

## Config (`config.yaml`)

```yaml
claude_code:
  enabled: true
  binary: ""              # empty = auto-detect on PATH
  model: ""               # empty = Claude Code default
  max_turns: 40
  run_timeout_min: 20
  max_attempts: 3
  max_cost_usd_project: 10
  max_cost_usd_task: 2
  auto_approve_plan: false
```

## Brain integration

- Before planning: recall user preferences (stack, design taste, past feedback).
- After each project: store what the user accepted/rejected as facts ("user prefers Tailwind", "user rejected light theme"), so the next spec matches the vision better.

## Tests

- `test_claude_worker.py` — stream-json parsing, timeout kill, resume flag, cost sum (fake binary).
- `test_claude_supervisor.py` — loop with fake worker + fake judge: pass path, retry-then-pass, 3 fails → blocked, budget stop, path-escape rejected.
- One manual live run: tiny vision ("static todo page") end to end, recorded in `docs/status-log.md`.

## Order of work

1. Worker + test (Phase 1) — usable alone via `cc_task`.
2. Mechanical review + retry loop (Phase 3, layers 1–2).
3. Planning + approval card (Phase 2).
4. LLM judge + screenshot review + final pass.
5. UI panel, notifications, Brain learning.

## Open questions for the user

- Auth: Claude subscription login or `ANTHROPIC_API_KEY`? (affects NSSM service setup)
- Default budget per project OK at $10?
- Should Mayday ever work on existing repos (outside `projects/`) without asking each time?
