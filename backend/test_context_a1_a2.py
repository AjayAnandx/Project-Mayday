"""A1 (page + clipboard context) and A2 (goal inference): classification, privacy, ingestion, goals, candidates."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.brain import episodes_now as en, ingest, page_kind as pk, proactive as pr
from backend.brain.watch import inbox
from backend.test_brain_proactive import env, kg  # noqa: F401  (env: shared autouse fixture)

NOW = datetime(2026, 12, 4, 12, 0)


# ── page classifier ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("url,title,kind", [
    ("https://www.booking.com/searchresults.html?ss=Pondicherry", "Hotels in Pondicherry", "travel_booking"),
    ("https://www.makemytrip.com/flights/", "Cheap flights", "travel_booking"),
    ("https://www.zomato.com/chennai/restaurants", "Best restaurants", "restaurant"),
    ("https://www.amazon.in/dp/B0123", "Sony headphones", "shopping"),
    ("https://github.com/org/repo/pull/12", "Fix login", "code_review"),
    ("https://shop.example.com/checkout", "Order confirmation #A1B2C3D4 - Rs. 1,299", "receipt"),
    ("https://www.youtube.com/watch?v=1", "A video", "video"),
    ("https://example.com/", "Homepage", "other"),
])
def test_page_kinds(url, title, kind):
    assert pk.classify_page(url, title)["kind"] == kind


def test_health_and_finance_pages_keep_no_topic_and_no_entities():
    for url, title, kind in [("https://www.practo.com/search?q=chest+pain", "Doctors for chest pain", "health"),
                             ("https://netbanking.hdfcbank.com/", "Account statement", "finance")]:
        r = pk.classify_page(url, title)
        assert r["kind"] == kind and r["topic"] == "" and r["entities"] == {} and r["compartment"] == kind


def test_topic_comes_from_the_search_words_and_entities_from_a_receipt_title():
    r = pk.classify_page("https://www.booking.com/s?ss=Pondicherry+beach+hotel", "Results")
    assert r["topic"] == "Pondicherry beach hotel"
    rc = pk.classify_page("https://shop.example.com/o", "Order confirmation Order #A1B2C3D4 Rs. 1,299")
    assert rc["entities"]["amount"] == "Rs. 1,299" and rc["entities"]["order_id"] == "A1B2C3D4"


def test_non_pages_and_blocked_pages_are_refused():
    assert pk.classify_page("chrome://settings", "x") is None and pk.classify_page("file:///c:/a.txt") is None
    assert pk.classify_page("https://www.mybank.com/x", "x", blocklist=["mybank.com"]) is None
    assert pk.classify_page("http://localhost:3000/", "dev")["kind"] == "other"


# ── clipboard classifier ─────────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["123456", "hunter2Pass!x9", "sk-abc123def456ghi789", "4111 1111 1111 1111",
                                  "-----BEGIN PRIVATE KEY-----", "my password is swordfish"])
def test_secrets_are_dropped(text):
    assert pk.classify_clip(text) is None and pk.looks_secret(text)


@pytest.mark.parametrize("text,kind", [
    ("1Z999AA10123456784", "tracking_number"), ("Traceback (most recent call last):\n  File x", "error_trace"),
    ("https://example.com/a?b=1", "url"), ("someone@example.com", "email"), ("+91 98765 43210", "phone"),
    ("Rs. 1,299.00", "amount"), ("2026-12-10 15:00", "date_time"), ("def add(a, b):\n    return a + b", "code"),
    ("just some words I copied", "text")])
def test_clip_kinds(text, kind):
    assert pk.classify_clip(text)["kind"] == kind


def test_only_some_kinds_keep_a_value_and_a_url_keeps_only_its_domain():
    assert pk.classify_clip("+91 98765 43210")["keep"] == "" and pk.classify_clip("someone@example.com")["keep"] == ""
    assert pk.classify_clip("https://www.example.com/secret/path?token=abc")["keep"] == "example.com"
    assert pk.classify_clip("just words")["keep"] == ""


def test_memory_only_store_expires():
    pk.remember_page("https://a.com/x", "T", {"kind": "other"}, now=1000.0)
    assert pk.recent_pages(now=1000.0 + pk.PAGE_TTL_S - 1) and not pk.recent_pages(now=1000.0 + pk.PAGE_TTL_S + 1)


# ── ingestion: off by default, nothing sensitive saved ───────────────────────

@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(ingest, "_cfg", lambda: {"browser": True, "clipboard": True, "blocklist": []})
    from backend.brain import signals
    monkeypatch.setattr(signals, "_cfg", lambda: {"enabled": True, "pause": False, "desktop": True, "ui": True, "location": False,
                                                   "backend": True, "browser": True, "clipboard": True, "retention_days": 14,
                                                   "flush_seconds": 60})


def test_off_by_default():
    assert ingest.ingest_page("https://booking.com/x", "Hotels")["accepted"] is False
    assert ingest.ingest_clip("Traceback (most recent call last):")["accepted"] is False


def test_a_page_saves_the_kind_and_never_the_address_or_title(env, on):
    from backend.brain.signals import get_bus
    r = ingest.ingest_page("https://www.booking.com/s?ss=Pondicherry&token=SECRET", "Hotels in Pondicherry - Booking")
    assert r["accepted"] and r["kind"] == "travel_booking"
    [sig] = [s for s in get_bus().recent("page_view", minutes=5)]
    assert sig["value"]["domain"] == "booking.com" and sig["value"]["topic"] == "Pondicherry"
    assert "SECRET" not in str(sig) and "http" not in str(sig["value"]) and "Booking" not in str(sig["value"])
    [row] = [e for e in inbox.recent(10) if e["source"] == "browser"]
    assert "Pondicherry" in row["summary"] and "SECRET" not in str(row)


def test_private_pages_log_no_topic(env, on):
    ingest.ingest_page("https://www.practo.com/search?q=chest+pain", "Doctors for chest pain")
    [row] = [e for e in inbox.recent(10) if e["source"] == "browser"]
    assert "chest" not in str(row) and row["compartment"] == "health"


def test_a_clipboard_secret_reaches_nothing(env, on):
    from backend.brain.signals import get_bus
    assert ingest.ingest_clip("hunter2Pass!x9")["accepted"] is False
    assert not get_bus().recent("clipboard", minutes=5) and not pk.recent_clips()


# ── the endpoint ─────────────────────────────────────────────────────────────

def test_context_endpoint_needs_the_token(env, on, monkeypatch, tmp_path):
    import backend.api.brain as api
    monkeypatch.setattr(api, "SENSOR_TOKEN_FILE", tmp_path / "tok")
    app = FastAPI()
    app.include_router(api.router)
    c = TestClient(app)
    body = {"source": "browser", "url": "https://www.zomato.com/chennai", "title": "Restaurants"}
    assert c.post("/api/brain/context", json=body).status_code == 401
    ok = c.post("/api/brain/context", json=body, headers={"X-Brain-Token": api.ensure_sensor_token()})
    assert ok.json()["kind"] == "restaurant"
    assert c.post("/api/brain/context", json={"source": "x"}, headers={"X-Brain-Token": api.ensure_sensor_token()}).status_code == 400


# ── A2: goals ────────────────────────────────────────────────────────────────

def _event(source, kind, entities, minutes_ago=5, compartment=None):
    ev = inbox.observe(source, kind, entities, f"{kind} {entities}", compartment=compartment)
    ts = (NOW.astimezone(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()
    with kg()._store._lock:
        kg()._store._conn.execute("UPDATE watch_events SET ts=? WHERE id=?", (ts, ev["id"]))
    return ev


def test_three_pages_across_two_sites_is_comparing(env):
    for i, d in enumerate(["zomato.com", "swiggy.com", "zomato.com"]):
        _event("browser", "restaurant", {"domain": d, "topic": "biryani"}, minutes_ago=10 + i)
    [g] = en.infer(NOW, app_category=None)
    assert g["goal"] == "comparing restaurants" and g["topic"] == "biryani" and len(g["evidence"]) == 3
    assert g["confidence"] >= 0.6


def test_too_few_or_too_old_pages_make_no_goal(env):
    _event("browser", "restaurant", {"domain": "zomato.com"})
    _event("browser", "restaurant", {"domain": "swiggy.com"})
    assert en.infer(NOW) == []
    for i in range(3):
        _event("browser", "shopping", {"domain": f"s{i}.com"}, minutes_ago=300)
    assert en.infer(NOW) == []


def test_private_pages_never_feed_a_goal(env):
    for i in range(4):
        _event("browser", "health", {"domain": f"h{i}.com"}, compartment="health")
        _event("browser", "restaurant", {"domain": f"r{i}.com"}, compartment="finance")
    assert en.infer(NOW) == []


def test_error_copied_while_coding_is_debugging_and_needs_the_code_app(env):
    _event("clipboard", "error_trace", {"kind": "error_trace"})
    assert en.infer(NOW, app_category="browser") == []
    [g] = en.infer(NOW, app_category="code")
    assert g["goal"] == "debugging an error"


def test_receipt_with_an_amount_is_an_expense_and_two_travel_pages_a_trip(env):
    _event("browser", "receipt", {"domain": "shop.com", "amount": "Rs. 99"})
    _event("browser", "travel_booking", {"domain": "booking.com", "topic": "Goa"})
    _event("browser", "travel_booking", {"domain": "makemytrip.com", "topic": "Goa"})
    assert {g["kind"] for g in en.infer(NOW)} == {"expense", "trip"}


def test_candidates_are_quiet_and_explained(env):
    for d in ["zomato.com", "swiggy.com", "zomato.com"]:
        _event("browser", "restaurant", {"domain": d, "topic": "biryani"})
    _event("browser", "receipt", {"domain": "shop.com", "amount": "Rs. 99"})
    cands = {c["type"]: c for c in en.candidates(NOW)}
    assert cands["goal_compare"]["surface"] == "chip" and "biryani" in cands["goal_compare"]["text"]
    assert cands["goal_expense"]["surface"] == "tray" and cands["goal_expense"]["action"]["kind"] == "planner_create_task"
    for c in cands.values():
        assert c["evidence"] and all(e.startswith("w:") for e in c["evidence"]) and c["urgency"] == "low"


def test_a_goal_chip_goes_through_the_normal_gates_and_lands_in_the_chip_bar(env, monkeypatch):
    monkeypatch.setattr(pr, "_in_quiet_hours", lambda now: False)
    for d in ["zomato.com", "swiggy.com", "zomato.com"]:
        _event("browser", "restaurant", {"domain": d, "topic": "biryani"})
    from backend.api.brain import _surface_items
    [c] = [c for c in en.candidates(NOW) if c["type"] == "goal_compare"]
    out = pr.submit(c, NOW)
    assert out["decision"] == "deliver" and env["sched"].sent == []        # silent
    [chip] = _surface_items("chip")
    assert "biryani" in chip["text"] and chip["chat_prompt"]
    assert pr.submit(c, NOW)["decision"] == "duplicate"                    # the same goal is not repeated


def test_goal_assist_is_registered_as_a_generator():
    from backend.brain import generators
    assert generators.goal_assist in generators.GENERATORS
