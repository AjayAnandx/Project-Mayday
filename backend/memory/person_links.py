"""Link people to every conversation that mentions them: person --mentioned_in--> conversation.

Two paths, both cheap:
- backfill (`link_person`): when a person is created (or gets a new alias), the existing
  FTS search (DataStore.search_conversations) gives candidates; each
  candidate is then verified with a word-boundary regex over user/assistant messages only
  (tool output is full of search results and would create false links).
- forward (`link_conversation`): after each chat turn, ONE compiled regex of all known
  people's names runs over the new messages. Rebuilt only when the set of people changes
  (KnowledgeGraph.people_version).

A first name alone counts only when it is unique among people, >= 3 letters, written
capitalised, and not an ordinary word ("I will call" never links a person named Will).

CLI: python -m backend.memory.person_links --backfill [--dry-run]
"""
from __future__ import annotations

import logging
import re
import threading

from backend.memory.knowledge_graph import KnowledgeGraph, _STOP_WORDS, get_graph

log = logging.getLogger(__name__)

RELATION = "mentioned_in"
META_FLAG = "person_links_v1"

# Ordinary words that are also first names: never matched on their own.
_COMMON = _STOP_WORDS | {
    "will", "mark", "may", "june", "july", "april", "august", "grace", "hope", "faith", "joy",
    "rose", "bill", "art", "ray", "sky", "summer", "autumn", "dawn", "eve", "max", "sam",
    "jack", "frank", "earnest", "rich", "sunny", "bob", "pat", "drew", "chase", "rob",
    "mayday", "user", "today", "tomorrow", "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday", "january", "february", "march", "september", "october",
    "november", "december",
}


def _name_of(node: dict) -> str:
    props = node.get("properties", {}) or {}
    if props.get("name"):
        return str(props["name"]).strip()
    label = node["label"]
    return label.split(":", 1)[1].strip() if label.lower().startswith("person:") else label.strip()


def _user_name() -> str:
    """The user's own name: never linked (it would tie the user to every conversation)."""
    try:
        from backend.core.user_awareness import get_awareness_store
        return (get_awareness_store().get_user_name() or "").strip().lower()
    except Exception:
        return ""


def _active_people(kg) -> list[dict]:
    me = _user_name()
    return [n for n in kg.get_nodes_by_type("person")
            if n.get("properties", {}).get("status") != "scraped" and len(_name_of(n)) >= 2
            and (not me or _name_of(n).lower() != me)]


def names_for(kg, node: dict, people: list[dict] | None = None) -> list[tuple[str, bool]]:
    """Mention terms for one person: [(term, case_sensitive)]."""
    people = people if people is not None else _active_people(kg)
    full = _name_of(node)
    me = _user_name()
    if me and full.lower() == me:
        return []
    terms: list[tuple[str, bool]] = []
    if full and full.lower() not in _COMMON:
        terms.append((full, False))
    store = getattr(kg, "_store", None)
    if store is not None:
        try:
            for a in store.aliases_for(node["id"]):
                if len(a) >= 3 and a.lower() not in _COMMON and a.lower() != full.lower():
                    terms.append((a, False))
        except Exception:
            pass
    first = full.split()[0] if full.split() else ""
    if (" " in full and len(first) >= 3 and first.lower() not in _COMMON
            and first.lower() not in set(me.split())
            and sum(1 for p in people if _name_of(p).split()[0].lower() == first.lower()) == 1):
        terms.append((first[:1].upper() + first[1:], True))
    return terms


def _term_regex(term: str, case_sensitive: bool) -> re.Pattern:
    return re.compile(r"(?<![\w])" + re.escape(term) + r"(?![\w])", 0 if case_sensitive else re.I)


def _chat_text(conv: dict) -> str:
    """User + assistant text only, plus the title."""
    parts = [conv.get("title") or ""]
    for m in conv.get("messages", []):
        if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str):
            parts.append(m["content"])
    return "\n".join(parts)


def _link(kg, person_id: str, conv: dict) -> bool:
    conv_node_id = kg.sync_conversation(conv)
    return kg.add_edge_if_missing(person_id, conv_node_id, RELATION) is not None


# ------------------------------------------------------------------ backfill
def link_person(node_id: str, *, dry_run: bool = False) -> list[str]:
    """Link one person to every existing conversation that mentions them. Returns conv ids."""
    from backend.core.data_store import get_store
    kg = get_graph()
    node = kg.get_node(node_id)
    if not node or node["type"] != "person":
        return []
    terms = names_for(kg, node)
    if not terms:
        return []
    store = get_store()
    candidates: set[str] = set()
    for term, _ in terms:
        candidates |= {c["id"] for c in store.search_conversations(term, 100_000)}
    regexes = [_term_regex(t, cs) for t, cs in terms]
    linked = []
    for cid in sorted(candidates):
        conv = store.get_conversation(cid)
        if not conv:
            continue
        text = _chat_text(conv)
        if any(r.search(text) for r in regexes):
            linked.append(cid)
            if not dry_run:
                _link(kg, node_id, conv)
    return linked


