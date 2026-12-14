"""Send guard (FRD 13.3 / FR-S2): only the Mayday mailbox can send; every other mailbox may read,
draft and label. Uses the REAL googleapiclient with its bundled Gmail discovery doc (no network)."""
import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent


@pytest.fixture
def real_build(monkeypatch):
    # test_gmail_service installs stub google modules in sys.modules: reload them all fresh for
    # this test (monkeypatch puts the previous entries back afterwards)
    for name in [m for m in sys.modules if m == "google" or m.startswith(("google.", "googleapiclient"))]:
        monkeypatch.delitem(sys.modules, name)
    from googleapiclient.discovery import build
    from backend.core import gmail_service as gs

    def make(account):
        return build("gmail", "v1", developerKey="offline", static_discovery=True,
                     requestBuilder=gs._guarded_request_builder(account))
    return make, gs


def _send_calls(svc):
    u = svc.users()
    return [lambda: u.messages().send(userId="me", body={"raw": "eA"}),
            lambda: u.drafts().send(userId="me", body={"id": "d1"})]


def _allowed_calls(svc):
    u = svc.users()
    return [lambda: u.drafts().create(userId="me", body={"message": {"raw": "eA", "threadId": "t"}}),
            lambda: u.drafts().delete(userId="me", id="d1"),
            lambda: u.threads().modify(userId="me", id="t", body={"removeLabelIds": ["INBOX"]}),
            lambda: u.labels().create(userId="me", body={"name": "Mayday/Needs reply"}),
            lambda: u.messages().get(userId="me", id="m", format="raw"),
            lambda: u.history().list(userId="me", startHistoryId="1"),
            lambda: u.settings().sendAs().list(userId="me")]


@pytest.mark.parametrize("account", ["user", "business-acme", "other"])
def test_every_non_mayday_mailbox_cannot_build_a_send(real_build, account):
    make, gs = real_build
    svc = make(account)
    for call in _send_calls(svc):
        with pytest.raises(gs.SendBlocked):
            call()


def test_a_batched_send_is_refused_before_it_is_queued(real_build):
    make, gs = real_build
    svc = make("user")
    batch = svc.new_batch_http_request()
    with pytest.raises(gs.SendBlocked):
        batch.add(svc.users().drafts().send(userId="me", body={"id": "d1"}))


@pytest.mark.parametrize("account", ["user", "agent"])
def test_reading_drafting_and_labelling_still_work(real_build, account):
    make, _ = real_build
    svc = make(account)
    for call in _allowed_calls(svc):
        assert call().methodId                     # built, not refused (never executed)


def test_the_mayday_mailbox_can_still_send(real_build):
    make, _ = real_build
    svc = make("agent")
    assert [c().methodId for c in _send_calls(svc)] == ["gmail.users.messages.send", "gmail.users.drafts.send"]


def test_there_is_exactly_one_gmail_build_and_no_raw_gmail_http():
    # A second build() or a raw HTTP call to the REST API would bypass the guard.
    builds, raw = [], []
    for p in BACKEND.rglob("*.py"):
        if p.name.startswith("test_") or "__pycache__" in p.parts:
            continue
        src = p.read_text(encoding="utf-8", errors="ignore")
        if re.search(r"""build\(\s*["']gmail["']""", src):
            builds.append(p.relative_to(BACKEND).as_posix())
        if "gmail.googleapis.com" in src or "googleapis.com/gmail" in src:
            raw.append(p.relative_to(BACKEND).as_posix())
    assert builds == ["core/gmail_service.py"]
    assert raw == []
