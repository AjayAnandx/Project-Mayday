# Mayday "Self" — an assistant that knows itself

Status: implemented S1–S7 + L4, and minimal levels 5–7 (2026-12-22), see `docs/brain.md` "Self-model". Proposed 2026-12-21. Research basis: `research/technical-agent-self-model-2026-12-21.md`.
Long-term vision (levels 4–7): `docs/self-model-vision.md`.

## 1. What we are building (and what we are not)

Mayday already knows **you**. The user persona, daily episodes and drift detection live in `backend/brain/reflection.py` and `backend/brain/drift.py`. It also already *audits* its actions in the ledger, `tool_log`, `worker_calls`, `state_log` and the operation log. What it lacks is a model of **itself**. It cannot answer these questions:

- "What did you do today / last Tuesday?" (its own actions, not your conversations)
- "What can you do now that you couldn't last month? What changed in you?" (code, tools, models, config)
- "How well are you doing? Where do you keep failing?"
- "What have you learned about how to work with me?"
- "Why did you do X?" (already partly answered by `ledger` + `why.py`)

**The functional definition of "feeling himself":** Mayday keeps a continuous, evidence-backed autobiography. It covers what I am, what I can do, how I changed, what I did, how it went and what I learned. It can talk about all of this in the first person.

**Not in scope:** claims of real emotions or consciousness, and Mayday editing its own code. Research shows LLM introspection is real but "highly unreliable and limited in scope" (Anthropic, arXiv 2601.01828), and self-explanations are often made up (arXiv 2305.04388, 2505.05410). Inner states are therefore expressed *functionally*: "gmail_send failed 3 times this week, so I'm being careful with it."

### The one rule (applies to every phase)
> **Every factual self-claim cites a record.** The LLM writes the narrative. The facts come from logs, git and the registry. A self-statement whose evidence ids don't resolve is dropped. This reuses `ledger.validate_why()`.

## 2. Architecture

```
            SOURCES (already exist)                       NEW: self layer (brain.db)
 ┌──────────────────────────────────────┐       ┌───────────────────────────────────────┐
 │ tool_log, actions, suggestions,       │──────▶│ self_events   (append-only stream)    │
 │ worker_calls, state_log, operations/  │       │ self_facts    (bi-temporal beliefs)   │
 │ lessons, feedback, proactive_health   │       │ self_episodes (daily "what I did")    │
 │ FUNCTION_MAP + MCP tools + config     │──────▶│ capability_snapshots (dated manifest) │
 │ git log + docs/status-log.md          │──────▶│ self_block    (always-loaded, ≤1.5k)  │
 └──────────────────────────────────────┘       └──────────────┬────────────────────────┘
                                                                │
              chat context ("Now" block)  ◀─────────────────────┤
              tools: whoami / my_changes / my_activity / my_performance
              Brain UI: "Self" tab   ·   /api/self/*   ·   weekly "state of me" note
```

New package: `backend/brain/self/` with `events.py`, `capabilities.py`, `evolution.py`, `episodes.py`, `block.py`, `metrics.py`, `tools.py`.

## 3. Data model (new tables in `brain.db`, created in `store.py` schema)

```sql
-- 1. everything Mayday itself did or underwent (Generative-Agents memory stream, pointed at self)
CREATE TABLE IF NOT EXISTS self_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  kind TEXT NOT NULL,        -- tool_call | action | suggestion | lesson | error | capability_added |
                             -- capability_removed | code_change | model_change | config_change | milestone
  summary TEXT NOT NULL,     -- one plain sentence, first person
  importance INTEGER NOT NULL DEFAULT 3,   -- 1..10, rule-based (no LLM)
  source TEXT NOT NULL,      -- table:id | git:<sha> | statuslog:<line> | registry:<snapshot_id>
  conversation_id TEXT,      -- gen_ai.conversation.id equivalent
  model TEXT,                -- gen_ai.request.model equivalent
  UNIQUE(source, kind)
);
CREATE INDEX IF NOT EXISTS idx_self_events_ts ON self_events(ts);

-- 2. beliefs about itself, bi-temporal (Zep/Graphiti): never overwritten, only invalidated
CREATE TABLE IF NOT EXISTS self_facts (
  id TEXT PRIMARY KEY,       -- "sf_<hash>"
  predicate TEXT NOT NULL,   -- has_tool | uses_model | weak_at | good_at | prefers_method | version
  object TEXT NOT NULL,
  evidence TEXT NOT NULL,    -- JSON list of self_events ids / sources
  confidence REAL NOT NULL,
  valid_at TEXT NOT NULL, invalid_at TEXT,     -- when true in the world
  created_at TEXT NOT NULL, expired_at TEXT    -- when Mayday knew / superseded it
);

-- 3. one row per day: "what I did" (mirrors user episodes)
CREATE TABLE IF NOT EXISTS self_episodes (
  day TEXT PRIMARY KEY, summary TEXT, highlights TEXT, struggles TEXT,
  learned TEXT, evidence TEXT, created_at TEXT
);

-- 4. dated manifest of what Mayday can do (Voyager skill library / A2A agent card)
CREATE TABLE IF NOT EXISTS capability_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  hash TEXT NOT NULL,        -- sha256 of the manifest; skip insert if unchanged
  manifest TEXT NOT NULL     -- JSON {tools:[{name,group,source}], mcp_servers:[], models:{}, features:[]}
);

-- 5. the always-loaded self block (Letta persona block), versioned
CREATE TABLE IF NOT EXISTS self_block_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, text TEXT, evidence TEXT, reason TEXT
);
```

