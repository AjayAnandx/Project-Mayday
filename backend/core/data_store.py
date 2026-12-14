import json
import uuid
import threading
import calendar
from datetime import datetime, timezone, timedelta
from pathlib import Path

from backend.core.config import load_config
from backend.core.search_index import NgramIndex, SearchTrie


def _utcnow():
    return datetime.now(timezone.utc).isoformat()


def _today_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class DataStore:
    def __init__(self):
        cfg = load_config()
        path = Path(cfg.get("data", {}).get("storage_path", "data.json"))
        if not path.is_absolute():
            path = Path(__file__).resolve().parent.parent.parent / path
        self._path = path
        self._conv_dir = Path(__file__).resolve().parent.parent.parent / "conversations"
        self._lock = threading.RLock()
        self._todos: list[dict] = []
        self._events: list[dict] = []
        self._todo_idx = NgramIndex(3)
        self._event_idx = NgramIndex(3)
        self._trie = SearchTrie()
        self._load()
        self._init_conv_dir()
        self._rebuild_search_indexes()

    def _load(self):
        from backend.db.kv import kv_doc
        self._kv = kv_doc(self._path)  # data.db; old data.json imported once
        data = self._kv.read({}) or {}
        self._todos = data.get("todos", [])
        self._events = data.get("events", [])

    def _save(self):
        self._kv.write({"todos": self._todos, "events": self._events})

    # --- Search Indexes ---

    def _rebuild_search_indexes(self):
        self._todo_idx = NgramIndex(3)
        self._event_idx = NgramIndex(3)
        self._trie = SearchTrie()
        for t in self._todos:
            self._index_todo(t)
        for e in self._events:
            self._index_event(e)

    def _index_todo(self, todo: dict):
        text = f"{todo['title']} {todo.get('description', '')}"
        self._todo_idx.add(todo["id"], text)
        self._trie.insert(todo["title"], f"todo:{todo['id']}")
        for word in todo["title"].split():
            self._trie.insert(word, f"todo:{todo['id']}")

    def _unindex_todo(self, todo_id: str):
        self._todo_idx.remove(todo_id)

    def _index_event(self, event: dict):
        text = f"{event['title']} {event.get('description', '')}"
        self._event_idx.add(event["id"], text)
        self._trie.insert(event["title"], f"event:{event['id']}")
        for word in event["title"].split():
            self._trie.insert(word, f"event:{event['id']}")

    def _unindex_event(self, event_id: str):
        self._event_idx.remove(event_id)

    # --- Todos & Events ---------------------------------------------------
    # Thin adapters over the Planner store (backend/core/planner_store.py), which
    # is the single source of truth since Mayday V2. Shapes returned here are the
    # legacy todo/event dicts so existing callers keep working unchanged.

    @staticmethod
    def _planner():
        from backend.core.planner_store import get_planner
        return get_planner()

    _TODO_KINDS = ("task", "waiting")

    def create_todo(self, title: str, description: str = "", due_date: str = None,
                    priority: int = 2, tags: list[str] = None,
                    recurrence: dict = None) -> dict:
        p = self._planner()
        item = p.create_item(title, kind="task", notes=description or "", due_at=due_date,
                             priority=priority or 2, tags=tags or [], recurrence=recurrence)
        return p.to_legacy_todo(item)

    def update_todo(self, todo_id: str, **kwargs) -> dict | None:
        p = self._planner()
        fields = {}
        for k, v in kwargs.items():
            if k == "description":
                fields["notes"] = v or ""
            elif k == "due_date":
                fields["due_at"] = v
            elif k == "completed":
                item = p.complete_item(todo_id, done=bool(v))
                if item is None:
                    return None
            elif k in ("title", "priority", "tags", "recurrence"):
                fields[k] = v
        item = p.update_item(todo_id, **fields) if fields else p.get_item(todo_id)
        return p.to_legacy_todo(item) if item else None

    def delete_todo(self, todo_id: str) -> bool:
        return self._planner().delete_item(todo_id)

    def find_duplicate_todos(self, title: str, due_date: str = None, exclude_id: str = None) -> list[dict]:
        p = self._planner()
        hits = [i for i in p.find_duplicates(title, day=due_date, exclude_id=exclude_id)
                if i["kind"] in self._TODO_KINDS]
        return [p.to_legacy_todo(i) for i in hits]

    def list_todos(self, include_completed: bool = True, query: str = "") -> list[dict]:
        p = self._planner()
        items = p.list_items("all", query=query or None, kinds=self._TODO_KINDS,
                             include_done=include_completed)
        return [p.to_legacy_todo(i) for i in items]

    def get_todo(self, todo_id: str) -> dict | None:
        p = self._planner()
        item = p.get_item(todo_id)
        return p.to_legacy_todo(item) if item and item["kind"] in self._TODO_KINDS else None

    def create_event(self, title: str, start_time: str, end_time: str,
                     description: str = "", all_day: bool = False,
                     recurrence: dict = None) -> dict:
        p = self._planner()
        item = p.create_item(title, kind="event", start_at=start_time, end_at=end_time,
                             notes=description or "", all_day=all_day, recurrence=recurrence)
        return p.to_legacy_event(item)

    def update_event(self, event_id: str, **kwargs) -> dict | None:
        p = self._planner()
        mapping = {"description": "notes", "start_time": "start_at", "end_time": "end_at"}
        fields = {mapping.get(k, k): v for k, v in kwargs.items()
                  if k in ("title", "description", "start_time", "end_time", "all_day", "recurrence")}
        item = p.update_item(event_id, **fields)
        return p.to_legacy_event(item) if item else None

    def delete_event(self, event_id: str) -> bool:
        return self._planner().delete_item(event_id)

    def find_duplicate_events(self, title: str, start_time: str, exclude_id: str = None) -> list[dict]:
        p = self._planner()
        hits = p.find_duplicates(title, kind="event", day=(start_time or "")[:10] or None,
                                 exclude_id=exclude_id)
        return [p.to_legacy_event(i) for i in hits]

    def list_events(self, start_date: str = None, end_date: str = None, query: str = "") -> list[dict]:
        """Without a range: the raw event series. With a range: recurrence-expanded
        instances inside it (tagged `_expanded`, so expand_recurring passes them through)."""
        p = self._planner()
        if start_date or end_date:
            start = start_date or end_date
            end = end_date or start_date
            items = p.list_items("calendar", start=start, end=end, kinds=("event",), query=query or None)
            out = []
            for i in items:
                ev = p.to_legacy_event(i)
                ev["_expanded"] = True
                out.append(ev)
            return out
        items = p.list_items("all", kinds=("event",), query=query or None, include_done=True)
        return [p.to_legacy_event(i) for i in items]

    def get_event(self, event_id: str) -> dict | None:
        p = self._planner()
        item = p.get_item(event_id)
        return p.to_legacy_event(item) if item and item["kind"] == "event" else None

    # --- Recurrence Expansion ---

    @staticmethod
    def _add_months(dt: datetime, months: int) -> datetime:
        total = dt.month - 1 + months
        year = dt.year + total // 12
        month = total % 12 + 1
        day = min(dt.day, calendar.monthrange(year, month)[1])
        return dt.replace(year=year, month=month, day=day,
                          hour=dt.hour, minute=dt.minute, second=dt.second)

    def expand_recurring(self, entity: dict, start_date: str, end_date: str) -> list[dict]:
        if entity.get("_expanded"):
            return [entity]  # already expanded by the planner (ranged list_events)
        rec = entity.get("recurrence")
        if not rec:
            return [entity]
        pattern = rec["pattern"]
        interval = rec.get("interval", 1)
        max_end = rec.get("end_date") or end_date
        max_count = rec.get("count")
        if end_date < start_date:
            return [entity]
        if max_end and max_end < start_date:
            return [entity]
        if max_count is not None and max_count < 1:
            return [entity]

        if "start_time" in entity:
            dt_field = "start_time"
            end_dt_field = "end_time"
        else:
            dt_field = "due_date"
            end_dt_field = None

        try:
            current = datetime.fromisoformat(entity[dt_field]).replace(tzinfo=None)
            end_current = datetime.fromisoformat(entity[end_dt_field]).replace(tzinfo=None) if end_dt_field and entity.get(end_dt_field) else None
        except (ValueError, KeyError):
            return [entity]

        start_dt = datetime.fromisoformat(start_date).replace(tzinfo=None) if start_date else current
        end_dt = datetime.fromisoformat(end_date).replace(tzinfo=None) if end_date else current
        max_end_dt = datetime.fromisoformat(max_end).replace(tzinfo=None) if max_end else None

        instances = []
        count = 0
        max_recurrences = 500

        while count < max_recurrences:
            if dt_field == "due_date":
                date_str = current.strftime("%Y-%m-%d")
            else:
                date_str = current.isoformat()

            if current > end_dt:
                break
            if max_end_dt and current > max_end_dt:
                break
            if max_count is not None and count >= max_count:
                break

            if current >= start_dt:
                instance = dict(entity)
                instance[dt_field] = date_str
                instance["_recurring"] = True
                instance["_original_id"] = entity["id"]
                if end_current and end_dt_field:
                    delta = end_current - (datetime.fromisoformat(entity[dt_field]).replace(tzinfo=None) if dt_field != "due_date" else current)
                    instance[end_dt_field] = (current + delta).isoformat()
                instances.append(instance)
                count += 1

            if pattern == "daily":
                current += timedelta(days=interval)
            elif pattern == "weekly":
                current += timedelta(weeks=interval)
            elif pattern == "biweekly":
                current += timedelta(weeks=2 * interval)
            elif pattern == "monthly":
                current = self._add_months(current, interval)
            elif pattern == "yearly":
                current = self._add_months(current, 12 * interval)
            else:
                break

        if not instances:
            instances.append(entity)
        return instances

    # --- Conversations (SQLite: mayday.db) ---

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS conversations(
        id TEXT PRIMARY KEY, day TEXT NOT NULL, title TEXT, created_at TEXT, updated_at TEXT,
        important INTEGER DEFAULT 0, extra TEXT);
    CREATE INDEX IF NOT EXISTS ix_conv_day ON conversations(day);
    CREATE TABLE IF NOT EXISTS messages(
        id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL, content TEXT, doc TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS ix_msg_conv ON messages(conversation_id, seq);
    CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
        content, content='messages', content_rowid='id', tokenize='porter unicode61');
    CREATE TRIGGER IF NOT EXISTS msg_ai AFTER INSERT ON messages BEGIN
        INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content); END;
    CREATE TRIGGER IF NOT EXISTS msg_ad AFTER DELETE ON messages BEGIN
        INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.id, old.content); END;
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    """
    _CONV_COLS = ("id", "title", "created_at", "updated_at", "important", "messages")

    def _init_conv_dir(self):
        from backend.db.database import Database
        self._db = Database(self._path.parent / "mayday.db")
        self._db.conn.executescript(self._SCHEMA)
        self._import_conversation_files(self._path.parent / "conversations")

    def _insert_conv(self, c, day: str, conv: dict) -> None:
        extra = {k: v for k, v in conv.items() if k not in self._CONV_COLS}
        c.execute("INSERT INTO conversations VALUES (?,?,?,?,?,?,?)",
                  (conv["id"], day, conv.get("title", ""), conv.get("created_at", ""), conv.get("updated_at", ""),
                   int(bool(conv.get("important"))), json.dumps(extra, ensure_ascii=False) if extra else None))
        for i, m in enumerate(conv.get("messages", [])):
            self._insert_msg(c, conv["id"], i, m)

    @staticmethod
    def _insert_msg(c, conv_id: str, seq: int, msg: dict) -> None:
        text = msg.get("content")
        c.execute("INSERT INTO messages(conversation_id, seq, content, doc) VALUES (?,?,?,?)",
                  (conv_id, seq, text if isinstance(text, str) else "", json.dumps(msg, ensure_ascii=False)))

    def _import_conversation_files(self, conv_dir: Path) -> None:
        """One-time import of the per-day JSON files (left untouched as a backup)."""
        db = self._db
        if db.conn.execute("SELECT 1 FROM meta WHERE key='conversations_imported'").fetchone() or not conv_dir.is_dir():
            return
        with db.transaction() as c:
            for p in sorted(conv_dir.glob("????-??-??.json")):
                try:
                    convs = json.loads(p.read_text(encoding="utf-8")).get("conversations", [])
                except (json.JSONDecodeError, OSError):
                    import logging
                    logging.getLogger(__name__).warning("conversations import: cannot read %s, skipped (file left on disk)", p)
                    continue
                for conv in convs:
                    if not c.execute("SELECT 1 FROM conversations WHERE id=?", (conv["id"],)).fetchone():
                        self._insert_conv(c, p.stem, conv)
            c.execute("INSERT INTO meta VALUES ('conversations_imported', ?)", (_utcnow(),))

    def _row_conv(self, r) -> dict:
        conv = {"id": r["id"], "title": r["title"], "created_at": r["created_at"],
                "updated_at": r["updated_at"], "important": bool(r["important"])}
        if r["extra"]:
            conv.update(json.loads(r["extra"]))
        conv["messages"] = [json.loads(m["doc"]) for m in self._db.conn.execute(
            "SELECT doc FROM messages WHERE conversation_id=? ORDER BY seq", (r["id"],))]
        return conv

    def create_conversation(self, title: str = "New conversation", important: bool = False) -> dict:
        conv = {"id": uuid.uuid4().hex[:12], "title": title, "created_at": _utcnow(),
                "updated_at": _utcnow(), "messages": [], "important": bool(important)}
        with self._db.transaction() as c:
            self._insert_conv(c, _today_str(), conv)
        try:
            from backend.core.awareness_observer import hook_conversation_saved
            hook_conversation_saved(conv)
        except Exception:
            # Observer is additive — never let it break persistence.
            pass
        return conv

    def set_conversation_important(self, conversation_id: str, important: bool = True) -> bool:
        with self._db.lock:
            n = self._db.conn.execute("UPDATE conversations SET important=? WHERE id=?",
                                      (int(bool(important)), conversation_id)).rowcount
        if not n:
            return False
        from backend.memory.knowledge_graph import get_graph
        try:
            get_graph().set_conversation_important_flag(conversation_id, bool(important))
        except Exception:
            pass
        return True

    def add_message(self, conversation_id: str, role: str, content: str, tool_call_id: str | None = None, tool_calls: list | None = None) -> dict | None:
        # content may be None for tool-call-only assistant turns; coerce so title slicing below is safe.
        content = content if isinstance(content, str) else ""
        msg = {"role": role, "content": content, "timestamp": _utcnow()}
        if tool_call_id:
            msg["tool_call_id"] = tool_call_id
        if tool_calls is not None:
            msg["tool_calls"] = tool_calls
        with self._db.transaction() as c:
            if not c.execute("SELECT 1 FROM conversations WHERE id=?", (conversation_id,)).fetchone():
                return None
            seq = c.execute("SELECT COALESCE(MAX(seq)+1, 0) FROM messages WHERE conversation_id=?",
                            (conversation_id,)).fetchone()[0]
            self._insert_msg(c, conversation_id, seq, msg)
            c.execute("UPDATE conversations SET updated_at=? WHERE id=?", (_utcnow(), conversation_id))
            if seq == 0 and role == "user":
                c.execute("UPDATE conversations SET title=? WHERE id=?", (content[:60], conversation_id))
        if role == "user":
            try:
                from backend.core.awareness_observer import hook_conversation_saved
                hook_conversation_saved(self.get_conversation(conversation_id))
            except Exception:
                # Observer is additive — never let it break persistence.
                pass
        return msg

    def get_conversation(self, conversation_id: str) -> dict | None:
        r = self._db.conn.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        return self._row_conv(r) if r else None

    def search_conversations(self, query: str, limit: int = 20) -> list[dict]:
        """Ranked (bm25) conversations whose title or messages match; each has a text snippet."""
        words = [w.replace('"', '""') for w in query.split()]
        if not words:
            return []
        match = " ".join(f'"{w}"*' for w in words)
        like = "%" + query.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        c = self._db.conn
        hits = c.execute(
            """SELECT cv.id, cv.title, cv.day, h.snip FROM (
                   SELECT rowid, rank, snippet(messages_fts, 0, '', '', '...', 12) AS snip
                   FROM messages_fts WHERE messages_fts MATCH ? ORDER BY rank LIMIT ?) h
               JOIN messages m ON m.id=h.rowid JOIN conversations cv ON cv.id=m.conversation_id
               ORDER BY h.rank""", (match, limit * 5)).fetchall()
        out: dict[str, dict] = {}
        for r in hits:
            out.setdefault(r["id"], {"id": r["id"], "title": r["title"], "date": r["day"], "snippet": r["snip"]})
        for r in c.execute("SELECT id, title, day FROM conversations WHERE title LIKE ? ESCAPE '!'", (like,)):
            out.setdefault(r["id"], {"id": r["id"], "title": r["title"], "date": r["day"], "snippet": r["title"]})
        return list(out.values())[:limit]

    def list_conversations(self, date: str | None = None, query: str = "") -> list[dict]:
        sql = "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS n FROM conversations c"
        where, args = [], []
        if date:
            where.append("c.day=?")
            args.append(date)
        if query:
            ids = [r["id"] for r in self.search_conversations(query, 100_000)]
            where.append(f"c.id IN ({','.join('?' * len(ids))})")
            args += ids
        rows = self._db.conn.execute(
            sql + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY c.day DESC, c.rowid", args)
        return [{"id": r["id"], "title": r["title"], "created_at": r["created_at"], "updated_at": r["updated_at"],
                 "message_count": r["n"], "important": bool(r["important"])} for r in rows]

    def delete_conversation(self, conversation_id: str) -> bool:
        with self._db.lock:
            return self._db.conn.execute("DELETE FROM conversations WHERE id=?", (conversation_id,)).rowcount > 0

    def get_recent_messages(self, conversation_id: str, limit: int = 20) -> list[dict]:
        """Model context. Inline OpenUI specs (``ui``) stay in storage for the UI but are
        replaced by a short note here, so they don't cost tokens on every later turn.

        The window never starts mid tool block: a ``role: tool`` first entry would
        leave its parent assistant ``tool_calls`` turn outside the window, which
        OpenAI-compatible providers reject with HTTP 400."""
        # +64 rows so _include_tool_parent (bounded to 64) can look back past the window.
        rows = self._db.conn.execute("SELECT doc FROM messages WHERE conversation_id=? ORDER BY seq DESC LIMIT ?",
                                     (conversation_id, limit + 64)).fetchall()
        messages = [json.loads(r["doc"]) for r in reversed(rows)]
        start = _include_tool_parent(messages, max(0, len(messages) - limit))
        return [_without_ui(m) for m in messages[start:]]


def _include_tool_parent(messages: list[dict], start: int) -> int:
    """Move ``start`` back so the window never begins on an orphan ``tool`` reply.

    Bounded scan (64 messages) so corrupt history can't walk the whole file.
    """
    if start <= 0 or messages[start].get("role") != "tool":
        return start
    wanted = messages[start].get("tool_call_id")
    if not wanted:
        return start
    for i in range(start - 1, max(0, start - 64) - 1, -1):
        msg = messages[i]
        if msg.get("role") != "assistant":
            continue
        for tc in msg.get("tool_calls") or []:
            if isinstance(tc, dict) and tc.get("id") == wanted:
                return i
    return start


def _without_ui(msg: dict) -> dict:
    content = msg.get("content")
    if msg.get("role") != "tool" or not isinstance(content, str) or '"ui"' not in content:
        return msg
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return msg
    if not isinstance(data, dict) or not isinstance(data.get("ui"), dict):
        return msg
    title = data["ui"].get("title") or "result"
    # The card replaces the page artifact in chat; without its URL the model stops
    # answering "view it here" with a link to the old page.
    data = {k: v for k, v in data.items() if k not in ("ui", "artifact")}
    data["shown_to_user"] = (f"inline card: {title}. The user already sees this card; do not repeat its "
                             "contents. Reply with at most one or two sentences of takeaway or next step.")
    return {**msg, "content": json.dumps(data, ensure_ascii=False)}


_store: DataStore | None = None


def get_store() -> DataStore:
    global _store
    if _store is None:
        _store = DataStore()
    return _store
