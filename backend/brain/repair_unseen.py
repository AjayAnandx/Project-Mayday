"""One-off repair: suggestions that were stamped 'ignored' but were never shown to anyone.

Before the seen receipt existed, a toast that expired while no Mayday window was open was labelled
'ignored' and taught its type to be quieter. This relabels those rows 'unseen' and takes their
contribution back out of ``type_stats``.

    python -m backend.brain.repair_unseen            # DRY RUN: prints what it would change
    python -m backend.brain.repair_unseen --apply    # writes (stop nothing; back up brain.db first)

Rows are only touched when ``outcome='ignored'`` and ``seen_at IS NULL`` and older than ``--before``
(default: the first receipt ever recorded, else now), so anything a visible tab confirmed is kept.
Reversal is exact unless the type's threshold had hit its clamp (-0.3 / 0.6), in which case it can
only be approximate; the report says so.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter

from backend.brain import feedback


def plan(store, before: str | None = None) -> tuple[list[dict], str]:
    if before is None:
        first = store._rows("SELECT MIN(seen_at) AS t FROM suggestions WHERE seen_at IS NOT NULL")[0]["t"]
        before = first or "9999"
    rows = store._rows("SELECT id, type, ts FROM suggestions WHERE outcome='ignored' AND seen_at IS NULL "
                       "AND channel != 'digest' AND ts < ? ORDER BY ts", (before,))
    return rows, before


def repair(store, apply: bool = False, before: str | None = None) -> dict:
    rows, before = plan(store, before)
    per_type = Counter(r["type"] for r in rows)
    upd = feedback._UPDATES["ignored"]
    report = {"before": before, "rows": len(rows), "by_type": dict(per_type), "applied": False,
              "approximate": []}
    if not apply or not rows:
        return report
    with store._lock:
        for r in rows:
            store._conn.execute("UPDATE suggestions SET outcome='unseen' WHERE id=? AND outcome='ignored'", (r["id"],))
        for t, n in per_type.items():
            before_stat = store._rows("SELECT threshold_offset FROM type_stats WHERE type=?", (t,))
            if before_stat and before_stat[0]["threshold_offset"] >= feedback._MAX_T:
                report["approximate"].append(t)  # clamped at the cap, so the reversal can undershoot
            store._conn.execute(
                "UPDATE type_stats SET ignores = MAX(0, ignores - ?), "
                "threshold_offset = MAX(?, threshold_offset - ?) WHERE type=?",
                (upd["ignores"] * n, feedback._MIN_T, upd["threshold"] * n, t))
    report["applied"] = True
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true", help="write the changes (default is a dry run)")
    ap.add_argument("--before", help="ISO timestamp; only rows older than this (default: first receipt, else now)")
    a = ap.parse_args(argv)
    from backend.memory.knowledge_graph import get_graph
    store = get_graph()._store
    if store is None:
        print("brain.db is not in use (memory.backend: json); nothing to repair")
        return 1
    rep = repair(store, apply=a.apply, before=a.before)
    print(f"{'APPLIED' if rep['applied'] else 'DRY RUN'}: {rep['rows']} suggestion(s) -> 'unseen' "
          f"(older than {rep['before']}); by type: {rep['by_type']}")
    if rep["approximate"]:
        print(f"note: threshold was at its cap for {rep['approximate']}; reversal is approximate")
    if not a.apply and rep["rows"]:
        print("re-run with --apply to write (back up brain.db first: python -m backend.brain.cli backup)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
