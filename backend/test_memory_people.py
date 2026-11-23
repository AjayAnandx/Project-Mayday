"""People in memory: one resolver for every tool, one-call recall, delete/re-add without loops."""
import pytest


@pytest.fixture(autouse=True)
def _sqlite(monkeypatch):
    import backend.memory.knowledge_graph as kgmod
    base = kgmod.load_config()
    cfg = {**base, "memory": {**base["memory"], "backend": "sqlite"}}
    monkeypatch.setattr(kgmod, "load_config", lambda: cfg)
    monkeypatch.setattr(kgmod, "_graph", None)


def kg():
    from backend.memory.knowledge_graph import get_graph
    return get_graph()


def _person(name="Kiran Rao"):
    return kg().add_node("person", f"person:{name.lower()}", {"name": name})


def test_resolver_finds_person_by_first_full_and_any_case():
    from backend.memory.memory_tools import recall_entity
    _person()
    for q in ("Kiran", "kiran rao", "KIRAN", "Rao"):
        assert "=== person: Kiran Rao ===" in recall_entity(q), q


def test_remember_attaches_to_existing_person_without_duplicate():
    from backend.memory.memory_tools import remember
    pid = _person()
    assert remember("Kiran", "birthday", "5 May").startswith("Remembered: Kiran Rao")
    assert remember("Kiran", "birthday", "5 May").startswith("Already remembered")
    labels = [n["label"].lower() for n in kg()._nodes.values()]
    assert "kiran" not in labels  # no concept twin
    assert any(e["source"] == pid and e["relation"] == "birthday" for e in kg()._edges)


def test_remember_value_links_to_existing_person():
    from backend.memory.memory_tools import remember
    pid = _person("Priya Nair")
    remember("user", "sister", "Priya", node_type="user")
    assert any(e["target"] == pid and e["relation"] == "sister" for e in kg()._edges)


def test_recall_answers_details_in_one_call():
    from backend.memory.memory_tools import remember, recall
    _person()
    remember("Kiran", "birthday", "5 May")
    remember("Kiran", "lives_in", "Bengaluru")
    out = recall("what's Kiran's birthday?")
    assert "birthday" in out and "5 May" in out and "Bengaluru" in out


def test_recall_redacts_sensitive_values():
    from backend.memory.memory_tools import remember, recall
    _person()
    remember("Kiran", "phone_number", "9876543210")
    out = recall("Kiran")
    assert "9876543210" not in out and "private" in out


def test_delete_then_readd_restores_without_refusal():
    from backend.memory.memory_tools import remember, recall, delete_entity
    pid = _person()
    remember("Kiran", "birthday", "5 May")
    assert "Removed person 'Kiran Rao'" in delete_entity("Kiran")
    assert "No memories found" in recall("Kiran Rao")
    out = remember("Kiran Rao", "phone", "call him evenings", node_type="person")
    assert "restored" in out and "scraped" not in out
    assert kg().get_node(pid)["properties"]["status"] == "active"
    assert len(kg().get_nodes_by_type("person")) == 1


def test_forget_one_detail_only_and_rejects_fact():
    from backend.memory.memory_tools import remember, forget
    pid = _person()
    remember("Kiran", "birthday", "5 May")
    remember("Kiran", "lives_in", "Bengaluru")
    k = kg()
    fact = k._store.add_fact(subject_id=pid, predicate="birthday", object="5 May", confidence=0.9, quote="x")
    assert forget("Kiran", "birthday", "5 may").startswith("Forgot")
    rels = {e["relation"] for e in k._edges if e["source"] == pid}
    assert rels == {"lives_in"}
    assert k._store.get_fact(fact["id"])["status"] == "rejected"


def test_ambiguous_first_name_lists_candidates_instead_of_guessing():
    from backend.memory.memory_tools import recall_entity, remember
    _person("Kiran Rao")
    _person("Kiran Shah")
    out = recall_entity("Kiran")
    assert "several" in out and "Kiran Rao" in out and "Kiran Shah" in out
    remember("Kiran", "likes", "chess")  # no guess: creates nothing on either person
    assert not any(e["relation"] == "likes" and kg().get_node(e["source"])["type"] == "person"
                   for e in kg()._edges)


def test_planner_person_resolves_and_delete_syncs_both_ways():
    from backend.core.planner_store import get_planner
    from backend.memory.memory_tools import recall_entity, delete_entity
    p = get_planner()
    person = p.create_person("Arun Kumar", email="arun@example.com")
    assert "Arun Kumar" in recall_entity("Arun")
    delete_entity("Arun")
    assert p.find_person("Arun Kumar") is None
    # planner delete -> graph node removed from recall
    p.create_person("Meena Iyer")
    node = kg().get_node_by_label("person:meena iyer")
    assert node["properties"]["status"] == "active"
    p.delete_person(p.find_person("Meena Iyer")["id"])
    assert kg().get_node(node["id"])["properties"]["status"] == "scraped"
    p.create_person("Meena Iyer")  # re-adding restores the same node
    assert kg().get_node(node["id"])["properties"]["status"] == "active"
    assert person["id"]


def test_search_hides_scraped_and_label_index_survives_shared_key():
    k = kg()
    a = k.add_node("concept", "Coorg")
    k.set_status_by_id(a, "scraped")
    assert k.search("Coorg") == []
    assert k.search("Coorg", include_scraped=True)
    b = k.add_node("concept", "coorg")  # same lower-case key now owned by b
    k.remove_node(a)
    assert k.get_node_by_label("Coorg")["id"] == b
