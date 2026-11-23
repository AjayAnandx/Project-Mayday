"""person --mentioned_in--> conversation links: backfill, forward linking, no false links."""
import pytest

from backend.memory import person_links


@pytest.fixture(autouse=True)
def _sqlite(monkeypatch):
    import backend.memory.knowledge_graph as kgmod
    base = kgmod.load_config()
    cfg = {**base, "memory": {**base["memory"], "backend": "sqlite"}}
    monkeypatch.setattr(kgmod, "load_config", lambda: cfg)
    monkeypatch.setattr(kgmod, "_graph", None)
    # The observer hook would extract facts from test messages; not under test here.
    import backend.core.awareness_observer as ao
    monkeypatch.setattr(ao, "hook_conversation_saved", lambda conv: None)


def kg():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()


def _conv(*user_msgs, assistant=None, tool=None):
    from backend.core.data_store import get_store
    s = get_store()
    c = s.create_conversation()
    for m in user_msgs:
        s.add_message(c["id"], "user", m)
    if assistant:
        s.add_message(c["id"], "assistant", assistant)
    if tool:
        s.add_message(c["id"], "tool", tool, tool_call_id="t1")
    return s.get_conversation(c["id"])


def _linked(pid):
    return {kg().get_node(e["target"])["label"] for e in kg()._adj_idx.get(pid, {}).get("out", [])
            if e["relation"] == "mentioned_in"}


def test_backfill_links_exactly_the_mentioning_conversations():
    c1 = _conv("Lunch with Kiran Rao tomorrow")
    c2 = _conv("Kiran said the trip moved")
    c3 = _conv("remind me", assistant="Sure, I'll tell kiran rao")
    _conv("buy rice at the kirana store")
    _conv("nothing here", tool="search result: Kiran Rao biography")  # tool output ignored
    pid = kg().add_node("person", "person:kiran rao", {"name": "Kiran Rao"})
    got = set(person_links.link_person(pid))
    assert got == {c1["id"], c2["id"], c3["id"]}
    assert _linked(pid) == got


def test_backfill_is_idempotent():
    _conv("met Kiran Rao")
    pid = kg().add_node("person", "person:kiran rao", {"name": "Kiran Rao"})
    person_links.link_person(pid)
    n = len(kg()._edges)
    person_links.link_person(pid)
    assert len(kg()._edges) == n


def test_common_word_first_name_never_links():
    c = _conv("I will call the bank", "Will Smith is calling")
    pid = kg().add_node("person", "person:will smith", {"name": "Will Smith"})
    assert set(person_links.link_person(pid)) == {c["id"]}  # via full name only
    other = _conv("I will call later")
    assert person_links.link_conversation(other) == 0


def test_first_name_needs_capital_and_uniqueness():
    kg().add_node("person", "person:arun kumar", {"name": "Arun Kumar"})
    assert person_links.link_conversation(_conv("Arun is coming over")) == 1
    kg().add_node("person", "person:arun mehta", {"name": "Arun Mehta"})
    # two Aruns now: a bare first name no longer links anyone
    assert person_links.link_conversation(_conv("Arun is coming over")) == 0


def test_forward_link_and_regex_rebuild_on_new_person():
    pid = kg().add_node("person", "person:meena iyer", {"name": "Meena Iyer"})
    c = _conv("dinner with Meena Iyer")
    assert person_links.link_conversation(c) == 1
    assert c["id"] in _linked(pid)
    pid2 = kg().add_node("person", "person:ravi", {"name": "Ravi"})
    assert person_links.link_conversation(_conv("call ravi")) == 1
    assert _linked(pid2)


def test_listener_backfills_on_person_creation(monkeypatch):
    c = _conv("Gita sent the photos")
    monkeypatch.setattr(person_links, "link_person_async", person_links._safe_link_person)
    person_links.register()
    pid = kg().add_node("person", "person:gita", {"name": "Gita"})
    assert _linked(pid) == {c["id"]}


def test_deleting_conversation_removes_links():
    from backend.core.data_store import get_store
    c = _conv("met Kiran Rao")
    pid = kg().add_node("person", "person:kiran rao", {"name": "Kiran Rao"})
    person_links.link_person(pid)
    get_store().delete_conversation(c["id"])
    kg().delete_conversation_node(c["id"])
    assert _linked(pid) == set()


def test_recall_entity_lists_linked_conversations_newest_first():
    from backend.memory.memory_tools import recall_entity
    _conv("Kiran Rao trip plan")
    pid = kg().add_node("person", "person:kiran rao", {"name": "Kiran Rao"})
    person_links.link_person(pid)
    out = recall_entity("Kiran")
    assert "Mentioned in 1 conversation" in out and "Kiran Rao trip plan" in out


def test_backfill_all_dry_run_writes_nothing():
    _conv("met Kiran Rao")
    kg().add_node("person", "person:kiran rao", {"name": "Kiran Rao"})
    n = len(kg()._edges)
    assert person_links.backfill_all(dry_run=True) == {"Kiran Rao": 1}
    assert len(kg()._edges) == n


def test_users_own_name_is_never_linked():
    from backend.core.user_awareness import get_awareness_store
    get_awareness_store().set_user_name("Ajay")
    pid = kg().add_node("person", "person:ajay", {"name": "Ajay"})
    _conv("Hi, I'm Ajay")
    assert person_links.link_person(pid) == []
    assert person_links.link_conversation(_conv("Ajay here again")) == 0
