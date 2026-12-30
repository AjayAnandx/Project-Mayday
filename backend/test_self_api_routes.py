"""Route-level checks for the /api/brain/self/* endpoints not covered by test_self_model.test_self_api."""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def sqlite_brain(monkeypatch):  # same isolation as test_self_model.py
    import backend.memory.knowledge_graph as kgmod
    base = kgmod.load_config()
    monkeypatch.setattr(kgmod, "load_config", lambda: {**base, "memory": {**base["memory"], "backend": "sqlite"}})
    monkeypatch.setattr(kgmod, "_graph", None)


@pytest.fixture
def c():
    from backend.main import app
    return TestClient(app)


def test_read_routes(c):
    for path in ("/self/proposals", "/self/agent-card", "/self/autonomy", "/self/relationship",
                 "/self/relationship?since=2026-01-01", "/self/fix-runs", "/self/prompt-rules"):
        assert c.get("/api/brain" + path).status_code == 200, path
    assert c.get("/api/brain/self/state-of-us/1999").status_code == 404


def test_bundle_round_trip_and_bad_input(c):
    r = c.post("/api/brain/self/export", json={"passphrase": "correct horse battery staple"})
    assert r.status_code == 200
    bundle = r.json()["bundle"]
    r = c.post("/api/brain/self/import", json={"passphrase": "correct horse battery staple", "data": bundle})
    assert r.status_code == 200
    assert c.post("/api/brain/self/import", json={"passphrase": "wrong passphrase!!", "data": bundle}).status_code == 400
    assert c.post("/api/brain/self/import", json={"passphrase": "x" * 20, "data": "not base64 !"}).status_code == 400


def test_bad_ids_are_400(c):
    assert c.post("/api/brain/self/autonomy", json={"group": "no-such-group", "revoke": True}).status_code == 400
    assert c.post("/api/brain/self/prompt-rules/no-such-rule", json={"approve": True}).status_code == 400
