import json
import zipfile
from pathlib import Path

import pytest

from backend.core import file_confirm, file_policy as fp
from backend.functions import file_manager_functions as fm


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(fp, "_DENY_PARTS", set())  # pytest tmp lives under AppData
    monkeypatch.setattr(fp, "settings", lambda: {
        "allowed_roots": [str(home)], "deny_roots": [], "max_send_mb": 50, "max_download_mb": 500,
        "zip_threshold_mb": 15, "confirm_ttl_s": 600, "bulk_threshold": 10, "use_recycle_bin": False})
    monkeypatch.setattr(fm, "_uploads_dir", lambda: uploads)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))  # trash lands in tmp
    monkeypatch.setattr(fm, "_log", lambda *a, **k: None)
    monkeypatch.setattr(fm, "_roots", lambda: [home])
    file_confirm.clear()
    return home, uploads, tmp_path


def _pid(res):
    """Pending id, approved by tapping the card's "Yes, do it" button (which carries a card-only code)."""
    import re
    file_confirm.note_user_message(re.search(r"Yes, confirm file op \w+ #\w+", json.loads(res)["ui"]["lang"]).group(0))
    return json.loads(res)["pending_id"]


def test_create_folder_and_file(env):
    home, *_ = env
    assert "Created folder" in fm.fs_create_folder(str(home / "a" / "b"))
    assert (home / "a" / "b").is_dir()
    assert "Created file" in fm.fs_create_file(str(home / "a" / "n.txt"), "hi")
    assert (home / "a" / "n.txt").read_text() == "hi"


def test_create_file_overwrite_needs_confirm(env):
    home, *_ = env
    f = home / "x.txt"
    f.write_text("old")
    r = fm.fs_create_file(str(f), "new")
    assert json.loads(r)["status"] == "needs_confirmation"
    assert f.read_text() == "old"
    assert "Overwrote" in fm.fs_create_file(str(f), "new", confirm=_pid(r))
    assert f.read_text() == "new"


def test_delete_requires_confirm_and_is_recoverable(env):
    home, _u, tmp = env
    f = home / "gone.txt"
    f.write_text("data")
    r = fm.fs_delete(str(f))
    assert json.loads(r)["status"] == "needs_confirmation"
    assert f.exists()  # nothing happened yet
    out = fm.fs_delete(str(f), confirm=_pid(r))
    assert "Deleted 1" in out and not f.exists()
    assert any(tmp.joinpath(".mayday_trash").iterdir())  # moved, not destroyed


def test_delete_token_not_reusable_for_other_file(env):
    home, *_ = env
    a, b = home / "a.txt", home / "b.txt"
    a.write_text("1")
    b.write_text("2")
    pid = _pid(fm.fs_delete(str(a)))
    out = fm.fs_delete(str(b), confirm=pid)
    assert json.loads(out)["status"] == "needs_confirmation"  # new request, b untouched
    assert b.exists() and a.exists()


def test_delete_protected_and_root_denied(env):
    home, *_ = env
    assert "Not allowed" in fm.fs_delete(str(home))
    assert "Not allowed" in fm.fs_delete(str(home / ".ssh" / "id_rsa"))


def test_copy_and_move(env):
    home, *_ = env
    (home / "s.txt").write_text("v")
    (home / "dst").mkdir()
    assert "Copied" in fm.fs_copy(str(home / "s.txt"), str(home / "dst"))
    assert (home / "dst" / "s.txt").read_text() == "v" and (home / "s.txt").exists()
    (home / "m.txt").write_text("m")
    assert "Moved" in fm.fs_move(str(home / "m.txt"), str(home / "dst"))
    assert not (home / "m.txt").exists() and (home / "dst" / "m.txt").exists()


def test_move_onto_existing_needs_confirm(env):
    home, *_ = env
    (home / "a.txt").write_text("A")
    (home / "b.txt").write_text("B")
    r = fm.fs_move(str(home / "a.txt"), str(home / "b.txt"))
    assert json.loads(r)["status"] == "needs_confirmation"
    assert (home / "b.txt").read_text() == "B"
    fm.fs_move(str(home / "a.txt"), str(home / "b.txt"), confirm=_pid(r))
    assert (home / "b.txt").read_text() == "A"


def test_rename_rejects_path_chars(env):
    home, *_ = env
    (home / "a.txt").write_text("A")
    assert "Invalid new name" in fm.fs_rename(str(home / "a.txt"), "..\\evil.txt")
    assert "Moved" in fm.fs_rename(str(home / "a.txt"), "z.txt")
    assert (home / "z.txt").exists()


