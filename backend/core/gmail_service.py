"""Gmail API wrapper — dedicated consumer mailbox (local-only, poll v1).

OAuth tokens: tokens/agent_token.json (Mayday) vs tokens/user_token.json
(personal, optional). userId="me" resolves to whichever credentials load —
no cross-pollution.

Auth flow lives in backend/api/gmail.py (start/callback). This module only
loads + refreshes Credentials and wraps googleapiclient calls.
"""
from __future__ import annotations

import base64
import json
import logging
import time
from email.message import EmailMessage
from pathlib import Path

from backend.core import secret_file

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/userinfo.email",
    "openid",
]

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CREDENTIALS_PATH = _REPO_ROOT / "backend" / "credentials" / "gmail_credentials.json"
DEFAULT_TOKEN_AGENT = _REPO_ROOT / "tokens" / "agent_token.json"
DEFAULT_TOKEN_USER = _REPO_ROOT / "tokens" / "user_token.json"

# Local idempotency cache: idempotency_key -> {message_id, thread_id, expires_at}
_IDEMPOTENCY_TTL_S = 24 * 3600
_sent_cache: dict[str, dict] = {}


class NeedsOAuth(Exception):
    """Raised when no usable token exists — frontend should show Connect."""


def _gmail_cfg() -> dict:
    try:
        from backend.core.config import load_config

        cfg = load_config().get("gmail", {}) or {}
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def _resolve(path_value: str | None, default: Path) -> Path:
    if path_value:
        p = Path(path_value)
        if not p.is_absolute():
            p = _REPO_ROOT / path_value
        return p
    return default


def get_credentials_path(client: str = "external") -> Path:
    """OAuth client file. "external" = the original app (config credentials_path); any other name is a
    separate Google Cloud project, e.g. a Personal-type app per consumer account or an Internal app per
    Workspace domain: backend/credentials/gmail_credentials_<name>.json (FRD 13.2)."""
    if not client or client == "external":
        return _resolve((_gmail_cfg().get("credentials_path") or "").strip() or None, DEFAULT_CREDENTIALS_PATH)
    if not client.replace("_", "").replace("-", "").replace(".", "").isalnum() or ".." in client:
        raise ValueError(f"bad OAuth client name {client!r}")
    return DEFAULT_CREDENTIALS_PATH.parent / f"gmail_credentials_{client}.json"


def get_token_path(account: str = "agent") -> Path:
    cfg = _gmail_cfg()
    if account == "user":
        return _resolve((cfg.get("token_path_user") or "").strip() or None, DEFAULT_TOKEN_USER)
    if account == "agent":
        return _resolve((cfg.get("token_path_agent") or "").strip() or None, DEFAULT_TOKEN_AGENT)
    if not account.replace("_", "").isalnum():          # ids come from the registry; never a path
        raise ValueError(f"bad mailbox id {account!r}")
    return DEFAULT_TOKEN_AGENT.parent / f"{account}_token.json"


def save_token(path: Path, data: dict) -> None:
    """Token files are DPAPI-encrypted when gmail.encrypt_tokens is on (FRD 13.2). Off by default until
    the backend service runs as the same Windows user as dev; plain and encrypted files both read."""
    secret_file.write_json(path, data, encrypt=bool(_gmail_cfg().get("encrypt_tokens", False)))


def is_authenticated(account: str = "agent") -> bool:
    return get_token_path(account).exists()


def ensure_token(account: str = "agent") -> Path:
    """Return token path or raise NeedsOAuth (missing/unreadable)."""
    p = get_token_path(account)
    if not p.exists():
        raise NeedsOAuth(f"No Gmail token for account={account!r} — connect via /api/auth/gmail/start")
    try:
        data = secret_file.read_json(p)
    except (json.JSONDecodeError, OSError, ValueError) as e:
        raise NeedsOAuth(f"Gmail token unreadable for account={account!r}: {e}")
    if not data.get("refresh_token") and not data.get("access_token"):
        raise NeedsOAuth(f"Gmail token has no credentials for account={account!r} — reconnect")
    return p


READONLY_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/userinfo.email",
    "openid",
]


def _service_scopes(account: str) -> list[str]:
    """Scopes for loading credentials, from the mailbox category: read-only mailboxes never
    request (or fail on) gmail.modify. Mirrors api/gmail._scopes_for."""
    from backend.core import mailboxes
    return SCOPES if mailboxes.scope(account) == "gmail.modify" else READONLY_SCOPES


# The only Gmail API methods that put mail on the wire (import/insert do not send).
SEND_METHODS = frozenset({"gmail.users.messages.send", "gmail.users.drafts.send"})


class SendBlocked(PermissionError):
    """A send was attempted from a mailbox that may only read / draft."""


def may_send(account: str) -> bool:
    from backend.core import mailboxes
    return mailboxes.may_send(account)


