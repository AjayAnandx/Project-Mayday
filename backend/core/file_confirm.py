"""Per-operation confirmation for destructive file changes.

A tool that needs approval calls ``request()`` and returns the pending JSON to the model.
Nothing executes until the tool is re-called with ``confirm=<id>``; ``consume()`` then
verifies the token matches the exact operation and paths AND that the user approved it in
their own message (``note_user_message``). The model sees the id, so the id alone is not
approval. In web chat the model writes UI too (its buttons post text as the user), so approval
there needs a second code that only the backend-built card's Yes button carries; the model never
sees a tool's ``ui`` (``data_store._without_ui``). Telegram/voice, where the model can't draw
buttons, may also approve with a bare "yes". Enforced in code, not the prompt.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid

from backend.core import file_policy

_LOCK = threading.Lock()
_PENDING: dict[str, dict] = {}
# No "confirm" here: phase approvals ask the user to "send confirm", which must not approve a file op.
# The whole message must be the yes: "yes, and what's the weather?" answers something else.
_YES = re.compile(r"^\s*(yes|yep|yeah|ok(ay)?|sure|go ahead|do it|approved?)\s*[.!]*\s*$", re.I)
_CANCEL = re.compile(r"\b(cancel|no|stop|don'?t)\b", re.I)


def _key(op: str, paths: list[str], extra: dict | None) -> str:
    return json.dumps([op, sorted(file_policy._norm(p) for p in paths), extra or {}], sort_keys=True)


def _purge(now: float) -> None:
    for pid in [k for k, v in _PENDING.items() if v["expires"] < now]:
        _PENDING.pop(pid, None)


def request(op: str, paths: list[str], summary: str, extra: dict | None = None,
            lines: list[str] | None = None) -> str:
    """Register a pending op and return the JSON string the tool should hand back."""
    from backend.core.openui_builder import confirm_op_ui
    now = time.time()
    ttl = file_policy.settings()["confirm_ttl_s"]
    pid = uuid.uuid4().hex[:8]
    code = uuid.uuid4().hex[:8]
    with _LOCK:
        _purge(now)
        _PENDING[pid] = {"key": _key(op, paths, extra), "expires": now + ttl, "op": op, "code": code}
    return json.dumps({
        "status": "needs_confirmation",
        "pending_id": pid,
        "message": f"{summary} Waiting for the user's approval (op {pid}). "
                   f"Do NOT retry until the user says yes; then call the same tool with confirm='{pid}'.",
        "uncacheable": True,
        "ui": confirm_op_ui(pid, summary, lines, code),
    })


def consume(confirm: str | None, op: str, paths: list[str], extra: dict | None = None) -> bool:
    """True once, only if `confirm` was issued for exactly this op + paths and is unexpired."""
    if not confirm:
        return False
    now = time.time()
    with _LOCK:
        _purge(now)
        item = _PENDING.get(str(confirm).strip())
        if not item or not item.get("approved") or item["op"] != op or item["key"] != _key(op, paths, extra):
            return False
        _PENDING.pop(str(confirm).strip(), None)  # single use
        return True


def note_user_message(text: str, allow_bare_yes: bool = False) -> None:
    """Called with the message of each chat turn before any tool runs. Approves an op when the
    text carries its card-only code ("Yes, confirm file op <id> #<code>"), or, with
    ``allow_bare_yes`` (channels where the model can't render buttons), a bare "yes" while
    exactly one op is waiting. A message naming an id with cancel/no drops that op."""
    t = text or ""
    with _LOCK:
        _purge(time.time())
        named = [pid for pid in _PENDING if pid in t]
        if named and _CANCEL.search(t):
            for pid in named:
                _PENDING.pop(pid, None)
            return
        ok = [pid for pid, v in _PENDING.items()
              if re.search(rf"\bconfirm file op {re.escape(pid)} #{re.escape(v['code'])}\b", t)]
        if not ok and allow_bare_yes and len(_PENDING) == 1 and _YES.match(t):
            ok = list(_PENDING)
        for pid in ok:
            _PENDING[pid]["approved"] = True


def cancel(pending_id: str) -> bool:
    with _LOCK:
        return _PENDING.pop(str(pending_id).strip(), None) is not None


def clear() -> None:
    with _LOCK:
        _PENDING.clear()
