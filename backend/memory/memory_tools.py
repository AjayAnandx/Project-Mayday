from backend.core.operation_log import get_operation_log
from backend.memory.knowledge_graph import get_graph

# Order matters: people are looked up first because "Kiran" should mean the person.
_PREFIXES = ("person:", "project:", "research:", "tag:", "date:", "concept:")
# Edges that are bookkeeping, not details worth showing in a recall answer.
_HIDDEN_RELATIONS = {"mentioned_in", "has_conversation", "precedes", "has_task_result", "references"}


def _is_scraped(node: dict | None) -> bool:
    return bool(node) and node.get("properties", {}).get("status") == "scraped"


def _display_name(node: dict) -> str:
    props = node.get("properties", {}) or {}
    if props.get("name"):
        return str(props["name"])
    label = node["label"]
    if node["type"] == "person" and label.lower().startswith("person:"):
        return label.split(":", 1)[1]
    return label


def _person_candidates(kg, name: str, include_scraped: bool) -> list[dict]:
    """People whose name, first name or any name token equals `name` (case-insensitive)."""
    key = name.strip().lower()
    out = []
    for n in kg.get_nodes_by_type("person"):
        if not include_scraped and _is_scraped(n):
            continue
        full = _display_name(n).strip().lower()
        if full == key or key in full.split():
            out.append(n)
    return out


def resolve_entity(kg, name: str, *, include_scraped: bool = False) -> dict | None:
    """Find the node a name refers to: exact label, prefixed label (person first), alias,
    planner person, then a unique first-name/token match among people. Never guesses
    between two candidates."""
    stripped = (name or "").strip()
    if not stripped:
        return None

    def ok(n):
        return n is not None and (include_scraped or not _is_scraped(n))

    node = kg.get_node_by_label(stripped)
    if ok(node):
        return node
    if ":" not in stripped:
        for p in _PREFIXES:
            node = kg.get_node_by_label(p + stripped)
            if ok(node):
                return node
    store = getattr(kg, "_store", None)
    if store is not None:
        try:
            nid = store.resolve_alias(stripped)
        except Exception:
            nid = None
        node = kg.get_node(nid) if nid else None
        if ok(node):
            return node
    try:
        from backend.core.planner_store import get_planner
        person = get_planner().find_person(stripped)
    except Exception:
        person = None
    if person:
        node = kg.get_node_by_label(f"person:{person['name']}")
        if ok(node):
            return node
    hits = _person_candidates(kg, stripped, include_scraped)
    return hits[0] if len(hits) == 1 else None


def _find_exact_node(kg, name: str) -> dict | None:
    """Kept for existing callers (capture, set_status); includes scraped nodes."""
    return resolve_entity(kg, name, include_scraped=True)


def _get_status(kg, name: str) -> str | None:
    node = _find_exact_node(kg, name)
    if node:
        return node.get("properties", {}).get("status")
    return None


def _set_alias(kg, alias: str, node_id: str) -> None:
    store = getattr(kg, "_store", None)
    if store is None or not alias.strip():
        return
    try:
        if store.resolve_alias(alias) != node_id:
            store.set_alias(alias, node_id)
            kg.people_version += 1
            from backend.memory import person_links
            node = kg.get_node(node_id)
            if node and node["type"] == "person":
                person_links.link_person_async(node_id)
    except Exception:
        pass


def remember(entity: str, relation: str, value: str, context: str = "", node_type: str = "concept") -> str:
    kg = get_graph()
    entity = entity.strip()
    value = value.strip()
    found = resolve_entity(kg, entity, include_scraped=True)
    revived = ""
    if found and _is_scraped(found):
        # The user is explicitly adding this again: restore it instead of refusing.
        kg.set_status_by_id(found["id"], "active")
        revived = " (restored a previously removed entry)"
    if found:
        source_id = found["id"]
    elif (node_type or "").lower() == "person":
        source_id = kg.add_node("person", f"person:{entity}", {"name": entity, "context": context})
    else:
        source_id = kg.add_node(node_type, entity, {"context": context})
    if found and found["type"] == "person" and entity.lower() != _display_name(found).lower():
        _set_alias(kg, entity, source_id)

    target_node = kg.get_node_by_label(value) or resolve_entity(kg, value, include_scraped=True)
    if target_node and _is_scraped(target_node):
        kg.set_status_by_id(target_node["id"], "active")
    target_id = target_node["id"] if target_node else kg.add_node("concept", value, {})
    edge_id = kg.add_edge_if_missing(source_id, target_id, relation)
    shown = _display_name(kg.get_node(source_id))
    if edge_id:
        get_operation_log().record("create", "memory", source_id, entity,
                                    details={"relation": relation, "target": value})
        return f"Remembered: {shown} --[{relation}]--> {value}{revived}"
    return f"Already remembered: {shown} --[{relation}]--> {value}{revived}"


