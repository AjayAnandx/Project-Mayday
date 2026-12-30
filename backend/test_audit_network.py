"""Audit fixes: origin/host guards, static-file sandbox CSP, single-instance lock, research path checks."""
import re
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from backend.test_research_store import make_fresh, cleanup  # noqa: F401  (autouse fixture)


def test_origin_regex_only_tailscale_cgnat():
    from backend.main import origin_allowed
    assert not origin_allowed("http://100.21.5.5:8080")
    assert not origin_allowed("http://100.128.0.1:80")
    assert origin_allowed("http://100.100.1.2:5173")
    assert origin_allowed("http://100.64.0.1:1")


def test_host_header_allowlist():
    from backend.main import app, host_allowed
    for ok in ("localhost:8771", "127.0.0.1", "[::1]:8771", "testserver", "100.100.1.2:8771", "mypc"):
        assert host_allowed(ok), ok
    for bad in ("evil.example", "evil.example:8771", "100.21.5.5", "192.168.1.5:8771"):
        assert not host_allowed(bad), bad
    client = TestClient(app)
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 403
    assert client.get("/api/health", headers={"host": "localhost:8771"}).status_code == 200


def test_static_mounts_get_sandbox_csp(tmp_path):
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    from backend.main import OriginGuard
    (tmp_path / "x.html").write_text("<script>1</script>")
    inner = FastAPI()
    inner.mount("/projects", StaticFiles(directory=tmp_path))
    inner.mount("/other", StaticFiles(directory=tmp_path))
    client = TestClient(OriginGuard(inner))
    assert client.get("/projects/x.html").headers["content-security-policy"] == "sandbox allow-scripts"
    assert "content-security-policy" not in client.get("/other/x.html").headers


def test_instance_lock_second_acquire_fails(tmp_path):
    import subprocess, sys
    from backend.main import acquire_instance_lock
    lock = tmp_path / "sub" / "x.lock"
    assert acquire_instance_lock(lock) is not None
    # a second process must be refused (msvcrt locks are per-process-range, so test cross-process)
    code = ("import sys; from backend.main import acquire_instance_lock as a; "
            "sys.exit(0 if a(sys.argv[1]) is None else 1)")
    assert subprocess.run([sys.executable, "-c", code, str(lock)], timeout=60).returncode == 0


def test_run_report_rejects_unknown_run_id():
    from fastapi import HTTPException
    import backend.api.research as r
    with mock.patch.object(r, "_record_or_404", return_value={"slug": "s", "runs": [{"id": "abc"}]}):
        with pytest.raises(HTTPException) as e:
            r.get_run_report("t", "..\\..\\secret")
        assert e.value.status_code == 404 and "not found" in e.value.detail


def test_note_filename_traversal_rejected():
    store, _ = make_fresh()
    store.create_research("Topic", "academic")
    for bad in ("../evil", "..\\evil", "sub/evil", "a..b"):
        assert "error" in store.add_research_note("Topic", bad, "x"), bad
    assert "error" not in store.add_research_note("Topic", "fine", "x")


def test_backup_replaces_atomically():
    store, _ = make_fresh()
    store._last_backup = 0.0
    store._maybe_backup()
    bak = store._db.path.with_name(store._db.path.name + ".bak")
    assert bak.exists() and not bak.with_name(bak.name + ".tmp").exists()
    store._last_backup = 0.0
    store._maybe_backup()  # second run over an existing .bak
    assert bak.exists() and store._last_backup > 0
