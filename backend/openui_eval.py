"""Live eval: does the model design a valid UI for every reply?

Sends everyday prompts to a RUNNING backend over /ws/chat (the real engine, tools and model),
then parses each final reply with the real frontend parser (frontend/scripts/openui-contract.mjs).

    python -m backend.openui_eval                 # default prompts, ws://localhost:8772
    python -m backend.openui_eval --url ws://localhost:8771/ws/chat --only weather,howto

Prompts are read-only (no task creation, no email sending). Each runs in a new conversation.
Reports: parse rate (target ≥ 90%), plain-markdown replies, components used, seconds per reply.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

PROMPTS = {
    "smalltalk": "hey mayday, how's it going?",
    "villas": "find me airbnb villas in goa with a pool for 12 people under 15k a night",
    "weather": "what's the weather in chennai today?",
    "compare": "compare the iphone 16 and the pixel 9 for me",
    "howto": "how do I make filter coffee at home?",
    "facts": "tell me about the eiffel tower",
    "data": "show me india's GDP growth for the last 5 years as a chart",
    "today": "what's on my plate today?",
    "plan": "help me plan a 3 day trip to munnar",
    "explain": "explain what a vector database is in simple terms",
}

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
BARE_ROOT = re.compile(r"^[ \t]*root[ \t]*=[ \t]*Stack\(", re.M)
FENCED = re.compile(r"```[ \t]*open-?ui[\w-]*[ \t]*\r?\n([\s\S]*?)(?:\r?\n```|$)", re.I)


def extract_program(reply: str) -> str | None:
    m = FENCED.search(reply)
    if m:
        return m.group(1).strip()
    m = BARE_ROOT.search(reply)
    return reply[m.start():].strip() if m else None


async def ask(url: str, text: str, timeout: float) -> tuple[str, float]:
    import websockets
    async with websockets.connect(url, max_size=None) as ws:
        await ws.send(json.dumps({"type": "new_conversation"}))
        t0 = time.time()
        await ws.send(json.dumps({"type": "message", "content": text}))
        final = ""
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout))
            if m.get("type") in ("final", "token") and not m.get("stream"):
                final = m.get("content") or final
            if m.get("type") == "done":
                return final, time.time() - t0


def parse_all(programs: list[dict]) -> dict[str, dict]:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(programs, f, ensure_ascii=False)
    proc = subprocess.run(["node", "scripts/openui-contract.mjs", f.name], cwd=FRONTEND,
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    return {r["name"]: r for r in out["report"]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://localhost:8772/ws/chat")
    ap.add_argument("--only", default="", help="comma-separated prompt names")
    ap.add_argument("--timeout", type=float, default=300)
    args = ap.parse_args()
    names = [n for n in (args.only.split(",") if args.only else PROMPTS) if n in PROMPTS]

    rows = []
    for name in names:
        try:
            reply, secs = asyncio.run(ask(args.url, PROMPTS[name], args.timeout))
        except Exception as e:  # keep going; one failure shouldn't stop the eval
            reply, secs = f"(error: {e})", 0.0
        rows.append({"name": name, "reply": reply, "secs": secs, "program": extract_program(reply)})
        print(f"  {name:<10} {secs:5.1f}s  {'UI' if rows[-1]['program'] else 'markdown'}", flush=True)

    parsed = parse_all([{"name": r["name"], "lang": r["program"]} for r in rows if r["program"]])
    comps: Counter = Counter()
    ok = 0
    print("\nname        result       components")
    for r in rows:
        rep = parsed.get(r["name"])
        if rep is None:
            status = "markdown"
        elif rep["ok"]:
            status, ok = "ok", ok + 1
        else:
            status = "BROKEN"
        used = sorted(set(re.findall(r"=\s*([A-Z]\w*)\(", r["program"] or "")))
        comps.update(used)
        problems = "" if not rep or rep["ok"] else f"  {rep['problems'][:2]}"
        print(f"{r['name']:<11} {status:<12} {', '.join(used)}{problems}")

    n = len(rows)
    ui = sum(1 for r in rows if r["program"])
    print(f"\nUI replies: {ui}/{n}   valid: {ok}/{n} ({ok / n:.0%})   "
          f"avg {sum(r['secs'] for r in rows) / max(n, 1):.1f}s")
    print("components:", ", ".join(f"{c}×{k}" for c, k in comps.most_common()))
    return 0 if ok / max(n, 1) >= 0.9 else 1


if __name__ == "__main__":
    sys.exit(main())