def link_person_async(node_id: str) -> None:
    threading.Thread(target=_safe_link_person, args=(node_id,), daemon=True,
                     name=f"person-links-{node_id}").start()


def _safe_link_person(node_id: str) -> None:
    try:
        n = len(link_person(node_id))
        if n:
            log.info("person_links: linked person %s to %d conversation(s)", node_id, n)
    except Exception:
        log.exception("person_links: backfill failed for %s", node_id)


def backfill_all(*, dry_run: bool = False) -> dict[str, int]:
    kg = get_graph()
    out = {}
    for p in _active_people(kg):
        out[_name_of(p)] = len(link_person(p["id"], dry_run=dry_run))
    return out


def backfill_once_async() -> None:
    """One-time link-up for people that existed before this feature (guarded by a meta flag)."""
    kg = get_graph()
    store = getattr(kg, "_store", None)
    if store is None or store.get_meta(META_FLAG):
        return

    def run():
        try:
            counts = backfill_all()
            store.set_meta(META_FLAG, "done")
            log.info("person_links: one-time backfill done (%d people, %d links)",
                     len(counts), sum(counts.values()))
        except Exception:
            log.exception("person_links: one-time backfill failed")

    threading.Thread(target=run, daemon=True, name="person-links-backfill").start()


# ------------------------------------------------------------------ forward
_cache: dict = {"key": None, "rx": None, "terms": {}}
_cache_lock = threading.Lock()


def _matcher(kg):
    """(insensitive regex, sensitive regex, term(lower or exact) -> person ids)."""
    # Keyed on the people themselves (id, name, status): a handful of tuples, and correct
    # even across graph instances or a name edited in place. Aliases bump people_version.
    key = (kg.people_version, frozenset((n["id"], _name_of(n), n.get("properties", {}).get("status"))
                                        for n in kg.get_nodes_by_type("person")))
    with _cache_lock:
        if _cache["key"] == key:
            return _cache["rx"]
        people = _active_people(kg)
        ci: dict[str, set[str]] = {}
        cs: dict[str, set[str]] = {}
        for p in people:
            for term, sensitive in names_for(kg, p, people):
                (cs if sensitive else ci).setdefault(term if sensitive else term.lower(), set()).add(p["id"])

        def build(terms, flags):
            if not terms:
                return None
            alts = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
            return re.compile(r"(?<![\w])(" + alts + r")(?![\w])", flags)

        rx = (build(ci, re.I), build(cs, 0), ci, cs)
        _cache.update(key=key, rx=rx)
        return rx


def people_in(kg, text: str) -> set[str]:
    rx_i, rx_s, ci, cs = _matcher(kg)
    found: set[str] = set()
    if rx_i is not None:
        for m in rx_i.finditer(text):
            found |= ci.get(m.group(1).lower(), set())
    if rx_s is not None:
        for m in rx_s.finditer(text):
            found |= cs.get(m.group(1), set())
    return found


def link_conversation(conv: dict, last_n: int = 2) -> int:
    """Link the people mentioned in the latest messages of a conversation. Returns new links."""
    if not conv or not conv.get("messages"):
        return 0
    kg = get_graph()
    recent = [m for m in conv["messages"][-last_n:]
              if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)]
    text = "\n".join(m["content"] for m in recent)
    if len(conv["messages"]) <= last_n:
        text = (conv.get("title") or "") + "\n" + text
    added = 0
    for pid in people_in(kg, text):
        if _link(kg, pid, conv):
            added += 1
    return added


# ------------------------------------------------------------------ wiring
def _on_person_created(node_id: str) -> None:
    link_person_async(node_id)
    threading.Thread(target=_link_mail_contacts, daemon=True, name="mail-contact-link").start()


def _link_mail_contacts() -> None:
    try:  # a new person may own an existing mail contact (exact email links, a full name asks)
        from backend.brain.watch import contacts
        contacts.link()
    except Exception as e:
        log.debug("mail contact link: %s", e)


def register() -> None:
    if _on_person_created not in KnowledgeGraph.person_listeners:
        KnowledgeGraph.person_listeners.append(_on_person_created)


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser(description="Link people to the conversations that mention them")
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.backfill:
        res = backfill_all(dry_run=a.dry_run)
        print(json.dumps({"dry_run": a.dry_run, "people": len(res), "links": sum(res.values()),
                          "per_person": res}, indent=2, ensure_ascii=False))
        if not a.dry_run:
            st = getattr(get_graph(), "_store", None)
            if st is not None:
                st.set_meta(META_FLAG, "done")
    else:
        ap.print_help()
