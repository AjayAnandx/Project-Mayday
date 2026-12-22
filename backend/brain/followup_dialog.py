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
PREP_LADDER = ["prep_check", "offer_help"]
GAP_LADDER = ["gap_ask"]
STAGE_HINTS = {
    "prep_check": "ask whether they have had a chance to prepare, and whether they would like your help",
    "offer_help": ("react to what they told you in one short sentence, then offer concrete help in ONE question "
                   "(a revision plan, practice questions, or blocking study time). Say what you would do"),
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
PREP_CHIPS = ["I'm ready", "Could use help", "Not yet"]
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


def stages_for(topic: str, kind: str = "after") -> list[str]:
    if kind == "prep":
        return PREP_LADDER
    if kind == "gap":
        return GAP_LADDER
    return STAGES.get(topic, STAGES["appointment"])


# ── opener ──────────────────────────────────────────────────────────────────

def _subj(row: dict) -> str:
    return f" {row['subject']}" if row.get("subject") else ""


def fallback_opener(row: dict) -> str:
    return OPENERS.get(row["topic"], OPENERS["appointment"]).format(subj=_subj(row))


def _clean_line(s: str) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip().strip('"'))
    return s[:280]


def _when(row: dict, now=None) -> str:
    from datetime import datetime
    start = fu._parse(row.get("event_start"))
    if not start:
        return "soon"
    days = (start.date() - (now or datetime.now()).date()).days
    return "today" if days <= 0 else "tomorrow" if days == 1 else f"on {start.strftime('%A')}"


def prep_context(row: dict) -> dict:
    """What Mayday already knows about this upcoming event. ``known`` decides which question is asked:
    known -> "did you prepare?", unknown -> "what's the exam?"."""
    subject = row.get("subject") or fu.prep_hint(row)
    facts = fu.facts_of(row)
    return {"subject": subject, "facts": facts, "known": bool(subject or facts)}


def fallback_prep_opener(row: dict, ctx: dict, now=None) -> str:
    topic, when = row["topic"], _when(row, now)
    subj = f" {ctx['subject']}" if ctx["subject"] else ""
    if not ctx["known"]:
        return f"Hey, what's the {topic} you have {when}?"
    if topic == "appointment":
        return f"Hey, your{subj} appointment is {when}. Anything you want to get ready for it?"
    return f"Hey, your{subj} {topic} is {when}. Did you get to prepare? Want me to help?"


_TONE = {"exam": "calm and encouraging", "interview": "calm and encouraging", "presentation": "supportive",
         "appointment": "light"}


def compose_prep_opener(row: dict, llm=None, now=None) -> tuple[str, str]:
    ctx = prep_context(row)
    text = fallback_prep_opener(row, ctx, now)
    if llm is not None and fu.settings()["cloud_worker"]:
        try:
            from backend.memory.sensitivity import redact
            what = f"{ctx['subject'] + ' ' if ctx['subject'] else ''}{row['topic']}"
            ask = ("ask whether they have had a chance to prepare and offer your help"
                   if ctx["known"] else f"ask what the {row['topic']} is for (the subject), nothing else")
            prompt = (
                "You are Mayday, a warm personal assistant who remembers what the user told you. Write ONE "
                f"short, natural message (max 2 sentences). The user has a {what} {_when(row, now)}"
                + (f" (they once said: \"{redact(row['source_text'])}\")" if row.get("source_text") else "")
                + f". Tone: {_TONE.get(row['topic'], 'friendly')}. In that message {ask}. Sound like a friend, not "
                "a survey: no lists, no emojis, exactly one question. Output only the message.")
            resp = llm.chat(messages=[{"role": "user", "content": prompt}], stream=False, tools=[], temperature=0.4)
            out, _ = llm.extract_response(resp)
            out = _clean_line(out or "")
            if 8 <= len(out) <= 280 and out.count("?") == 1:
                text = out
        except Exception as e:
            logger.debug("prep opener LLM failed: %s", e)
    return text, opener_program(row, text)


def compose_gap_opener(row: dict, now=None) -> tuple[str, str]:
    """One short question when a missing fact blocks something useful (the time of a dated event)."""
    text = f"Quick one: what time is \"{row['subject']}\" {_when(row, now)}? I'd like to fit it into your day."
    return text, opener_program(row, text)


