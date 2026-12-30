"""Self-QA: questions about Mayday's own history, answered by its self tools and checked against the tables.

Tool-level, no LLM: an item is correct when its expected value appears in the tool's output.
"""
from __future__ import annotations

import json
import random
from collections import Counter
from datetime import datetime

from backend.brain.selfmodel import _store
from backend.brain.selfmodel import tools as t


def _day(ts: str) -> str:
    return datetime.fromisoformat(ts).astimezone().date().isoformat()


def generate(n: int = 20, seed: int = 0) -> list[dict]:
    st = _store()
    if st is None:
        return []
    items = []
    calls = Counter((r["tool"], _day(r["ts"])) for r in st._rows(
        "SELECT tool, ts FROM self_events WHERE kind='tool_call' AND tool IS NOT NULL"))
    for (tool, day), c in calls.items():
        items.append({"q": f"How many times did you call {tool} on {day}?", "tool": "my_activity",
                      "args": {"day": day}, "expect": f"{tool} {c}"})
    snaps = st._rows("SELECT ts, manifest FROM capability_snapshots ORDER BY ts, id")
    if snaps:
        first = _day(snaps[0]["ts"])
        for r in st._rows("SELECT ts, tool FROM self_events WHERE kind='capability_added' AND tool IS NOT NULL"):
            items.append({"q": f"When was {r['tool']} added?", "tool": "my_changes",
                          "args": {"since": first, "area": r["tool"]}, "expect": _day(r["ts"])})
        by_day = {_day(s["ts"]): json.loads(s["manifest"]) for s in snaps}  # last snapshot of each day wins
        for day, m in by_day.items():
            if (m.get("models") or {}).get("chat"):
                items.append({"q": f"Which chat model were you using on {day}?", "tool": "capabilities_at",
                              "args": {"date": day}, "expect": m["models"]["chat"]})
    for r in st._rows("SELECT ts, summary FROM self_events WHERE kind='code_change'"):
        items.append({"q": f"What changed on {_day(r['ts'])}?", "tool": "my_changes",
                      "args": {"since": _day(r["ts"])}, "expect": r["summary"].split(" — ")[0]})
    random.Random(seed).shuffle(items)
    return items[:n]


def score(items: list[dict]) -> dict:
    correct = sum(str(i["expect"]) in t.FUNCTIONS[i["tool"]](**i["args"]) for i in items)
    return {"n": len(items), "correct": correct, "accuracy": correct / len(items) if items else 0.0}


if __name__ == "__main__":
    print("self_qa", score(generate(50)))


_ASK = ("These are your own records:\n{records}\n\nQuestion about yourself: {q}\n"
        "Answer in one short sentence using only the records.")


def score_model(items: list[dict], llm) -> dict:
    """Model-level self-QA: the chat model answers from the same tool output. Measures how well the CURRENT
    model reads its own records, so it changes when the model changes (score() above does not)."""
    correct = 0
    for i in items:
        records = t.FUNCTIONS[i["tool"]](**i["args"])
        try:
            content, _ = llm.extract_response(llm.chat([{"role": "user", "content": _ASK.format(records=records[:3000], q=i["q"])}]))
        except Exception:
            content = ""
        correct += str(i["expect"]).lower() in (content or "").lower()
    return {"n": len(items), "correct": correct, "accuracy": correct / len(items) if items else 0.0}