def _guarded_request_builder(account: str):
    """requestBuilder for build(): refuses send methods when the build happens, so .execute(),
    batch.add() and any later code path are all covered. gmail.modify allows sending, so the
    OAuth scope cannot enforce draft-only — this is the enforcement (FRD 13.3)."""
    from googleapiclient.http import HttpRequest

    allow = may_send(account)

    class _Guarded(HttpRequest):
        def __init__(self, *a, **k):
            if not allow and k.get("methodId") in SEND_METHODS:
                raise SendBlocked(f"{k['methodId']} refused: mailbox {account!r} may not send")
            super().__init__(*a, **k)

    return _Guarded


def get_gmail_service(account: str = "agent"):
    """Build an authorized Gmail v1 service (transparent refresh). The ONLY build("gmail") in the
    backend (a test checks): every Gmail call goes through the send guard."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    token_path = ensure_token(account)
    creds = Credentials.from_authorized_user_info(secret_file.read_json(token_path), _service_scopes(account))
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as e:
            # Refresh tokens die when the OAuth app is in Testing mode (7 days),
            # access is revoked, or the password changed. Surface this as a
            # reconnect prompt instead of a generic sync failure.
            if "invalid_grant" in str(e) or "expired or revoked" in str(e):
                raise NeedsOAuth(
                    f"Gmail token expired or revoked for account={account!r} — reconnect")
            raise
        save_token(token_path, json.loads(creds.to_json()))
    elif not creds.valid:
        raise NeedsOAuth(f"Gmail credentials invalid for account={account!r} — reconnect")
    return build("gmail", "v1", credentials=creds, requestBuilder=_guarded_request_builder(account))


def get_profile(account: str = "agent") -> dict:
    svc = get_gmail_service(account)
    return svc.users().getProfile(userId="me").execute()


# --- Message wrappers (used by REST proxy + future gmail_* tools) ---


def list_messages(query: str = "is:unread", label_ids: list | None = None,
                  max_results: int = 10, page_token: str | None = None,
                  account: str = "agent") -> dict:
    svc = get_gmail_service(account)
    kwargs: dict = {"userId": "me", "q": query, "maxResults": max_results}
    if label_ids:
        kwargs["labelIds"] = label_ids
    if page_token:
        kwargs["pageToken"] = page_token
    return svc.users().messages().list(**kwargs).execute()


def get_message(message_id: str, fmt: str = "full", account: str = "agent",
                metadata_headers: list | None = None) -> dict:
    svc = get_gmail_service(account)
    kwargs: dict = {"userId": "me", "id": message_id, "format": fmt}
    if fmt == "metadata":
        kwargs["metadataHeaders"] = metadata_headers or ["From", "Subject", "Date"]
    return svc.users().messages().get(**kwargs).execute()


def get_attachment(message_id: str, attachment_id: str, account: str = "agent") -> dict:
    """One attachment's body ({"data": base64url, "size": n}); read-only, so it is allowed on the personal account."""
    svc = get_gmail_service(account)
    return svc.users().messages().attachments().get(userId="me", messageId=message_id, id=attachment_id).execute()


def get_history(start_history_id: str, history_types: list | None = None,
                account: str = "agent") -> dict:
    """All history pages since start_history_id, merged into one response."""
    svc = get_gmail_service(account)
    out: dict = {"history": []}
    token = None
    while True:
        kwargs: dict = {"userId": "me", "startHistoryId": start_history_id,
                        "historyTypes": history_types or ["messageAdded", "labelAdded"]}
        if token:
            kwargs["pageToken"] = token
        page = svc.users().history().list(**kwargs).execute()
        out["history"].extend(page.get("history", []) or [])
        if page.get("historyId"):
            out["historyId"] = page["historyId"]
        token = page.get("nextPageToken")
        if not token:
            return out


def _refuse_user_writes(account: str, op: str) -> None:
    from backend.core import mailboxes
    if mailboxes.scope(account) != "gmail.modify":
        raise PermissionError(
            f"Refused: {op} on a read-only mailbox (account={account!r}). "
            "Personal and other mailboxes are read-only by design — outbound mail uses the agent mailbox.")


def _prune_cache(now: float) -> None:
    expired = [k for k, v in _sent_cache.items() if v.get("expires_at", 0) <= now]
    for k in expired:
        _sent_cache.pop(k, None)


_MAX_ATTACH_BYTES = 18 * 1024 * 1024  # Gmail caps a message at ~25 MB after base64 (+33%)


def _add_attachments(msg: EmailMessage, paths: list | None) -> None:
    """Attach local files. Refuses protected paths, folders, missing files, and >18 MB total."""
    if not paths:
        return
    if isinstance(paths, str):
        import re
        paths = [x.strip() for x in re.split(r"\n|\s\|\s", paths) if x.strip()]
    import mimetypes
    from pathlib import Path
    from backend.core import file_policy
    total = 0
    for raw in paths:
        p = Path(str(raw)).expanduser()
        why = file_policy.is_protected(p)
        if why:
            raise ValueError(f"Refused to attach '{p.name}': protected ({why})")
        if not p.is_file():
            raise ValueError(f"Attachment not found or not a file: {p} (zip folders first with fs_zip)")
        total += p.stat().st_size
        if total > _MAX_ATTACH_BYTES:
            raise ValueError("Attachments exceed ~18 MB. Zip them smaller or send a download link instead.")
        ctype, enc = mimetypes.guess_type(p.name)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1) if enc is None else ("application", "octet-stream")
        msg.add_attachment(p.read_bytes(), maintype=maintype, subtype=subtype, filename=p.name)