_CLOCK = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?(?!\d)", re.I)


def parse_clock(text: str) -> str | None:
    """'3pm', 'at 15:30', '10 am', '2' -> 'HH:MM'. A bare 1-7 means pm (nobody meets at 2 am)."""
    t = (text or "").strip()
    m = _CLOCK.search(t)
    if not m or (not m.group(2) and not m.group(3) and len(_words(t)) > 3):
        return None   # a lone number inside a sentence is not a time
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower().replace(".", "")
    if ap == "pm" and h < 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    elif not ap and 1 <= h <= 7:
        h += 12
    return f"{h:02d}:{mi:02d}" if 0 <= h < 24 and 0 <= mi < 60 else None


def analyse_gap_reply(row: dict, text: str) -> dict:
    base = {"engagement": "medium", "wants_to_stop": False, "topic_changed": False, "sentiment": "neutral",
            "facts": {}, "confident": True}
    if _STOP.search(text or ""):
        return {**base, "engagement": "off", "wants_to_stop": True}
    clock = parse_clock(text)
    if clock:
        return {**base, "engagement": "high", "facts": {"time": clock}}
    return {**base, "engagement": "low"}


def compose_opener(row: dict, llm=None, now=None) -> tuple[str, str]:
    """(plain text, OpenUI program). Model-written when allowed and available, else a warm template."""
    if row.get("kind") == "gap":
        return compose_gap_opener(row, now)
    if row.get("kind") == "prep":
        return compose_prep_opener(row, llm, now)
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
    if row.get("kind") == "gap":
        chips = ["Not now"]
    elif row.get("kind") == "prep":
        chips = PREP_CHIPS if prep_context(row)["known"] else ["Not now"]
    else:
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


_READY = re.compile(r"\b(i'?m ready|i am ready|ready|prepared|all set|well prepared|revised everything|"
                    r"done studying|confident|covered everything)\b", re.I)
_NOT_READY = re.compile(r"\b(not (yet|ready|prepared|started)|haven'?t (started|studied|prepared|revised|begun)|"
                        r"nothing (yet|done)|barely|not at all)\b", re.I)
_PARTIAL = re.compile(r"\b(some|a bit|partly|partially|half|a little|halfway|not fully|still (need|have|left)|"
                      r"mostly|almost)\b", re.I)
_HELP = re.compile(r"\b(help|could use|need (some |a )?hand|quiz me|revision plan|study plan)\b", re.I)
_SUBJ_STOP = {"it's", "its", "it", "is", "the", "my", "a", "an", "exam", "exams", "test", "tests", "paper", "for",
              "about", "on", "of", "just", "um", "uh", "well", "oh", "so", "i", "have", "has", "got", "tomorrow",
              "today", "tonight", "final", "finals", "mid", "term", "monday", "tuesday", "wednesday", "thursday",
              "friday", "saturday", "sunday", "and", "it'll", "that's", "thats", "that", "this", "its", "yes",
              "yeah", "yep", "no", "nope", "ok", "okay", "please", "thanks"}


def _subject_from(text: str) -> str:
    words = [w for w in re.sub(r"[^a-z0-9 +#.\-']", " ", (text or "").lower()).split() if w not in _SUBJ_STOP]
    return " ".join(words) if 1 <= len(words) <= 3 else ""


