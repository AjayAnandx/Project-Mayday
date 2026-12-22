from datetime import datetime

from backend.core import recurrence as rec


def dt(s):
    return datetime.fromisoformat(s)


def test_normalize_legacy_biweekly():
    r = rec.normalize_rule({"pattern": "biweekly", "end_date": "2026-12-31"})
    assert r["freq"] == "weekly" and r["interval"] == 2 and r["until"] == "2026-12-31"


def test_normalize_invalid_returns_none():
    assert rec.normalize_rule(None) is None
    assert rec.normalize_rule({"freq": "hourly"}) is None


def test_weekdays_skip_weekend():
    r = rec.normalize_rule({"freq": "weekdays"})
    fri = dt("2026-11-20T09:00")  # Friday
    assert rec.next_occurrence(fri, r) == dt("2026-11-23T09:00")  # Monday


def test_weekly_byweekday_interval_wraps():
    r = rec.normalize_rule({"freq": "weekly", "interval": 2, "byweekday": [0, 2]})
    wed = dt("2026-11-18T10:00")
    assert rec.next_occurrence(wed, r) == dt("2026-11-30T10:00")  # Monday two weeks on
    mon = dt("2026-11-16T10:00")
    assert rec.next_occurrence(mon, r) == dt("2026-11-18T10:00")


def test_monthly_clamps_short_months():
    r = rec.normalize_rule({"freq": "monthly"})
    assert rec.next_occurrence(dt("2026-01-31T08:00"), r) == dt("2026-02-28T08:00")


def test_monthly_bymonthday_restores_day():
    r = rec.normalize_rule({"freq": "monthly", "bymonthday": 31})
    assert rec.next_occurrence(dt("2026-02-28T08:00"), r) == dt("2026-03-31T08:00")


def test_occurrences_respect_count_and_until():
    r = rec.normalize_rule({"freq": "daily", "count": 3})
    occ = rec.occurrences(dt("2026-11-01T09:00"), r, dt("2026-11-01T00:00"), dt("2026-11-30T00:00"))
    assert len(occ) == 3
    r2 = rec.normalize_rule({"freq": "daily", "until": "2026-11-05"})
    occ2 = rec.occurrences(dt("2026-11-01T09:00"), r2, dt("2026-11-01T00:00"), dt("2026-11-30T00:00"))
    assert occ2[-1].date().isoformat() == "2026-11-05"


def test_old_daily_series_still_expands():
    # anchored > 1000 days back: the old walk hit MAX_EXPANSION before the window and returned []
    r = rec.normalize_rule({"freq": "daily"})
    occ = rec.occurrences(dt("2020-01-01T07:00"), r, dt("2026-12-20T00:00"), dt("2026-12-21T23:59"))
    assert occ == [dt("2026-12-20T07:00"), dt("2026-12-21T07:00")]


def test_old_weekday_series_still_expands():
    r = rec.normalize_rule({"freq": "weekdays"})
    occ = rec.occurrences(dt("2019-01-07T09:00"), r, dt("2026-12-19T00:00"), dt("2026-12-22T23:59"))  # Sat..Tue
    assert [o.date().isoformat() for o in occ] == ["2026-12-21", "2026-12-22"]


def test_monthly_without_bymonthday_does_not_drift():
    r = rec.normalize_rule({"freq": "monthly"})
    occ = rec.occurrences(dt("2026-01-31T08:00"), r, dt("2026-01-01T00:00"), dt("2026-04-30T23:59"))
    assert [o.day for o in occ] == [31, 28, 31, 30]


def test_occurrences_expand_before_range_filter():
    # series anchored long before the window still yields in-window instances
    r = rec.normalize_rule({"freq": "weekly"})
    occ = rec.occurrences(dt("2026-01-05T10:00"), r, dt("2026-11-16T00:00"), dt("2026-11-22T23:59"))
    assert occ == [dt("2026-11-16T10:00")]


def test_advance_fast_forwards_past_instances():
    r = rec.normalize_rule({"freq": "daily"})
    nxt = rec.advance(dt("2026-11-01T09:00"), r, completed_at=dt("2026-11-18T12:00"))
    assert nxt == dt("2026-11-18T09:00")


def test_advance_from_completion():
    r = rec.normalize_rule({"freq": "daily", "interval": 3, "repeat_from": "completion"})
    nxt = rec.advance(dt("2026-11-01T09:00"), r, completed_at=dt("2026-11-10T18:30"))
    assert nxt == dt("2026-11-13T09:00")


def test_advance_ends_series():
    r = rec.normalize_rule({"freq": "daily", "count": 2})
    assert rec.advance(dt("2026-11-01T09:00"), r, done_count=1) is None


def test_describe():
    assert rec.describe({"freq": "weekly", "byweekday": [0, 4]}) == "every week on Mon, Fri"


def test_yearly_leap_day_returns_on_leap_years():
    from datetime import datetime
    from backend.core import recurrence as rec
    r = rec.pin_day(rec.normalize_rule({"freq": "yearly"}), datetime(2028, 2, 29))
    d, seen = datetime(2028, 2, 29), []
    for _ in range(4):
        d = rec.advance(d, r)
        seen.append(d.date().isoformat())
    assert seen == ["2029-02-28", "2030-02-28", "2031-02-28", "2032-02-29"]


def test_legacy_unpinned_monthly_keeps_day_31_and_caps_history(tmp_path):
    from backend.core.planner_store import PlannerStore, KEEP_COMPLETIONS
    s = PlannerStore(base_dir=tmp_path, migrate=False)
    s._items["i1"] = {"id": "i1", "title": "rent", "kind": "task", "status": "open", "due_at": "2027-01-31",
                      "recurrence": {"freq": "monthly", "interval": 1}, "completions": [{"at": "x"}] * KEEP_COMPLETIONS,
                      "tags": [], "checklist": []}
    s.complete_item("i1")
    s.complete_item("i1")
    it = s.get_item("i1")
    assert it["due_at"] == "2027-03-31"          # Jan 31 -> Feb 28 -> Mar 31, not Mar 28
    assert len(it["completions"]) == KEEP_COMPLETIONS and it["done_count"] == KEEP_COMPLETIONS + 2
