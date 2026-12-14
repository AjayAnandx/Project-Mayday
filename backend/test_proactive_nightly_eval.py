"""Proactive V4 A0: the nightly policy check (own process) and how its result is read back."""
import json
import subprocess

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.brain import reflection
from backend.brain_eval import nightly

_REAL_NIGHTLY_EVAL = reflection._nightly_policy_eval   # conftest replaces it per test


def _run_dir(base, name, summary, proactive=None):
    d = base / name
    d.mkdir(parents=True)
    (d / "results.json").write_text(json.dumps({"summary": summary, "proactive": proactive or []}), encoding="utf-8")


def test_latest_is_none_without_runs(tmp_path):
    assert nightly.latest(tmp_path / "missing") is None


def test_latest_reports_headline_numbers_deltas_and_ok(tmp_path):
    _run_dir(tmp_path, "20261125-020000-nightly", {"decision_accuracy": 1.0, "speak_f1": 0.9, "history_n": 10})
    _run_dir(tmp_path, "20261126-020000-nightly", {"decision_accuracy": 1.0, "speak_f1": 0.95, "history_n": 12,
                                                     "unsupported_autonomy": 0})
    got = nightly.latest(tmp_path)
    assert got["ran_at"] == "2026-11-26T02:00:00" and got["ok"] is True
    assert got["summary"]["history_n"] == 12 and got["deltas"] == {"speak_f1": "better"}
    assert nightly.latest(tmp_path)["failures"] == []


def test_a_regression_makes_ok_false_and_lists_the_case(tmp_path):
    bad = [{"id": "c1", "expect": {"decision": "deliver"}, "got": {"decision": "digest"}, "decision_ok": False,
            "mode_ok": None, "unsupported_autonomy": False}]
    _run_dir(tmp_path, "20261126-020000-nightly", {"decision_accuracy": 0.96}, bad)
    got = nightly.latest(tmp_path)
    assert got["ok"] is False and "c1" in got["failures"][0]
    _run_dir(tmp_path, "20261127-020000-nightly", {"decision_accuracy": 1.0, "unsupported_autonomy": 1})
    assert nightly.latest(tmp_path)["ok"] is False                    # unsupported autonomy is always a defect


def test_run_nightly_reports_failure_and_timeout_without_raising(monkeypatch):
    class P:
        returncode, stderr = 2, b"boom"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: P())
    assert nightly.run_nightly() == {"ok": False, "error": "exit code 2"}

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("x", 1)
    monkeypatch.setattr(subprocess, "run", slow)
    assert "timed out" in nightly.run_nightly(1)["error"]
    P.returncode = 0
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: P())
    assert nightly.run_nightly() == {"ok": True}


def test_reflection_hook_respects_the_config_switch(monkeypatch):
    import backend.core.config as cfgmod
    calls = []
    monkeypatch.setattr(nightly, "run_nightly", lambda: calls.append(1) or {"ok": True})
    base = cfgmod.load_config()
    off = {**base, "brain": {**(base.get("brain") or {}), "proactive": {"nightly_eval": False}}}
    monkeypatch.setattr(cfgmod, "load_config", lambda: off)
    assert _REAL_NIGHTLY_EVAL() == {"skipped": "disabled"} and calls == []
    monkeypatch.setattr(cfgmod, "load_config", lambda: base)
    assert _REAL_NIGHTLY_EVAL() == {"ok": True} and calls == [1]


def test_endpoint_returns_an_empty_shape_before_the_first_run(monkeypatch):
    from backend.api import brain
    monkeypatch.setattr(nightly, "latest", lambda suite_dir=None: None)
    app = FastAPI()
    app.include_router(brain.router)
    assert TestClient(app).get("/api/brain/proactive/eval").json()["ok"] is None
