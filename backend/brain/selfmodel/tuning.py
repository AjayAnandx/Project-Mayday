"""Level 5, prompt self-tuning: Mayday proposes one short rule for its own prompt from a cited struggle.
The user approves it. An active rule is rolled back automatically if the overall tool success rate drops.
Versions are kept in meta 'self_prompt_rules' as a list of {id, text, evidence, status, ...}.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from backend.brain.selfmodel import NO_FEELINGS, SUBJECT, _cfg, _store
from backend.brain.selfmodel import events as ev

KEY = "self_prompt_rules"
MAX_ACTIVE = 5
TRIAL_DAYS = 7
DROP = 0.05  # roll back if the success rate falls more than 5 points


def rules() -> list[dict]:
    st = _store()
    return json.loads((st.get_meta(KEY) if st else None) or "[]")


def _save(rs: list[dict]) -> None:
    _store().set_meta(KEY, json.dumps(rs))


def active_text() -> str:
    act = [r["text"] for r in rules() if r["status"] == "active"]
    return ("Rules I set for myself from my own failures: " + " ".join(act)) if act else ""


def _ok_rate(since: str, until: str | None = None) -> tuple[int, float | None]:
    st = _store()
    q = "SELECT COUNT(*) AS n, SUM(ok) AS ok FROM self_events WHERE kind='tool_call' AND ts >= ?"
    args = [since]
    if until:
        q += " AND ts < ?"
        args.append(until)
    r = st._rows(q, tuple(args))[0]
    n = int(r["n"] or 0)
    return n, (int(r["ok"] or 0) / n if n else None)


_PROMPT = """You are Mayday. From the struggle below, write ONE short instruction (max 25 words) you will follow
in future replies to avoid it. {rule} Do not change safety, approval or privacy behaviour.
Struggle [{fid}]: {text}
Return JSON only: {{"rule": "...", "evidence": ["{fid}"]}}
JSON:"""


def propose(llm) -> dict | None:
    """Weekly: at most one pending rule, from the newest 'struggling' fact that has none yet."""
    st = _store()
    if st is None or not _cfg()["enabled"]:
        return None
    rs = rules()
    if any(r["status"] == "pending" for r in rs):
        return None
    used = {r.get("struggle") for r in rs}  # by text: self_reflect makes a new fact id each week
    fact = next((f for f in reversed(st.find_facts(SUBJECT, "struggling")) if f["object"] not in used), None)
    if not fact:
        return None
    from backend.brain.reflection import _ask
    data = _ask(llm, _PROMPT.format(rule=NO_FEELINGS, fid=fact["id"], text=fact["object"])) or {}
    text = " ".join(str(data.get("rule") or "").split())[:200]
    if not text:
        return None
    r = {"id": "pr_" + uuid.uuid4().hex[:8], "text": text, "evidence": [fact["id"]], "struggle": fact["object"],
         "status": "pending",
         "created_at": datetime.now(timezone.utc).isoformat()}
    _save(rs + [r])
    return r


def decide(rule_id: str, approve: bool) -> dict:
    """User only (API). Approving starts a trial that records the success rate of the 7 days before."""
    rs = rules()
    r = next((x for x in rs if x["id"] == rule_id), None)
    if r is None or r["status"] not in ("pending", "active"):
        raise ValueError("no such pending or active rule")
    now = datetime.now(timezone.utc)
    if approve and r["status"] == "active":
        return r  # already adopted: a second click changes nothing
    if approve and r["status"] == "pending":
        if sum(x["status"] == "active" for x in rs) >= MAX_ACTIVE:
            raise ValueError(f"at most {MAX_ACTIVE} active rules")
        n, before = _ok_rate((now - timedelta(days=TRIAL_DAYS)).isoformat())
        r.update(status="active", activated_at=now.isoformat(),
                 rate_before=before if n >= _cfg()["min_calls"] else None)  # too little data: no rollback test
        ev.record("milestone", f"I adopted a rule for myself: {r['text']}", f"prompt_rule:{r['id']}")
    else:
        r.update(status="rejected" if r["status"] == "pending" else "retired", decided_at=now.isoformat())
    _save(rs)
    return r


def check_rollbacks(now: datetime | None = None) -> list[str]:
    """Nightly: after the trial, roll back a rule whose success rate is clearly worse than before."""
    if _store() is None or not _cfg()["enabled"]:
        return []
    now = now or datetime.now(timezone.utc)
    rs, out = rules(), []
    for r in rs:
        if r["status"] != "active" or r.get("verdict") or r.get("rate_before") is None:
            continue
        start = r["activated_at"]
        if start > (now - timedelta(days=TRIAL_DAYS)).isoformat():
            continue
        n, after = _ok_rate(start, (datetime.fromisoformat(start) + timedelta(days=TRIAL_DAYS)).isoformat())
        if n < _cfg()["min_calls"] or after is None:
            continue
        r["rate_after"] = round(after, 4)
        if after < r["rate_before"] - DROP:
            r.update(status="rolled_back", verdict="worse")
            ev.record("milestone", f"I rolled back my rule \"{r['text'][:80]}\": tool success went "
                                   f"{r['rate_before']:.0%} → {after:.0%}", f"prompt_rule:{r['id']}:rollback")
            out.append(r["id"])
        else:
            r["verdict"] = "kept"
    _save(rs)
    return out
