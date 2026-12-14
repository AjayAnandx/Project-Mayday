"""Mailbox registry (FRD FR-A1..A8): categories decide scopes and sending; the old agent/user slots
migrate in place. conftest points gmail_store.STATE_PATH at a temp file."""
import pytest

from backend.core import gmail_store, mailboxes


@pytest.fixture
def tokens(tmp_path, monkeypatch):
    from backend.core import gmail_service
    monkeypatch.setattr(gmail_service, "DEFAULT_TOKEN_AGENT", tmp_path / "agent_token.json")
    monkeypatch.setattr(gmail_service, "DEFAULT_TOKEN_USER", tmp_path / "user_token.json")
    monkeypatch.setattr(gmail_service, "_gmail_cfg", lambda: {})
    return tmp_path


def test_the_two_old_slots_become_mayday_and_personal():
    gmail_store.set_agent_email("mayday@example.com")
    gmail_store.set_user_email("me@example.com")
    rows = {m["id"]: m for m in mailboxes.accounts()}
    assert rows["agent"]["category"] == "mayday" and rows["agent"]["email"] == "mayday@example.com"
    assert rows["user"]["category"] == "personal" and rows["user"]["email"] == "me@example.com"
    assert mailboxes.may_send("agent") and not mailboxes.may_send("user")
    assert mailboxes.scope("user") == "gmail.readonly"


def test_categories_decide_scope_and_sending():
    biz = mailboxes.add("business", "Acme", email="Me@Acme.com")
    other = mailboxes.add("other", "Side project")
    assert biz["id"].startswith("mb_") and biz["email"] == "me@acme.com" and biz["status"] == "not_connected"
    assert mailboxes.scope(biz["id"]) == "gmail.modify" and not mailboxes.may_send(biz["id"])
    assert mailboxes.scope(other["id"]) == "gmail.readonly" and not mailboxes.may_send(other["id"])
    assert mailboxes.category("mb_unknown") == "other" and not mailboxes.may_send("mb_unknown")


def test_add_refuses_bad_input():
    for args in [("mayday", "Second"), ("boss", "X"), ("business", "  ")]:
        with pytest.raises(ValueError):
            mailboxes.add(*args)
    mailboxes.add("business", "Acme", email="a@acme.com")
    with pytest.raises(ValueError):
        mailboxes.add("business", "Acme again", email="A@acme.com")


def test_update_only_touches_editable_fields_and_status_reports_changes():
    biz = mailboxes.add("business", "Acme")
    assert mailboxes.update(biz["id"], label="Acme Ltd", color="#f59e0b")["label"] == "Acme Ltd"
    with pytest.raises(ValueError):
        mailboxes.update(biz["id"], category="mayday")          # cannot promote itself to a sender
    assert mailboxes.set_status(biz["id"], "needs_reconnect") is True
    assert mailboxes.set_status(biz["id"], "needs_reconnect") is False   # unchanged -> warn only once


def test_each_mailbox_has_its_own_sync_cursor_and_token_file(tokens):
    from backend.core.gmail_service import get_token_path
    biz = mailboxes.add("business", "Acme")
    gmail_store.set_history_id("agent", "10")
    gmail_store.set_history_id(biz["id"], "99")
    assert gmail_store.get_history_id("agent") == "10" and gmail_store.get_history_id(biz["id"]) == "99"
    assert get_token_path(biz["id"]) == tokens / f"{biz['id']}_token.json"
    with pytest.raises(ValueError):
        get_token_path("../../evil")


def test_remove_forgets_cursor_and_token_but_never_the_mayday_mailbox(tokens):
    from backend.core.gmail_service import get_token_path
    biz = mailboxes.add("business", "Acme")
    gmail_store.set_history_id(biz["id"], "99")
    get_token_path(biz["id"]).write_text("{}")
    mailboxes.remove(biz["id"])
    assert mailboxes.get(biz["id"]) is None and gmail_store.get_history_id(biz["id"]) is None
    assert not get_token_path(biz["id"]).exists()
    with pytest.raises(ValueError):
        mailboxes.remove("agent")


