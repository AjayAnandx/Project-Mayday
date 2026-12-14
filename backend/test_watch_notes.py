"""A1b: the non-mail watchers. Each logs what reached Mayday and what happened to it, without changing behaviour."""
import asyncio
import re
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.brain.watch import inbox, note
from backend.brain.watch import notes as notes_mod


@pytest.fixture(autouse=True)
def _sqlite(monkeypatch):
    import backend.memory.knowledge_graph as kgmod
    base = kgmod.load_config()
    cfg = {**base, "memory": {**base["memory"], "backend": "sqlite"}}
    monkeypatch.setattr(kgmod, "load_config", lambda: cfg)
    monkeypatch.setattr(kgmod, "_graph", None)


def _rows():
    return sorted(inbox.recent(50), key=lambda r: r["ts"])


# ── the helper ───────────────────────────────────────────────────────────────

def test_note_logs_a_handled_event_with_its_compartment():
    ev = note("planner", "event_ended", "Dentist appointment has ended", reason="check-in scheduled", ref="ended:1")
    [row] = _rows()
    assert row["id"] == ev["id"] and row["decision"] == "handled" and row["reason"] == "check-in scheduled"
    assert row["source"] == "planner" and row["kind"] == "event_ended" and row["compartment"] == "health"


def test_the_same_ref_is_logged_once_and_no_ref_means_every_time():
    assert note("research", "research_done", "research done: x", ref="r1") is not None
    assert note("research", "research_done", "research done: x", ref="r1") is None
    note("dev", "dev_server_restarted", "site was unhealthy")
    note("dev", "dev_server_restarted", "site was unhealthy")
    assert len(_rows()) == 3


@pytest.mark.parametrize("cfg", [{"enabled": False}, {"others": False}])
def test_the_switches_turn_it_off(monkeypatch, cfg):
    monkeypatch.setattr(notes_mod, "load_config", lambda: {"brain": {"watch": cfg}})
    assert note("planner", "planner_alert", "due today: x", ref="k") is None and _rows() == []


def test_note_never_raises(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(inbox, "observe", boom)
    assert note("planner", "planner_alert", "x") is None


def test_day_line_and_route_count_handled_events():
    from backend.api import brain
    note("planner", "planner_alert", "due today: Pay rent", ref="a")
    note("research", "research_done", "research done: x", ref="b")
    got = TestClient(_app(brain)).get("/api/brain/watch").json()
    assert got["today"]["handled"] == 2 and "handled 2" in got["today"]["line"]
    assert {e["source"] for e in got["events"]} == {"planner", "research"}


def _app(brain):
    app = FastAPI()
    app.include_router(brain.router)
    return app


# ── the hooks ────────────────────────────────────────────────────────────────

def test_planner_alerts_are_logged_once_each():
    from backend.core.scheduler import Scheduler

    class FakePlanner:
        def __init__(self):
            self.fired = []

        def pending_alerts(self):
            return [{"reason": "due_today", "key": "k1", "item": {"id": "i1", "kind": "task", "title": "Pay rent"}}]

        def mark_fired(self, key):
            self.fired.append(key)
    fake = FakePlanner()
    sch = Scheduler()
    sch._planner = lambda: fake
    asyncio.run(sch._check_planner())
    asyncio.run(sch._check_planner())                                    # the same alert key again: one row
    [row] = _rows()
    assert row["kind"] == "planner_alert" and row["summary"] == "due today: Pay rent" and row["reason"] == "you were notified"
    assert fake.fired == ["k1", "k1"]


def test_the_follow_up_scan_logs_an_ended_event_once():
    from backend.brain import followups as fu
    from backend.core.planner_store import get_planner
    item = get_planner().create_item("Physics exam", kind="event", start_at="2026-11-26T09:00")
    assert fu.scan_planner(datetime(2026, 11, 27, 10, 0), force=True) == 1
    assert fu.scan_planner(datetime(2026, 11, 27, 10, 30), force=True) == 0
    [row] = _rows()
    assert row["kind"] == "event_ended" and row["summary"] == "Physics exam has ended" and row["ref"] == f"ended:{item['id']}"


def test_the_dev_monitor_logs_restarts_and_one_give_up_per_hour(monkeypatch):
    import backend.core.dev_monitor as dm

    class Runner:
        stopped = 0

        def stop(self):
            Runner.stopped += 1

        def exec_background(self, cmd):
            return {"pid": 1}

    class FakeRunner:
        @staticmethod
        def get_or_create(slug):
            return Runner()

    async def no_sleep(_):
        return None
    monkeypatch.setattr(dm, "ProjectRunner", FakeRunner)
    monkeypatch.setattr(dm.asyncio, "sleep", no_sleep)
    monkeypatch.setattr("backend.core.local_playwright.cdp_health_check", lambda url, timeout=0: {"status": "fail", "blank": True})
    mon = dm.DevMonitor(max_restarts=1)
    monkeypatch.setattr(mon, "_check_http", lambda url: (False, "refused"))
    mon.register("site", "http://localhost:5173", "npm run dev")
    info = mon._targets["site"]
    for _ in range(3):
        asyncio.run(mon._check_one("site", info))
    kinds = [r["kind"] for r in _rows()]
    assert kinds == ["dev_server_restarted", "dev_server_down"]           # the 3rd check in the same hour adds nothing
    assert [r["summary"] for r in _rows()] == ["site was unhealthy: restart attempt 1", "site is still down after 1 restarts"]


def test_a_finished_research_run_is_logged(monkeypatch):
    from backend.core import research_autopilot as ra
    import backend.core.research_report as rr
    import backend.core.research_store as rs
    monkeypatch.setattr(ra, "announce", lambda *a, **k: {"announced": True})
    monkeypatch.setattr(ra, "_report_path", lambda final: None)
    monkeypatch.setattr(rr, "voice_summary", lambda record, final: "summary")
    monkeypatch.setattr(rs, "get_research_store", lambda: type("S", (), {"_get_by_topic": lambda s, t: {"topic": t, "claims": []}})())
    assert ra.on_run_finished("solar panels", {"id": "run9", "status": "done", "brief": {}}) == {"announced": True}
    [row] = _rows()
    assert row["source"] == "research" and row["summary"] == "research done: solar panels" and row["ref"] == "run9"


def test_telegram_messages_are_logged_by_length_never_by_content():
    """The handler is async and wired to Telegram, so this guards the source: the note must not carry the text."""
    src = Path(__file__).resolve().parent.joinpath("telegram", "bot.py").read_text(encoding="utf-8")
    block = re.search(r'note\("telegram".*?reason="answered in chat"\)', src, re.S)
    assert block, "the Telegram watch hook is missing"
    assert "len(text)" in block.group(0) and "{text}" not in block.group(0) and "text[" not in block.group(0)
