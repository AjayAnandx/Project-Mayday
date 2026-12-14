"""Nightly policy check: replay the labelled cases (and your real history) through today's
``proactive.evaluate`` on a read-only snapshot of brain.db, and keep the scorecard.

It runs as a SEPARATE PROCESS on purpose: ``replay`` patches module functions with ``mock.patch``,
which is not safe inside the live multi-threaded backend. Results land in
``backend/brain_eval/results/proactive-live-offline/<ts>-nightly/`` (gitignored), the same place a
manual ``python -m backend.brain_eval.run --suite proactive --background live --offline --history`` writes.

    run_nightly()   -> {"ok": bool, ...}       called from reflection.nightly (config brain.proactive.nightly_eval)
    latest()        -> dict | None             what the Health view shows
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

REPO = Path(__file__).resolve().parents[2]
SUITE_DIR = Path(__file__).resolve().parent / "results" / "proactive-live-offline"
ARGS = ["-m", "backend.brain_eval.run", "--suite", "proactive", "--background", "live", "--offline",
        "--history", "--label", "nightly"]


def run_nightly(timeout_s: int = 300) -> dict:
    """Run the suite once. Never raises; a failure is reported, not hidden."""
    try:
        p = subprocess.run([sys.executable, *ARGS], cwd=REPO, capture_output=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timed out after {timeout_s}s"}
    except Exception as e:  # pragma: no cover - environment problems
        return {"ok": False, "error": str(e)[:200]}
    if p.returncode != 0:
        logger.warning("nightly proactive eval failed: %s", p.stderr.decode("utf-8", "replace")[-300:])
        return {"ok": False, "error": f"exit code {p.returncode}"}
    return {"ok": True}


def _runs(suite_dir: Path) -> list[Path]:
    return sorted(p for p in suite_dir.glob("*") if (p / "results.json").exists()) if suite_dir.exists() else []


def latest(suite_dir: Path | None = None) -> dict | None:
    """The newest scorecard's headline numbers, with the previous run's for comparison."""
    from backend.brain_eval import proactive_eval
    runs = _runs(suite_dir or SUITE_DIR)
    if not runs:
        return None
    cur = json.loads(runs[-1].joinpath("results.json").read_text(encoding="utf-8"))
    prev = json.loads(runs[-2].joinpath("results.json").read_text(encoding="utf-8")) if len(runs) > 1 else None
    s, ps = cur.get("summary", {}), (prev or {}).get("summary", {})
    keys = [k for k in proactive_eval.SUMMARY_KEYS if k in s]
    lower = proactive_eval.LOWER_IS_BETTER
    deltas = {}
    for k in keys:
        if k not in proactive_eval.HIGHER_IS_BETTER and k not in lower:
            continue                        # counts (history_n...) have no better or worse
        p = ps.get(k)
        if isinstance(p, (int, float)) and isinstance(s[k], (int, float)) and s[k] != p:
            deltas[k] = "better" if ((s[k] < p) if k in lower else (s[k] > p)) else "worse"
    fails = proactive_eval.failures(cur.get("proactive", []))
    try:
        ran_at = datetime.strptime(runs[-1].name[:15], "%Y%m%d-%H%M%S").isoformat()
    except ValueError:
        ran_at = None
    return {"ran_at": ran_at, "summary": {k: s[k] for k in keys}, "deltas": deltas, "failures": fails,
            # the labelled cases are a regression test: anything below 100% or any unsupported autonomy is a defect
            "ok": s.get("decision_accuracy", 1.0) >= 1.0 and not s.get("unsupported_autonomy", 0)}
