"""Search gold set: query -> ids that must appear in the merged top 5 (recall@5 must stay 100%)."""
from backend.api.search import unified_search
from backend.core.data_store import get_store
from backend.core.operation_log import get_operation_log


def _seed():
    s = get_store()
    c1 = s.create_conversation("x")["id"]
    s.add_message(c1, "assistant", "Booked flights to Lisbon for the conference in March")
    c2 = s.create_conversation("y")["id"]
    s.add_message(c2, "assistant", "The quarterly invoice from Acme was paid late")
    t = s.create_todo("Renew passport before Lisbon trip")
    op = get_operation_log().record("create", "todo", "t9", "Pay Acme invoice", user_message="pay invoice")
    return {"c1": c1, "c2": c2, "todo": t["id"], "op": op["id"]}


def test_gold_set_recall_at_5():
    ids = _seed()
    gold = {"lisbon": {ids["c1"], ids["todo"]}, "invoices": {ids["c2"], ids["op"]}, "passport": {ids["todo"]}}
    for q, expected in gold.items():
        top5 = {h["id"] for h in unified_search(q=q, limit=20)["top"][:5]}
        assert expected <= top5, (q, expected - top5)


def test_top_interleaves_stores_and_keeps_old_keys():
    _seed()
    r = unified_search(q="lisbon", limit=20)
    assert {"todos", "conversations", "operations", "top"} <= set(r)
    assert len({h["kind"] for h in r["top"]}) >= 2
