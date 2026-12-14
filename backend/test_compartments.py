"""A6 phase 1: the compartment rules (pure functions; nothing enforces them yet)."""
import pytest

from backend.brain import compartments as cp


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(cp, "load_config", lambda: {"brain": {"compartments": {}}})


@pytest.mark.parametrize("text,want", [
    ("Dr. Rao said take 25 mg after lunch", "health"),
    ("pay the EMI and the credit card bill", "finance"),
    ("dinner with mom on Sunday", "family"),
    ("prepare the sprint demo for the client", "work"),
    ("buy running shoes", "personal"),                       # no match -> default
    ("", "personal"),
    ("image of a doctorate thesis", "personal"),             # word boundaries: not 'doctor', not 'mg'
    ("email the client about the loan interest", "finance"),  # two matches -> the more restrictive
    ("mom's surgery next week", "health"),                   # family + health -> health
    ("confirm villa booking, set a budget", "personal"),      # a bare "budget" is not finance...
    ("monthly budget of Rs. 20000", "finance"),               # ...with an amount it is
    ("expenses $40 for lunch", "finance"),
    ("submit the expense report", "finance"),
])
def test_classify(text, want):
    assert cp.classify(text) == want


def test_hints_and_planner_lists_combine_with_text():
    assert cp.classify("buy a gift", hint=["family"]) == "family"
    assert cp.classify("fix the build", planner_list="Work") == "work"
    assert cp.classify("fix the build", planner_list="Work", hint=["health"]) == "health"
    assert cp.classify("x", hint=["not-a-compartment"]) == "personal"


def test_user_keywords_extend_the_defaults_and_cannot_remove_them(monkeypatch):
    monkeypatch.setattr(cp, "load_config", lambda: {"brain": {"compartments": {
        "rules": {"health": {"keywords": ["gym"]}, "work": {"planner_lists": ["SRM"]}}}}})
    assert cp.classify("morning gym") == "health" and cp.classify("see the doctor") == "health"
    assert cp.classify("homework", planner_list="srm") == "work"


def test_classifier_fails_closed(monkeypatch):
    def boom():
        raise RuntimeError("config broke")
    monkeypatch.setattr(cp, "load_config", boom)
    assert cp.classify("anything") == "health"
    assert cp.can_feed("work", "work") is False and cp.channel_ok("work", "toast") is False
    assert cp.allow_cloud("anything") is False and cp.enabled() is False


def test_restrictive_order_and_unknown_names():
    assert cp.restrictive("work", "family", "personal") == "family"
    assert cp.restrictive("finance", "health") == "health"
    assert cp.restrictive("work", "mystery") == "mystery"     # unknown ranks most restrictive


@pytest.mark.parametrize("ev,sug,ok", [
    ("work", "work", True), ("work", "personal", True), ("work", "family", False), ("work", "health", False),
    ("personal", "work", True), ("personal", "family", True), ("personal", "finance", False),
    ("family", "work", False), ("family", "personal", True),
    ("health", "health", True), ("health", "work", False), ("health", "personal", False),
    ("finance", "finance", True), ("finance", "work", False),
])
def test_may_feed_matrix(ev, sug, ok):
    assert cp.can_feed(ev, sug) is ok


def test_resolve_takes_the_most_restrictive_evidence_and_lists_what_is_blocked():
    assert cp.resolve(["work", "personal"]) == {"compartment": "personal", "blocked": []}
    assert cp.resolve(["work", "health"]) == {"compartment": "health", "blocked": ["work"]}
    assert cp.resolve(["health", "finance"])["blocked"] == ["finance"]
    assert cp.resolve([]) == {"compartment": "personal", "blocked": []}


def test_channels_health_and_finance_stay_in_the_local_app():
    for comp in ("work", "personal", "family"):
        assert all(cp.channel_ok(comp, c) for c in cp.CHANNELS)
    for comp in ("health", "finance"):
        assert [c for c in cp.CHANNELS if cp.channel_ok(comp, c)] == ["toast", "chip", "tray"]


def test_cloud_rule_by_text_or_compartment():
    assert cp.allow_cloud("plan the sprint") is True
    assert cp.allow_cloud("my prescription dosage") is False
    assert cp.allow_cloud("whatever", compartment="finance") is False
    assert cp.allow_cloud("my salary", compartment="work") is True      # an explicit label wins


