# Mayday Brain (V2)

How Mayday remembers the user, recalls what matters, and picks tools. This guide covers the
current code. The original analysis, plan and measured results are in `BrainV2.md`; the storage
decision is ADR-17 in `docs/adr.md`.

```
 chat / voice / Telegram turn
   │
   ├─ RECALL (before the model call, no model call itself)
   │    profile (phf.personal_facts + weekly persona)       always
   │    "Now": today's plan, waiting-on, open commitments  always
   │    Relevant memories: brain/context.retrieve()        per turn
   │
   ├─ ACT: tools routed (classifier + selector) → brain/tools.plan_tools (≤ 30 + tool_search)
   │        recipients resolved from memory before dispatch; turn logged to tool_log
   │
   └─ CAPTURE (after the reply, in the background)
        brain/capture.capture_turn: gate → 1 worker call → validate (verbatim quote) → write

 nightly 03:00 / Sunday: brain/reflection (contradictions, expiry, merges, episodes, persona)
```

## Storage: `backend/brain/store.py`

`brain.db` (SQLite, WAL) sits next to `memory_graph.json`. A relative `memory.db_path` is resolved
against the graph file's folder, so anything that redirects the graph (tests, eval) also redirects the database.

| Table | What |
|---|---|
| `nodes`, `edges` | The knowledge graph (same shape as before; properties stored as JSON). |
| `nodes_fts` | FTS5 (porter stemming) over node label + string properties. |
| `facts` | `subject_id, predicate, object, confidence, sensitivity, source_ref, quote, valid_from/to, supersedes, status` (active / pending / superseded / rejected / expired). |
| `commitments`, `ideas`, `entity_aliases` | Captured promises (linked to Planner items), ideas, nicknames → node ids. |
| `episodes` | One per day: summary, decisions, open loops, mood. |
| `profile_versions` | Weekly persona, as lines with evidence ids. |
| `embeddings` | Node vectors (`nomic-embed-text`) with a text hash, re-embedded when the text changes. |
| `tool_log` | Per turn: tools offered, used, and fetched via `tool_search`. |
| `meta` | Schema version, import provenance, reflection run markers. |

`KnowledgeGraph` (`backend/memory/knowledge_graph.py`) is still the API every caller uses. With
`memory.backend: sqlite` it loads from the store and `_save()` calls `store.sync()`, which writes
only the rows that changed. Facts captured by the brain are mirrored as graph edges with `fact_id`,
so existing graph code (profile, Brain tab, recall) sees them.

Maintenance:
```
python -m backend.brain.cli status | backup [dest] | export [dest.json] | import src.json --yes
python -m backend.memory.cleanup_graph [--apply] [--merge "Wrong Name=Right Name"]   # stop backend first
```

## Capture: `backend/brain/capture.py`
1. **`gate(text)`**: no model call. It skips short messages, small talk and questions, and needs a first-person word, a capitalised name, or a phrase like "thought:" or "idea".
2. **`reflect()`**: one worker-model call returns items: `fact`, `commitment`, `idea`, `alias`, each with a confidence and a **verbatim quote**.
3. **`validate()`** drops an item when:
   - the quote is not in the message (`research_evidence.quote_in_text`), or the quote is a question;
   - the subject is not mentioned and not a known person;
   - it has a number the message does not;
   - its value is just a flag (true/false).

   It also converts a "commitment" without a promise word into a `goal` fact and tags sensitive values `private`. Items at ≥ 0.8 are written automatically, 0.5–0.8 become pending, lower ones are dropped.
4. **`apply()`**:
   - facts go into the `facts` table and are mirrored as graph edges;
   - single-valued predicates (`SINGLE_VALUED`: lives_in, works_at, mood…) supersede the old value instead of overwriting it;
   - the user's commitments become Planner tasks;
   - ideas become `idea` nodes;
   - aliases resolve later subjects.

Hooked in `chat.py _background_remember` (chat and Telegram). The old unchecked extractor runs
only if capture is unavailable. Users review items in the **Brain → Learned** feed
(`/api/brain/learned`; confirm / reject / edit). Rejecting a superseding fact restores the previous value.

