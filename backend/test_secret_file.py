"""DPAPI token encryption (FRD 13.2): encrypted at rest, old plain files still read, opt-in by config."""
import json
import sys

import pytest

from backend.core import secret_file

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows-only")


def test_round_trip_and_nothing_readable_on_disk(tmp_path):
    p = tmp_path / "t.json"
    secret_file.write_json(p, {"refresh_token": "rt-secret"}, encrypt=True)
    assert p.read_text().startswith("DPAPI1:") and "rt-secret" not in p.read_text()
    assert secret_file.read_json(p) == {"refresh_token": "rt-secret"}


def test_plain_files_from_before_still_read(tmp_path):
    p = tmp_path / "t.json"
    p.write_text(json.dumps({"refresh_token": "old"}))
    assert secret_file.read_json(p)["refresh_token"] == "old" and not secret_file.is_encrypted(p)


def test_a_tampered_file_fails_loudly(tmp_path):
    p = tmp_path / "t.json"
    p.write_text("DPAPI1:" + "QUJD" * 20)
    with pytest.raises(OSError):
        secret_file.read_json(p)


def test_save_token_follows_the_config_switch(tmp_path, monkeypatch):
    from backend.core import gmail_service
    p = tmp_path / "agent_token.json"
    monkeypatch.setattr(gmail_service, "_gmail_cfg", lambda: {})
    gmail_service.save_token(p, {"refresh_token": "a"})
    assert not secret_file.is_encrypted(p)                         # default off until the service runs as the user
    monkeypatch.setattr(gmail_service, "_gmail_cfg", lambda: {"encrypt_tokens": True})
    gmail_service.save_token(p, {"refresh_token": "a"})
    assert secret_file.is_encrypted(p) and secret_file.read_json(p)["refresh_token"] == "a"
