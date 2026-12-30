"""Level 6, self-continuity: the self lives in the data, not the model.

- A chat-model change starts a new measuring window (see metrics._since): old scores belong to the old model.
- export_bundle / import_bundle: the self tables as one encrypted, authenticated file (Fernet + PBKDF2).
- agent_card: an A2A-style self-description built from the latest capability snapshot.
shortcut: Telegram/voice already share this backend's brain.db, so there is no separate multi-instance ledger;
build one when an instance runs on another machine.
"""
from __future__ import annotations

import base64
import json
import os

from backend.brain.selfmodel import SUBJECT, _store

BASELINE_KEY = "self_baseline_since"
PREV_KEY = "self_prev_model_rates"
QA_KEY = "self_qa_by_model"
# (table, WHERE) pairs exported; only Mayday's own records
TABLES = (("self_events", ""), ("capability_snapshots", ""), ("self_block_versions", ""),
          ("facts", f"WHERE subject_id = '{SUBJECT}'"), ("episodes", "WHERE kind = 'self'"),
          ("lessons", ""), ("workflows", ""))
_MAGIC = b"MAYDAYSELF1"
# id-keyed (autoincrement) tables: other records cite their ids (e<id>), so ids must survive a restore
_SERIAL = ("self_events", "capability_snapshots", "self_block_versions")
META_KEYS = ("self_baseline_since", "self_autonomy_revoked", "self_ingest_cursor", "self_prev_model_rates",
             "self_prompt_rules")


def baseline_since() -> str | None:
    st = _store()
    return st.get_meta(BASELINE_KEY) if st else None


def rebaseline(ts: str, prev_model: str | None = None) -> None:
    """Keep the old model's per-tool rates for a later before/after comparison, then start a new window."""
    st = _store()
    if st is None:
        return
    from backend.brain.selfmodel.metrics import tool_stats
    before = {s["tool"]: s["rate"] for s in tool_stats() if s["rate"] is not None}
    st.set_meta(PREV_KEY, json.dumps({"since": ts, "rates": before, "compared": False,
                                      "qa_before": qa_scores().get(prev_model) if prev_model else None,
                                      "model_before": prev_model}))
    st.set_meta(BASELINE_KEY, ts)


def _model_name() -> str:
    from backend.brain.selfmodel.capabilities import latest
    snap = latest()
    return ((json.loads(snap["manifest"]).get("models") or {}).get("chat") or "unknown") if snap else "unknown"


def qa_scores() -> dict:
    st = _store()
    return json.loads((st.get_meta(QA_KEY) if st else None) or "{}")


def measure_model(llm, n: int = 10) -> dict | None:
    """Weekly, and after a model change: model-level self-QA, stored per chat model."""
    from datetime import datetime, timezone
    from backend.brain_eval import self_qa
    from backend.brain.selfmodel import _cfg
    st = _store()
    if st is None or not _cfg()["enabled"] or llm is None:
        return None
    items = self_qa.generate(n)
    if not items:
        return None
    res = {**self_qa.score_model(items, llm), "ts": datetime.now(timezone.utc).isoformat()}
    scores = qa_scores()
    scores[_model_name()] = res
    st.set_meta(QA_KEY, json.dumps(scores))
    return res


def compare_models(now=None, days: int = 7, llm=None) -> str | None:
    """Nightly: a week after a model change, record per-tool rates before → after as a milestone."""
    from datetime import datetime, timedelta, timezone
    from backend.brain.selfmodel import events as ev
    from backend.brain.selfmodel.metrics import tool_stats
    from backend.brain.selfmodel import _cfg
    st = _store()
    if st is None or not _cfg()["enabled"]:
        return None
    prev = json.loads(st.get_meta(PREV_KEY) or "{}")
    now = now or datetime.now(timezone.utc)
    if not prev or prev["compared"] or prev["since"] > (now - timedelta(days=days)).isoformat():
        return None
    after = {s["tool"]: s["rate"] for s in tool_stats(now=now) if s["rate"] is not None}
    both = sorted(set(prev["rates"]) & set(after))
    parts = [f"{t} {prev['rates'][t]:.0%}→{after[t]:.0%}" for t in both]
    qa_after = measure_model(llm) if llm is not None else None
    qb = prev.get("qa_before")
    if qa_after and qb:
        parts.insert(0, f"self-QA {qb['accuracy']:.0%}→{qa_after['accuracy']:.0%}")
    elif qa_after:
        parts.insert(0, f"self-QA on the new model {qa_after['accuracy']:.0%} (none recorded for the old one)")
    text = ("After my model change: " + ", ".join(parts)) if parts else \
        "A week after my model change there is not enough data on the same tools to compare yet."
    if not parts and len(after) == 0:
        return None  # nothing measured yet: try again tomorrow
    ev.record("milestone", text[:500], f"model_compare:{prev['since']}")
    prev["compared"] = True
    st.set_meta(PREV_KEY, json.dumps(prev))
    return text


def _fernet(passphrase: str, salt: bytes):
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=480_000)
    return Fernet(base64.urlsafe_b64encode(kdf.derive(passphrase.encode())))


def _cols(st, table: str) -> set[str]:
    return {r["name"] for r in st._rows(f"PRAGMA table_info({table})")}


def export_bundle(passphrase: str) -> bytes:
    if len(passphrase or "") < 8:
        raise ValueError("passphrase must be at least 8 characters")
    st = _store()
    if st is None:
        raise RuntimeError("needs the sqlite brain backend")
    data = {}
    for table, where in TABLES:
        if _cols(st, table):
            data[table] = st._rows(f"SELECT * FROM {table} {where}")
    data["meta"] = st._rows("SELECT key, value FROM meta WHERE key IN (%s) OR key LIKE 'state_of_us:%%'"
                            % ",".join("?" for _ in META_KEYS), META_KEYS)
    salt = os.urandom(16)
    return _MAGIC + salt + _fernet(passphrase, salt).encrypt(json.dumps(data).encode())


