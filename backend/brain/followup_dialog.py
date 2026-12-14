"""The conversation side of follow-up threads: the opener, reading replies, choosing the next question.

    compose_opener(row, llm)    -> (plain text, OpenUI program with chips)
    analyse_reply(row, text, llm) -> {engagement, wants_to_stop, topic_changed, facts, sentiment, confident}
    plan_next(row, analysis)    -> (next_stage | None, finished)
    guidance(row, mode, ...)    -> the "FOLLOW-UP IN PROGRESS" block injected into the system prompt

Heuristics decide the obvious cases ("ok", "not now", a long answer about the exam) with no model
call. The worker model is used only for ambiguous replies and to extract facts, on redacted text.
Replies are never judged right or wrong here: only engagement and stop signals.
"""
from __future__ import annotations

import json
import logging
import re

from backend.brain import followups as fu

logger = logging.getLogger(__name__)

STAGES = {
    "exam": ["how_was_it", "which_paper", "hard_parts", "offer_crosscheck", "review", "wrap_up"],
    "interview": ["how_was_it", "which_paper", "hard_parts", "wrap_up"],
    "presentation": ["how_was_it", "hard_parts", "wrap_up"],
    "appointment": ["how_was_it", "wrap_up"],
}
STAGE_HINTS = {
    "how_was_it": "ask how it went (was it easy or tough?)",
    "which_paper": "ask which paper/subject it was and what they wrote about",
    "hard_parts": "ask which part was hardest, or which questions they're unsure about",
    "offer_crosscheck": ("offer to cross-check: if they share the question paper (PDF via the paperclip) and what "
                         "they wrote, you will solve it independently and compare. Say your answers can be wrong "
                         "and they should verify with their textbook. Make it easy to say no"),
    "review": ("they shared the paper or their answers: read it (read_pdf / search_pdfs), solve each question "
               "yourself, then show a comparison (question, their answer, your answer, match or differ, how sure "
               "you are). Never claim to be certain"),
    "wrap_up": "ask if there's anything they want to plan next (revision, the next exam, a break)",
}
CHIPS = {
    "how_was_it": ["It was easy", "It was tough", "Mixed, some good some bad", "Not now"],
    "offer_crosscheck": ["Yes, let's check", "Maybe later", "No thanks"],
}
OPENERS = {
    "exam": "Hey! How did your{subj} exam go? Was it easy or tough?",
    "interview": "Hey! How did your{subj} interview go? Did it feel good?",
    "presentation": "Hey! How did your{subj} presentation go?",
    "appointment": "Hey! How did your{subj} appointment go? Everything okay?",
}

# "don't want" only with talking words: "I don't want to fail again" is an answer, not a stop
_NO_TALK = r"don'?t (want|wanna|feel like) (to )?(talk|talking|discuss|discussing|get into|go into|think about|thinking about)|don'?t ask"
_STOP = re.compile(
    rf"\b(not now|skip( this| it)?|stop (asking|it|this)|{_NO_TALK}|leave it|no thanks|"
    r"no thank you|drop it|never ?mind|forget it|change the topic|another topic|talk about something else|"
    r"i'?d rather not|maybe later|ask me later)\b", re.I)
# Saying "no" to ONE offer (the paper cross-check) is not saying "stop talking about my exam".
_HARD_STOP = re.compile(r"\b(stop (asking|it|this)|drop it|leave it|never ?mind|forget it|change the topic|"
                        rf"another topic|talk about something else|{_NO_TALK}|"
                        r"i'?d rather not)\b", re.I)
_DECLINE = re.compile(r"\b(no thanks|no thank you|maybe later|not now|skip( it| this)?|nah|don'?t need|no need|"
                      r"not really|i'?ll pass|later)\b", re.I)
_UPLOADED = re.compile(r"^\s*I've uploaded a document", re.I)
_ACCEPT = re.compile(r"\b(yes|yeah|yep|sure|ok(ay)?|let'?s (check|do|go)|go ahead|please|do it|sounds good)\b", re.I)
_LOW = {"ok", "okay", "k", "kk", "hmm", "hm", "mm", "fine", "cool", "sure", "yes", "yeah", "yep", "no", "nope",
        "idk", "dunno", "maybe", "nothing", "nah", "hi", "hello", "thanks", "ty", "lol", "haha", "oh", "ah"}
