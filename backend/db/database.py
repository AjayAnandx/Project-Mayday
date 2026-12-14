"""mayday.db: one shared SQLite connection (WAL), modelled on BrainStore. brain.db stays separate."""
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent.parent
DB_DIR = ROOT / "database"


def db_home(path: Path | str) -> Path:
    """Project databases live in database/<name>/<file>.db; paths outside the project (tests, research folder) are kept."""
    p = Path(path).resolve()
    if DB_DIR in p.parents or ROOT not in p.parents:
        return p
    name = p.parent.name if p.stem == "index" else p.stem  # pdfs/index.db -> database/pdfs/index.db
    return DB_DIR / name / p.name


class Database:
    def __init__(self, path: Path | str):
        self.path = db_home(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        for p in ("journal_mode=WAL", "synchronous=NORMAL", "busy_timeout=5000", "foreign_keys=ON"):
            self.conn.execute(f"PRAGMA {p}")

    @contextmanager
    def transaction(self):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    def backup(self, dest: Path | str) -> None:
        with self.lock:
            self.conn.execute("VACUUM INTO ?", (str(dest),))