def import_bundle(blob: bytes, passphrase: str, replace: bool = False) -> dict:
    """Restore a bundle. Rows already present are skipped. If this Mayday has its own, different self records
    under the same ids, it refuses unless replace=True, which first clears this instance's self records.
    Wrong passphrase or tampering -> ValueError."""
    from cryptography.fernet import InvalidToken
    if not blob.startswith(_MAGIC):
        raise ValueError("not a Mayday self bundle")
    salt, token = blob[len(_MAGIC):len(_MAGIC) + 16], blob[len(_MAGIC) + 16:]
    try:
        data = json.loads(_fernet(passphrase, salt).decrypt(token))
    except InvalidToken:
        raise ValueError("wrong passphrase or the bundle was changed")
    st = _store()
    wheres = dict(TABLES)
    if not replace:
        for table in _SERIAL:
            for row in data.get(table, []):
                have = st._rows(f"SELECT * FROM {table} WHERE id=?", (row["id"],))
                if have and {k: have[0].get(k) for k in row} != row:
                    raise ValueError("this Mayday already has its own self records; restore with replace=true "
                                     "to swap them for the bundle")
    out = {}
    with st._lock:
        st._conn.execute("BEGIN IMMEDIATE")  # autocommit connection: one transaction, so a failure wipes nothing
        try:
            if replace:
                for table, where in TABLES:
                    if table in data:
                        st._conn.execute(f"DELETE FROM {table} {where}")
            for table, rows in data.items():
                if table == "meta":
                    n = 0
                    for r in rows:  # without replace, never overwrite this instance's settings (e.g. a revocation)
                        if not (r["key"] in META_KEYS or r["key"].startswith("state_of_us:")):
                            continue
                        verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
                        n += st._conn.execute(f"{verb} INTO meta(key, value) VALUES (?, ?)",
                                              (r["key"], r["value"])).rowcount or 0
                    out["meta"] = n
                    continue
                if table not in wheres:
                    continue
                cols = _cols(st, table)
                n = 0
                for row in rows:
                    row = {k: v for k, v in row.items() if k in cols}
                    if not row:
                        continue
                    cur = st._conn.execute(f"INSERT OR IGNORE INTO {table} ({', '.join(row)}) "
                                           f"VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))
                    n += cur.rowcount or 0
                out[table] = n
            st._conn.execute("COMMIT")
        except Exception:
            st._conn.execute("ROLLBACK")
            raise
    return out


def agent_card() -> dict:
    from backend.brain.selfmodel.capabilities import latest
    snap = latest()
    m = json.loads(snap["manifest"]) if snap else {"tools": [], "models": {}}
    return {"name": "Mayday", "description": "Personal assistant: planner, memory, mail, research, coding supervision.",
            "version": snap["ts"] if snap else None, "url": "http://localhost:8771",
            "capabilities": {"streaming": True}, "defaultInputModes": ["text"], "defaultOutputModes": ["text"],
            "skills": [{"id": t["name"], "name": t["name"], "description": t.get("description", ""),
                        "tags": [t.get("group", "other")]} for t in m.get("tools", [])]}


# ---- One self-ledger across machines: another Mayday pushes its self events here (tailnet/PC only). ----
PUSH_KEY = "self_push_cursor"
_INST_RE = __import__("re").compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def ingest_remote(instance: str, events: list[dict]) -> int:
    """Store events from another instance. Sources are prefixed so they never collide with local ones."""
    from backend.brain.selfmodel import events as ev
    if not _INST_RE.match(instance or ""):
        raise ValueError("instance must be 1-32 chars of a-z, 0-9, -")
    n = 0
    for e in (events or [])[:5000]:
        kind = str(e.get("kind") or "")
        if kind not in ev.KINDS or not e.get("source") or not e.get("ts"):
            continue
        n += ev.record(kind, f"[{instance}] {str(e.get('summary') or '')[:450]}",
                       f"inst:{instance}:{str(e['source'])[:200]}", ts=str(e["ts"]),
                       tool=(str(e["tool"])[:80] if e.get("tool") else None),
                       ok=None if e.get("ok") is None else bool(e["ok"]))
    return n


def push_to_peer(peer_url: str, instance: str, post=None) -> int:
    """Send local events newer than the cursor to the main Mayday. Events received from peers are not re-sent."""
    from backend.brain.selfmodel import _cfg
    st = _store()
    if st is None or not _cfg()["enabled"] or not peer_url:
        return 0
    cursor = int(st.get_meta(PUSH_KEY) or 0)
    rows = st._rows("SELECT id, ts, kind, summary, source, tool, ok FROM self_events WHERE id > ? "
                    "AND source NOT LIKE 'inst:%' ORDER BY id LIMIT 1000", (cursor,))
    if not rows:
        return 0
    body = {"instance": instance, "events": [{k: r[k] for k in ("ts", "kind", "summary", "source", "tool", "ok")}
                                             for r in rows]}
    if post is None:
        import urllib.request

        def post(b):
            req = urllib.request.Request(peer_url.rstrip("/") + "/api/brain/self/events/ingest",
                                         data=json.dumps(b).encode(), headers={"Content-Type": "application/json"})
            return json.loads(urllib.request.urlopen(req, timeout=30).read())
    post_result = post(body)  # raises on failure: the cursor stays, the next night retries
    st.set_meta(PUSH_KEY, str(rows[-1]["id"]))
    return int(post_result.get("stored", 0))
