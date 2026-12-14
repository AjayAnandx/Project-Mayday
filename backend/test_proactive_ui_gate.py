"""Fix 2: don't toast into the void. A suggestion waits until a Mayday window is polling, then is delivered."""
import threading
import time

import pytest

from backend.brain import proactive as pr
from backend.core.scheduler import Scheduler
from backend.test_brain_proactive import NOON, cand, env  # noqa: F401  (env is the shared autouse fixture)

_REAL_REACHABLE, _REAL_ON_POLL = pr._ui_reachable, pr.on_ui_poll   # conftest replaces both per test


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(time, "monotonic", c)
    return c


def test_scheduler_reachable_only_while_polled(clock):
    s = Scheduler()
    assert not s.ui_reachable(90)                      # nobody has polled since the backend started
    assert s.note_poll() is None                       # first poll ever
    assert s.ui_reachable(90)
    clock.t += 60
    assert s.ui_reachable(90)
    clock.t += 31
    assert not s.ui_reachable(90)                      # the last tab went away
    assert s.note_poll() == pytest.approx(91)          # ...and the gap is reported when one returns
    assert s.ui_reachable(90)


def test_gate_uses_the_scheduler_and_zero_disables_it(env, monkeypatch):
    class Sch:
        reachable = False

        def ui_reachable(self, w):
            return self.reachable
    sch = Sch()
    monkeypatch.setattr("backend.core.scheduler.get_scheduler", lambda: sch)
    env["settings"]["ui_presence_s"] = 90
    assert _REAL_REACHABLE() is False
    sch.reachable = True
    assert _REAL_REACHABLE() is True
    sch.reachable = False
    env["settings"]["ui_presence_s"] = 0
    assert _REAL_REACHABLE() is True                    # 0 = no gate


def test_no_window_defers_even_urgent_and_logs_nothing_shown(env, monkeypatch):
    monkeypatch.setattr(pr, "_ui_reachable", lambda: False)
    out = pr.submit(cand(), NOON)
    assert out["decision"] == "defer" and out["reason"] == "no Mayday window open"
    assert env["sched"].sent == []
    assert pr.submit(cand(urgency="urgent", text="Leave now"), NOON)["decision"] == "defer"
    from backend.memory.knowledge_graph import get_graph
    assert get_graph()._store._rows("SELECT COUNT(*) n FROM suggestions")[0]["n"] == 0   # nothing "shown"


def test_deferred_is_delivered_when_a_window_returns(env, monkeypatch):
    up = {"v": False}
    monkeypatch.setattr(pr, "_ui_reachable", lambda: up["v"])
    assert pr.submit(cand(), NOON)["decision"] == "defer"
    up["v"] = True
    assert len(pr.on_transition(NOON)) == 1 and len(env["sched"].sent) == 1   # pinned: not the real clock


def test_on_ui_poll_redelivers_only_after_a_gap_and_only_once_at_a_time(env, monkeypatch):
    ran, release = [], threading.Event()

    def slow_transition():
        ran.append(1)
        release.wait(2)
        return []
    monkeypatch.setattr(pr, "on_transition", slow_transition)
    env["settings"]["ui_presence_s"] = 90
    _REAL_ON_POLL(5.0)                                  # polled 5 s ago: the window never left
    time.sleep(0.1)
    assert ran == []
    _REAL_ON_POLL(300.0)                                # back after 5 min
    _REAL_ON_POLL(None)                                 # a second tab / first poll after restart, same moment
    time.sleep(0.2)
    assert ran == [1]                                   # the second call found one already running
    release.set()
    env["settings"]["ui_presence_s"] = 0
    time.sleep(0.2)
    _REAL_ON_POLL(300.0)
    time.sleep(0.1)
    assert ran == [1]                                   # gate disabled: no redelivery
