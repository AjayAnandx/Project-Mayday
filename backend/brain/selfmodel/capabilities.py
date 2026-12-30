"""What Mayday can do, as dated snapshots: tools, MCP servers, models, feature flags.

A snapshot is stored only when the manifest changed; the diff becomes capability_added/removed and
model_change events plus has_tool facts on subject "self". The first snapshot is a silent baseline.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from backend.brain.selfmodel import SUBJECT, _cfg, _store
from backend.brain.selfmodel import events as ev
from backend.core.config import load_config


def _models(cfg: dict) -> dict:
    prov = cfg.get("providers") or {}
    default = prov.get("default")
    chat = (cfg.get(default) or {}).get("model") if default else None
    worker = ((cfg.get("models") or {}).get("worker") or {}).get("model")
    return {k: v for k, v in {"chat": chat or (cfg.get("ollama") or {}).get("model"),
                              "worker": worker,
                              "coder": "claude-code" if (cfg.get("claude_code") or {}).get("enabled", True) else None
                              }.items() if v}


def build_manifest(cfg: dict | None = None, tool_defs: list[dict] | None = None,
                   groups: dict | None = None) -> dict:
    cfg = cfg if cfg is not None else load_config()
    if tool_defs is None:
        from backend.assistant.function_registry import LOCAL_TOOL_DEFINITIONS
        tool_defs = LOCAL_TOOL_DEFINITIONS
    if groups is None:
        try:
            from backend.api.chat import GROUP_SETS  # lazy: chat.py imports a lot
            groups = GROUP_SETS
        except Exception:
            groups = {}
    tools = {}
    for t in tool_defs:
        fn = t.get("function") or t
        name = fn.get("name")
        if name:
            group = next((g for g, names in groups.items() if name in names), "other")
            tools[name] = {"name": name, "group": group, "description": str(fn.get("description") or "")[:160]}
    servers = sorted(((cfg.get("mcp") or {}).get("servers") or {}).keys())
    features = sorted(k for k, v in cfg.items() if isinstance(v, dict) and v.get("enabled") is True)
    return {"tools": [tools[k] for k in sorted(tools)], "mcp_servers": servers, "models": _models(cfg),
            "features": features}


def _hash(manifest: dict) -> str:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


def latest(st=None) -> dict | None:
    st = st or _store()
    if st is None:
        return None
    rows = st._rows("SELECT * FROM capability_snapshots ORDER BY ts DESC, id DESC LIMIT 1")
    return rows[0] if rows else None


def snapshot(now: datetime | None = None, manifest: dict | None = None) -> dict | None:
    st = _store()
    if st is None or not _cfg()["enabled"]:
        return None
    manifest = manifest if manifest is not None else build_manifest()
    h = _hash(manifest)
    prev = latest(st)
    if prev and prev["hash"] == h:
        return None
    ts = (now or datetime.now(timezone.utc)).isoformat()
    with st._lock:
        sid = st._conn.execute("INSERT INTO capability_snapshots(ts, hash, manifest) VALUES (?,?,?)",
                               (ts, h, json.dumps(manifest, sort_keys=True))).lastrowid
    out = {"id": sid, "added": [], "removed": [], "model_changes": {}}
    if not prev:  # baseline: install day must not flood the stream
        for t in manifest["tools"]:
            st.add_fact(subject_id=SUBJECT, predicate="has_tool", object=t["name"], confidence=1.0,
                        quote=f"registry snapshot {sid}", source_ref=f"registry:{sid}")
        return out
    old = json.loads(prev["manifest"])
    old_names = {t["name"] for t in old.get("tools", [])} | set(old.get("mcp_servers", []))
    new_names = {t["name"] for t in manifest["tools"]} | set(manifest["mcp_servers"])
    new_tools = {t["name"] for t in manifest["tools"]}
    out["added"] = sorted(new_names - old_names)
    out["removed"] = sorted(old_names - new_names)
    for name in out["added"]:
        what = "tool" if name in new_tools else "connection"
        ev.record("capability_added", f"I gained the {name} {what}", f"registry:{sid}:{name}", ts=ts, tool=name)
        if name in new_tools:
            st.add_fact(subject_id=SUBJECT, predicate="has_tool", object=name, confidence=1.0,
                        quote=f"registry snapshot {sid}", source_ref=f"registry:{sid}")
    for name in out["removed"]:
        ev.record("capability_removed", f"I lost {name}", f"registry:{sid}:{name}", ts=ts, tool=name)
        for f in st.find_facts(SUBJECT, "has_tool"):
            if f["object"] == name:
                st.update_fact(f["id"], status="superseded", valid_to=ts)
    om, nm = old.get("models", {}), manifest.get("models", {})
    for key in sorted(set(om) | set(nm)):
        if om.get(key) != nm.get(key):
            out["model_changes"][key] = [om.get(key), nm.get(key)]
            ev.record("model_change", f"My {key} model changed from {om.get(key) or 'none'} to {nm.get(key) or 'none'}",
                      f"registry:{sid}:model:{key}", ts=ts)
    if "chat" in out["model_changes"]:
        from backend.brain.selfmodel.continuity import rebaseline
        rebaseline(ev.to_utc(ts), om.get("chat"))
        ev.record("milestone", "My reasoning model changed, so I started re-measuring my strengths",
                  f"registry:{sid}:rebaseline", ts=ts)
    return out


def capabilities_at(ts: str) -> dict | None:
    st = _store()
    if st is None:
        return None
    rows = st._rows("SELECT manifest FROM capability_snapshots WHERE ts <= ? ORDER BY ts DESC, id DESC LIMIT 1",
                    (ts,))
    return json.loads(rows[0]["manifest"]) if rows else None


def first_snapshot_ts() -> str | None:
    st = _store()
    rows = st._rows("SELECT ts FROM capability_snapshots ORDER BY ts LIMIT 1") if st else []
    return rows[0]["ts"] if rows else None
