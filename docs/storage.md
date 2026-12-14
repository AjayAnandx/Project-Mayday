# Storage (SQLite, since 2026-12)

Each store keeps its public API and an in-memory working copy where it had one; persistence moved from whole-file JSON rewrites to SQLite (WAL, busy timeout, transactions). The old JSON is imported **once** on first start and left untouched as a backup.

| Data | Database | Tables |
|---|---|---|
| Conversations | `mayday.db` | `conversations`, `messages`, `messages_fts` (FTS5 porter, bm25) |
| Operation log | `mayday.db` | `operations`, `operations_fts` |
| Research | `<research folder>/research.db` | `topics` (one row per topic) |
| Projects | `projects.db` (beside `projects.json`) | `projects` |
| Planner | `planner/planner.db` | `items`, `people`, `fired` |
| Approval gates, Gmail state | `<name>.db` beside the old JSON | `kv` (one cached JSON document) |
| Music history | `music_history.db` | `music_plays` |
| Brain (graph + memory) | `brain.db` | unchanged, see `docs/brain.md` |

Code: `backend/db/database.py` (connection), `backend/db/kv.py` (small documents).

- **Import guard:** a `meta` row (`<store>_imported`) is set only after a successful import; an unreadable JSON file is retried on the next start. Conversation day files that this account cannot read are skipped with a warning.
- **Rollback:** revert the code; the JSON files are still there. Writes made after the switch exist only in the databases.
- **Tests:** `backend/conftest.py` points every one of these stores at temp files and guards the live `mayday.db`.
- **Search:** `unified_search` returns per-store hits plus a merged `top` list (reciprocal-rank fusion). Gold set: `backend/test_db_search_quality.py`.
- **Also in SQLite via `kv_doc` (2026-12-11):** PDF index + page text (`pdfs/index.db`, key `meta:<id>`), screenshot index, component store, visual-test baselines, digest state, research autopilot state, habitus + recent practice log (`habitus.db`), legacy DataStore (`data.db`).
- **Still files on purpose:** the binary files (PDFs, images, uploads), research notes (`.md`), Gmail OAuth token, `memory_graph.json` (rollback backend), per-project `task_events.log` recovery journal, config.
- Report: `docs/sqlite-migration-report.md`.