# ------------------------------------------------------------------ read
def _details(kg, node: dict, limit: int = 12) -> list[str]:
    """1-hop relationships plus active brain facts, sensitive values redacted."""
    from backend.memory.sensitivity import is_sensitive
    lines, seen = [], set()
    adj = kg._adj_idx.get(node["id"], {})
    for e in adj.get("out", []) + adj.get("in", []):
        rel = e.get("relation", "")
        if rel in _HIDDEN_RELATIONS:
            continue
        src, tgt = kg.get_node(e["source"]), kg.get_node(e["target"])
        if not src or not tgt or _is_scraped(src) or _is_scraped(tgt):
            continue
        if tgt["type"] == "conversation" or src["type"] == "conversation":
            continue
        s, t = _display_name(src), _display_name(tgt)
        if is_sensitive(rel, t):
            t = "[private — ask the user before sharing]"
        line = f"  {s} --[{rel}]--> {t}"
        if line not in seen:
            seen.add(line)
            lines.append(line)
        if len(lines) >= limit:
            break
    store = getattr(kg, "_store", None)
    if store is not None:
        try:
            for f in store.facts_for(node["id"], limit=limit):
                obj = f["object"]
                if f.get("sensitivity") != "normal" or is_sensitive(f["predicate"], obj):
                    obj = "[private — ask the user before sharing]"
                line = f"  {_display_name(node)} --[{f['predicate']}]--> {obj}"
                if line not in seen:
                    seen.add(line)
                    lines.append(line)
        except Exception:
            pass
    return lines


def _conversations(kg, node: dict, limit: int = 5) -> list[str]:
    convs = []
    for e in kg._adj_idx.get(node["id"], {}).get("out", []):
        if e.get("relation") != "mentioned_in":
            continue
        c = kg.get_node(e["target"])
        if c and c["type"] == "conversation":
            convs.append(c)
    if not convs:
        return []
    convs.sort(key=lambda c: str(c.get("properties", {}).get("date") or ""), reverse=True)
    lines = [f"Mentioned in {len(convs)} conversation(s), newest first "
             f"(open one with get_conversation_history):"]
    for c in convs[:limit]:
        p = c.get("properties", {})
        lines.append(f"  {p.get('date') or '?'} — {p.get('title') or 'Conversation'} (id: {c['label']})")
    return lines


def _props(node: dict) -> list[str]:
    from backend.memory.sensitivity import is_sensitive
    out = []
    for k, v in (node.get("properties", {}) or {}).items():
        if not v or k in ("status", "name", "_text") or k.startswith("_"):
            continue
        sv = str(v)
        if is_sensitive(k, sv):
            sv = "[private — ask the user before sharing]"
        out.append(f"  {k}: {sv[:200]}")
    return out


def _card(kg, node: dict) -> list[str]:
    lines = [f"=== {node['type']}: {_display_name(node)} ==="]
    lines += _props(node)
    det = _details(kg, node)
    if det:
        lines.append("Details:")
        lines += det
    lines += _conversations(kg, node)
    return lines


def recall(query: str = "") -> str:
    if not query or not query.strip():
        return "No query provided. Call recall(\"your search term\") with a specific term to search memories."
    kg = get_graph()
    results = kg.search(query)
    # A name in the query that resolves to a person goes first, even when the wording
    # around it ("Kiran's birthday") would rank other nodes higher.
    direct = None
    for word in [query] + query.replace("'s", " ").replace("’s", " ").split():
        word = word.strip(" ?.,!\"'")
        if len(word) < 3:
            continue
        hit = resolve_entity(kg, word)
        if hit and hit["type"] == "person":
            direct = hit
            break
    if direct:
        results = [direct] + [n for n in results if n["id"] != direct["id"]]
    if not results:
        return f"No memories found for: {query}"
    lines, carded = [], 0
    for node in results[:10]:
        if carded < 3 and node["type"] in ("person", "project", "concept", "user", "organization", "place"):
            lines += _card(kg, node)
            carded += 1
        else:
            lines.append(f"- {node['type']}: {_display_name(node)}")
            lines += _props(node)[:4]
    return "\n".join(lines)


