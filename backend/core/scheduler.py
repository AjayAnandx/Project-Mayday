import asyncio
import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)


def _utcnow():
    return datetime.now(timezone.utc)


def _is_not_found(e: Exception) -> bool:
    status = getattr(getattr(e, "resp", None), "status", None)  # googleapiclient HttpError
    return str(status) == "404" or "404" in str(e)


def _today_str():
    return _utcnow().strftime("%Y-%m-%d")


REMINDERS_PATH = Path(__file__).resolve().parent.parent.parent / "reminders.json"  # legacy; migrated into the planner
BROADCAST_KEEP = 200  # notifications kept for multi-client polling
RECENT_ON_OPEN_S = 600  # a newly opened tab (since=-1) still gets notifications fired this recently


def _hhmm(value: str | None) -> str:
    if not value or len(value) < 16:
        return ""
    return datetime.fromisoformat(value).strftime("%I:%M %p").lstrip("0")


def build_planner_notification(alert: dict) -> dict:
    """Turn a PlannerStore alert into the UI notification payload."""
    item = alert["item"]
    kind, reason, title = item["kind"], alert["reason"], item["title"]
    person = (alert.get("person") or {}).get("name", "")
    actions = ["done", "snooze"]
    if reason == "reminder" and kind == "event":
        head, cat, actions = "Upcoming event", "event_reminder", ["snooze"]
        when = _hhmm(alert.get("occurrence"))
        body = f"{title}" + (f" at {when}" if when else "")
    elif reason == "reminder" and kind == "reminder":
        head, cat, body = "Reminder", "custom_reminder", title
    elif reason == "reminder":
        head, cat, body = "Task due", "task_due", title
    elif reason == "overdue":
        head, cat, body = "Overdue", "todo_overdue", f"{title} was due {item.get('due_at', '')[:10]}"
    elif reason == "due_today":
        head, cat, body = "Due today", "task_due", title
    elif reason == "follow_up":
        head, cat = f"Follow up with {person or 'them'}", "follow_up"
        body = f"Still waiting on: {title}"
    else:  # snooze
        head, cat, body = "Snoozed reminder", "custom_reminder", title
    return {
        "type": "notification",
        "id": alert["key"],
        "title": head,
        "body": body,
        "category": cat,
        "item_id": item["id"],
        "item_kind": kind,
        "actions": actions,
        "action": {"page": "planner"},
    }


def _auto_draft_nudge(item_id: str) -> bool:
    """Draft (never send) a follow-up email for a waiting item. True if drafted."""
    try:
        # Through the ledger (A4): the draft shows up in "What Mayday did" with a reason and an Undo that deletes it.
        from backend.brain.proactive import execute
        execute("planner_nudge_draft", {"item_id": item_id, "automatic": True}, mode="silent_prep",
                why="A follow-up on a waiting-on item was due, so Mayday drafted a polite chase (never sent).",
                evidence=[f"p:{item_id}"])
        return True
    except ValueError:
        return False            # nothing was drafted (recently chased, no email saved...): not an error
    except Exception as e:
        logger.warning("auto nudge draft failed for %s: %s", item_id, e)
        return False


