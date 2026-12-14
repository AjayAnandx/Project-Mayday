"""Mail contacts linked to known people, and the mail facts they add to meeting prep packs."""
import pytest

from backend.brain.watch import contacts, threads


@pytest.fixture
def tray(monkeypatch):
    got = []
    import backend.brain.proactive as pro
    monkeypatch.setattr(pro, "submit", lambda c, *a: got.append(c) or {})
    return got


def _person(name, email=""):
    from backend.core.planner_store import get_planner
    return get_planner().create_person(name, email=email)


def _exchange(addr, name, account="biz"):
    contacts.touch(account, addr, name, "in", "m1", "Quote for Q1")
    contacts.touch(account, addr, name, "out", "m2", "Re: Quote for Q1")


def _row(addr):
    return contacts._store()._rows("SELECT * FROM mail_contacts WHERE hash=?", (threads.hash_addr(addr),))[0]


def test_exact_email_links_when_contact_becomes_a_client(tray):
    p = _person("Priya Rao", "Priya@Acme.co.in")
    _exchange("priya@acme.co.in", "Priya R")
    r = _row("priya@acme.co.in")
    assert (r["person_id"], r["person_name"], r["link_by"]) == (f"pl:{p['id']}", "Priya Rao", "email")
    assert not tray
    assert [c["hash"] for c in contacts.for_person(p["id"])] == [r["hash"]]


def test_full_name_only_proposes_then_confirm_and_undo(tray):
    from backend.brain.proactive import ACTIONS, NEVER_AUTONOMOUS
    p = _person("Ravi Kumar")
    _exchange("ravi@kumarco.com", "Ravi Kumar")
    assert _row("ravi@kumarco.com")["person_id"] is None                 # never linked on a name alone
    assert len(tray) == 1 and tray[0]["action"]["kind"] == "link_contact" and "link_contact" in NEVER_AUTONOMOUS
    undo = ACTIONS["link_contact"]["exec"](tray[0]["action"]["payload"])
    assert _row("ravi@kumarco.com")["person_id"] == f"pl:{p['id']}"
    ACTIONS["link_contact"]["undo"](undo)
    assert _row("ravi@kumarco.com")["person_id"] is None
    tray.clear()
    assert contacts.link() == {"linked": 0, "proposed": 0} and not tray    # an unlink is final


def test_ambiguous_first_name_and_private_contacts_are_not_proposed(tray):
    _person("Sam Lee")
    _person("Sam Lee Jr")
    _exchange("sam@lee.io", "Sam")                                         # first name only
    _person("Anita Shah")
    h = threads.hash_addr("anita@clinic.in")
    threads._upsert("biz", "t9", {"counterpart": h, "who": "Anita Shah", "title": "lab results", "comp": "health"})
    _exchange("anita@clinic.in", "Anita Shah")
    assert not tray and _row("sam@lee.io")["person_id"] is None and _row("anita@clinic.in")["person_id"] is None


def test_prep_pack_cites_owed_threads_and_promises_but_never_private_text(tray):
    from backend.brain import prep
    p = _person("Priya Rao", "priya@acme.co.in")
    _exchange("priya@acme.co.in", "Priya Rao")
    h = threads.hash_addr("priya@acme.co.in")
    threads._upsert("biz", "t1", {"counterpart": h, "who": "Priya Rao", "title": "Signed contract", "owed": "them",
                                 "last_ts": "2026-12-10T09:00:00", "last_msg": "m2"})
    threads._upsert("biz", "t2", {"counterpart": h, "who": "Priya Rao", "title": "loan statement", "owed": "you",
                                 "comp": "finance", "last_ts": "2026-12-11T09:00:00"})
    contacts._store()._insert("mail_promises", {"id": "pr1", "account": "biz", "thread_id": "t1", "msg_id": "m2",
                                                "who": "Priya", "what": "send the revised quote", "quote": "x",
                                                "due_at": "2026-12-16", "status": "open", "confidence": 0.95})
    target = {"key": "e1", "id": "e1", "kind": "event", "title": "Call with Priya", "notes": "",
              "starts_at": "2026-12-15T10:00", "people": [{"name": "Priya Rao", "planner_id": p["id"]}]}
    text = "\n".join(s["text"] for s in prep.gather(target))
    assert "Waiting on their reply to \"Signed contract\"" in text
    assert "You promised by mail: send the revised quote" in text and "mails in" in text
    assert "loan statement" not in text


def test_event_notes_email_finds_the_contact():
    from backend.brain import prep
    _exchange("dev@orbit.io", "Dinesh Varma")
    people = prep._mail_people("Attendees: Dev@Orbit.io", [])
    assert people == [{"name": "Dinesh Varma", "mail_hash": threads.hash_addr("dev@orbit.io")}]


def test_private_first_exchange_never_links_or_reaches_briefs(tray):
    from backend.brain import prep
    from backend.core.person_brief import get_person_brief
    p = _person("Meera Iyer", "meera@finplan.in")
    contacts.touch("biz", "meera@finplan.in", "Meera Iyer", "in", "m1", "tax return", comp="finance")
    contacts.touch("biz", "meera@finplan.in", "Meera Iyer", "out", "m2", "Re: tax return", comp="finance")
    assert _row("meera@finplan.in")["person_id"] is None                   # no thread row yet: comp alone blocks it
    h = threads.hash_addr("meera@finplan.in")
    threads._upsert("biz", "t5", {"counterpart": h, "who": "Meera Iyer", "title": "", "comp": "finance"})
    contacts.link()
    assert _row("meera@finplan.in")["person_id"] is None                   # exact email, but private
    contacts.set_link(h, f"pl:{p['id']}", "Meera Iyer", "email")           # even if linked by hand ...
    assert contacts.for_person(p["id"]) == []                              # ... no brief lines leave
    assert "Mail:" not in get_person_brief("Meera Iyer")
    target = {"people": [{"name": "Meera Iyer", "mail_hash": h}], "id": "e", "kind": "event", "title": "x",
              "starts_at": "y"}
    assert not [s for s in prep.gather(target) if s["kind"] == "email"]