_REQUEST = re.compile(
    r"^\s*(?:please\s+)?(?:remind me|set (?:a|an|my)|play |open |show me|send |find |search |add (?:a|an|to) |"
    r"create |make (?:a|an) |what(?:'s| is| are) |when |how (?:do|to|can) |can you |could you |tell me about |"
    r"call |email |book |schedule |translate |write (?:a|an|me) )", re.I)
_ON_TOPIC = re.compile(r"\b(exam|test|paper|question|marks?|score|easy|tough|hard|difficult|answer|wrote|written|"
                       r"subject|syllabus|interview|presentation|went|result|portion|section|chapter|time|"
                       r"nervous|stress|confident|failed?|passed?)\b", re.I)
# "mixed" first: "some good some bad" must not read as easy
_DIFFICULTY = [("mixed", r"\b(mixed|average|okay-?ish|so-?so|medium|moderate|some good|half)\b"),
               ("easy", r"\b(easy|simple|piece of cake|smooth|went well|great|good)\b"),
               ("tough", r"\b(tough|hard|difficult|brutal|terrible|bad|lengthy|struggled|killer|rough)\b")]
_NEG = r"(?:\b(?:not|never|no|isnt|wasnt|didnt|dont)\b|n't)"
_NEGATED = re.compile(_NEG + r"\s+(\w+\s+)?$")  # a negation just before the word ("not easy", "wasn't that good")


# Words that tie a message in ANOTHER conversation to this thread. Narrower than _ON_TOPIC on purpose:
# "write a unit test", "what time is it" or "it went fine" in a new chat are not about the exam.
_THREAD_WORDS = {"exam": r"exams?|paper|viva|midterms?|finals?",
                 "interview": r"interviews?|interviewers?",
                 "presentation": r"presentations?|pitch|demo|slides",
                 "appointment": r"appointments?|check-?up|doctor|dentist|surgery"}


def mentions_thread(row: dict, text: str) -> bool:
    """Does this message name the thread's own subject or event (e.g. "physics", "the exam")?"""
    alts = [_THREAD_WORDS.get(row.get("topic") or "", "")]
    if row.get("subject"):
        alts.append(re.escape(row["subject"]))
    pat = "|".join(a for a in alts if a)
    return bool(pat) and bool(re.search(rf"\b(?:{pat})\b", text or "", re.I))


def stages_for(topic: str) -> list[str]:
    return STAGES.get(topic, STAGES["appointment"])


# ── opener ──────────────────────────────────────────────────────────────────

def _subj(row: dict) -> str:
    return f" {row['subject']}" if row.get("subject") else ""


def fallback_opener(row: dict) -> str:
    return OPENERS.get(row["topic"], OPENERS["appointment"]).format(subj=_subj(row))


def _clean_line(s: str) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip().strip('"'))
    return s[:280]


def compose_opener(row: dict, llm=None) -> tuple[str, str]:
    """(plain text, OpenUI program). Model-written when allowed and available, else a warm template."""
    text = fallback_opener(row)
    if llm is not None and fu.settings()["cloud_worker"]:
        try:
            from backend.memory.sensitivity import redact
            facts = fu.facts_of(row)
            prompt = (
                "You are Mayday, a warm personal assistant who remembers what the user told you. Write ONE "
                "short, natural message (max 2 sentences) opening a check-in. The user told you earlier: "
                f"\"{redact(row['source_text'])}\". That {row['topic']}"
                f"{' (' + row['subject'] + ')' if row['subject'] else ''} should be over by now. "
                "Ask how it went and whether it was easy or tough. Sound like a friend, not a survey: no "
                "bullet points, no emojis, no more than one question. Output only the message."
                + (f" Known: {redact(json.dumps(facts))}." if facts else ""))
            resp = llm.chat(messages=[{"role": "user", "content": prompt}], stream=False, tools=[], temperature=0.4)
            out, _ = llm.extract_response(resp)
            out = _clean_line(out or "")
            if 8 <= len(out) <= 280 and out.count("?") >= 1:
                text = out
        except Exception as e:
            logger.debug("opener LLM failed: %s", e)
    return text, opener_program(row, text)


def opener_program(row: dict, text: str) -> str:
    from backend.core.openui_builder import Spec
    spec = Spec()
    kids = [spec.text(text)]
    chips = CHIPS.get(row.get("stage") or "how_was_it")
    if chips:
        kids.append(spec.add("QuickReplies", chips))
    return spec.build(kids)