class Scheduler:
    def __init__(self):
        self._seen_gmail: set[str] = set()
        self._queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=BROADCAST_KEEP)  # bounded: nobody may be reading
        self._queue_loop: asyncio.AbstractEventLoop | None = None  # set by the /ws reader
        self._lock = threading.Lock()
        self._fired_notifications: list[dict] = []   # legacy drain-on-read buffer
        self._broadcast: list[tuple[int, dict, float]] = []  # (seq, notification, fired_at) for multi-client reads
        self._seq = 0
        self._last_poll: float | None = None          # monotonic time of the last UI poll (see ui_reachable)

    # ── reminder API (backed by the Planner store; kind="reminder") ──────────
    @staticmethod
    def _planner():
        from backend.core.planner_store import get_planner
        return get_planner()

    def add_reminder(self, message: str, datetime_str: str) -> tuple[str, bool, str]:
        """Create a reminder at local time `datetime_str`. Past times move to now+1min.

        Returns (id, adjusted, stored_local_time)."""
        from backend.core.planner_store import norm_time, now_local
        adjusted = False
        try:
            normalized = norm_time(datetime_str)
            when = datetime.fromisoformat(normalized)
            if len(normalized) == 10:
                when = when.replace(hour=9)  # date-only reminder → 09:00
        except (ValueError, TypeError):
            when, adjusted = now_local(), True
        if when < now_local():
            when, adjusted = now_local() + timedelta(minutes=1), True
        stored = when.strftime("%Y-%m-%dT%H:%M")
        item = self._planner().create_item(message, kind="reminder", due_at=stored,
                                           source={"type": "reminder_api"})
        return item["id"], adjusted, stored

    def list_reminders(self) -> list[dict]:
        from backend.core.planner_store import now_local
        now = now_local().strftime("%Y-%m-%dT%H:%M")
        out = []
        for it in self._planner().list_items("all", kinds=("reminder",)):
            if (it.get("due_at") or "") >= now[: len(it.get("due_at") or "")]:
                out.append({"id": it["id"], "message": it["title"], "datetime": it["due_at"],
                            "created_at": it["created_at"], "fired": False})
        return out

    def delete_reminder(self, reminder_id: str) -> bool:
        item = self._planner().get_item(reminder_id)
        if not item or item["kind"] != "reminder":
            return False
        return self._planner().delete_item(reminder_id)

    # ── delivery ─────────────────────────────────────────────────────────────
    def get_queue(self) -> asyncio.Queue:
        self._queue_loop = asyncio.get_running_loop()
        return self._queue

    def get_fired_notifications(self) -> list[dict]:
        with self._lock:
            result = list(self._fired_notifications)
            self._fired_notifications.clear()
            return result

    def get_fired_since(self, since: int | None) -> dict:
        """Broadcast read: every client sees every notification newer than `since`.

        A client starts with since=-1 (or omitted) to learn the current cursor
        without replaying history, then polls with the returned `seq`.
        """
        with self._lock:
            if since is None or since < 0:
                # a tab opened just after a reminder fired still sees it (recent items only, no old history)
                cutoff = time.time() - RECENT_ON_OPEN_S
                return {"seq": self._seq, "items": [n for s, n, t in self._broadcast if t >= cutoff]}
            if since > self._seq:
                since = 0  # the server restarted (seq reset): the client's cursor is from before; send all buffered
            return {"seq": self._seq, "items": [n for s, n, _t in self._broadcast if s > since]}

    def note_poll(self) -> float | None:
        """A UI asked for notifications. Returns seconds since the previous poll (None = first ever)."""
        now = time.monotonic()
        with self._lock:
            prev, self._last_poll = self._last_poll, now
        return None if prev is None else now - prev

    def ui_reachable(self, window_s: float) -> bool:
        """Is some Mayday window polling? Every open tab polls every 3 s (a hidden one about once a
        minute), so a toast fired when nobody has polled recently would be lost."""
        with self._lock:
            last = self._last_poll
        return last is not None and time.monotonic() - last <= window_s

    def _deliver(self, n: dict):
        """Single delivery path: broadcast log (multi-tab UI) + legacy drain buffer + WS queue."""
        with self._lock:
            self._seq += 1
            self._broadcast.append((self._seq, n, time.time()))
            del self._broadcast[:-BROADCAST_KEEP]
            self._fired_notifications.append(n)
            del self._fired_notifications[:-BROADCAST_KEEP]  # the UI polls _broadcast; this list may never be drained
        loop = self._queue_loop
        if loop is not None and not loop.is_closed():
            # _deliver also runs on worker threads (Telegram, voice); asyncio.Queue is loop-only
            loop.call_soon_threadsafe(self._put_queue, n)

    def _put_queue(self, n: dict):
        try:
            self._queue.put_nowait(n)
        except asyncio.QueueFull:
            pass

    def fire_notification(self, title: str, body: str, category: str = "event_reminder", action_page: str = "chat",
                          extra: dict | None = None):
        self._deliver({**(extra or {}),
            "type": "notification",
            "id": f"immediate_{uuid.uuid4().hex[:8]}",
            "title": title,
            "body": body,
            "category": category,
            "action": {"page": action_page},
        })

    async def run(self):
        logger.info("Scheduler started")
        while True:
            await self._check_planner()
            await self._check_digest()
            await self._check_gmail()
            await self._check_commute()
            await self._check_brain()
            await asyncio.sleep(60)

    async def _check_brain(self):
        """Brain V2 P6: nightly consolidation + weekly persona (each at most once)."""
        try:
            from backend.brain.reflection import maybe_reflect
            await asyncio.get_running_loop().run_in_executor(None, maybe_reflect)
        except Exception as e:
            logger.exception("Scheduler _check_brain error: %s", e)

    # ── planner alerts ───────────────────────────────────────────────────────
    async def _check_planner(self):
        try:
            planner = self._planner()
            for alert in planner.pending_alerts():
                n = build_planner_notification(alert)
                # mark first: a failed save must not re-deliver (or re-draft) the same alert every minute
                planner.mark_fired(alert["key"])
                if alert["reason"] == "follow_up":
                    drafted = await asyncio.get_running_loop().run_in_executor(
                        None, _auto_draft_nudge, alert["item"]["id"])
                    if drafted:
                        n["body"] += " — a polite follow-up draft is waiting in Gmail for your approval."
                self._deliver(n)
                try:
                    from backend.brain.watch import note
                    note("planner", "planner_alert", f"{str(alert['reason']).replace('_', ' ')}: {alert['item'].get('title', '')}",
                         reason="you were notified", ref=alert["key"])
                except Exception:
                    pass
        except Exception as e:
            logger.exception("Scheduler _check_planner error: %s", e)

    async def _check_digest(self):
        try:
            from backend.core.planner_digest import maybe_send_digests
            await asyncio.get_running_loop().run_in_executor(None, maybe_send_digests)
        except Exception as e:
            logger.exception("Scheduler _check_digest error: %s", e)

    async def _check_gmail(self):
        """Poll the dedicated Mayday mailbox (60s, history.list incremental sync).

        Skips silently when gmail is disabled or not connected (no token).
        Survives historyId expiry via unread-list fallback. Leaves UNREAD set
        until the user reads via gmail_read + gmail_modify.
        """
        try:
            from backend.core.config import load_config
            cfg = load_config().get("gmail", {}) or {}
        except Exception:
            return
        if not cfg.get("enabled", True):
            return
        account = (cfg.get("account") or "agent").strip() or "agent"
        try:
            from backend.core import mailboxes
            accounts = ([a["id"] for a in mailboxes.accounts() if a.get("enabled", True)]
                        if account == "both" else ["agent"])
        except Exception as e:
            logger.warning("Scheduler mailbox registry unreadable: %s", e)
            accounts = ["agent", "user"] if account == "both" else ["agent"]
        try:
            from backend.core import gmail_store
            from backend.core.gmail_service import NeedsOAuth
        except Exception as e:
            logger.warning("Scheduler _check_gmail import failed: %s", e)
            return
        loop = asyncio.get_running_loop()
        for acct in accounts:
            try:
                await loop.run_in_executor(None, self._sync_gmail_account, acct)
            except Exception as e:
                logger.warning("Scheduler _check_gmail(%s) error: %s", acct, e)
        try:   # reply-owed chips, they-owe waiting items, retry of failed messages (FRD FR-R, NFR-R2)
            from backend.brain.watch import threads
            await loop.run_in_executor(None, threads.scan)
        except Exception as e:
            logger.warning("Scheduler mail owed scan error: %s", e)

    def _sync_gmail_account(self, account: str) -> None:
        from backend.core import gmail_store
        from backend.core.gmail_service import (
            NeedsOAuth, get_history, get_message, get_profile, list_messages,
        )
        try:
            last = gmail_store.get_history_id(account)
            if last is None:
                prof = get_profile(account)
                if prof.get("historyId"):
                    gmail_store.set_history_id(account, str(prof["historyId"]))
                # Agent slot owns the stored agent_email; a user-slot sync must
                # never overwrite it with the personal address.
                if account == "agent" and prof.get("emailAddress"):
                    gmail_store.set_agent_email(prof["emailAddress"])
                return
            try:
                hist = get_history(last, account=account)
            except Exception as e:
                if "404" not in str(e):
                    raise
                # historyId expired — fallback to unread scan, then resume incremental sync from now
                prof = get_profile(account)
                data = list_messages(query="is:unread", max_results=20, account=account)
                for m in data.get("messages", []) or []:
                    self._notify_gmail_message(account, m["id"],
                                               lambda mid: get_message(mid, fmt="metadata", account=account))
                if prof.get("historyId"):
                    gmail_store.set_history_id(account, str(prof["historyId"]))
                return
            all_ok = True
            for rec in hist.get("history", []) or []:
                for added in rec.get("messagesAdded", []) or []:
                    mid = (added.get("message", {}) or {}).get("id", "")
                    if not mid:
                        continue
                    all_ok &= self._notify_gmail_message(account, mid,
                                                         lambda m, _a=account: get_message(m, fmt="metadata", account=_a))
            # a failed fetch keeps the old historyId, so the next sync retries it (seen ones are skipped)
            if all_ok and hist.get("historyId"):
                gmail_store.set_history_id(account, str(hist["historyId"]))
            self._mailbox_status(account, "ok")
        except NeedsOAuth as e:
            # never connected: stay quiet; connected once but the token died: say so, once (FR-A7)
            from backend.core.gmail_service import get_token_path
            if get_token_path(account).exists():
                if self._mailbox_status(account, "needs_reconnect"):
                    logger.warning("Gmail mailbox %s needs reconnecting: %s", account, e)
                    self.fire_notification("Reconnect mailbox", f"Gmail sign-in for '{account}' expired. "
                                           "Reconnect it from the Dashboard.", category="email", action_page="dashboard")
            else:
                self._mailbox_status(account, "not_connected")
        except Exception as e:
            logger.warning("Gmail sync(%s) failed: %s", account, e)

    @staticmethod
    def _mailbox_status(account: str, status: str) -> bool:
        """Record a mailbox's sync status; True only when it changed. Never raises."""
        try:
            from backend.core import mailboxes
            return mailboxes.set_status(account, status)
        except Exception as e:
            logger.debug("mailbox status not recorded: %s", e)
            return False

    def _notify_gmail_message(self, account: str, message_id: str, fetch) -> bool:
        """False only when the fetch failed (the caller then retries this message later)."""
        key = f"gmail:{account}:{message_id}"
        if key in self._seen_gmail:
            return True
        try:
            meta = fetch(message_id)
        except Exception as e:
            if _is_not_found(e):
                return True  # deleted since history listed it: done, must not pin the cursor forever
            logger.warning("Gmail metadata fetch failed for %s: %s", message_id, e)
            return False
        if len(self._seen_gmail) > 5000:   # in-memory only; old ids no longer come back from history
            self._seen_gmail.clear()
        self._seen_gmail.add(key)
        hdrs = {h.get("name", ""): h.get("value", "")
                for h in ((meta.get("payload", {}) or {}).get("headers", []) or [])}
        frm, subject = hdrs.get("From", "?"), hdrs.get("Subject", "(no subject)")
        tid = meta.get("threadId", "")
        labels = set(meta.get("labelIds") or [])
        if "DRAFT" in labels and "SENT" not in labels:
            return True  # unsent draft: not inbound mail, and not a reply yet
        if "SENT" in labels:
            # the user's own sent mail: no "New Email" alert, no urgency signal; it only updates thread state
            try:
                from backend.brain.watch import on_email
                on_email(account, message_id)
            except Exception as e:
                logger.debug("watch hook failed: %s", e)
            return True
        self.fire_notification("New Email", f"{frm}: {subject}",
                               category="email", action_page="chat")
        # Brain V3 P8: urgent-message signal (sender identity reduced to "known"/"unknown").
        try:
            from backend.brain.signals import publish
            from backend.brain.timing import important_senders, urgency
            score, reasons = urgency(frm, subject, meta.get("snippet", ""), important_senders())
            if score >= 0.6:
                publish("urgent_message", "backend", {"channel": "gmail", "account": account,
                                                      "score": round(score, 2), "reasons": reasons},
                        subject=message_id)
        except Exception as e:
            logger.debug("urgency scoring failed: %s", e)
        # Emails are not written to the knowledge graph (Brain V2): they live in
        # Gmail + the operation log, and as graph nodes they were 1 in 5 nodes of
        # pure retrieval noise. tid/account stay for the op-log/notification.
        _ = (tid, account)
        try:
            from backend.core.operation_log import get_operation_log
            get_operation_log().record("create", "email", message_id, subject)
        except Exception:
            pass
        # A1b: understand the mail (invite? proposed time? request?) and log one decision. Never raises.
        try:
            from backend.brain.watch import on_email
            on_email(account, message_id)
        except Exception as e:
            logger.debug("watch hook failed: %s", e)
        return True

    async def _check_commute(self):
        """Commute guard: for events starting in ~15-45 min with a place-like
        destination, check live traffic from home and nudge when tight.
        Once per event. Silent when Maps is off/keyless."""
        try:
            from backend.core.config import load_config
            maps_cfg = load_config().get("maps", {}) or {}
        except Exception:
            return
        if not maps_cfg.get("enabled", True) or not (maps_cfg.get("api_key") or "").strip():
            return
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, self._sync_commute)
        except Exception as e:
            logger.warning("Scheduler _check_commute error: %s", e)

    def _sync_commute(self) -> None:
        import re
        from backend.core.data_store import get_store

        try:
            from backend.core.maps_service import (compute_route, fmt_duration,
                                                   resolve_point, search_places)
        except Exception as e:
            logger.warning("Commute guard maps import failed: %s", e)
            return
        try:
            from backend.core.location import resolve_location
            loc = resolve_location() or {}
        except Exception:
            loc = {}
        from datetime import datetime as _dt
        # planner event times are naive local wall-clock, so compare in local time, not UTC
        now = _dt.now().replace(microsecond=0)
        window_end = now + timedelta(minutes=45)
        try:
            events = get_store().list_events(start_date=now.isoformat(),
                                            end_date=window_end.isoformat())
        except Exception:
            return
        for ev in events:
            ev_id = ev.get("id", "")
            key = f"commute:{ev_id}"
            if key in self._seen_gmail:
                continue
            start = ev.get("start_time", "")
            try:
                start_dt = _dt.fromisoformat(start)
            except (TypeError, ValueError):
                continue
            if start_dt.tzinfo is not None:
                start_dt = start_dt.astimezone().replace(tzinfo=None)
            if not (now < start_dt <= window_end):
                continue
            text = f"{ev.get('title', '')} {ev.get('description', '')}".strip()
            dest = None
            m = re.search(r"\b(?:at|in|to|@)\s+([A-Z][\w\s&'\-.]{2,40})", text)
            if m:
                dest = m.group(1).strip()
            if not dest:
                continue
            try:
                o = resolve_point("home", loc.get("lat"), loc.get("lon"))
                hits = search_places(dest, o["lat"], o["lng"], max_results=1)
                if not hits or hits[0].get("lat") is None:
                    continue
                h = hits[0]
                d = {"lat": h["lat"], "lng": h["lng"], "label": h["name"]}
                r = compute_route(o, d, mode="drive")
                best = r.get("best", {}) or {}
                dur = best.get("duration_s")
                if dur is None:
                    continue
                leave_by = start_dt - timedelta(seconds=dur + 600)
                if now >= leave_by:
                    self._seen_gmail.add(key)
                    self.fire_notification(
                        "Leave now 🚗",
                        f"{ev.get('title', 'Event')} at {start[11:16]} — "
                        f"{fmt_duration(dur)} with traffic to {h['name']}.",
                        category="commute", action_page="chat")
                    try:
                        from backend.brain.watch import note
                        note("commute", "commute_tight", f"time to leave for {ev.get('title', 'an event')}",
                             reason="you were nudged", ref=key)
                    except Exception:
                        pass
                    try:
                        from backend.brain.signals import publish
                        static = best.get("static_duration_s") or dur
                        publish("traffic_delay", "backend",
                                {"travel_min": round(dur / 60), "delay_min": round(max(0, dur - static) / 60),
                                 "starts_in_min": round((start_dt - now).total_seconds() / 60)},
                                subject=ev_id)
                    except Exception:
                        pass
            except Exception as e:
                logger.warning("Commute check failed for event %s: %s", ev_id, e)
                continue


_scheduler: Scheduler | None = None


def get_scheduler() -> Scheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = Scheduler()
    return _scheduler
