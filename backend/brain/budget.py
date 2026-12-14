"""Daily ceiling on background worker-model calls (Proactive V4 A0).

Brain features that think in the background (capture, lessons, intents, prep packs, curiosity,
routines, follow-up reply reading, the nightly reflection) get their model through ``worker(purpose)``.
Every ``chat`` call is counted per day and purpose in ``brain.db``; when the day's total reaches
``brain.proactive.worker_calls_per_day`` further calls raise ``BudgetExceeded``. Callers already treat
a model error as "use the cheap fallback", so hitting the ceiling degrades quietly instead of spending.

* ``0`` means unlimited (counting still happens, so the health view stays honest).
* ``reflection`` (the nightly digest/episodes) is counted but never blocked, and does not use up the
  ceiling (``used_today`` leaves exempt purposes out), so a heavy night can't pause capture next day.
* The user's own chat turns do NOT go through here.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime

logger = logging.getLogger(__name__)

_SCHEMA = """CREATE TABLE IF NOT EXISTS worker_calls (
    day TEXT NOT NULL, purpose TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, denied INTEGER NOT NULL DEFAULT 0,
    kept_local INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, purpose))"""

DEFAULT_CEILING = 250
EXEMPT = {"reflection"}
_warned: set[str] = set()
_lock = threading.Lock()


class BudgetExceeded(RuntimeError):
    """The day's background worker-call ceiling is used up (treated like any model failure)."""


def _today() -> str:
    return datetime.now().date().isoformat()


def _store():
    from backend.memory.knowledge_graph import get_graph
    store = get_graph()._store
    if store is None:
        return None
    with store._lock:
        store._conn.executescript(_SCHEMA)
    return store


def ceiling() -> int:
    try:
        from backend.core.config import load_config
        v = ((((load_config().get("brain") or {}).get("proactive")) or {}).get("worker_calls_per_day"))
        return DEFAULT_CEILING if v is None else max(0, int(v))
    except Exception:
        return DEFAULT_CEILING


def used_today(day: str | None = None) -> int:
    store = _store()
    if store is None:
        return 0
    exempt = ",".join("?" * len(EXEMPT))
    rows = store._rows(f"SELECT COALESCE(SUM(n), 0) AS n FROM worker_calls WHERE day=? AND purpose NOT IN ({exempt})",
                       (day or _today(), *EXEMPT))
    return int(rows[0]["n"])


def _bump(purpose: str, column: str) -> None:
    store = _store()
    if store is None:
        return
    day = _today()
    with store._lock:
        store._conn.execute("INSERT OR IGNORE INTO worker_calls(day, purpose) VALUES (?, ?)", (day, purpose))
        store._conn.execute(f"UPDATE worker_calls SET {column} = {column} + 1 WHERE day=? AND purpose=?",
                            (day, purpose))


def admit(purpose: str) -> None:
    """Count one call, or raise BudgetExceeded when the ceiling is reached."""
    cap = ceiling()
    with _lock:
        if cap and purpose not in EXEMPT and used_today() >= cap:
            _bump(purpose, "denied")
            if _today() not in _warned:
                _warned.add(_today())
                logger.warning("worker-call ceiling reached (%d/day): background model calls paused until tomorrow", cap)
            raise BudgetExceeded(f"daily worker-call ceiling ({cap}) reached")
        _bump(purpose, "n")


class CloudBlocked(BudgetExceeded):
    """The prompt holds health or finance material (A6), so it is not sent to the cloud worker model. A
    BudgetExceeded on purpose: every caller already falls back to its no-model path on that."""


def _prompt_text(args, kwargs) -> str:
    msgs = kwargs.get("messages") or (args[0] if args else [])
    parts: list[str] = []
    for m in msgs or []:
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, str):
            parts.append(c)
        elif isinstance(c, list):
            parts += [p.get("text", "") for p in c if isinstance(p, dict)]
    return "\n".join(parts)


def _check_private(purpose: str, args, kwargs) -> None:
    from backend.brain import compartments
    if not compartments.enabled() or compartments.allow_cloud(_prompt_text(args, kwargs)):
        return
    _bump(purpose, "kept_local")                  # counted, not spent: it never reached the model
    raise CloudBlocked(f"{purpose}: private topic, kept off the cloud model")


class _Counted:
    """The worker client, but every ``chat`` call is admitted (and counted) first."""

    def __init__(self, client, purpose: str):
        self._client, self._purpose = client, purpose

    def chat(self, *args, **kwargs):
        _check_private(self._purpose, args, kwargs)   # before admit: a blocked call must not use the ceiling
        admit(self._purpose)
        return self._client.chat(*args, **kwargs)

    def __getattr__(self, name):  # extract_response and friends pass straight through
        return getattr(self._client, name)


def worker(purpose: str):
    """The budgeted worker model for a background feature (``purpose`` names it in the health view)."""
    from backend.assistant import llm_client
    return _Counted(llm_client.get_worker_client(), purpose)


def snapshot(day: str | None = None) -> dict:
    day = day or _today()
    store = _store()
    rows = store._rows("SELECT purpose, n, denied, kept_local FROM worker_calls WHERE day=? ORDER BY n DESC", (day,)) if store else []
    used = sum(r["n"] for r in rows if r["purpose"] not in EXEMPT)  # what counts against the ceiling
    denied = sum(r["denied"] for r in rows)
    kept_local = {r["purpose"]: r["kept_local"] for r in rows if r["kept_local"]}
    cap = ceiling()
    return {"day": day, "ceiling": cap, "used": used, "denied": denied,
            "remaining": (max(0, cap - used) if cap else None),
            "by_purpose": {r["purpose"]: r["n"] for r in rows}, "kept_local": kept_local}
