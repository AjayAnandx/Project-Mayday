"""Background-service audit fixes: Telegram auth, Gmail sync cursor, reminder buffer, digest, sender retry."""
import asyncio
import types

import pytest


# ── Telegram auth ────────────────────────────────────────────────────

def _update(chat_id=42):
    replies = []

    async def reply_text(text, **_k):
        replies.append(text)
    msg = types.SimpleNamespace(reply_text=reply_text)
    return types.SimpleNamespace(effective_chat=types.SimpleNamespace(id=chat_id),
                                 effective_user=None, message=msg), replies


def test_empty_allowlist_fails_closed(monkeypatch):
    from backend.telegram import bot
    monkeypatch.setattr(bot, "_get_telegram_config", lambda: {"allowed_chat_ids": []})
    assert bot._is_authorized(42) is False
    monkeypatch.setattr(bot, "_get_telegram_config", lambda: {"allowed_chat_ids": [42]})
    assert bot._is_authorized(42) is True


def test_commands_refuse_unauthorized(monkeypatch):
    from backend.telegram import bot, commands
    monkeypatch.setattr(bot, "_get_telegram_config", lambda: {"allowed_chat_ids": []})
    ctx = types.SimpleNamespace(args=["x"], chat_data={})
    for fn in (commands.cmd_help, commands.cmd_topics, commands.cmd_status, commands.cmd_pdf,
               commands.cmd_csv, commands.cmd_chart, commands.cmd_file):
        upd, replies = _update()
        asyncio.run(fn(upd, ctx))
        assert replies == ["Not authorized."], fn.__name__
    upd, replies = _update()
    asyncio.run(commands.cmd_start(upd, ctx))
    assert len(replies) == 1 and "42" in replies[0] and "/pdf" not in replies[0]


# ── Telegram send retry ──────────────────────────────────────────────

def test_plain_retry_only_on_parse_error():
    telegram_error = pytest.importorskip("telegram.error")
    from backend.telegram.sender import TelegramSender

    def run(exc):
        calls = []

        async def send_message(**k):
            calls.append(k["parse_mode"])
            if k["parse_mode"] is not None:
                raise exc
        s = TelegramSender.__new__(TelegramSender)
        s.bot, s.chat_id = types.SimpleNamespace(send_message=send_message), 1
        asyncio.run(s._send_text("hi"))
        return calls
    assert run(telegram_error.BadRequest("Can't parse entities")) == ["MarkdownV2", None]
    assert run(telegram_error.TimedOut()) == ["MarkdownV2"]


# ── Reminder buffer ──────────────────────────────────────────────────

def test_fired_since_after_restart_and_new_tab():
    from backend.core.scheduler import Scheduler
    s = Scheduler()
    s.fire_notification("Reminder", "call mom")
    assert [n["title"] for n in s.get_fired_since(-1)["items"]] == ["Reminder"]  # fresh tab sees recent
    assert len(s.get_fired_since(57)["items"]) == 1  # client cursor from before a restart


# ── Gmail sync ───────────────────────────────────────────────────────

class _NotFound(Exception):
    resp = types.SimpleNamespace(status=404)


@pytest.fixture
def gmail(monkeypatch):
    from backend.core import gmail_service, gmail_store
    store = {"hid": "5"}
    monkeypatch.setattr(gmail_store, "get_history_id", lambda a: store["hid"])
    monkeypatch.setattr(gmail_store, "set_history_id", lambda a, h: store.__setitem__("hid", h))
    monkeypatch.setattr(gmail_service, "get_profile", lambda a: {"historyId": "900"})
    return gmail_service, store


