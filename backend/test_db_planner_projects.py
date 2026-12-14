import json
from backend.core.planner_store import PlannerStore


def test_planner_import_once_and_roundtrip(tmp_path):
    (tmp_path / "items.json").write_text(json.dumps({"version": 1, "items": [
        {"id": "i1", "kind": "task", "title": "Old task", "status": "open"}], "fired": {"k|a|1": "2999-01-01T00:00:00"}}))
    s = PlannerStore(base_dir=tmp_path, migrate=False)
    assert "i1" in s._items and "k|a|1" in s._fired
    s.mark_fired("x|alert|2")
    s2 = PlannerStore(base_dir=tmp_path, migrate=False)   # second start reads the DB, not items.json
    assert set(s2._fired) >= {"k|a|1", "x|alert|2"} and list(s2._items) == ["i1"]
    (tmp_path / "items.json").write_text("{ broken")      # JSON is only a backup now
    assert list(PlannerStore(base_dir=tmp_path, migrate=False)._items) == ["i1"]


def test_project_import_and_only_changed_row_written(tmp_path):
    from unittest import mock
    from backend.core import project_store as ps
    (tmp_path / "projects.json").write_text(json.dumps({"projects": [
        {"id": f"p{i}", "name": f"P{i}", "folder": f"p{i}", "tasks": []} for i in (1, 2)]}))
    cfg = {"data": {"projects_path": str(tmp_path / "projects.json"), "projects_dir": str(tmp_path / "pr")}}
    with mock.patch.object(ps, "load_config", return_value=cfg):
        s = ps.ProjectStore()
        assert [p["id"] for p in s._projects] == ["p1", "p2"]
        s._projects[0]["token_usage"] = 5
        before = dict(s._saved)
        s._save(force=True)
        assert [k for k in s._saved if s._saved[k] != before[k]] == ["p1"]
        assert [p["token_usage"] for p in ps.ProjectStore()._projects][0] == 5