def recall_entity(name: str = "", entity: str = "") -> str:
    name = entity or name
    if not name:
        return "Missing required parameter: name or entity"
    kg = get_graph()
    node = resolve_entity(kg, name)
    if not node:
        people = _person_candidates(kg, name, include_scraped=False)
        others = [n for n in kg.search(name)[:5] if n not in people]
        cands = people + others
        if not cands:
            return f"No entity found: {name}. Nothing in memory matches this name."
        if len(cands) == 1:
            node = cands[0]
        else:
            opts = "; ".join(f"{n['type']}: {_display_name(n)}" for n in cands[:6])
            return (f"'{name}' matches several entries: {opts}. Ask the user which one, or call "
                    f"recall_entity with the full name.")
    return "\n".join(_card(kg, node))


# ------------------------------------------------------------------ delete
def _redact_self(store, fid: str) -> None:
    """Forgetting a fact blanks self-model events that came from records citing it."""
    try:
        from backend.brain.selfmodel.events import redact_source
        for table in ("actions", "suggestions"):
            cols = {r["name"] for r in store._rows(f"PRAGMA table_info({table})")}
            if "evidence" in cols:
                for r in store._rows(f"SELECT id FROM {table} WHERE evidence LIKE ?", (f"%{fid}%",)):
                    redact_source(f"{table}:{r['id']}")
    except Exception:
        pass


def _reject_facts(kg, node_id: str, predicate: str | None = None, obj: str | None = None) -> int:
    store = getattr(kg, "_store", None)
    if store is None:
        return 0
    n = 0
    try:
        for f in store.facts_for(node_id, limit=500):
            if predicate and f["predicate"].lower() != predicate.lower():
                continue
            if obj and obj.lower() not in f["object"].lower():
                continue
            store.update_fact(f["id"], status="rejected")
            n += 1
            _redact_self(store, f["id"])
    except Exception:
        pass
    return n


def delete_entity(name: str = "", entity: str = "") -> str:
    name = entity or name
    if not name:
        return "Missing required parameter: name or entity"
    kg = get_graph()
    exact = resolve_entity(kg, name)
    if not exact:
        if resolve_entity(kg, name, include_scraped=True):
            return f"'{name}' was already removed from memory."
        return f"No entity found: {name}"
    kg.set_status_by_id(exact["id"], "scraped")
    _reject_facts(kg, exact["id"])
    if exact["type"] == "person":
        try:
            from backend.core.planner_store import get_planner
            p = get_planner()
            person = p.find_person(_display_name(exact))
            if person:
                p.delete_person(person["id"], _sync_graph=False)
        except Exception:
            pass
    get_operation_log().record("delete", exact["type"], exact["id"], name,
                                details={"status": "scraped"})
    return (f"Removed {exact['type']} '{_display_name(exact)}' from memory. "
            f"Remembering it again later restores it.")


def forget(entity: str, relation: str | None = None, value: str | None = None) -> str:
    if not relation or not value:
        return delete_entity(entity)
    kg = get_graph()
    node = resolve_entity(kg, entity)
    if not node:
        return f"No entity found: {entity}"
    rel_l, val_l = relation.strip().lower(), value.strip().lower()
    out_edges = [e for e in kg._adj_idx.get(node["id"], {}).get("out", [])
                 if e.get("relation", "").lower() == rel_l]
    targets = [(e, kg.get_node(e["target"])) for e in out_edges]
    exact = [(e, t) for e, t in targets if t and t["label"].strip().lower() == val_l]
    chosen = exact or [(e, t) for e, t in targets if t and val_l in t["label"].lower()]
    removed = sum(1 for e, t in chosen if kg.remove_edge(node["id"], t["id"], e["relation"]))
    removed_facts = _reject_facts(kg, node["id"], relation, value)
    if removed or removed_facts:
        get_operation_log().record("delete", "memory", node["id"], entity,
                                    details={"relation": relation, "target": value})
        return f"Forgot: {_display_name(node)} --[{relation}]--> {value}"
    return f"No matching memory found to forget: {entity} --[{relation}]--> {value}"


def set_status(name: str = "", status: str = "", entity: str = "") -> str:
    name = entity or name
    if not name:
        return "Missing required parameter: name or entity"
    if not status:
        return "Missing required parameter: status"
    kg = get_graph()
    exact = _find_exact_node(kg, name)
    if not exact:
        return f"No entity found: {name}"
    old = exact["properties"].get("status", "active")
    kg.set_status_by_id(exact["id"], status)
    get_operation_log().record("update", exact["type"], exact["id"], name,
                                details={"status": f"{old} -> {status}"})
    return f"Updated '{name}' status: {old} → {status}"