def analyse_prep_reply(row: dict, text: str, llm=None) -> dict:
    """Reply to "did you prepare?" / "what's the exam?": subject, how prepared, whether they want help."""
    t = text or ""
    base = {"engagement": "medium", "wants_to_stop": False, "topic_changed": False, "sentiment": "neutral",
            "facts": {}, "confident": False}
    stage = row.get("stage")
    if stage == "offer_help" and not _HARD_STOP.search(t):
        if _DECLINE.search(t):
            return {**base, "facts": {"wants_help": "no"}, "confident": True}
        if _ACCEPT.search(t) or _HELP.search(t):
            return {**base, "engagement": "high", "facts": {"wants_help": "yes"}, "confident": True}
    if _STOP.search(t):
        return {**base, "engagement": "off", "wants_to_stop": True, "confident": True}
    words = _words(t)
    if not words or (len(words) <= 2 and all(w in _LOW for w in words)):
        return {**base, "engagement": "low", "confident": True}
    if _REQUEST.search(t) and not _ON_TOPIC.search(t):
        return {**base, "engagement": "low", "topic_changed": True, "confident": True}
    facts: dict = {}
    if _NOT_READY.search(t):
        facts["prep_state"] = "not_started"
    elif _PARTIAL.search(t):
        facts["prep_state"] = "partial"
    elif _READY.search(t):
        facts["prep_state"] = "ready"
    if _HELP.search(t):
        facts["wants_help"] = "yes"
    if not row.get("subject") and "prep_state" not in facts and "wants_help" not in facts:
        subj = _subject_from(t)
        if subj:
            facts["subject"] = subj
    out = {**base, "facts": facts, "engagement": "high" if len(words) >= 12 else "medium",
           "confident": bool(facts)}
    if out["confident"] or llm is None or not fu.settings()["cloud_worker"]:
        return out
    try:
        from backend.memory.sensitivity import redact
        prompt = (
            f"A user is replying to a friendly question about their upcoming {row['topic']}"
            f"{' (' + row['subject'] + ')' if row.get('subject') else ''}. The question was about: "
            f"{STAGE_HINTS.get(stage, 'how prepared they are')}.\nUser reply: \"{redact(t)[:600]}\"\n\n"
            "Return ONLY JSON: {\"engagement\": \"high|medium|low|off\", \"wants_to_stop\": bool, "
            "\"topic_changed\": bool, \"facts\": {\"subject\": \"\", \"prep_state\": "
            "\"ready|partial|not_started|\", \"weak_parts\": \"\", \"wants_help\": \"yes|no|\"}}. "
            "subject only if they name what the event is for. Do not invent facts.")
        resp = llm.chat(messages=[{"role": "user", "content": prompt}], stream=False, tools=[], temperature=0)
        content, _ = llm.extract_response(resp)
        data = _parse_json(content or "")
    except Exception as e:
        logger.debug("analyse_prep_reply LLM failed: %s", e)
        return out
    if not data:
        return out
    eng = str(data.get("engagement", "")).lower()
    if eng in fu.ENGAGEMENT:
        out["engagement"] = eng
    out["wants_to_stop"] = bool(data.get("wants_to_stop") is True)
    out["topic_changed"] = bool(data.get("topic_changed") is True)
    for k, v in (data.get("facts") or {}).items():
        if isinstance(v, str) and v.strip() and k in ("subject", "weak_parts", "prep_state", "wants_help"):
            if k == "prep_state" and v not in ("ready", "partial", "not_started"):
                continue
            if k == "wants_help" and v not in ("yes", "no"):
                continue
            facts[k] = v.strip()[:80]
    out["facts"], out["confident"] = facts, True
    return out


def analyse_reply(row: dict, text: str, llm=None) -> dict:
    """Engagement + facts for one user reply. Never raises."""
    if row.get("kind") == "prep":
        return analyse_prep_reply(row, text, llm)
    if row.get("kind") == "gap":
        return analyse_gap_reply(row, text)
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
    ladder = stages_for(row["topic"], row.get("kind") or "after")
    facts = {**fu.facts_of(row), **(analysis.get("facts") or {})}
    if row.get("kind") == "gap":
        return None, True
    if row.get("kind") == "prep":
        if row["stage"] != "prep_check":
            return None, True
        if facts.get("wants_help") in ("yes", "no") or facts.get("prep_state") == "ready":
            return None, True       # they asked for help (help now) / declined / are ready (wish them luck)
        return "offer_help", False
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
    if mode == "finish" and row.get("kind") == "gap":
        got = (facts or {}).get("time")
        return base + (f"They told you the time ({got}) and it is now on their Planner: confirm in ONE short sentence, "
                       "no question." if got else "They did not give a time: say that is fine in one short line, "
                       "no question, and do not ask again.")
    if mode == "finish" and row.get("kind") == "prep":
        if (facts or {}).get("wants_help") == "yes":
            return base + (
                "They want your help preparing. Acknowledge in one short sentence, then ask for what you need "
                "to be useful (topics, how much time they have) in ONE question, or, if you already know enough, "
                "start right away with a short plan or a few practice questions. Adding tasks or study blocks to "
                "their Planner is a change to their data: describe it and do it only after they say yes.")
        return base + ("This is the end of the check-in: respond warmly in one or two sentences (wish them luck "
                       "if it is soon), with NO question about the topic, and let them lead.")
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
