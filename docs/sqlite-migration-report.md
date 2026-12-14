# SQLite migration report (plan.md "Move Mayday's JSON data into a local SQLite database")

Date: 2026-12-04 · Branch: `feat/brain-v2-v3`

## Result

| Check | Result |
|---|---|
| Full suite (`python -m pytest backend -q`) | **1191 passed, 0 failed** (10 min 18 s) |
| Live-data guard (`mayday.db`, `brain.db`, `memory_graph.json`) | passed |
| Live `.db` files created by the test run | none (checked after the run) |
| Real-data imports (on copies) | counts match source for every store (table below) |

Phases 0-5 are built (phase 5 partly), and phase 6 is partly built (merged ranking and a gold set; semantic recall is not). Phase 7 (clean-up) is not started.

## What moved to SQLite

| Store | Database file | What changed | Real-data check (copy) |
|---|---|---|---|
| Conversations | `mayday.db` | `add_message` is one insert; FTS5 (porter, bm25) replaces the in-memory trigram index; `search_conversations()` returns ranked hits with snippets | 510 of 510 readable conversations; search 7 ms; `add_message` 0.46 ms |
| Operation log | `mayday.db` | one insert per record; `query()` is SQL + FTS; in-memory indexes and the flusher thread removed | 16,980 of 16,980 operations; query ~1 ms; record 0.7 ms; import ~3.7 s once |
| Research | `Mayday Research/research.db` | one row per topic; a save writes only changed topics in one transaction; rolling backup via `VACUUM INTO` | 25 of 25 topics; reload 0.2 s; save ~40 ms |
| Projects | `projects.db` (next to `projects.json`) | row per project, changed rows only | 13 of 13; save 0.7 ms |
| Planner | `planner/planner.db` | items, people and fired alerts in tables; `mark_fired` is one insert | 13 of 13 items |
| Approval gate, Gmail state | `approval_gates.db`, `gmail_state.db` | JSON document in SQLite, cached in memory (`backend/db/kv.py`); no more file read per chat turn | covered by tests |
| Music history | `music_history.db` | one row per play | covered by tests |

Every store imports its JSON once and leaves the original untouched as a backup. A file that can't be read is never marked as imported, so the import is retried on the next start.

New code: `backend/db/database.py` (WAL, busy timeout, foreign keys, transactions, backup), `backend/db/kv.py`. Callers changed: `backend/api/search.py` and `backend/memory/person_links.py` now use `search_conversations()`.

## Phase 6: retrieval quality

- `unified_search` returns a new `top` list: each store's own ranking merged with reciprocal-rank fusion (`_rrf` from `backend/brain/context.py`). Existing per-store keys are unchanged. The `unified_search` chat tool shows "Best matches" first.
- Gold set `backend/test_db_search_quality.py` (query -> ids that must be in the merged top 5). It found a real gap: the operation log index did not stem words, so "invoices" missed "invoice". Fixed by switching it to the porter tokenizer; a database made before this is rebuilt automatically.
- Not built: semantic recall (embeddings table, `Embedder` generalisation); before/after recall numbers; runs of `brain_eval` and `research_eval --suite smoke`.

## Tests

- New: `test_db_conversations.py`, `test_db_operations.py`, `test_db_planner_projects.py`, `test_db_small_state.py`, `test_db_search_quality.py`.
- Updated to the new storage contract: `test_none_content.py` (old index no longer exists), `test_research_evidence.py` (two tests asserted JSON-file rewrites), `test_project_store_v2.py` (hand-built store needs the DB; temp dirs ignore Windows cleanup errors).
- `conftest.py` now isolates the operation log, research and project stores, approval gate, Gmail state and music history in temp files. Before, several tests wrote to the live files. It also adds `mayday.db` to the live-data guard.

## Deviations from the plan

- No `json | sqlite` config switch, no `cli`/`bench`/`importer`/`migrations` modules. Rollback = revert the code; the JSON files are still there.
- Separate database files per store (`research.db`, `projects.db`, `planner.db`, ...) instead of one `mayday.db`, so each store follows its own configured path and tests stay isolated. `mayday.db` holds conversations and operations.
- Conversation search is word-prefix based (porter stemming). The old trigram index matched partial substrings, for example "lbon" finding "Lisbon"; that no longer works.
- Research save is ~40 ms against the 20 ms target (every save re-serializes all topics to find the changed ones).

## Not done

- Phase 3: derived research search table and FTS (the `ResearchIndex` 10-second rebuild remains). Research autopilot state is still `research_state.json`.
- Phase 4: planner search and `/api/search/prefix` are still the in-memory n-gram index and linear scan.
- Phase 5: screenshots, component and PDF indexes, digest and trend state, habitus; PDF full-text search.
- Phase 6: optional semantic recall, before/after recall numbers, the `brain_eval` and `research_eval` regression runs.
- Phase 7: moving the old JSON files to `backups/`, ADR-18, `docs/storage.md`, CLAUDE.md "Data" row.
- A live check: restart the backend on 8772 by hand, send messages, reload (history restored), Ctrl+K search, complete a planner item.

## Risks

- Four conversation day files (2026-07-13, 07-15, 07-16, 07-17) are unreadable by this account (Windows permissions). They are skipped with a logged warning and the import is marked done, so those conversations will not appear until they are imported another way.
- While the old backend keeps running, it still writes the JSON files. Restart it so the new code takes over; the first start imports the current JSON (about 4-5 s for conversations, operations and research each).
- Writes made after the switch exist only in the databases. Export before any rollback if they must be kept (no export command exists yet).
