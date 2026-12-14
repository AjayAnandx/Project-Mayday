"""A1: one entry point for what the browser extension and the clipboard watcher report.

    ingest_page(url, title)   -> {"accepted", "kind", ...}
    ingest_clip(text)         -> {"accepted", "kind", ...}

Both are OFF unless `brain.sensors.browser` / `brain.sensors.clipboard` is true. What is saved is the domain, the
kind and (for non-private kinds) a short topic; the full URL, the title and the copied text stay in memory only
(`page_kind.remember_*`, 2 h / 30 min). Only kinds that could matter to a goal are also written to the watch log,
so "what did Mayday see?" stays readable and A2 has evidence it can cite (`w:<id>`).
"""
from __future__ import annotations

import logging

from backend.brain import page_kind
from backend.core.config import load_config

logger = logging.getLogger(__name__)

# Worth a row in the watch log (the rest are only counted as signals).
NOTABLE_PAGES = {"travel_booking", "restaurant", "shopping", "receipt", "code_review", "health", "finance"}
NOTABLE_CLIPS = {"tracking_number", "error_trace", "date_time", "amount"}


def _cfg() -> dict:
    s = (load_config().get("brain", {}) or {}).get("sensors", {}) or {}
    return {"browser": bool(s.get("browser", False)), "clipboard": bool(s.get("clipboard", False)),
            "blocklist": [str(x) for x in (s.get("browser_blocklist") or [])]}


def _observe(source: str, kind: str, summary: str, entities: dict, ref: str | None, compartment: str | None) -> dict | None:
    from backend.brain import compartments
    from backend.brain.watch import inbox
    comp = compartments.restrictive(compartments.classify(summary), compartment or compartments.classify(""))
    ev = inbox.observe(source, kind, entities, summary, ref=ref, compartment=comp)
    if not ev.get("duplicate"):
        inbox.decide(ev["id"], "ignored", "context only: used for goal inference")
    return ev


def ingest_page(url: str, title: str = "") -> dict:
    c = _cfg()
    if not c["browser"]:
        return {"accepted": False, "reason": "browser watching is off"}
    info = page_kind.classify_page(url, title, c["blocklist"])
    if info is None:
        return {"accepted": False, "reason": "not a page to watch"}
    from backend.brain.signals import publish
    value = {"domain": info["domain"], "kind": info["kind"], **({"topic": info["topic"]} if info["topic"] else {})}
    publish("page_view", "browser", value, subject=info["domain"],
            sensitivity=info["compartment"] or "normal")
    page_kind.remember_page(url, title, info)
    if info["kind"] in NOTABLE_PAGES:
        word = {"travel_booking": "a travel booking page", "restaurant": "a restaurant page", "shopping": "a shopping page",
                "receipt": "an order or receipt page", "code_review": "a code review page",
                "health": "a health page", "finance": "a finance page"}[info["kind"]]
        topic = f" about {info['topic']}" if info["topic"] else ""
        _observe("browser", info["kind"], f"Looked at {word}{topic} on {info['domain']}", {**info["entities"], "domain": info["domain"],
                 **({"topic": info["topic"]} if info["topic"] else {})}, None, info["compartment"])
    return {"accepted": True, "kind": info["kind"], "domain": info["domain"]}


def ingest_clip(text: str) -> dict:
    c = _cfg()
    if not c["clipboard"]:
        return {"accepted": False, "reason": "clipboard watching is off"}
    info = page_kind.classify_clip(text)
    if info is None:
        return {"accepted": False, "reason": "dropped"}
    from backend.brain.signals import publish
    publish("clipboard", "clipboard", {"kind": info["kind"], "length": info["length"]})
    page_kind.remember_clip({"kind": info["kind"], "value": info["keep"]})
    if info["kind"] in NOTABLE_CLIPS:
        _observe("clipboard", info["kind"], f"Copied something that looks like {info['kind'].replace('_', ' ')}",
                 {"kind": info["kind"]}, None, None)
    return {"accepted": True, "kind": info["kind"]}