Importance rules (deterministic): an error or failure = 6, a capability change = 7, a code change = 5, an autonomous action = 5, a routine tool call = 2, a user-thanked or accepted suggestion = 4, a user correction = 8.

## 4. Phases

### Phase S1 — Self event stream ("what I did") · 1 day
- `self/events.py: ingest(since)` copies new rows from `tool_log`, `actions`, `suggestions` (with the user's reaction), `lessons`, failed `worker_calls` and `state_log` changes into `self_events`. Each row gets a one-sentence template summary (no LLM): "I called gmail_send for Priya — failed: auth expired." `UNIQUE(source, kind)` makes the job idempotent.
- It runs every 10 min in the existing scheduler. The cursor is kept in the `meta` table.
- **Done when:** `SELECT * FROM self_events WHERE ts >= date('now')` lists today's tool calls and actions with correct summaries.

### Phase S2 — Capability registry + diffs ("what I can do, and what's new") · 1 day
- `self/capabilities.py: snapshot()` runs at backend startup and once a day. It builds the manifest from `FUNCTION_MAP` keys + `LOCAL_TOOL_DEFINITIONS` (descriptions), `GROUP_SETS` groups, MCP servers in `config.yaml` (and tools discovered when connected), models from `config.yaml` (`ollama.model`, provider tiers) and feature flags (`monitor.enabled`, voice, etc.).
- If the hash changed, it inserts a snapshot and diffs it against the previous one. Each added or removed tool, model switch or new MCP server becomes a `self_events` row (`capability_added`, `model_change`, …) plus `self_facts` (`has_tool X valid_at=now`; for removed tools the fact gets `invalid_at`).
- It also measures each capability: success rate and use count per tool from `tool_log` over 30 days. This feeds `good_at` and `weak_at` facts (≥10 calls, success ≥95% or ≤70%).
- **Done when:** adding a dummy tool and restarting produces "capability_added: dummy_tool", and `whoami` lists it.

### Phase S3 — Code evolution awareness ("how I was built and changed") · 1.5 days
- `self/evolution.py: ingest_git(repo=".")` runs `git log --since=<cursor> --name-status --format=%H|%aI|%s` through `subprocess` (read-only, fixed args, no shell). Each commit becomes a `code_change` event, with the affected areas derived from paths (`backend/brain/*` → "my memory", `backend/api/chat.py` → "how I chat", `frontend/*` → "my interface", `backend/functions/*` → "my tools").
- `ingest_status_log()` parses `docs/status-log.md` checklist lines (`- [x] **Feature**: …`) into `milestone` events, deduped by line hash. Status-log lines have no dates, so it uses the date of the commit that added the line (`git log -S"<line>" --format=%aI -1`) and caches the result.
- One-time backfill: the whole history (67 commits + status log) gives Mayday its "childhood".
- No self-modification: this module only *reads* git. Write access to the repo stays outside the brain.
- **Done when:** "What changed in you this week?" lists real commits in plain language with their dates.

### Phase S4 — Daily self-episode + weekly self-reflection ("how I feel about myself") · 1.5 days
- Extend `reflection.nightly()` with `self/episodes.write(day)`. It makes ONE worker-model call over that day's `self_events` (importance-sorted, capped at 4k chars) and returns JSON `{summary, highlights[], struggles[], learned[], evidence[]}`. Each item must cite `self_events` ids, and items that fail `validate_why` are dropped.
- Extend `reflection.weekly()` with a Generative-Agents-style reflection. It asks three questions over the week's episodes and metrics: *What am I getting better at? Where do I keep failing? What changed in me?* The answers become `self_facts` (`good_at`, `weak_at`, `changed`), with evidence and confidence. They supersede rather than overwrite.
- Struggles that repeat feed the existing `lessons.py` queue, so self-knowledge turns into behaviour.
- **Done when:** the episode for yesterday reads like "I helped plan 4 items, drafted 2 replies; my calendar lookup failed twice because…", with every line clickable to evidence.

### Phase S5 — The self block in every chat ("I know who I am right now") · 0.5 day
- `self/block.py: render()` builds ≤1.5k chars from the latest snapshot, the top `self_facts`, the last episode and active lessons. For example:
  ```
  I am Mayday, your local assistant (running gemma4:31b-cloud, v<last commit date>).
  New this week: page monitoring (Hawk Eye), 5 tools. Changed: streaming replies.
  Strong: planner (98% ok over 210 calls). Weak: gmail_send (71%, auth expiry).
  Yesterday: 23 tool calls, 2 suggestions accepted, 1 dismissed.
  ```
- It is injected through the existing "Now"/context builder (`backend/brain/context.py`) only when the query is self-referential (classifier intent `self`: "you", "yourself", "what can you", "what did you", "changed"). Otherwise it adds just a 1-line identity, to save tokens.
- Each regeneration is stored in `self_block_versions`, so "how my self-description changed" is itself answerable.

### Phase S6 — Self tools + API + UI · 1.5 days
Tools (registered in `FUNCTION_MAP`, new router group `self`):

| Tool | Answers | Reads |
|---|---|---|
| `whoami(detail?)` | identity, model, capabilities by group, strengths/weaknesses | latest snapshot, self_facts |
| `my_changes(since?, area?)` | "what changed in you" | code_change / capability / model events |
| `my_activity(day? \| since?, kind?)` | "what did you do" | self_events, self_episodes |
| `my_performance(days=30)` | success rates, proactive health, lessons | tool_log, `proactive_health.compute()` |
| `capabilities_at(date)` | "what could you do in June?" | capability_snapshots ≤ date |

API: `GET /api/self/summary`, `/api/self/events?since=&kind=`, `/api/self/episodes`, `/api/self/capabilities?at=`, `/api/self/changes?since=`.

UI: add a **Self** tab to `frontend/src/components/brain/BrainPanel.tsx`.
- A timeline of the "life story" (milestones + capability changes + episodes, colour by kind).
- A capability chart that shows the tool count over time.
- A health card with strong/weak tools.
- "Why?" on every line, reusing `WhyPanel`.

New graph node type `self` (green ring) linked to `capability`/`milestone` nodes.

### Phase S7 — Self-QA benchmark ("prove it knows itself") · 1 day
- `backend/brain_eval/self_qa.py` generates questions from ground truth: "how many times did you call X on <day>?", "when was tool Y added?", "which model were you using on <date>?", "what changed on <commit date>?". It asks them through the normal chat engine and scores exact or numeric matches against the tables.
- It is added to `python -m backend.brain_eval.run`. Targets: ≥90% factual accuracy and 0 uncited self-claims (a claim is uncited if it names a number or date absent from tool outputs).

### Phase S8 (later, optional) — Self-improvement proposals, human-gated
Weekly, Mayday may *propose* (never apply) changes: "gmail_send fails on token expiry 6×/week — suggest auto-refresh", or "planner queries often miss recurrence — add test X". Each proposal goes to the existing proactive card queue as an idea. The user decides, and the work happens outside Mayday (Claude Code). This follows the DGM lesson: change only behind human approval plus measured evals (`brain_eval`).

## 5. Privacy and safety
- Self events summarise actions but don't copy message bodies. They hold ids, and the content stays in its original store, under the same compartments (`compartments.py`) and off-the-record rules.
- `forget` on a user fact also redacts the `self_events` summaries that quote it (join on source id).
- The git ingest uses fixed-argument subprocess calls, read-only, restricted to the repo path.
- Functional language only. The prompt forbids claiming feelings or consciousness. "I'm struggling with X" is allowed only when it is backed by failure counts.

## 6. Effort and order

| Phase | Effort | Value |
|---|---|---|
| S1 events | 1 d | foundation |
| S2 capabilities | 1 d | "what I can do / what's new" |
| S3 git + status log | 1.5 d | "how I evolved" |
| S4 self-episodes + reflection | 1.5 d | "how I feel about my week" |
| S5 self block | 0.5 d | it *talks* like it knows itself |
| S6 tools/API/UI | 1.5 d | user-visible |
| S7 benchmark | 1 d | proof, regression guard |
| S8 proposals | later | self-improvement loop |

Recommended first cut: **S1 → S2 → S3 → S6 tools only**. That's ~4 days, and Mayday can already answer "what did you do / what changed in you / what can you do now", fully grounded.

## 7. Files

New: `backend/brain/self/{__init__,events,capabilities,evolution,episodes,block,metrics,tools}.py`, `backend/api/self_api.py`, `backend/brain_eval/self_qa.py`, `backend/test_self_model.py`, `frontend/src/components/brain/SelfView.tsx`.
Edited: `backend/brain/store.py` (schema), `backend/brain/reflection.py` (nightly/weekly hooks), `backend/brain/context.py` (self block), `backend/core/scheduler.py` (ingest job), `backend/core/query_classifier.py` (`self` intent), `backend/api/chat.py` (`GROUP_SETS["self"]`), `backend/assistant/function_registry.py`, `backend/main.py`, `frontend/src/components/brain/BrainPanel.tsx`, `docs/brain.md`, `docs/api-endpoints.md`, `docs/status-log.md`.

## 8. Tests (`backend/test_self_model.py`)
- The ingest is idempotent (running twice gives the same rows), and the cursor advances.
- A capability diff on an added or removed tool gives correct events and `invalid_at` set on removal.
- The git parser works on a fixture repo (temp dir, 3 commits), with correct area mapping.
- Episode items with unresolvable evidence are dropped.
- The self block stays ≤1.5k chars and its numbers match the tables.
- `capabilities_at(date)` returns the snapshot in force at that date.