def test_read_only_mailboxes_refuse_writes_and_business_may_draft():
    from backend.core.gmail_service import _refuse_user_writes, _service_scopes
    biz = mailboxes.add("business", "Acme")
    with pytest.raises(PermissionError):
        _refuse_user_writes("user", "create_draft")
    _refuse_user_writes(biz["id"], "create_draft")             # allowed: drafting is the point
    assert "gmail.modify" in _service_scopes(biz["id"])[0] and "gmail.readonly" in _service_scopes("user")[0]


def test_registry_routes(tokens):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api.gmail import router
    app = FastAPI(); app.include_router(router)
    c = TestClient(app)
    r = c.post("/api/mail/accounts", json={"category": "business", "label": "Acme"})
    assert r.status_code == 200 and r.json()["connect_url"].endswith(r.json()["id"])
    mid = r.json()["id"]
    listed = {m["id"]: m for m in c.get("/api/mail/accounts").json()["accounts"]}
    assert listed[mid]["can_send"] is False and listed["agent"]["can_send"] is True
    assert c.post("/api/mail/accounts", json={"category": "mayday", "label": "x"}).status_code == 400
    assert c.patch(f"/api/mail/accounts/{mid}", json={"category": "mayday"}).status_code == 400
    assert c.get("/api/auth/gmail/start", params={"account": "mb_nope"}, follow_redirects=False).status_code == 400
    assert c.delete(f"/api/mail/accounts/{mid}").status_code == 200
    assert c.delete("/api/mail/accounts/agent").status_code == 400


def test_chat_tools_accept_registered_mailboxes_only():
    from backend.functions.gmail_functions import _check_account
    biz = mailboxes.add("business", "Acme")
    assert _check_account(biz["id"]) is None and _check_account("user") is None
    assert "Connected mailboxes" in _check_account("mb_nope")


def test_a_dead_token_marks_the_mailbox_and_warns_once(tokens, monkeypatch):
    from backend.core import gmail_service
    from backend.core.scheduler import Scheduler

    def dead(*_a, **_k):
        raise gmail_service.NeedsOAuth("Gmail token expired or revoked")
    monkeypatch.setattr(gmail_service, "get_history", dead)
    gmail_store.set_history_id("user", "5")
    s = Scheduler()
    fired = []
    monkeypatch.setattr(s, "fire_notification", lambda *a, **k: fired.append(a))

    s._sync_gmail_account("user")                       # no token file: never connected -> quiet
    assert mailboxes.get("user")["status"] == "not_connected" and fired == []

    gmail_service.get_token_path("user").write_text("{}")
    s._sync_gmail_account("user")
    s._sync_gmail_account("user")
    assert mailboxes.get("user")["status"] == "needs_reconnect" and len(fired) == 1


def test_each_mailbox_signs_in_through_its_own_oauth_app(tmp_path, monkeypatch):
    import json
    from backend.api import gmail as api
    from backend.core import gmail_service
    monkeypatch.setattr(gmail_service, "DEFAULT_CREDENTIALS_PATH", tmp_path / "gmail_credentials.json")
    monkeypatch.setattr(gmail_service, "_gmail_cfg", lambda: {})
    for name, cid in [("gmail_credentials.json", "ext-id"), ("gmail_credentials_internal-acme.com.json", "acme-id")]:
        (tmp_path / name).write_text(json.dumps({"installed": {"client_id": cid, "client_secret": "s"}}))
    biz = mailboxes.add("business", "Acme", oauth_client="internal-acme.com")
    assert api._client_pair("agent")[0] == "ext-id"
    assert api._client_pair(biz["id"])[0] == "acme-id"
    for bad in ["../x", "a/b"]:
        with pytest.raises(ValueError):
            gmail_service.get_credentials_path(bad)


def test_sign_in_uses_pkce_and_sends_the_verifier_back(monkeypatch):
    import base64, hashlib, urllib.parse
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api import gmail as api
    monkeypatch.setattr(api, "_client_pair", lambda *a: ("cid", "csec"))
    app = FastAPI(); app.include_router(api.router)
    loc = TestClient(app).get("/api/auth/gmail/start", params={"account": "user"}, follow_redirects=False).headers["location"]
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(loc).query))
    saved = api._OAUTH_STATES[q["state"]]
    want = base64.urlsafe_b64encode(hashlib.sha256(saved["verifier"].encode()).digest()).rstrip(b"=").decode()
    assert q["code_challenge_method"] == "S256" and q["code_challenge"] == want
