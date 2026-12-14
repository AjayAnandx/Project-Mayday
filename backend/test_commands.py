"""A4 leftovers: focus_mode_on, open_prep, the desktop command queue and the sensor agent's side of it."""
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.brain import commands as cm, proactive as pr, sensor_agent as sa
from backend.core import file_policy
from backend.test_brain_proactive import NOON, cand, env  # noqa: F401  (env: shared autouse fixture)


@pytest.fixture(autouse=True)
def clean_queue():
    cm._q.clear()
    yield
    cm._q.clear()


@pytest.fixture
def allow_files(monkeypatch):
    """The file policy is tested elsewhere; here every path is allowed so the extension rules are what we see."""
    monkeypatch.setattr(file_policy, "check", lambda p, op, cfg=None: file_policy.Decision(file_policy.ALLOW))


# ── what may be opened ───────────────────────────────────────────────────────

@pytest.mark.parametrize("bad", ["", "javascript:alert(1)", "file:///C:/Windows/system32/calc.exe", "ms-settings:privacy",
                                 "https://", "C:\\x\\run.exe", "notes.bat", "x.lnk"])
def test_refuses_anything_that_is_not_a_page_or_a_document(bad, allow_files):
    with pytest.raises(ValueError):
        cm.validate_open(bad)


def test_opens_web_pages_and_documents_that_exist(tmp_path, allow_files):
    pdf = tmp_path / "prep.pdf"
    pdf.write_bytes(b"%PDF")
    assert cm.validate_open("https://example.com/deck") == "https://example.com/deck"
    assert cm.validate_open(str(pdf)) == str(pdf.resolve())
    with pytest.raises(ValueError, match="not found"):
        cm.validate_open(str(tmp_path / "missing.pdf"))


def test_the_file_policy_still_applies(tmp_path, monkeypatch):
    f = tmp_path / "secret.txt"
    f.write_text("x")
    monkeypatch.setattr(file_policy, "check", lambda p, op, cfg=None: file_policy.Decision(file_policy.DENY, "protected"))
    with pytest.raises(ValueError, match="protected"):
        cm.validate_open(str(f))


def test_the_queue_hands_each_command_out_once_and_drops_stale_ones():
    cm.enqueue_open("https://example.com/a")
    old = cm.enqueue_open("https://example.com/b")
    old["ts"] -= cm.TTL_S + 5
    [got] = cm.drain()
    assert got["target"] == "https://example.com/a" and set(got) == {"id", "kind", "target"}
    assert cm.drain() == []


# ── the actions ──────────────────────────────────────────────────────────────

def test_open_prep_queues_a_command_and_is_logged(env, allow_files):
    res = pr.execute("open_prep", {"target": "https://example.com/pack"}, mode="nudge", why="prep", evidence=[])
    assert res["type"] == "open_prep" and [c["target"] for c in cm.drain()] == ["https://example.com/pack"]
    assert pr.undo(res["id"])                          # nothing to take back, but the log entry closes cleanly


def test_open_prep_with_a_bad_target_fails_and_queues_nothing(env):
    with pytest.raises(ValueError):
        pr.execute("open_prep", {"target": "javascript:1"}, mode="nudge", why="x", evidence=[])
    assert cm.drain() == []


def test_focus_mode_holds_toasts_but_not_urgent_ones_and_undo_ends_it(env):
    assert pr.submit(cand(dedupe="a"), NOON)["decision"] == "deliver"
    res = pr.execute("focus_mode_on", {"minutes": 30}, mode="nudge", why="deep work", evidence=[])
    assert cm.muted_until() is not None
    held = pr.submit(cand(dedupe="b"), NOON)
    assert held["decision"] == "defer" and held["reason"] == "focus mode is on"
    assert pr.submit(cand(dedupe="c", urgency="urgent"), NOON)["decision"] == "deliver"
    assert pr.undo(res["id"]) and cm.muted_until() is None
    assert pr.submit(cand(dedupe="d"), NOON)["decision"] == "deliver"


def test_focus_minutes_are_clamped_and_an_expired_mute_is_off(env):
    from datetime import datetime, timedelta, timezone
    r = cm.set_mute(100000)
    assert datetime.fromisoformat(r["until"]) - datetime.now(timezone.utc) < timedelta(hours=4, minutes=1)
    cm.set_mute(1, now=datetime.now(timezone.utc) - timedelta(hours=1))        # ends in the past
    assert cm.muted_until() is None


def test_neither_action_may_become_autonomous_by_mistake():
    assert pr.ACTIONS["focus_mode_on"]["internal"] and pr.ACTIONS["open_prep"]["risk"] <= 0.1
    assert "gmail_send" in pr.NEVER_AUTONOMOUS


# ── endpoint and agent ───────────────────────────────────────────────────────

def test_the_commands_endpoint_needs_the_sensor_token(env, monkeypatch, tmp_path, allow_files):
    import backend.api.brain as api
    monkeypatch.setattr(api, "SENSOR_TOKEN_FILE", tmp_path / "tok")
    app = FastAPI()
    app.include_router(api.router)
    c = TestClient(app)
    cm.enqueue_open("https://example.com/x")
    assert c.get("/api/brain/sensor/commands").status_code == 401
    assert c.get("/api/brain/sensor/commands", headers={"X-Brain-Token": "wrong"}).status_code == 401
    assert cm._q                                           # a refused request takes nothing
    got = c.get("/api/brain/sensor/commands", headers={"X-Brain-Token": api.ensure_sensor_token()}).json()
    assert [x["target"] for x in got["commands"]] == ["https://example.com/x"] and not cm._q


def test_the_agent_opens_pages_and_documents_only_and_trusts_nothing(tmp_path):
    opened = []
    opener = lambda t: opened.append(t) or True        # webbrowser.open reports success with a bool
    pdf, exe = tmp_path / "a.pdf", tmp_path / "a.exe"
    pdf.write_bytes(b"x")
    exe.write_bytes(b"x")
    assert sa.run_command({"kind": "open", "target": "https://example.com"}, opener=opener)
    assert sa.run_command({"kind": "open", "target": str(pdf)}, opener=opener)
    assert not sa.run_command({"kind": "open", "target": str(exe)}, opener=opener)           # not a document
    assert not sa.run_command({"kind": "open", "target": str(tmp_path / "gone.pdf")}, opener=opener)
    assert not sa.run_command({"kind": "open", "target": "javascript:alert(1)"}, opener=opener)
    assert not sa.run_command({"kind": "shell", "target": "calc"}, opener=opener)
    assert opened == ["https://example.com", str(pdf)]


def test_both_extension_lists_match():
    assert sa.OPEN_EXT == cm.OPEN_EXT                      # the agent keeps its own copy: they must not drift