def test_config_can_loosen_cloud_for_one_compartment(monkeypatch):
    monkeypatch.setattr(cp, "load_config", lambda: {"brain": {"compartments": {"cloud": {"finance": True}}}})
    assert cp.allow_cloud("my salary") is True and cp.allow_cloud("my prescription") is False


def test_filter_for_prompt_drops_what_may_not_inform_the_purpose():
    items = [{"id": 1, "text": "client wants the demo Friday"},
             {"id": 2, "text": "takes 25 mg of medicine X"},                 # classified: health
             {"id": 3, "text": "likes mornings", "compartment": "personal"},
             {"id": 4, "object": "mom's birthday"}]                         # classified: family
    assert [i["id"] for i in cp.filter_for_prompt(items, "work")] == [1, 3]
    assert [i["id"] for i in cp.filter_for_prompt(items, "personal")] == [1, 3, 4]
    assert [i["id"] for i in cp.filter_for_prompt(items, "health")] == [2]


def test_enabled_reads_the_switch(monkeypatch):
    assert cp.enabled() is False
    monkeypatch.setattr(cp, "load_config", lambda: {"brain": {"compartments": {"enabled": True}}})
    assert cp.enabled() is True


# ── phase 2: columns + backfill ──────────────────────────────────────────────

@pytest.fixture
def store(monkeypatch):
    import backend.memory.knowledge_graph as kgmod
    base = kgmod.load_config()               # conftest's isolated config (temp graph + brain.db), NOT the real one
    cfg = {**base, "memory": {**base["memory"], "backend": "sqlite"}}
    monkeypatch.setattr(kgmod, "load_config", lambda: cfg)
    monkeypatch.setattr(kgmod, "_graph", None)
    st = kgmod.get_graph()._store
    # a test that writes must never be able to reach the real brain.db
    from backend.brain_eval.isolation import LIVE_DB
    assert str(st.path) != str(LIVE_DB), "this test would write to the live brain.db"
    return st


def test_every_table_has_the_compartment_column(store):
    for t in ("facts", "episodes", "commitments", "intents", "signals", "candidates", "suggestions"):
        assert "compartment" in {r[1] for r in store._conn.execute(f"PRAGMA table_info({t})")}


def test_backfill_dry_run_then_apply_never_overwrites_a_label(store):
    store.add_fact(subject_id=None, predicate="takes", object="25 mg of medicine X", confidence=0.9, quote="25 mg")
    store.add_fact(subject_id=None, predicate="likes", object="mornings", confidence=0.9, quote="mornings")
    kept = store.add_fact(subject_id=None, predicate="pays", object="the EMI", confidence=0.9, quote="EMI")
    store._conn.execute("UPDATE facts SET compartment='work' WHERE id=?", (kept["id"],))   # a user override
    dry = cp.backfill(store, apply=False)
    assert dry["applied"] is False and dry["tables"]["facts"]["counts"] == {"health": 1}
    assert dry["tables"]["facts"]["unmatched"] == 1                  # "mornings": no rule, so it is left unlabelled
    assert store._rows("SELECT COUNT(*) n FROM facts WHERE compartment IS NULL")[0]["n"] == 2   # nothing written
    assert any("medicine" in x for x in dry["tables"]["facts"]["samples"]["health"])
    rep = cp.backfill(store, apply=True)
    assert rep["applied"] is True
    got = {r["object"]: r["compartment"] for r in store._rows("SELECT object, compartment FROM facts")}
    assert got == {"25 mg of medicine X": "health", "mornings": None, "the EMI": "work"}   # override kept
    assert cp.backfill(store, apply=True)["tables"]["facts"]["counts"] == {}                     # idempotent


def test_backfill_labels_suggestions_and_candidates_from_text_and_why(store):
    store._insert("suggestions", {"id": "g_1", "candidate_id": None, "ts": "2026-11-27T00:00:00+00:00",
                                  "type": "t", "mode": "nudge", "channel": "toast", "text": "Move the dentist visit?",
                                  "why": "You mentioned it", "expires_at": None, "outcome": None, "outcome_at": None,
                                  "latency_s": None})
    cp.backfill(store, apply=True)
    assert store._rows("SELECT compartment FROM suggestions WHERE id='g_1'")[0]["compartment"] == "health"


def test_backfill_samples_are_redacted(store):
    store.add_fact(subject_id=None, predicate="phone of my doctor", object="9876543210", confidence=0.9, quote="x")
    samples = cp.backfill(store)["tables"]["facts"]["samples"]["health"]
    assert samples and "9876543210" not in samples[0]
