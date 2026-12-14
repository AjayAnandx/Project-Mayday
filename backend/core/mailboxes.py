"""Mailbox registry (FRD docs/business-email-frd.md FR-A1..A8): any number of Gmail mailboxes, each with a
category that decides its OAuth scopes and whether Mayday may send from it.

The two original slots keep their ids for every existing caller: "agent" = the Mayday mailbox (category
mayday) and "user" = the personal inbox (category personal). New mailboxes get ids like "mb_1a2b3c".
Stored as one list in gmail_state (database/gmail_state/gmail_state.db, key "accounts").
"""
from __future__ import annotations

import secrets
import threading

from backend.core import gmail_store
from backend.db.kv import kv_doc

# category -> what a mailbox of that kind may do (FRD section 5)
CATEGORIES = {
    "mayday":   {"scope": "gmail.modify",   "send": True},
    "business": {"scope": "gmail.modify",   "send": False},   # modify allows send: the guard in gmail_service blocks it
    "personal": {"scope": "gmail.readonly", "send": False},
    "other":    {"scope": "gmail.readonly", "send": False},
}
EDITABLE = {"label", "color", "enabled", "email", "oauth_client", "auto_labels"}   # auto_labels: FR-M1, default off
STATUSES = {"ok", "needs_reconnect", "not_connected"}

_lock = threading.Lock()


def _seed() -> list[dict]:
    """First run: the two fixed slots become registry entries (FR-A4)."""
    from backend.core.gmail_store import get_agent_email, get_user_email
    return [
        {"id": "agent", "category": "mayday", "label": "Mayday", "color": "#22c55e", "email": get_agent_email(),
         "oauth_client": "external", "enabled": True, "status": "ok"},
        {"id": "user", "category": "personal", "label": "Personal", "color": "#3b82f6", "email": get_user_email(),
         "oauth_client": "external", "enabled": True, "status": "ok"},
    ]


def _load() -> list[dict]:
    kv = kv_doc(gmail_store.STATE_PATH)       # read each time: tests redirect it
    rows = kv.get("accounts")
    if rows is None:
        rows = _seed()
        kv.put("accounts", rows)
    return rows


def _save(rows: list[dict]) -> None:
    kv_doc(gmail_store.STATE_PATH).put("accounts", rows)


def accounts() -> list[dict]:
    with _lock:
        return [dict(r) for r in _load()]


def get(account_id: str) -> dict | None:
    return next((r for r in accounts() if r["id"] == account_id), None)


def category(account_id: str) -> str:
    """Unknown ids get the most restricted category."""
    row = get(account_id)
    return row["category"] if row else "other"


def may_send(account_id: str) -> bool:
    return CATEGORIES[category(account_id)]["send"]


def scope(account_id: str) -> str:
    return CATEGORIES[category(account_id)]["scope"]


def add(category_name: str, label: str, email: str = "", oauth_client: str = "external") -> dict:
    if category_name not in CATEGORIES:
        raise ValueError(f"category must be one of {sorted(CATEGORIES)}")
    if category_name == "mayday":
        raise ValueError("there is exactly one Mayday mailbox")
    label = (label or "").strip()[:40]
    if not label:
        raise ValueError("label is required")
    row = {"id": "mb_" + secrets.token_hex(3), "category": category_name, "label": label, "color": "#a3a3a3",
           "email": (email or "").strip().lower(), "oauth_client": oauth_client or "external",
           "enabled": True, "status": "not_connected"}
    with _lock:
        rows = _load()
        if row["email"] and any(r.get("email", "").lower() == row["email"] for r in rows):
            raise ValueError(f"{row['email']} is already connected")
        rows.append(row)
        _save(rows)
    return dict(row)


def update(account_id: str, **fields) -> dict:
    bad = set(fields) - EDITABLE
    if bad:
        raise ValueError(f"cannot change {sorted(bad)}")
    with _lock:
        rows = _load()
        row = next((r for r in rows if r["id"] == account_id), None)
        if row is None:
            raise KeyError(account_id)
        row.update(fields)
        _save(rows)
        return dict(row)


def set_status(account_id: str, status: str) -> bool:
    """Returns True when the status actually changed (callers log once per change, FR-A7)."""
    if status not in STATUSES:
        raise ValueError(status)
    with _lock:
        rows = _load()
        row = next((r for r in rows if r["id"] == account_id), None)
        if row is None or row.get("status") == status:
            return False
        row["status"] = status
        _save(rows)
        return True


def remove(account_id: str) -> None:
    """Forget a mailbox: registry row, sync cursor and token (FR-A8).
    shortcut: watch-log rows for the mailbox are kept; delete them when FR-A8's derived tables exist."""
    if category(account_id) == "mayday":
        raise ValueError("the Mayday mailbox cannot be removed")
    from backend.core import gmail_service
    with _lock:
        rows = _load()
        if not any(r["id"] == account_id for r in rows):
            raise KeyError(account_id)
        _save([r for r in rows if r["id"] != account_id])
    gmail_store.clear_history_id(account_id)
    gmail_service.get_token_path(account_id).unlink(missing_ok=True)