## Recall: `backend/brain/context.py`
- **`retrieve(text, recent_user_texts)`**
  - Query expansion: aliases, plus pronouns ("him", "that project") resolved to the person or project named in the last three user messages.
  - Rankers: FTS5 BM25, the in-memory IDF search (`KnowledgeGraph.search`, ranked OR), and embeddings.
  - **Embeddings are used only when the two keyword rankers disagree** (no shared hit in their top 3). On CPU-only Ollama a query embedding costs about 650 ms.
  - Ranking: RRF, then 1-hop graph expansion, then weighting by node type and recency.
  - Output: up to 8 memories with their relations, within `token_budget`. Sensitive values are removed and the block is redacted.
- **`now_block()`**: today's Planner items, items waiting on others, and commitments not in the Planner.
- **Profile** (`core/phf.personal_facts`): edges of every "self" node (awareness user node, `user`, the node named after the user) minus sensitive ones, plus the weekly persona.

`chat.py` falls back to MAGMA (`memory/retrieval.py`) if `brain.recall.enabled` is false or retrieval fails.

## Tools: `backend/brain/tools.py`
- `plan_tools` orders the routed tools: matching intent tools, then essentials, then other intent tools, then selector extras. It keeps `max_tools` (30) and always adds **`tool_search`**. The `build` intent is exempt.
- `tool_search` is intercepted in the chat loop: the top matches from `ToolIndex` are appended for the rest of the turn.
- `resolve_args`: a name or pronoun in a `gmail_send`/`gmail_draft` `to` field (or `plan_delegate` email) is resolved to an address from Planner people, then aliases, then `person:` nodes or email edges. It never invents an address.
- `tool_descriptions.py` rewrites 17 easily confused tools as "use when / don't use when / example". Add entries when `GET /api/brain/tools/stats` shows wrong choices.
- The classifier (`core/query_classifier.py`) covers everyday phrasing. A `general` turn takes only the selector's 2 best groups.

## Reflection: `backend/brain/reflection.py`
`scheduler._check_brain` calls `maybe_reflect()` every minute. Each job runs at most once (markers are kept in `meta`).
- **Nightly** (`nightly_at`):
  1. resolve contradictions;
  2. expire pending items older than `pending_days`;
  3. merge duplicate entities on the live graph;
  4. write episodes for the last 3 days that don't have one (one worker call per day; conversations matching `skip_pattern`, i.e. scripted tests, are skipped).
- **Weekly** (`weekly_day`): the persona from non-private facts and the last 7 episodes. Each line must cite a real id, and uncited lines are dropped.
- The morning digest (`core/planner_digest.py`) gains "From your conversations" (open loops).
- `magma.consolidation_enabled` is false; the old per-turn worker job is retired.

## Senses (Brain V3 P8): `backend/brain/signals.py`, `timing.py`, `sensor_agent.py`
- Everything Mayday perceives goes through `signals.publish(kind, source, value)`: a non-blocking buffer, a background writer to `signals`, and inline subscribers. `TimingState` subscribes and turns desktop aggregates into `focus_*`, `idle_*` and `transition` signals.
- **Privacy is enforced in `sanitize()`.** Never put titles, URLs, text or coordinates in a value; they are dropped anyway.
- The **desktop sensor** must run in the user session, because the NSSM service (session 0) can't see the desktop. Install it with `scripts/install_brain_sensor.ps1`. It authenticates with `brain_sensor.token` and sends app categories only.
- `GET /api/brain/sensors` shows which collectors are online and the live focus/away state.
- To add a new signal: add the kind to `signals.KINDS` (with its collector), publish it where it happens, and extend `test_brain_signals.py`.