# ── reading a reply ─────────────────────────────────────────────────────────

def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z']+", text.lower())


def _facts_from_text(text: str) -> dict:
    low = text.lower()
    out = {}
    for label, rx in _DIFFICULTY:
        # "not easy" / "wasn't that good" say nothing reliable: skip and let the model read it
        if any(not _NEGATED.search(low[:m.start()]) for m in re.finditer(rx, low)):
            out["difficulty"] = label
            break
    m = re.search(r"\b(?:paper|section)\s*(\d+|[ivx]+|[a-d])\b", low)
    if m:
        out["paper"] = f"paper {m.group(1)}"
    return out


def quick_signals(text: str) -> dict:
    """Free, instant read of a reply. ``confident`` False means a model should look too."""
    t = (text or "").strip()
    words = _words(t)
    base = {"engagement": "medium", "wants_to_stop": False, "topic_changed": False,
            "facts": _facts_from_text(t), "sentiment": "neutral", "confident": False}
    if _STOP.search(t):
        return {**base, "engagement": "off", "wants_to_stop": True, "confident": True}
    if not words or (len(words) <= 2 and all(w in _LOW for w in words)):
        return {**base, "engagement": "low", "confident": True}
    if _REQUEST.search(t) and not _ON_TOPIC.search(t):
        return {**base, "engagement": "low", "topic_changed": True, "confident": True}
    if len(words) >= 12 and _ON_TOPIC.search(t):
        return {**base, "engagement": "high", "confident": True}
    if base["facts"].get("difficulty") and len(words) <= 6 and not re.search(_NEG, t.lower()):
        return {**base, "engagement": "medium", "confident": True}  # "it was tough" is a real answer
    return base


