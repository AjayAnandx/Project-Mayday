import json
import re
import uuid
import threading
from datetime import datetime, timezone
from pathlib import Path

from backend.db.database import Database

_ROOT = Path(__file__).resolve().parent.parent.parent

_SCHEMA = """
CREATE TABLE IF NOT EXISTS operations(
    id TEXT PRIMARY KEY, ts TEXT NOT NULL, action TEXT, entity_type TEXT, text TEXT, doc TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_ops_ts ON operations(ts);
CREATE INDEX IF NOT EXISTS ix_ops_action ON operations(action, ts);
CREATE INDEX IF NOT EXISTS ix_ops_type ON operations(entity_type, ts);
CREATE VIRTUAL TABLE IF NOT EXISTS operations_fts USING fts5(
    text, content='operations', content_rowid='rowid', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS ops_ai AFTER INSERT ON operations BEGIN
    INSERT INTO operations_fts(rowid, text) VALUES (new.rowid, new.text); END;
CREATE TRIGGER IF NOT EXISTS ops_ad AFTER DELETE ON operations BEGIN
    INSERT INTO operations_fts(operations_fts, rowid, text) VALUES ('delete', old.rowid, old.text); END;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


def _utcnow():
    return datetime.now(timezone.utc).isoformat()


def _text(op: dict) -> str:
    return f"{op.get('entity_name', '')} {op.get('description', '')} {op.get('user_message', '')}"


def _insert(c, op: dict) -> None:
    c.execute("INSERT OR IGNORE INTO operations(id, ts, action, entity_type, text, doc) VALUES (?,?,?,?,?,?)",
              (op["id"], op.get("timestamp", ""), op.get("action", ""), op.get("entity_type", ""),
               _text(op), json.dumps(op, ensure_ascii=False)))


class OperationLog:
    """Operation log in mayday.db. The old operations/YYYY-MM.json files are imported once and left as a backup."""

    def __init__(self, db: Database | None = None, ops_dir: Path | None = None):
        self._db = db or Database(_ROOT / "mayday.db")
        c = self._db.conn
        old = c.execute("SELECT sql FROM sqlite_master WHERE name='operations_fts'").fetchone()
        if old and "porter" not in old["sql"]:  # database made before stemming was added: rebuild the index
            c.executescript("DROP TRIGGER IF EXISTS ops_ai; DROP TRIGGER IF EXISTS ops_ad; DROP TABLE operations_fts;")
            c.executescript(_SCHEMA)
            c.execute("INSERT INTO operations_fts(operations_fts) VALUES('rebuild')")
        c.executescript(_SCHEMA)
        self._import_files(ops_dir or _ROOT / "operations")

    def _import_files(self, ops_dir: Path) -> None:
        if self._db.conn.execute("SELECT 1 FROM meta WHERE key='operations_imported'").fetchone() or not ops_dir.is_dir():
            return
        with self._db.transaction() as c:
            for p in sorted(ops_dir.glob("????-??.json")):
                try:
                    raw = p.read_text(encoding="utf-8")
                    ops = json.loads(raw) if raw.startswith("[") else [
                        json.loads(line) for line in raw.splitlines() if line.strip()]
                except (json.JSONDecodeError, OSError):
                    continue  # unreadable month: skipped, file stays on disk
                for op in ops:
                    _insert(c, op)
            c.execute("INSERT INTO meta VALUES ('operations_imported', ?)", (_utcnow(),))

    def record(self, action: str, entity_type: str, entity_id: str,
               entity_name: str, details: dict | None = None, user_message: str = ""):
        op = {
            "id": uuid.uuid4().hex[:12],
            "timestamp": _utcnow(),
            "action": action,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "entity_name": entity_name,
            "details": details or {},
            "user_message": user_message,
        }
        with self._db.transaction() as c:
            _insert(c, op)
        return op

    record_sync = record  # kept for callers/tests that used the old synchronous variant

    def flush(self, timeout: float = 1.0):
        """Writes are synchronous now; kept so existing callers keep working."""

    def query(self, action: str | None = None, entity_type: str | None = None,
              date_from: str | None = None, date_to: str | None = None,
              query: str | None = None, limit: int = 20) -> list[dict]:
        where, args = [], []
        if action:
            where.append("action=?"); args.append(action)
        if entity_type:
            where.append("entity_type=?"); args.append(entity_type)
        if date_from:
            where.append("ts>=?"); args.append(date_from)
        if date_to:
            where.append("ts<=?"); args.append(date_to + "Z")
        if query:
            tokens = set(re.findall(r"[a-z0-9]+", query.lower()))
            if not tokens:
                return []
            where.append("rowid IN (SELECT rowid FROM operations_fts WHERE operations_fts MATCH ?)")
            args.append(" ".join(f'"{t}"' for t in sorted(tokens)))
        sql = "SELECT doc FROM operations" + (" WHERE " + " AND ".join(where) if where else "")
        rows = self._db.conn.execute(sql + " ORDER BY ts DESC LIMIT ?", (*args, limit)).fetchall()
        return [json.loads(r["doc"]) for r in rows]


_instance: OperationLog | None = None
_instance_lock = threading.Lock()


def get_operation_log() -> OperationLog:
    global _instance
    if _instance is None:
        with _instance_lock:
            if _instance is None:
                _instance = OperationLog()
    return _instance