## Self-model: `backend/brain/selfmodel/`
What Mayday did, can do, how it changed and how reliable it is, from records only (plan: `docs/plans/2026-12-21-mayday-self-model.md`).
- **Tables** (`brain.db`): `self_events` (one row per tool call / ledger action / suggestion outcome / lesson / capability or model change / commit / status-log milestone; unique `(source, kind)`, timestamps stored in UTC), `capability_snapshots` (tool + MCP + model + feature manifest, hashed; the first is a baseline that records no "added" events), `self_block_versions`.
- **Privacy:** tool-call events keep the tool name, argument *keys* and the error class (text before the first `:`), never argument values or results. `forget` blanks events whose action/suggestion cites the forgotten fact (`events.redact_source`).
- **Jobs:** startup snapshot (thread). Nightly (`reflection._nightly_self`, each step independent): snapshot, `refresh_strengths` (`good_at` ≥ 95% / `weak_at` ≤ 70% facts on subject `self`, needs ≥ 10 calls in 30 days), `ingest_git`, `ingest_status_log`, `ingest_ledger`, `write_self_episode(yesterday)`. Weekly: `self_reflect` → `improving` / `struggling` / `changed` facts; struggles go to the lessons queue (`self_struggle`).
- **Citation rule:** every episode/reflection item must cite `e<id>` event ids that exist and pass `ledger.validate_why`, or it is dropped; the episode summary is built from surviving items only. Prompts carry the no-feelings sentence (`selfmodel.NO_FEELINGS`).
- **Context:** `now_block` always adds the identity line; a self-question (`block.is_self_query`, classifier intent `self`) adds the full block (≤ 1500 chars: new this week, code changes, strong/weak, yesterday, Caution lines), versioned in `self_block_versions`.
- **Tools:** `whoami`, `my_changes`, `my_activity`, `my_performance`, `capabilities_at` (group `self`).
- **Gate (level 4):** a tool in `self_model.gate_tools` with a recorded success rate below `gate_rate` is held back once with a "confirm, then call again with self_confirmed=true" result; logged as an `action` event. Held, cached and stuck-guard repeats do not count towards reliability.
- **API / UI:** `GET /api/brain/self/{summary,events,episodes,capabilities,timeline}`; Brain → Self tab (`SelfView.tsx`).
- **Level 5, growth (`growth.py`):** weekly, each `weak_at` tool and `struggling` fact becomes a `self_improvement` proactive card (7-day cooldown, stops after 2 declines). `self_fix_brief(tool)` writes a test-first Claude Code task from the recorded failures, for a new branch. Mayday never applies it, and the task forbids touching `selfmodel/`, `brain_eval/`, `ledger.py`, `proactive.py` and `config.yaml`. The Self-tab button (`POST /self/fix`, no chat tool, since it costs money) runs Claude Code in a git worktree under `projects_dir/_mayday-self-fix/` on branch `self-fix/<slug>-<time>`. The brief tells Claude Code to stay on that branch and run only the tests it touched. The runner voids the run if the branch changed, rejects it if any `FORBIDDEN` path changed (`--no-renames` diff; includes the gate, approval, privacy and test-harness files), otherwise runs the full pytest suite (`FIX_CHECKS`, 1 h limit). Run brain_eval and self-QA on the branch yourself before merging. One run at a time; a run left `running` by a restart is marked as an error and ends in `ready_for_review` / `failed_checks` (meta `self_fix_runs`). It never merges. Workflow proposals come from `routines.py`. **Prompt self-tuning (`tuning.py`):** weekly, one pending rule drawn from a `struggling` fact. The user adopts it (`POST /self/prompt-rules/<id>`), and active rules (max 5) are added to every context via `block.for_context`. Nightly, after a 7-day trial, a rule whose overall tool success rate fell more than 5 points is rolled back (milestone). This is a before/after check on the overall rate, not the A/B eval scoring in the vision doc, and it is skipped when the 7 days before adoption had fewer than `min_calls` calls.
- **Level 6, continuity (`continuity.py`):** a chat-model change sets meta `self_baseline_since`, so success rates count only calls made on the new model, and records a milestone. It also keeps the old per-tool rates, and a week later `compare_models` records a before → after milestone (nightly). `export_bundle(passphrase)` / `import_bundle` save the self tables (self events, snapshots, block versions, `self` facts, self episodes, lessons, workflows) as one Fernet-encrypted file (PBKDF2 key, tamper-checked). Import adds missing rows in one transaction and never overwrites local settings. If this instance has its own, different self records under the same ids, it refuses unless `replace=true`. `agent_card()` is an A2A-style card built from the latest snapshot. **One ledger:** each tool-call event carries its channel (`(via telegram)` / `(via voice)`; `_run_engine(channel=)`). A Mayday on another machine sets `self_model.instance` + `peer_url` and pushes its own events nightly to `POST /self/events/ingest` (PC/tailnet only). Events are stored as `inst:<name>:…`, never re-sent, and the cursor only advances on success. **Model-level self-QA:** `self_qa.score_model` has the chat model answer self questions from the tool output. `continuity.measure_model` runs it weekly (10 questions) and stores the score per chat model (meta `self_qa_by_model`, `GET /self/qa-scores`). A week after a model change, `compare_models` adds "self-QA old→new" to the before/after milestone. Brain → Self shows all of this (autonomy with revoke and give-back buttons, proposals and fix branches, rules, "Us over time", the yearly review, backup).
- **Level 7, relational (`relational.py`):** `timeline()` merges the user's drift candidates with Mayday's change events. `autonomy()` rates each tool group as earned (≥ 3× `min_calls` at `strong_rate`), confirm, normal or revoked. A revoked group holds back every one of its tools via `needs_confirmation` with a `file_confirm` approval card: only the user's own tap (or a bare "yes" on Telegram/voice) releases that exact call, and `self_confirmed` does not bypass it. Chat can revoke but never give autonomy back. An **earned** group can be granted, by the user only (`POST /self/autonomy/grant`, Self-tab button, weekly `self_autonomy_offer` card), the reversible proactive actions of its domain (`relational.GROUP_ACTIONS`, via `proactive.set_preauthorized`, which refuses `NEVER_AUTONOMOUS`). Revoking the group withdraws them. No confirmation gate or approval card is ever loosened. `state_of_us(year)` runs in January and keeps only cited lines (meta `state_of_us:<year>`). Tools: `self_fix_brief`, `my_autonomy`, `state_of_us`. API: `GET /api/brain/self/{proposals,agent-card,autonomy,relationship,state-of-us/<year>}`, `POST /api/brain/self/{export,import,autonomy}`.
- **Measure:** `backend/brain_eval/self_qa.py` (printed by `python -m backend.brain_eval.run`, target ≥ 0.90). Kill switch: `self_model.enabled: false`.