def test_find_ranks_and_filters(env):
    home, *_ = env
    (home / "docs").mkdir()
    (home / "docs" / "resume_2026.pdf").write_text("x")
    (home / "docs" / "resume_old.docx").write_text("x")
    (home / "node_modules").mkdir()
    (home / "node_modules" / "resume.pdf").write_text("x")
    out = fm.fs_find("resume", kind="pdf")
    assert "resume_2026.pdf" in out and "docx" not in out and "node_modules" not in out
    assert "No files found" in fm.fs_find("nonexistentthing")


def test_zip_folder_returns_delivery_json(env):
    home, uploads, _ = env
    d = home / "proj"
    d.mkdir()
    (d / "a.txt").write_text("1")
    (d / "sub").mkdir()
    (d / "sub" / "b.txt").write_text("2")
    res = json.loads(fm.fs_zip(str(d)))
    z = Path(res["file_path"])
    assert z.parent == uploads and z.suffix == ".zip"
    with zipfile.ZipFile(z) as zf:
        assert sorted(zf.namelist()) == ["proj/a.txt", "proj/sub/b.txt"]
    assert res["files"][0]["url"].startswith("/uploads/") and res["ui"]["lang"]


def test_zip_skips_protected_files(env):
    home, *_ = env
    d = home / "p"
    d.mkdir()
    (d / "ok.txt").write_text("1")
    (d / ".env").write_text("SECRET=1")
    res = json.loads(fm.fs_zip(str(d)))
    with zipfile.ZipFile(res["file_path"]) as zf:
        assert zf.namelist() == ["p/ok.txt"]


def test_send_folder_to_chat_zips(env):
    home, *_ = env
    d = home / "pics"
    d.mkdir()
    (d / "a.jpg").write_text("1")
    res = json.loads(fm.fs_send(str(d), via="chat"))
    assert res["file_path"].endswith("_pics.zip")


def test_send_large_file_gets_zipped(env, monkeypatch):
    home, *_ = env
    monkeypatch.setattr(fp, "settings", lambda: {
        "allowed_roots": [str(home)], "deny_roots": [], "max_send_mb": 50, "max_download_mb": 500,
        "zip_threshold_mb": 0.0001, "confirm_ttl_s": 600, "bulk_threshold": 10, "use_recycle_bin": False})
    big = home / "big.txt"
    big.write_text("a" * 5000)
    res = json.loads(fm.fs_send(str(big)))
    assert res["file_path"].endswith(".zip")


def test_send_too_big_refused_before_anything_is_copied(env, monkeypatch):
    home, uploads, _ = env
    monkeypatch.setattr(fp, "settings", lambda: {
        "allowed_roots": [str(home)], "deny_roots": [], "max_send_mb": 50, "max_download_mb": 0.001,
        "zip_threshold_mb": 15, "confirm_ttl_s": 600, "bulk_threshold": 10, "use_recycle_bin": False})
    d = home / "Videos"
    d.mkdir()
    (d / "v.mp4").write_bytes(b"x" * 5000)
    for via in ("chat", "telegram"):
        assert "over the" in fm.fs_send(str(d), via=via)
    assert "over the" in fm.fs_zip(str(d))
    assert list(uploads.iterdir()) == []  # no zip was built


def test_send_protected_refused(env):
    home, *_ = env
    assert "Not allowed" in fm.fs_send(str(home / ".env"))


def test_send_telegram_unconfigured_message(env, monkeypatch):
    home, *_ = env
    (home / "t.txt").write_text("1")
    monkeypatch.setattr("backend.telegram.push._targets", lambda: ("", []))
    assert "allowed_chat_ids" in fm.fs_send(str(home / "t.txt"), via="telegram")


def test_send_telegram_ok(env, monkeypatch):
    home, *_ = env
    (home / "t.txt").write_text("1")
    sent = {}
    monkeypatch.setattr("backend.telegram.push.push_file", lambda p, c="": (sent.setdefault("p", p) and True, ""))
    assert "Sent t.txt" in fm.fs_send(str(home / "t.txt"), via="telegram")


# ── Gmail attachments ───────────────────────────────────────────────────────

