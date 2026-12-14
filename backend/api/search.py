from fastapi import APIRouter, Query

from backend.core.data_store import get_store
from backend.core.operation_log import get_operation_log
from backend.core.pdf_store import get_pdf_store
from backend.core.project_index import get_project_index
from backend.core.research_index import get_research_index
from backend.memory.knowledge_graph import get_graph

router = APIRouter(prefix="/api/search", tags=["search"])


def _snippet(text: str, query: str, max_len: int = 100) -> str:
    if not text or not query:
        return (text or "")[:max_len]
    q = query.lower()
    text_lower = text.lower()
    idx = text_lower.find(q)
    if idx == -1:
        return text[:max_len]
    start = max(0, idx - 40)
    end = min(len(text), idx + len(q) + 40)
    snippet = text[start:end]
    if start > 0:
        snippet = "..." + snippet
    if end < len(text):
        snippet = snippet + "..."
    return snippet[:max_len]


@router.get("")
def unified_search(q: str = Query("", min_length=1), limit: int = 20):
    store = get_store()
    kg = get_graph()
    olog = get_operation_log()

    todos = store.list_todos(query=q)

    events = store.list_events(query=q)

    conversations = store.search_conversations(q, limit)

    graph_nodes = []
    for node in kg.search(q):
        if len(graph_nodes) >= limit:
            break
        graph_nodes.append({
            "id": node["id"],
            "label": node["label"],
            "type": node["type"],
            "snippet": _snippet(str(node.get("properties", {})), q),
        })

    operations = olog.query(query=q, limit=limit)

    documents = get_pdf_store().search(q, limit)
    document_results = [
        {
            "id": d["id"],
            "title": d.get("title", d.get("filename", "")),
            "snippet": f"{d['filename']} ({d['pages']} pages)",
        }
        for d in documents
    ]

    research_results = get_research_index().search(q, limit)

    project_results = get_project_index().search(q, limit)

    result = {
        "todos": [
            {
                "id": t["id"],
                "title": t["title"],
                "snippet": _snippet(t.get("description", ""), q) or t["title"],
            }
            for t in todos[:limit]
        ],
        "events": [
            {
                "id": e["id"],
                "title": e["title"],
                "snippet": f"{e['start_time'][:10]} — {e.get('description', '')[:60]}" if e.get("description") else e["start_time"][:10],
            }
            for e in events[:limit]
        ],
        "conversations": conversations[:limit],
        "graph_nodes": graph_nodes[:limit],
        "operations": [
            {
                "id": op.get("id", ""),
                "action": op.get("action", ""),
                "entity_type": op.get("entity_type", ""),
                "entity_name": op.get("entity_name", ""),
                "timestamp": op.get("timestamp", ""),
            }
            for op in operations[:limit]
        ],
        "documents": document_results[:limit],
        "research": [
            {
                "id": f"{r['kind']}:{r['slug']}:{r.get('filename', '')}",
                "kind": r["kind"],
                "topic": r["topic"],
                "slug": r["slug"],
                "filename": r.get("filename", ""),
                "snippet": r["snippet"],
            }
            for r in research_results
        ],
        "projects": [
            {
                "id": f"project:{r['folder']}:{r['rel_path']}",
                "folder": r["folder"],
                "filename": r["filename"],
                "rel_path": r["rel_path"],
                "snippet": r["snippet"],
            }
            for r in project_results
        ],
    }
    result["top"] = _merge_top(result, limit)
    return result


# Result keys that hold hits, with the field that names each hit.
_TOP_KINDS = {"todos": "title", "events": "title", "conversations": "title", "graph_nodes": "label",
              "operations": "entity_name", "documents": "title", "research": "topic", "projects": "rel_path"}


def _merge_top(result: dict, limit: int) -> list[dict]:
    """One list across all stores: reciprocal-rank fusion of each store's own ranking (rank 1 of every store first)."""
    from backend.brain.context import _rrf
    hits = {f"{kind}:{h['id']}": {"kind": kind, "id": h["id"], "title": h.get(name) or "", "snippet": h.get("snippet", "")}
            for kind, name in _TOP_KINDS.items() for h in result.get(kind, [])}
    scores = _rrf([[f"{kind}:{h['id']}" for h in result.get(kind, [])] for kind in _TOP_KINDS])
    return [hits[k] for k in sorted(scores, key=scores.get, reverse=True)[:limit]]


@router.get("/prefix")
def prefix_search(q: str = Query("", min_length=1), limit: int = 20):
    """Autocomplete over planner items: a title or any word in it starts with q."""
    from backend.core.planner_store import get_planner
    needle = q.strip().lower()
    todos, events = [], []
    for it in get_planner().all_items():
        title = it["title"]
        words = [title.lower(), *title.lower().split()]
        if not any(w.startswith(needle) for w in words):
            continue
        bucket = events if it["kind"] == "event" else todos
        if len(bucket) < limit:
            bucket.append({"id": it["id"], "title": title})
    return {"todos": todos, "events": events, "conversations": []}