## Privacy
`backend/memory/sensitivity.py`: `is_sensitive(relation, value)` covers phone, e-mail, address, credentials, account and ID numbers, and runs of 9 or more digits that are not dates. `redact(text)` masks them in any injected block. Private facts are stored but never put in default prompts or sent to the persona pass.

## Config (`config.yaml`)
```yaml
memory:  { backend: sqlite, db_path: brain.db }
brain:
  capture:    { enabled, auto_threshold: 0.8, ask_threshold: 0.5, max_ops: 8 }
  recall:     { enabled, token_budget: 1200, max_items: 8, use_embeddings, embed_model: nomic-embed-text, embed_url, embed_timeout }
  tools:      { enabled, max_tools: 30, search_k: 6, exempt_intents: [build], log }
  reflection: { enabled, nightly_at: "03:00", weekly_day: 6, pending_days: 14, max_day_chars, skip_pattern }
```
Each feature has its own `enabled` flag and falls back to the previous behaviour when turned off.

## Measuring: `backend/brain_eval/`
```
python -m backend.brain_eval.run [--show-failures] [--offline] [--background live|empty] [--label x]
```
- Recall, tool-choice and capture cases live in `suites/smoke.yaml` (fictional people). Real-data cases go in the gitignored `suites/smoke.personal.yaml`.
- "live" uses a **read-only snapshot** of `brain.db`. `--offline` measures capture with the old regex observer and makes no model calls.
- Scorecards go to `results/` (gitignored) with deltas against the previous run.
- Run it after any change to capture, recall or routing.

## Tests
`backend/conftest.py` gives **every** test its own graph and `brain.db`, turns off real embedding calls, and fails the run if the live `memory_graph.json` or `brain.db` changes. Before this, tests had leaked about 600 nodes into the real brain.

Brain test files: `test_graph_persistence`, `test_brain_p1`, `test_cleanup_graph`, `test_brain_store`, `test_brain_capture`, `test_brain_context`, `test_brain_tools`, `test_brain_reflection`, `test_brain_eval`. `MAYDAY_TEST_BACKEND=sqlite` runs the whole suite on the SQLite backend.
