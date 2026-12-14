"""Gmail OAuth + minimal REST proxy — dedicated consumer mailbox (local-only).

One-click flow:
  1. Frontend opens GET /api/auth/gmail/start?account=agent (new tab)
  2. User picks maydayishereatwork@gmail.com (login_hint) → Grant
  3. Google redirects to http://localhost:8772/api/auth/gmail/callback
  4. Backend exchanges code, writes tokens/agent_token.json (0600),
     verifies getProfile == agent_email, bootstraps historyId
  5. Frontend polls GET /api/gmail/status → badge replaces Connect button
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
import urllib.parse
from pathlib import Path

import httpx

from backend.core import secret_file
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from backend.core import gmail_store
from backend.core.gmail_service import (
    SCOPES,
    NeedsOAuth,
    get_credentials_path,
    get_profile,
    get_token_path,
    is_authenticated,
    list_messages,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["gmail"])

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

# state -> {account, expires_at} (in-memory CSRF, 10 min TTL)
_OAUTH_STATES: dict[str, dict] = {}
_STATE_TTL_S = 600


def _gmail_cfg() -> dict:
    try:
        from backend.core.config import load_config

        cfg = load_config().get("gmail", {}) or {}
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def _redirect_uri(request: Request | None = None) -> str:
    """Callback URL. Follow the port the browser is actually using when
    Mayday is opened on loopback, so the Windows service (8771) and the dev
    server (8772) both complete OAuth against the right listener."""
    cfg = _gmail_cfg()
    configured = (cfg.get("redirect_uri") or "").strip()
    if request is not None:
        host = (request.url.hostname or "").lower()
        if host in ("localhost", "127.0.0.1") and request.url.port:
            return f"http://localhost:{request.url.port}/api/auth/gmail/callback"
    return configured or "http://localhost:8771/api/auth/gmail/callback"


def _agent_email() -> str:
    cfg = _gmail_cfg()
    email = (cfg.get("agent_email") or "").strip()
    if not email:
        email = gmail_store.get_agent_email()
    return email


def _user_email() -> str:
    cfg = _gmail_cfg()
    email = (cfg.get("user_email") or "").strip()
    if not email:
        email = gmail_store.get_user_email()
    return email


_SCOPE_URLS = {
    "gmail.modify": "https://www.googleapis.com/auth/gmail.modify",
    "gmail.readonly": "https://www.googleapis.com/auth/gmail.readonly",
    "userinfo.email": "https://www.googleapis.com/auth/userinfo.email",
    "openid": "openid",
}


def _scopes_for(account: str) -> list[str]:
    """Per-account OAuth scopes. Personal slot is ALWAYS readonly."""
    cfg = _gmail_cfg()
    from backend.core import mailboxes
    if account not in ("agent", "user"):
        want = mailboxes.scope(account)               # registry mailboxes: the category decides
    elif account == "user":
        want = (cfg.get("scopes_user") or "gmail.readonly").strip()
        if want != "gmail.readonly":
            logger.warning("Refusing scopes_user=%r — personal slot is always readonly", want)
            want = "gmail.readonly"
    else:
        want = (cfg.get("scopes_agent") or "gmail.modify").strip()
        if want not in ("gmail.modify", "gmail.readonly"):
            want = "gmail.modify"
    return [_SCOPE_URLS[want], _SCOPE_URLS["userinfo.email"], _SCOPE_URLS["openid"]]


def _client_pair(account: str = "agent") -> tuple[str, str]:
    """client id/secret of the OAuth app this mailbox signs in through (mailbox field oauth_client)."""
    from backend.core import mailboxes
    try:
        cred_path = get_credentials_path((mailboxes.get(account) or {}).get("oauth_client") or "external")
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not cred_path.exists():
        raise HTTPException(500, f"Gmail credentials.json missing at {cred_path} — see docs/llm-gateway.md setup")
    try:
        data = json.loads(cred_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        raise HTTPException(500, f"Gmail credentials.json unreadable: {e}")
    web = data.get("web") or data.get("installed") or {}
    client_id = web.get("client_id", "")
    client_secret = web.get("client_secret", "")
    if not client_id or not client_secret:
        raise HTTPException(500, "Gmail credentials.json has no client_id/client_secret")
    return client_id, client_secret


def _prune_states(now: float) -> None:
    for k in [k for k, v in _OAUTH_STATES.items() if v.get("expires_at", 0) <= now]:
        _OAUTH_STATES.pop(k, None)


def _persist_token(token_path: Path, token_data: dict, client_id: str, client_secret: str) -> None:
    """Write an authorized-user token file google-auth can reload.

    The raw exchange response lacks client_id/client_secret, which
    Credentials.from_authorized_user_file requires (else: "Authorized user
    info was not in the expected format"). Inject them before writing.
    """
    token_data = dict(token_data)
    token_data.setdefault("client_id", client_id)
    token_data.setdefault("client_secret", client_secret)
    from backend.core.gmail_service import save_token
    save_token(token_path, token_data)


@router.get("/api/gmail/status")
def gmail_status():
    cfg = _gmail_cfg()
    account = (cfg.get("account") or "agent").strip() or "agent"
    email = _agent_email()
    authed = is_authenticated("agent")
    user_email = _user_email()
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "account": account,
        "agent_email": email,
        "authenticated": authed,
        "history_id": gmail_store.get_history_id("agent"),
        "user": {
            "email": user_email,
            "authenticated": is_authenticated("user"),
            "history_id": gmail_store.get_history_id("user"),
        },
        "redirect_uri": _redirect_uri(),
        "ui_mode": cfg.get("ui_mode", "minimal"),
    }


def _known(account: str) -> dict:
    from backend.core import mailboxes
    row = mailboxes.get(account)
    if not row:
        raise HTTPException(400, f"unknown mailbox {account!r}: add it first (POST /api/mail/accounts)")
    return row


def _expected_email(account: str) -> str:
    if account == "agent":
        return _agent_email()
    if account == "user":
        return _user_email()
    from backend.core import mailboxes
    return (mailboxes.get(account) or {}).get("email", "")


@router.get("/api/auth/gmail/start")
def gmail_auth_start(request: Request, account: str = Query("agent")):
    _known(account)
    client_id, _ = _client_pair(account)
    redirect_uri = _redirect_uri(request)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)          # PKCE (RFC 7636, S256): a stolen code is useless alone
    _prune_states(time.time())
    _OAUTH_STATES[state] = {
        "account": account,
        "redirect_uri": redirect_uri,
        "verifier": verifier,
        "expires_at": time.time() + _STATE_TTL_S,
    }
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(_scopes_for(account)),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "include_granted_scopes": "true",
        "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode(),
        "code_challenge_method": "S256",
    }
    # login_hint steers the account picker: Mayday mailbox for agent,
    # personal address for the read-only user slot.
    hint = _expected_email(account)
    if hint:
        params["login_hint"] = hint
        params["prompt"] = "select_account consent"
    url = GOOGLE_AUTH_URL + "?" + urllib.parse.urlencode(params)
    return RedirectResponse(url, status_code=302)


@router.get("/api/auth/gmail/callback")
def gmail_auth_callback(code: str = Query(""), state: str = Query("")):
    _prune_states(time.time())
    saved = _OAUTH_STATES.pop(state, None)
    if not saved:
        raise HTTPException(403, "Invalid/expired OAuth state — restart Connect from Mayday")
    account = saved.get("account", "agent")
    if not code:
        raise HTTPException(400, "Google returned no code (consent denied?)")

    client_id, client_secret = _client_pair(account)
    redirect_uri = saved.get("redirect_uri") or _redirect_uri()
    try:
        r = httpx.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                **({"code_verifier": saved["verifier"]} if saved.get("verifier") else {}),
            },
            timeout=30,
        )
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Token exchange transport error: {e}")
    if r.status_code != 200:
        detail = r.text[:500]
        logger.warning("Gmail token exchange failed %s: %s", r.status_code, detail)
        raise HTTPException(502, f"Google token exchange failed ({r.status_code}): {detail}")
    token_data = r.json()

    token_path = get_token_path(account)
    # Preserve an existing refresh_token if Google omits it on re-consent
    if not token_data.get("refresh_token") and token_path.exists():
        try:
            old = secret_file.read_json(token_path)
            if old.get("refresh_token"):
                token_data["refresh_token"] = old["refresh_token"]
        except (json.JSONDecodeError, OSError, ValueError):
            pass
    _persist_token(token_path, token_data, client_id, client_secret)

    # Verify identity: getProfile must be the Mayday mailbox, not personal
    try:
        profile = get_profile(account)
    except NeedsOAuth as e:
        raise HTTPException(502, f"Token saved but Gmail auth failed: {e}")
    except Exception as e:
        raise HTTPException(502, f"Token saved but getProfile failed: {e}")
    email = (profile.get("emailAddress") or "").strip()
    expected = _expected_email(account)
    from backend.core import mailboxes
    taken = next((m for m in mailboxes.accounts() if m["id"] != account
                  and (m.get("email") or "").lower() == email.lower()), None)
    want_scope = _scopes_for(account)[0]
    if taken or want_scope not in (token_data.get("scope") or want_scope):
        try:
            token_path.unlink()
        except OSError:
            pass
        raise HTTPException(400, f"{email} is already connected as '{taken['label']}'." if taken else
                            "Gmail access was not granted. Re-click Connect and TICK the Gmail permission box.")
    if expected and email.lower() != expected.lower():
        try:
            token_path.unlink()
        except OSError:
            pass
        which = (mailboxes.get(account) or {}).get("label", account)
        raise HTTPException(
            400,
            f"Wrong account: connected {email} but Mayday expects {expected} ({which}). "
            "Re-click Connect and pick the right account in the picker.",
        )
    # Keep identities separate: the agent slot owns agent_email, the personal
    # slot owns user_email. Never let a personal reconnect overwrite Mayday's.
    if account == "agent":
        gmail_store.set_agent_email(email)
    elif account == "user":
        gmail_store.set_user_email(email)
    mailboxes.update(account, email=email.lower())
    mailboxes.set_status(account, "ok")
    if profile.get("historyId"):
        gmail_store.set_history_id(account, str(profile["historyId"]))
    logger.info("Gmail connected: account=%s email=%s", account, email)
    return HTMLResponse(
        f"<html><body style='font-family:sans-serif;background:#050505;color:#e5e5e5;padding:40px'>"
        f"<h2 style='color:#22c55e'>Mayday Gmail connected</h2>"
        f"<p><b>{email}</b> ({account})</p>"
        f"<p>You can close this tab and return to Mayday.</p></body></html>"
    )


@router.get("/api/gmail/messages")
def gmail_messages(q: str = Query("is:unread"), limit: int = Query(10, ge=1, le=50),
                   account: str = Query("agent")):
    _known(account)
    try:
        data = list_messages(query=q, max_results=limit, account=account)
    except NeedsOAuth as e:
        raise HTTPException(401, str(e))
    except Exception as e:
        msg = str(e)
        if "invalid_grant" in msg or "expired or revoked" in msg:
            raise HTTPException(
                401,
                f"Gmail token expired or revoked for {account} — reconnect to restore access.",
            )
        # Token exists but Gmail scope was unchecked on the consent screen
        # (Google granted only userinfo.email/openid). Tell user how to fix.
        if ("insufficientPermissions" in msg or "accessNotConfigured" in msg
                or "invalid_scope" in msg
                or "insufficient authentication scopes" in msg.lower()):
            want = _scopes_for(account)[0].rsplit("/", 1)[-1]
            raise HTTPException(
                403,
                f"Gmail token lacks the {want} scope (only basic profile was granted). "
                "Re-click Connect and CHECK the Gmail permission box on the consent screen.",
            )
        raise HTTPException(502, f"Gmail list failed: {e}")
    return {"q": q, "messages": data.get("messages", []),
            "resultSizeEstimate": data.get("resultSizeEstimate", 0)}


# ── Mailbox registry (FRD FR-A1, A2, A8) ─────────────────────────────────────

@router.get("/api/mail/accounts")
def mail_accounts():
    from backend.core import mailboxes
    return {"accounts": [{**m, "authenticated": is_authenticated(m["id"]),
                          "can_send": mailboxes.may_send(m["id"]), "scope": mailboxes.scope(m["id"])}
                         for m in mailboxes.accounts()],
            "categories": sorted(mailboxes.CATEGORIES)}


@router.post("/api/mail/accounts")
def mail_account_add(body: dict):
    from backend.core import mailboxes
    try:
        row = mailboxes.add(str(body.get("category", "")), str(body.get("label", "")),
                            email=str(body.get("email", "")), oauth_client=str(body.get("oauth_client", "external")))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {**row, "connect_url": f"/api/auth/gmail/start?account={row['id']}"}


@router.patch("/api/mail/accounts/{account_id}")
def mail_account_update(account_id: str, body: dict):
    from backend.core import mailboxes
    try:
        return mailboxes.update(account_id, **body)
    except KeyError:
        raise HTTPException(404, "no such mailbox")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.delete("/api/mail/accounts/{account_id}")
def mail_account_remove(account_id: str):
    from backend.core import mailboxes
    try:
        mailboxes.remove(account_id)
    except KeyError:
        raise HTTPException(404, "no such mailbox")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"removed": account_id}


# ── Phase 2: triaged threads (FR-U2 filter, FR-R4 snooze) ────────────────────

@router.get("/api/mail/threads")
def mail_threads(mailbox: str | None = None, category: str | None = None, cls: str | None = None,
                 owed: str | None = None, limit: int = 100):
    from backend.brain.watch import threads, triage
    if cls and cls not in triage.CLASSES:
        raise HTTPException(400, f"cls must be one of {triage.CLASSES}")
    rows = threads.triaged(mailbox, category, cls, limit)
    if owed in ("you", "them"):
        rows = [r for r in rows if r.get("owed") == owed]
    keep = ("account", "thread_id", "who", "title", "cls", "priority", "reason", "confidence", "check_flag", "by",
            "last_dir", "last_ts", "owed", "snoozed_until", "mailbox_label", "mailbox_color")
    # private (health/finance) threads keep their state but not their title
    return {"threads": [{k: (None if k in ("title", "who") and threads.is_private(r) else r.get(k)) for k in keep}
                        for r in rows]}


@router.post("/api/mail/threads/{account}/{thread_id}/snooze")
def mail_thread_snooze(account: str, thread_id: str, body: dict):
    from backend.brain.watch import threads
    days = body.get("days")
    if days not in (1, 3, None):
        raise HTTPException(400, "days must be 1, 3 or null (never)")
    if not threads.snooze(account, thread_id, days):
        raise HTTPException(404, "no such thread")
    return {"snoozed": thread_id, "days": days}


# ── Phase 3 / 4: backfill, client files, promises, style profiles ───────────

@router.post("/api/mail/accounts/{account_id}/backfill")
def mail_backfill(account_id: str):
    import threading
    from backend.brain.watch import pipeline
    _known(account_id)
    if (pipeline.BACKFILL.get(account_id) or {}).get("status") == "running":
        return pipeline.BACKFILL[account_id]
    threading.Thread(target=pipeline.backfill, args=(account_id,), daemon=True, name=f"backfill-{account_id}").start()
    return {"status": "started"}


@router.get("/api/mail/accounts/{account_id}/backfill")
def mail_backfill_status(account_id: str):
    from backend.brain.watch import pipeline
    return pipeline.BACKFILL.get(account_id) or {"status": "idle"}


_CLIENT_KEYS = ("hash", "name", "company", "mailboxes", "n_in", "n_out", "last_contact", "person_id", "person_name",
                "link_by")


@router.get("/api/mail/clients")
def mail_clients(limit: int = 100, person_id: str | None = None):
    from backend.brain.watch import contacts
    rows = contacts.for_person(person_id) if person_id else contacts.clients(limit)
    return {"clients": [{k: c.get(k) for k in _CLIENT_KEYS} for c in rows]}


@router.delete("/api/mail/clients/{h}/link")
def mail_client_unlink(h: str):
    from backend.brain.watch import contacts
    if not contacts.unlink(h):
        raise HTTPException(404, "not linked")
    return {"unlinked": True}


@router.get("/api/mail/clients/{h}/brief")
def mail_client_brief(h: str):
    from backend.brain.watch import contacts
    b = contacts.brief(h=h)
    if not b:
        raise HTTPException(404, "no such contact")
    return b


@router.get("/api/mail/promises")
def mail_promises(account: str | None = None, status: str | None = "open"):
    from backend.brain.watch import promises
    rows = promises.listing(account, status)
    return {"promises": [{**r, "what": "a private promise" if r.get("comp") in ("health", "finance") else r["what"],
                          "quote": None if r.get("comp") in ("health", "finance") else r["quote"]} for r in rows]}


@router.post("/api/mail/promises/{promise_id}/reopen")
def mail_promise_reopen(promise_id: str):
    from backend.brain.watch import promises
    if not promises.reopen(promise_id):
        raise HTTPException(404, "no closed promise with that id")
    return {"reopened": promise_id}


@router.get("/api/mail/accounts/{account_id}/style")
def mail_style(account_id: str):
    from backend.brain.watch import style
    _known(account_id)
    return style.get(account_id)


@router.put("/api/mail/accounts/{account_id}/style")
def mail_style_notes(account_id: str, body: dict):
    from backend.brain.watch import style
    _known(account_id)
    return style.set_notes(account_id, str(body.get("notes", ""))[:600])
