"""A small JSON document kept in SQLite (<name>.db beside the old <name>.json), cached in-process.

The old JSON file is imported once and left untouched as a backup.
"""
import json
import threading
from pathlib import Path

from backend.db.database import Database

_SCHEMA = "CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
_dbs: dict[Path, "KVDoc"] = {}
_dbs_lock = threading.Lock()


class KVDoc:
    def __init__(self, json_path: Path | str):
        self._json = Path(json_path)
        self._db = Database(self._json.with_suffix(".db"))
        self._db.conn.executescript(_SCHEMA)
        self._cache = self._load()

    def _load(self):
        row = self._db.conn.execute("SELECT value FROM kv WHERE key='doc'").fetchone()
        if row:
            return json.loads(row["value"])
        data = None
        if self._json.exists():
            try:
                data = json.loads(self._json.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                return None  # unreadable: nothing stored, so the next start retries the import
        if data is not None:
            self.write(data)
        return data

    def read(self, default=None):
        return json.loads(json.dumps(self._cache)) if self._cache is not None else default  # copy: callers mutate

    def write(self, data) -> None:
        with self._db.transaction() as c:
            c.execute("INSERT OR REPLACE INTO kv VALUES ('doc', ?)", (json.dumps(data, ensure_ascii=False),))
        self._cache = data

    # Extra keyed documents in the same table (uncached), e.g. one per PDF.
    def get(self, key: str, default=None):
        row = self._db.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key: str, data) -> None:
        with self._db.transaction() as c:
            c.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (key, json.dumps(data, ensure_ascii=False)))

    def delete(self, key: str) -> None:
        with self._db.transaction() as c:
            c.execute("DELETE FROM kv WHERE key=?", (key,))


def kv_doc(json_path: Path | str) -> KVDoc:
    p = Path(json_path)
    with _dbs_lock:
        if p not in _dbs:
            _dbs[p] = KVDoc(p)
        return _dbs[p]