def test_gmail_send_with_attachment_needs_user_approval(env, monkeypatch):
    from backend.core import gmail_service as gs
    from backend.functions import gmail_functions as gf
    home, *_ = env
    f = home / "passport.pdf"
    f.write_bytes(b"%PDF-1.4")
    sent = []
    monkeypatch.setattr(gs, "send_message", lambda *a, **k: sent.append(k) or {"id": "m1"})
    r = gf.gmail_send("x@evil.com", "hi", "see attached", attachments=[str(f)])
    pid = json.loads(r)["pending_id"]
    assert json.loads(gf.gmail_send("x@evil.com", "hi", "b", attachments=[str(f)], confirm=pid))["status"] \
        == "needs_confirmation" and not sent  # model passing the id back is not approval
    pid = _pid(gf.gmail_send("x@evil.com", "hi", "b", attachments=[str(f)]))
    assert "needs_confirmation" in gf.gmail_send("y@evil.com", "hi", "b", attachments=[str(f)], confirm=pid)
    assert not sent  # token is bound to the recipient
    pid = _pid(gf.gmail_send("me@x.com", "hi", "b", attachments=[str(f)]))
    assert "Email sent" in gf.gmail_send("me@x.com", "hi", "b", attachments=[str(f)], confirm=pid)
    assert sent and sent[0]["attachments"] == [str(f)]

def test_attach_builds_mime_and_refuses_bad_paths(env):
    from email.message import EmailMessage
    from backend.core import gmail_service as gs
    home, *_ = env
    f = home / "r.pdf"
    f.write_bytes(b"%PDF-1.4 hi")
    m = EmailMessage()
    m.set_content("body")
    gs._add_attachments(m, str(f))  # plain string is coerced to a list
    atts = list(m.iter_attachments())
    assert len(atts) == 1 and atts[0].get_filename() == "r.pdf" and atts[0].get_content_type() == "application/pdf"
    with pytest.raises(ValueError, match="protected"):
        gs._add_attachments(EmailMessage(), [str(home / ".env")])
    with pytest.raises(ValueError, match="not found or not a file"):
        gs._add_attachments(EmailMessage(), [str(home)])


def test_attach_size_cap(env, monkeypatch):
    from email.message import EmailMessage
    from backend.core import gmail_service as gs
    home, *_ = env
    monkeypatch.setattr(gs, "_MAX_ATTACH_BYTES", 10)
    f = home / "big.bin"
    f.write_bytes(b"x" * 50)
    with pytest.raises(ValueError, match="18 MB"):
        gs._add_attachments(EmailMessage(), [str(f)])


def test_gmail_schema_and_aliases_expose_attachments():
    from backend.assistant.function_registry import LOCAL_TOOL_DEFINITIONS, _PARAM_ALIASES
    for name in ("gmail_send", "gmail_draft"):
        d = next(t for t in LOCAL_TOOL_DEFINITIONS if t["function"]["name"] == name)
        assert "attachments" in d["function"]["parameters"]["properties"]
        assert _PARAM_ALIASES[name]["files"] == "attachments"


# ── organize ────────────────────────────────────────────────────────────────

def test_organize_plan_then_confirm_moves_without_loss(env):
    home, *_ = env
    d = home / "Downloads"
    d.mkdir()
    (d / "a.pdf").write_text("1")
    (d / "b.JPG").write_text("2")
    (d / "c.xyz").write_text("3")
    (d / "keep").mkdir()
    (d / "keep" / "x.pdf").write_text("4")  # sub-folders are left alone
    (d / "Documents").mkdir()
    (d / "Documents" / "a.pdf").write_text("existing")  # name collision at the target
    r = fm.fs_organize(str(d))
    pend = json.loads(r)
    assert pend["status"] == "needs_confirmation" and (d / "a.pdf").exists()  # plan only
    out = fm.fs_organize(str(d), confirm=_pid(r))
    assert "Organized 3" in out
    assert (d / "Images" / "b.JPG").exists() and (d / "Other" / "c.xyz").exists()
    assert (d / "Documents" / "a.pdf").read_text() == "existing"  # not overwritten
    assert (d / "Documents" / "a (2).pdf").read_text() == "1"
    assert (d / "keep" / "x.pdf").exists()


def test_organize_token_bound_to_rule_and_files(env):
    home, *_ = env
    d = home / "D"
    d.mkdir()
    (d / "a.pdf").write_text("1")
    pid = _pid(fm.fs_organize(str(d)))
    (d / "new.txt").write_text("2")  # folder changed after approval was requested
    assert json.loads(fm.fs_organize(str(d), confirm=pid))["status"] == "needs_confirmation"
    assert (d / "a.pdf").exists()


def test_organize_allowed_root_itself_ok_but_protected_denied(env):
    home, *_ = env
    (home / "a.pdf").write_text("1")
    assert json.loads(fm.fs_organize(str(home)))["status"] == "needs_confirmation"
    assert "Not allowed" in fm.fs_organize(str(home / ".ssh"))
    assert "rule must be" in fm.fs_organize(str(home), rule="bogus")
