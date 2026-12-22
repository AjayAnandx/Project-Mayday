import json
import re
import time

import pytest

from backend.core import file_confirm as fc


@pytest.fixture(autouse=True)
def _clean():
    fc.clear()
    yield
    fc.clear()


def _button_text(res: str) -> str:
    """What the card's "Yes, do it" button sends (it carries a code the model never sees)."""
    return re.search(r"Yes, confirm file op \w+ #\w+", json.loads(res)["ui"]["lang"]).group(0)


def _pid(res: str) -> str:
    """Pending id, approved by tapping the card's button."""
    fc.note_user_message(_button_text(res))
    return json.loads(res)["pending_id"]


def test_token_alone_is_not_approval():
    # The model sees the id in the tool result; passing it back without the user approving must fail.
    res = fc.request("delete", ["C:/x/a.txt"], "s")
    pid = json.loads(res)["pending_id"]
    assert not fc.consume(pid, "delete", ["C:/x/a.txt"])
    fc.note_user_message(f"Yes, confirm file op {pid}")  # a model-drawn button knows only the id
    assert not fc.consume(pid, "delete", ["C:/x/a.txt"])
    fc.note_user_message("yes")  # web chat: bare yes could come from a model-drawn chip
    assert not fc.consume(pid, "delete", ["C:/x/a.txt"])
    fc.note_user_message(_button_text(res))
    assert fc.consume(pid, "delete", ["C:/x/a.txt"])


def test_bare_yes_must_be_the_whole_message():
    res = fc.request("delete", ["C:/x/a.txt"], "s")
    pid = json.loads(res)["pending_id"]
    fc.note_user_message("yes, and what's the weather?", allow_bare_yes=True)
    assert not fc.consume(pid, "delete", ["C:/x/a.txt"])
    fc.note_user_message("Yes!", allow_bare_yes=True)
    assert fc.consume(pid, "delete", ["C:/x/a.txt"])


def test_code_must_come_with_its_own_op_id():
    res = fc.request("delete", ["C:/x/a.txt"], "s")
    pid = json.loads(res)["pending_id"]
    code = re.search(r"#(\w+)", json.loads(res)["ui"]["lang"]).group(1)
    fc.note_user_message(f"look at this: #{code}")  # code alone, not the card's phrase
    assert not fc.consume(pid, "delete", ["C:/x/a.txt"])


def test_code_never_in_what_the_model_reads():
    res = json.loads(fc.request("delete", ["a"], "s"))
    code = re.search(r"#(\w+)", res["ui"]["lang"]).group(1)
    assert code not in json.dumps({k: v for k, v in res.items() if k != "ui"})
    assert code not in res["ui"]["fallback_text"]


def test_bare_yes_only_where_model_cannot_draw_buttons():
    a = json.loads(fc.request("delete", ["a"], "s"))["pending_id"]
    fc.note_user_message("yes", allow_bare_yes=True)
    assert fc.consume(a, "delete", ["a"])
    a = json.loads(fc.request("delete", ["a"], "s"))["pending_id"]
    b = json.loads(fc.request("delete", ["b"], "s"))["pending_id"]
    fc.note_user_message("yes", allow_bare_yes=True)  # ambiguous: two waiting
    assert not fc.consume(a, "delete", ["a"]) and not fc.consume(b, "delete", ["b"])
    fc.cancel(b)
    fc.note_user_message("confirm", allow_bare_yes=True)  # phase-approval word, not a file approval
    assert not fc.consume(a, "delete", ["a"])


def test_cancel_message_drops_op():
    res = fc.request("delete", ["a"], "s")
    pid = json.loads(res)["pending_id"]
    fc.note_user_message(f"Cancel file op {pid}")
    fc.note_user_message(_button_text(res))
    assert not fc.consume(pid, "delete", ["a"])


def test_request_returns_pending_with_ui():
    d = json.loads(fc.request("delete", ["C:/x/a.txt"], "Delete a.txt?"))
    assert d["status"] == "needs_confirmation" and d["uncacheable"]
    assert d["ui"]["lang"] and "confirm file op" in d["ui"]["lang"]


def test_consume_matches_exact_op_and_paths_once():
    pid = _pid(fc.request("delete", ["C:/x/a.txt"], "s"))
    assert fc.consume(pid, "delete", ["C:/x/a.txt"])
    assert not fc.consume(pid, "delete", ["C:/x/a.txt"])  # single use


def test_token_for_other_path_or_op_rejected():
    pid = _pid(fc.request("delete", ["C:/x/a.txt"], "s"))
    assert not fc.consume(pid, "delete", ["C:/x/b.txt"])
    assert not fc.consume(pid, "move", ["C:/x/a.txt"])
    assert fc.consume(pid, "delete", ["C:/x/a.txt"])  # still valid for the right one


def test_missing_or_bogus_token():
    assert not fc.consume(None, "delete", ["a"])
    assert not fc.consume("nope", "delete", ["a"])


def test_expiry(monkeypatch):
    pid = _pid(fc.request("delete", ["a"], "s"))
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 10_000)
    assert not fc.consume(pid, "delete", ["a"])


def test_cancel():
    pid = _pid(fc.request("delete", ["a"], "s"))
    assert fc.cancel(pid)
    assert not fc.consume(pid, "delete", ["a"])