def _parse_json(content: str) -> dict:
    m = re.search(r"\{.*\}", content or "", re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def analyse_reply(row: dict, text: str, llm=None) -> dict:
    """Engagement + facts for one user reply. Never raises."""
    if _UPLOADED.search(text or ""):
        # the chat's attach button sends this when the user shares the paper (PDF or photos): that IS the
        # answer to the cross-check offer, whatever stage we were at
        return {"engagement": "high", "wants_to_stop": False, "topic_changed": False, "sentiment": "neutral",
                "confident": True, "facts": {"crosscheck": "accepted", "paper_shared": "yes"}}
    if row.get("stage") == "offer_crosscheck" and not _HARD_STOP.search(text or ""):
        # the answer to the cross-check offer: accept / decline, never a reason to end the check-in
        base = {"engagement": "medium", "wants_to_stop": False, "topic_changed": False, "sentiment": "neutral",
                "confident": True}
        if _DECLINE.search(text or ""):
            return {**base, "facts": {"crosscheck": "declined"}}
        if _ACCEPT.search(text or ""):
            return {**base, "engagement": "high", "facts": {"crosscheck": "accepted"}}
    sig = quick_signals(text)
    if sig["confident"] and not (sig["engagement"] == "high" and llm is not None and fu.settings()["cloud_worker"]):
        return sig
    if llm is None or not fu.settings()["cloud_worker"]:
        return sig
    try:
        from backend.memory.sensitivity import redact
        prompt = (
            f"A user is replying to a friendly check-in about their {row['topic']}"
            f"{' (' + row['subject'] + ')' if row['subject'] else ''}. Your last question was about: "
            f"{STAGE_HINTS.get(row['stage'], 'how it went')}.\nUser reply: \"{redact(text)[:600]}\"\n\n"
            "Return ONLY JSON: {\"engagement\": \"high|medium|low|off\", \"sentiment\": \"positive|neutral|negative\", "
            "\"wants_to_stop\": bool, \"topic_changed\": bool, \"facts\": {\"difficulty\": \"easy|tough|mixed|\", "
            "\"paper\": \"\", \"hard_parts\": \"\", \"score\": \"\", \"notes\": \"\"}}. "
            "engagement=low/off if they brush it off or give nothing; topic_changed=true if they moved to an "
            "unrelated request; wants_to_stop=true only if they ask not to talk about it. Do not invent facts.")
        resp = llm.chat(messages=[{"role": "user", "content": prompt}], stream=False, tools=[], temperature=0)
        content, _ = llm.extract_response(resp)
        data = _parse_json(content or "")
    except Exception as e:
        logger.debug("analyse_reply LLM failed: %s", e)
        return sig
    if not data:
        return sig
    out = dict(sig)
    eng = str(data.get("engagement", "")).lower()
    if eng in fu.ENGAGEMENT:
        out["engagement"] = eng
    out["sentiment"] = data.get("sentiment") if data.get("sentiment") in ("positive", "neutral", "negative") else "neutral"
    # a model can add a stop/topic change the heuristics missed; it can never cancel one they saw
    out["wants_to_stop"] = bool(sig["wants_to_stop"] or data.get("wants_to_stop") is True)
    out["topic_changed"] = bool(sig["topic_changed"] or data.get("topic_changed") is True)
    facts = dict(sig["facts"])
    for k, v in (data.get("facts") or {}).items():
        if k in ("difficulty", "paper", "hard_parts", "score", "notes") and isinstance(v, str) and v.strip():
            facts[k] = v.strip()[:160]
    if facts.get("difficulty") not in (None, "easy", "tough", "mixed"):
        facts.pop("difficulty")
    out["facts"], out["confident"] = facts, True
    return out


# ── choosing the next question ──────────────────────────────────────────────

def _satisfied(stage: str, facts: dict) -> bool:
    return {"how_was_it": "difficulty" in facts, "which_paper": "paper" in facts,
            "hard_parts": "hard_parts" in facts}.get(stage, False)


def plan_next(row: dict, analysis: dict) -> tuple[str | None, bool]:
    """(stage to ask next, finished). Never repeats a stage, never skips more than answered ones."""
    ladder = stages_for(row["topic"])
    facts = {**fu.facts_of(row), **(analysis.get("facts") or {})}
    try:
        i = ladder.index(row["stage"])
    except ValueError:
        i = 0
    if row["stage"] == ladder[-1]:
        return None, True  # the wrap-up question has been answered
    if facts.get("paper_shared") and "review" in ladder and row["stage"] != "review":
        return "review", False  # they handed us the paper: do the cross-check now
    if row["stage"] == "offer_crosscheck" and facts.get("crosscheck") == "declined":
        return "wrap_up", False  # no paper review: go straight to the wrap-up
    j = i + 1
    while j < len(ladder) - 1 and _satisfied(ladder[j], facts):
        j += 1
    return ladder[j], False


# ── system-prompt guidance ──────────────────────────────────────────────────

def guidance(row: dict, mode: str, next_stage: str | None = None, facts: dict | None = None) -> str:
    """``mode``: ack (event just announced) | ask | finish | stop."""
    what = f"{row['topic']}{' (' + row['subject'] + ')' if row.get('subject') else ''}"
    if mode == "ack":
        return (f"\n\n### FOLLOW-UP\nThe user just told you about an upcoming {what}. In ONE warm sentence wish them "
                "well and say you'll ask how it went afterwards. Do not ask them questions about it now.")
    if mode == "stop":
        return (f"\n\n### FOLLOW-UP ENDED\nYou were checking in about the user's {what} but they don't want to go on "
                "with it. Acknowledge in at most one short line, NEVER bring the {what} up again, and move on: "
                "answer whatever they asked, or offer help with what's next in their day.".replace("{what}", what))
    known = ", ".join(f"{k}: {v}" for k, v in (facts or {}).items() if v)
    base = (f"\n\n### FOLLOW-UP IN PROGRESS ({what})\nYou are in a friendly check-in with the user about their {what}. "
            + (f"What you know so far: {known}. " if known else ""))
    if mode == "finish":
        return base + ("This is the end of the check-in: respond warmly to what they said in one or two sentences, "
                       "with NO question about the topic, and let them lead.")
    if next_stage == "review":
        return base + (
            "They agreed to the cross-check. If they haven't shared the paper yet, tell them how: attach the "
            "question paper PDF with the paperclip, and type or paste what they wrote. Once you have the paper "
            "(read_pdf / search_pdfs): solve each question yourself FIRST, then show a comparison (question, "
            "their answer, your answer, match or differ, how sure you are). Say plainly that your answers can be "
            "wrong and they should verify with their textbook. Never mark them 'wrong' as fact, say 'differs'. "
            "Keep it kind. Ask no extra questions.")
    hint = STAGE_HINTS.get(next_stage or "", "ask one natural follow-up")
    return base + ("First react to what they just said in one short, human sentence (be kind if it went badly, "
                   "never judge their answers). Then ask exactly ONE question: "
                   f"{hint}. Never ask two questions, no lists, no survey tone. If they seem uninterested, drop it.")
