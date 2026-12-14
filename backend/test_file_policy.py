import os
from pathlib import Path

import pytest

from backend.core import file_policy as fp


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    # pytest's tmp dir lives under AppData\Local\Temp, which is denied in real use;
    # the dedicated AppData test below re-enables the rule explicitly.
    monkeypatch.setattr(fp, "_DENY_PARTS", set())
    root = tmp_path / "home"
    root.mkdir()
    return {"allowed_roots": [str(root)], "deny_roots": [], "max_send_mb": 50,
            "zip_threshold_mb": 15, "confirm_ttl_s": 600, "bulk_threshold": 10,
            "use_recycle_bin": True}, root


def test_allows_read_and_create_inside_root(cfg):
    c, root = cfg
    assert fp.check(root / "a.txt", "read", c).ok
    assert fp.check(root / "new" / "b.txt", "create", c).ok


@pytest.mark.skipif(os.name != "nt", reason="Windows path aliasing")
@pytest.mark.parametrize("suffix", ["::$DATA", ":x", ".", " ", ". "])
def test_windows_aliases_of_protected_names(cfg, suffix):
    c, root = cfg
    assert fp.is_protected(str(root / "proj" / ".env") + suffix, c)


@pytest.mark.skipif(os.name != "nt", reason="Windows path aliasing")
def test_trailing_dot_folder_still_mayday_repo(cfg):
    c, _root = cfg
    repo = Path(fp.__file__).resolve().parent.parent.parent
    assert fp.is_protected(str(repo) + r".\backend\main.py", c)


def test_delete_always_needs_confirm(cfg):
    c, root = cfg
    assert fp.check(root / "a.txt", "delete", c).verdict == fp.CONFIRM


def test_outside_root_needs_confirm(cfg, tmp_path):
    c, _ = cfg
    other = tmp_path / "elsewhere" / "x.txt"
    assert fp.check(other, "create", c).verdict == fp.CONFIRM


def test_cannot_delete_or_move_allowed_root(cfg):
    c, root = cfg
    assert fp.check(root, "delete", c).verdict == fp.DENY
    assert fp.check(root, "move", c).verdict == fp.DENY


def test_secrets_denied(cfg):
    c, root = cfg
    assert fp.check(root / ".ssh" / "id_rsa", "read", c).verdict == fp.DENY
    assert fp.check(root / ".env", "read", c).verdict == fp.DENY
    monkeypatch_parts = {"appdata"}
    fp._DENY_PARTS, saved = monkeypatch_parts, fp._DENY_PARTS
    try:
        assert fp.check(root / "AppData" / "x", "read", c).verdict == fp.DENY
    finally:
        fp._DENY_PARTS = saved


def test_drive_root_denied(cfg):
    c, _ = cfg
    drive_root = os.path.splitdrive(str(Path.cwd()))[0] + os.sep
    assert fp.check(drive_root, "read", c).verdict == fp.DENY


def test_system_dir_denied(cfg):
    c, _ = cfg
    sysdir = os.environ.get("SystemRoot") or "/etc"
    assert fp.check(os.path.join(sysdir, "x.txt"), "read", c).verdict == fp.DENY


def test_repo_folder_denied_but_uploads_ok(cfg):
    c, _ = cfg
    repo = Path(fp.__file__).resolve().parent.parent.parent
    assert fp.check(repo / "config.yaml", "read", c).verdict == fp.DENY
    assert fp.check(repo / "backend" / "main.py", "create", c).verdict == fp.DENY
    assert fp.is_protected(repo / "uploads" / "x.zip", c) == ""


def test_traversal_resolved(cfg):
    c, root = cfg
    sneaky = root / ".." / ".." / "Windows" / "x" if os.name == "nt" else root / ".." / ".." / "etc" / "x"
    # whatever it resolves to must not be silently allowed inside the root
    assert fp.check(sneaky, "create", c).verdict != fp.ALLOW


@pytest.mark.skipif(os.name != "nt", reason="case-insensitivity is Windows-specific")
def test_case_insensitive_deny(cfg):
    c, root = cfg
    assert fp.check(str(root / ".SSH" / "k"), "read", c).verdict == fp.DENY