def test_gmail_404_message_does_not_pin_cursor(gmail, monkeypatch):
    gs, store = gmail
    from backend.core.scheduler import Scheduler
    monkeypatch.setattr(gs, "get_history", lambda h, account: {
        "historyId": "10", "history": [{"messagesAdded": [{"message": {"id": "gone"}}, {"message": {"id": "d"}}]}]})

    def get_message(mid, **_k):
        if mid == "gone":
            raise _NotFound("HttpError 404")
        return {"labelIds": ["DRAFT"], "payload": {"headers": []}}
    monkeypatch.setattr(gs, "get_message", get_message)
    s = Scheduler()
    fired = []
    monkeypatch.setattr(s, "fire_notification", lambda *a, **k: fired.append(a))
    s._sync_gmail_account("agent")
    assert store["hid"] == "10" and fired == []  # 404 counted done, draft not alerted


def test_gmail_expired_history_resumes_from_profile(gmail, monkeypatch):
    gs, store = gmail
    from backend.core.scheduler import Scheduler

    def expired(*_a, **_k):
        raise Exception("HttpError 404 historyId too old")
    monkeypatch.setattr(gs, "get_history", expired)
    monkeypatch.setattr(gs, "list_messages", lambda **_k: {"messages": []})
    Scheduler()._sync_gmail_account("agent")
    assert store["hid"] == "900"


def test_get_history_follows_pages(monkeypatch):
    from backend.core import gmail_service
    pages = {None: {"history": [{"id": 1}], "nextPageToken": "p2", "historyId": "7"},
             "p2": {"history": [{"id": 2}], "historyId": "8"}}

    class Req:
        def __init__(self, k): self.k = k
        def execute(self): return pages[self.k.get("pageToken")]
    hist = types.SimpleNamespace(list=lambda **k: Req(k))
    svc = types.SimpleNamespace(users=lambda: types.SimpleNamespace(history=lambda: hist))
    monkeypatch.setattr(gmail_service, "get_gmail_service", lambda a: svc)
    out = gmail_service.get_history("1", account="agent")
    assert out == {"history": [{"id": 1}, {"id": 2}], "historyId": "8"}


# ── Digest: at most once ─────────────────────────────────────────────

def test_digest_timeout_is_not_resent(monkeypatch):
    from datetime import datetime, timedelta
    from backend.core import planner_digest as pd
    state = {}
    monkeypatch.setattr(pd, "_digest_cfg", lambda: {"enabled": True, "to": "a@b.c", "morning": "07:00", "evening": "23:59"})
    monkeypatch.setattr(pd, "_load_state", lambda: state)
    monkeypatch.setattr(pd, "_save_state", lambda s: None)
    calls = []

    def boom(*_a, **_k):
        calls.append(1)
        raise TimeoutError("read timed out")
    monkeypatch.setattr(pd, "send_digest", boom)
    now = datetime(2026, 12, 29, 8, 0)
    pd.maybe_send_digests(now)
    pd.maybe_send_digests(now + timedelta(hours=2))
    assert len(calls) == 1


def test_telegram_poller_retries_with_backoff_then_stops(monkeypatch):
    import asyncio
    from backend.telegram import bot
    calls, sleeps = [], []

    async def flaky():
        calls.append(1)
        if len(calls) < 4:
            raise OSError("network down")

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(bot, "run_telegram_bot", flaky)
    monkeypatch.setattr(bot.asyncio, "sleep", fake_sleep)
    asyncio.run(bot.start_telegram_poller(max_delay=60))
    assert len(calls) == 4 and sleeps == [30.0, 60, 60]


def test_telegram_poller_cancel_is_not_retried(monkeypatch):
    import asyncio
    import pytest
    from backend.telegram import bot

    async def cancelled():
        raise asyncio.CancelledError

    monkeypatch.setattr(bot, "run_telegram_bot", cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(bot.start_telegram_poller())


def test_spawn_bg_holds_task_until_done():
    import asyncio
    from backend.api import chat

    async def main():
        gate = asyncio.Event()

        async def job():
            await gate.wait()
            return 7

        t = chat.spawn_bg(job())
        assert t in chat._BG_TASKS
        gate.set()
        assert await t == 7
        await asyncio.sleep(0)  # let the done-callback run
        assert t not in chat._BG_TASKS

    asyncio.run(main())
