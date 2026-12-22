from datetime import datetime

from backend.core.planner_parse import parse_quick_add

NOW = datetime(2026, 12, 16, 10, 0)  # a Wednesday


def _due(text):
    out = parse_quick_add(text, now=NOW)
    return out.get("due_at") or out.get("start_at")


def test_relative_dates():
    assert _due("call mom tomorrow 3pm").startswith("2026-12-17T15:00")
    assert _due("pay rent next fri").startswith("2026-12-25")
    assert _due("renew passport in 2 weeks").startswith("2026-12-30")


def test_no_date_and_garbage_do_not_crash():
    assert _due("buy milk") is None
    assert parse_quick_add("", now=NOW)["kind"] == "task"
    parse_quick_add("!!! ### ~~ 99:99 for xyz", now=NOW)


def test_priority_and_tags():
    out = parse_quick_add("ship report p1 #work", now=NOW)
    assert out["priority"] == 1 and out["tags"] == ["work"]