def send_message(to, subject: str, text: str, html: str | None = None,
                 cc: list | None = None, bcc: list | None = None,
                 thread_id: str | None = None, in_reply_to: str | None = None,
                 account: str = "agent", idempotency_key: str | None = None,
                 attachments: list | None = None) -> dict:
    """Send via users.messages.send. Same idempotency_key+payload returns cached id."""
    _refuse_user_writes(account, "send_message")
    now = time.time()
    _prune_cache(now)
    if idempotency_key and idempotency_key in _sent_cache:
        cached = _sent_cache[idempotency_key]
        return {"id": cached["message_id"], "threadId": cached.get("thread_id", thread_id or ""),
                "historyId": "", "cached": True}

    msg = EmailMessage()
    msg["To"] = to if isinstance(to, str) else ", ".join(to)
    msg["Subject"] = subject
    if cc:
        msg["Cc"] = ", ".join(cc)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(text or "")
    if html:
        msg.add_alternative(html, subtype="html")
    _add_attachments(msg, attachments)

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    body: dict = {"raw": raw}
    if thread_id:
        body["threadId"] = thread_id
    svc = get_gmail_service(account)
    sent = svc.users().messages().send(userId="me", body=body).execute()
    if idempotency_key:
        _sent_cache[idempotency_key] = {
            "message_id": sent.get("id", ""),
            "thread_id": sent.get("threadId", thread_id or ""),
            "expires_at": now + _IDEMPOTENCY_TTL_S,
        }
    return sent


def modify_labels(message_id: str, add_labels: list | None = None,
                  remove_labels: list | None = None, account: str = "agent") -> dict:
    _refuse_user_writes(account, "modify_labels")
    svc = get_gmail_service(account)
    body: dict = {}
    if add_labels:
        body["addLabelIds"] = add_labels
    if remove_labels:
        body["removeLabelIds"] = remove_labels
    return svc.users().messages().modify(userId="me", id=message_id, body=body).execute()


def batch_modify(message_ids: list, add_labels: list | None = None, remove_labels: list | None = None,
                 account: str = "agent") -> None:
    """Add/remove labels on up to 1,000 messages in one call (archive = remove INBOX, mark read = remove UNREAD).
    Mayday never trashes or deletes mail (FR-M3): there is deliberately no such function here."""
    _refuse_user_writes(account, "batch_modify")
    ids = [i for i in message_ids if i][:1000]
    if not ids:
        return
    body: dict = {"ids": ids}
    if add_labels:
        body["addLabelIds"] = add_labels
    if remove_labels:
        body["removeLabelIds"] = remove_labels
    get_gmail_service(account).users().messages().batchModify(userId="me", body=body).execute()


def ensure_label(name: str, account: str = "agent") -> str:
    """The id of a user label, created (with its parents, "Mayday" before "Mayday/Waiting") when missing."""
    _refuse_user_writes(account, "ensure_label")
    svc = get_gmail_service(account)
    have = {l["name"]: l["id"] for l in svc.users().labels().list(userId="me").execute().get("labels", [])}
    parts = name.split("/")
    for i in range(1, len(parts) + 1):
        n = "/".join(parts[:i])
        if n not in have:
            have[n] = create_label(n, account=account)["id"]
    return have[name]


def get_thread(thread_id: str, fmt: str = "full", account: str = "agent") -> dict:
    svc = get_gmail_service(account)
    return svc.users().threads().get(userId="me", id=thread_id, format=fmt).execute()


def create_label(name: str, account: str = "agent") -> dict:
    _refuse_user_writes(account, "create_label")
    svc = get_gmail_service(account)
    body = {"name": name, "labelListVisibility": "labelShow",
            "messageListVisibility": "show"}
    return svc.users().labels().create(userId="me", body=body).execute()


def create_draft(to, subject: str, text: str, html: str | None = None,
                 cc: list | None = None, thread_id: str | None = None,
                 account: str = "agent", attachments: list | None = None,
                 in_reply_to: str | None = None, references: str | None = None) -> dict:
    """Create a Gmail draft (approval gate: user reviews before send)."""
    _refuse_user_writes(account, "create_draft")
    msg = EmailMessage()
    msg["To"] = to if isinstance(to, str) else ", ".join(to)
    msg["Subject"] = subject
    if cc:
        msg["Cc"] = ", ".join(cc)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = f"{references} {in_reply_to}".strip() if references else in_reply_to
    msg.set_content(text or "")
    if html:
        msg.add_alternative(html, subtype="html")
    _add_attachments(msg, attachments)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    draft_body: dict = {"message": {"raw": raw}}
    if thread_id:
        draft_body["message"]["threadId"] = thread_id
    svc = get_gmail_service(account)
    return svc.users().drafts().create(userId="me", body=draft_body).execute()
