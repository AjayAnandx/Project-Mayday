"""Audit fixes: atomic token write, transactional signal rollup, supervisor base branch + merge check."""
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from backend.core import secret_file


def test_token_round_trip_and_failed_write_keeps_old(tmp_path, monkeypatch):
    p = tmp_path / "tok.json"
    secret_file.write_json(p, {"a": 1}, encrypt=False)
    assert secret_file.read_json(p) == {"a": 1}

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(secret_file.os, "replace", boom)
    with pytest.raises(OSError):
        secret_file.write_json(p, {"a": 2}, encrypt=False)
    assert secret_file.read_json(p) == {"a": 1}
    assert not p.with_name("tok.json.tmp").exists()


from backend.test_brain_signals import _env  # noqa: E402,F401  (reuse the signals fixture)


def test_rollup_is_atomic(_env, monkeypatch):
    from backend.brain import signals as sg
    bus = sg.get_bus()
    store = bus._store()
    old = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    store._conn.execute("INSERT INTO signals(ts, kind, source, value) VALUES (?,?,?,?)",
                        (old, "ui.page", "test", '{"n": 1}'))
    stats = lambda: store._rows("SELECT * FROM signal_stats")
    before = stats()
    real = sg.json.dumps

    def fail(*a, **k):
        raise RuntimeError("crash mid-rollup")
    monkeypatch.setattr(sg.json, "dumps", fail)
    with pytest.raises(RuntimeError):
        bus.prune()
    monkeypatch.setattr(sg.json, "dumps", real)
    assert stats() == before
    assert store._rows("SELECT COUNT(*) AS c FROM signals WHERE ts=?", (old,))[0]["c"] == 1
    assert bus.prune()["rolled_up"] >= 1
    assert bus.prune()["rolled_up"] == 0  # second run adds nothing


def _g(d, *a):
    return subprocess.run(["git", *a], cwd=d, capture_output=True, text=True).stdout.strip()


def test_base_branch_fallback_and_restart(tmp_path):
    from backend.core import claude_supervisor as sup
    from backend.functions import claude_code_functions as ccf
    d = tmp_path / "p"
    d.mkdir()
    ccf._ensure_repo(d)
    ccf.commit(d, "init")
    main = _g(d, "rev-parse", "--abbrev-ref", "HEAD")
    assert sup._base_branch(d, {"base_branch": "dev"}) == "dev"
    _g(d, "checkout", "-q", "-B", "mayday/task-1")
    assert sup._base_branch(d, {}) == main
    assert not ccf._git_ok(d, "merge", "--ff-only", "no-such-branch")
    (d / "x.txt").write_text("wip")
    sup.save_state(d, {"state": "running", "tasks": [{"status": "in_progress"}], "base_branch": main})
    assert sup.reset_after_restart(tmp_path) == 1
    assert _g(d, "rev-parse", "--abbrev-ref", "HEAD") == main
    assert "x.txt" in _g(d, "ls-tree", "--name-only", "mayday/task-1")
