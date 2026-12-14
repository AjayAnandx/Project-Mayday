import json
import threading
import backend.core.data_store as dsmod


def _store(monkeypatch, tmp_path, with_files=False):
    if with_files:
        d = tmp_path / "conversations"; d.mkdir()
        (d / "2026-01-02.json").write_text(json.dumps({"date": "2026-01-02", "conversations": [{
            "id": "old1", "title": "Trip", "created_at": "2026-01-02T00:00:00", "updated_at": "x", "custom": 7,
            "messages": [{"role": "user", "content": "planning a Lisbon holiday", "timestamp": "t", "ui": {"a": 1}}]}]}))
    monkeypatch.setattr(dsmod, "load_config", lambda: {"data": {"storage_path": str(tmp_path / "data.json")}})
    dsmod._store = None
    return dsmod.get_store()


def test_import_once_search_and_roundtrip(monkeypatch, tmp_path):
    s = _store(monkeypatch, tmp_path, with_files=True)
    c = s.get_conversation("old1")
    assert c["custom"] == 7 and c["messages"][0]["ui"] == {"a": 1}
    assert [r["id"] for r in s.search_conversations("holidays")] == ["old1"]  # porter stemming
    assert s.list_conversations(date="2026-01-02")[0]["message_count"] == 1
    s2 = _store(monkeypatch, tmp_path)  # reopen: no duplicate import
    assert len(s2.list_conversations()) == 1


def test_add_delete_and_threads(monkeypatch, tmp_path):
    s = _store(monkeypatch, tmp_path)
    cid = s.create_conversation("t")["id"]
    ts = [threading.Thread(target=lambda: [s.add_message(cid, "assistant", f"alpha {i}") for i in range(20)]) for _ in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(s.get_conversation(cid)["messages"]) == 80
    assert len(s.get_recent_messages(cid, 5)) == 5
    assert s.search_conversations("alpha")[0]["id"] == cid
    assert s.add_message("nope", "user", "x") is None
    assert s.delete_conversation(cid) and not s.search_conversations("alpha")
