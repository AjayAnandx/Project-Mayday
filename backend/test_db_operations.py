import json
from backend.core.operation_log import OperationLog
from backend.db.database import Database


def test_import_once_query_and_filters(tmp_path):
    d = tmp_path / "operations"; d.mkdir()
    ops = [{"id": "a", "timestamp": "2026-01-05T10:00:00+00:00", "action": "create", "entity_type": "todo",
            "entity_name": "Buy milk", "user_message": "", "details": {}},
           {"id": "b", "timestamp": "2026-01-06T10:00:00+00:00", "action": "delete", "entity_type": "event",
            "entity_name": "Dentist visit", "user_message": "", "details": {}}]
    (d / "2026-01.json").write_text("\n".join(json.dumps(o) for o in ops))
    db = Database(tmp_path / "m.db")
    log = OperationLog(db, d)
    assert [o["id"] for o in log.query()] == ["b", "a"]
    assert [o["id"] for o in log.query(query="milk")] == ["a"]
    assert [o["id"] for o in log.query(action="delete", entity_type="event")] == ["b"]
    assert [o["id"] for o in log.query(date_from="2026-01-05", date_to="2026-01-05")] == ["a"]
    assert log.query(query="!!") == []
    new = log.record("create", "todo", "t1", "Call mum", user_message="call mum")
    assert log.query(query="mum")[0]["id"] == new["id"]
    assert len(OperationLog(db, d).query(limit=10)) == 3  # reopen: no duplicate import
