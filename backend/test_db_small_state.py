import json
from backend.core import approval_gate as ag, gmail_store as gs
from backend.core.music_history import MusicHistory


def test_kv_import_cache_and_gate(tmp_path, monkeypatch):
    (tmp_path / "approval_gates.json").write_text(json.dumps({"c1": {"phase": "build", "gated": True}}))
    monkeypatch.setattr(ag, "_gate_path", tmp_path / "approval_gates.json")
    assert ag.is_gated("c1") == (True, "build")
    ag.clear_gate("c1")
    assert ag.is_gated("c1") == (False, "")
    (tmp_path / "approval_gates.json").write_text("{ broken")  # JSON is only a backup now
    assert ag.is_gated("c1") == (False, "")


def test_gmail_state_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(gs, "STATE_PATH", tmp_path / "g.json")
    gs.set_history_id("agent", 42); gs.set_agent_email(" a@b.c ")
    assert gs.get_history_id("agent") == "42" and gs.get_agent_email() == "a@b.c"


def test_music_import_and_persist(tmp_path):
    (tmp_path / "m.json").write_text(json.dumps([{"id": "x", "video_id": "v1", "title": "T", "artist": "A",
                                                  "language": "en", "played_at": "2026-01-01T00:00:00+00:00"}]))
    m = MusicHistory(tmp_path / "m.json")
    m.record_play({"video_id": "v2", "title": "U", "artist": "B"})
    m2 = MusicHistory(tmp_path / "m.json")
    assert m2.total_plays() == 2 and m2.recent(1)[0]["video_id"] == "v2"
    m2.clear()
    assert MusicHistory(tmp_path / "m.json").total_plays() == 0
