import json
from datetime import datetime, timedelta

import pytest

from backend.brain import followup_dialog as fd
from backend.brain import followups as fu

NOW = datetime(2026, 11, 25, 10, 0)


class FakeLLM:
    def __init__(self, reply):
        self.reply, self.calls, self.prompts = reply, 0, []

    def chat(self, messages, **kw):
        self.calls += 1
        self.prompts.append(messages[0]["content"])
        if isinstance(self.reply, Exception):
            raise self.reply
        return {"content": self.reply if isinstance(self.reply, str) else json.dumps(self.reply)}

    def extract_response(self, resp):
        return resp["content"], None


def _row(**kw):
    t = fu.ensure_thread(fu.detect("my physics exam starts today", NOW), "my physics exam starts today", now=NOW)
    row = fu.get(t["id"])
    return {**row, **kw}


# ── quick heuristics (no model) ─────────────────────────────────────────────

@pytest.mark.parametrize("text", ["not now", "skip this", "stop asking me about it", "maybe later", "No thanks",
                                  "I'd rather not talk about it", "drop it"])
def test_stop_phrases(text):
    s = fd.quick_signals(text)
    assert s["wants_to_stop"] and s["engagement"] == "off" and s["confident"]


@pytest.mark.parametrize("text", ["ok", "hmm", "idk", "fine", "yeah", "k", "lol", ""])
def test_brush_offs_are_low(text):
    s = fd.quick_signals(text)
    assert s["engagement"] == "low" and s["confident"] and not s["wants_to_stop"]


@pytest.mark.parametrize("text", ["remind me to call the bank at 5", "play something calm",
                                  "what's the weather tomorrow", "can you open my notes"])
def test_unrelated_requests_are_topic_change(text):
    s = fd.quick_signals(text)
    assert s["topic_changed"] and s["confident"]


def test_engaged_answer_is_high_and_extracts_difficulty():
    s = fd.quick_signals("It was quite tough honestly, the second section had a lot of numerical questions "
                         "and I ran out of time in paper 2")
    assert s["engagement"] == "high" and s["facts"] == {"difficulty": "tough", "paper": "paper 2"}


def test_short_real_answer_is_not_a_brush_off():
    s = fd.quick_signals("it was easy")
    assert s["engagement"] == "medium" and s["facts"]["difficulty"] == "easy" and not s["topic_changed"]


@pytest.mark.parametrize("text,want", [("Mixed, some good some bad", "mixed"),   # our own chip
                                       ("It was not easy at all", None), ("not good", None),
                                       ("it wasn't that hard", None), ("it was tough", "tough")])
def test_difficulty_respects_mixed_and_negation(text, want):
    s = fd.quick_signals(text)
    assert s["facts"].get("difficulty") == want
    if want is None:
        assert not s["confident"]  # negated: left for the model to read, never stored as a confident fact


@pytest.mark.parametrize("text", ["It was tough, I don't want to fail again", "I don't want to lose marks there"])
def test_dont_want_about_the_exam_is_not_a_stop(text):
    assert not fd.quick_signals(text)["wants_to_stop"]


def test_dont_want_to_talk_is_a_stop():
    assert fd.quick_signals("I don't want to talk about it")["wants_to_stop"]


def test_message_in_another_chat_must_name_the_thread():
    row = _row()                                            # physics exam
    assert not fd.mentions_thread(row, "write a unit test for the parser")
    assert not fd.mentions_thread(row, "what time is it")
    assert fd.mentions_thread(row, "physics was rough")
    assert fd.mentions_thread(row, "the exam went fine")


def test_on_topic_question_is_not_a_topic_change():
    assert not fd.quick_signals("what questions did the paper have, how many marks was it?")["topic_changed"]


# ── analyse_reply with a model ──────────────────────────────────────────────

def test_confident_heuristic_skips_the_model():
    llm = FakeLLM({})
    assert fd.analyse_reply(_row(), "not now", llm)["wants_to_stop"]
    assert llm.calls == 0


def test_ambiguous_reply_asks_the_model_and_merges_facts():
    llm = FakeLLM({"engagement": "high", "sentiment": "negative", "wants_to_stop": False, "topic_changed": False,
                   "facts": {"difficulty": "tough", "hard_parts": "thermodynamics numericals", "score": ""}})
    out = fd.analyse_reply(_row(), "honestly I blanked on the thermo numericals, so frustrating", llm)
    assert llm.calls == 1 and out["engagement"] == "high" and out["sentiment"] == "negative"
    assert out["facts"] == {"difficulty": "tough", "hard_parts": "thermodynamics numericals"}


def test_model_can_add_a_stop_but_never_cancel_one():
    llm = FakeLLM({"engagement": "high", "wants_to_stop": True, "facts": {}})
    assert fd.analyse_reply(_row(), "hmm let me think about what to say here", llm)["wants_to_stop"]
    llm = FakeLLM({"engagement": "high", "wants_to_stop": False, "facts": {}})
    assert fd.analyse_reply(_row(), "stop asking me", llm)["wants_to_stop"]  # heuristic stop wins, no call


def test_model_garbage_or_failure_falls_back_to_heuristics():
    for bad in ("not json at all", RuntimeError("boom"), {"engagement": "banana", "facts": {"difficulty": "weird"}}):
        out = fd.analyse_reply(_row(), "well it was a really strange paper to be honest with you", FakeLLM(bad))
        assert out["engagement"] in fu.ENGAGEMENT and out["facts"].get("difficulty") in (None, "easy", "tough", "mixed")


def test_cloud_worker_off_never_calls_the_model(monkeypatch):
    monkeypatch.setattr(fu, "settings", lambda: {**fu.DEFAULTS, "cloud_worker": False})
    llm = FakeLLM({})
    fd.analyse_reply(_row(), "well it was a really strange paper to be honest with you", llm)
    text, program = fd.compose_opener(_row(), llm)
    assert llm.calls == 0 and "physics" in text


def test_reply_text_is_redacted_before_the_model_sees_it():
    llm = FakeLLM({"engagement": "medium", "facts": {}})
    fd.analyse_reply(_row(), "call me on 9876543210 after, the paper was a strange one honestly", llm)
    assert "9876543210" not in llm.prompts[0]


# ── next question ───────────────────────────────────────────────────────────

def test_ladder_walks_in_order_without_repeating():
    row = _row(stage="how_was_it")
    seen = []
    while True:
        nxt, done = fd.plan_next(row, {"facts": {}})
        if done:
            break
        seen.append(nxt)
        row = {**row, "stage": nxt}
    assert seen == ["which_paper", "hard_parts", "offer_crosscheck", "review", "wrap_up"]
    assert fd.plan_next({**row, "stage": "wrap_up"}, {"facts": {}}) == (None, True)


def test_answered_stages_are_skipped():
    row = _row(stage="how_was_it")
    nxt, _ = fd.plan_next(row, {"facts": {"difficulty": "tough", "paper": "paper 2"}})
    assert nxt == "hard_parts"
    nxt, _ = fd.plan_next(row, {"facts": {"paper": "paper 2", "hard_parts": "numericals"}})
    assert nxt == "offer_crosscheck"


def test_short_topics_have_short_ladders():
    appt = fu.ensure_thread(fu.detect("my dentist appointment is tomorrow", NOW), "x", now=NOW)
    row = fu.get(appt["id"])
    assert fd.plan_next(row, {"facts": {}}) == ("wrap_up", False)


# ── cross-check offer ───────────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["No thanks", "maybe later", "not now", "nah I'm good", "skip it"])
def test_declining_the_offer_is_not_a_stop(text):
    out = fd.analyse_reply(_row(stage="offer_crosscheck"), text, None)
    assert not out["wants_to_stop"] and out["facts"] == {"crosscheck": "declined"}


def test_hard_stop_at_the_offer_still_stops():
    out = fd.analyse_reply(_row(stage="offer_crosscheck"), "stop asking me about this", None)
    assert out["wants_to_stop"]


def test_accepting_the_offer_moves_to_review():
    row = _row(stage="offer_crosscheck")
    out = fd.analyse_reply(row, "Yes, let's check", None)
    assert out["facts"] == {"crosscheck": "accepted"} and out["engagement"] == "high"
    assert fd.plan_next(row, out) == ("review", False)


def test_declining_skips_review_straight_to_wrapup():
    row = _row(stage="offer_crosscheck")
    out = fd.analyse_reply(row, "no thanks", None)
    assert fd.plan_next(row, out) == ("wrap_up", False)


def test_the_same_words_at_other_stages_keep_their_normal_meaning():
    # "not now" at the opener is a real stop; only the offer stage treats it as declining the offer
    assert fd.analyse_reply(_row(stage="how_was_it"), "not now", None)["wants_to_stop"]


UPLOAD_PDF = ("I've uploaded a document: **paper2.pdf** (4 pages, id: `abc123`). Please read it and understand "
              "its contents so you can answer questions about it.")
UPLOAD_PHOTO = ("I've uploaded a document from 2 photos: **Photo of IMG_1.pdf** (2 pages, id: `abc123`). Please read "
                "it and understand its contents so you can answer questions about it. 3 spots were hard to read, "
                "so tell me if anything looks unclear rather than guessing.")


@pytest.mark.parametrize("msg", [UPLOAD_PDF, UPLOAD_PHOTO])
@pytest.mark.parametrize("stage", ["how_was_it", "which_paper", "offer_crosscheck"])
def test_sharing_the_paper_at_any_stage_jumps_to_the_review(msg, stage):
    row = _row(stage=stage)
    out = fd.analyse_reply(row, msg, FakeLLM({}))
    assert out["engagement"] == "high" and not out["wants_to_stop"] and not out["topic_changed"]
    assert out["facts"]["paper_shared"] == "yes" and out["facts"]["crosscheck"] == "accepted"
    assert fd.plan_next(row, out) == ("review", False)


def test_upload_needs_no_model_call_and_a_second_upload_moves_on():
    llm = FakeLLM({})
    row = _row(stage="review")
    out = fd.analyse_reply(row, UPLOAD_PHOTO, llm)
    assert llm.calls == 0
    assert fd.plan_next(row, out) == ("wrap_up", False)     # already reviewing: never loops on review


def test_other_sentences_that_mention_uploading_are_not_mistaken_for_it():
    for text in ("I uploaded my assignment to the portal", "I've uploaded the photos to drive already"):
        assert not fd.analyse_reply(_row(stage="how_was_it"), text, None)["facts"].get("paper_shared")


def test_a_short_topic_without_a_review_stage_ignores_uploads():
    appt = fu.ensure_thread(fu.detect("my dentist appointment is tomorrow", NOW), "x", now=NOW)
    row = fu.get(appt["id"])
    assert fd.plan_next(row, fd.analyse_reply(row, UPLOAD_PDF, None)) == ("wrap_up", False)


def test_review_guidance_is_honest_and_asks_no_extra_questions():
    g = fd.guidance(_row(), "ask", "review", {"difficulty": "tough"})
    assert "solve each question yourself FIRST" in g and "can be wrong" in g and "paperclip" in g
    assert "exactly ONE question" not in g and "Ask no extra questions" in g


# ── opener ──────────────────────────────────────────────────────────────────

def test_fallback_opener_is_human_and_has_chips():
    text, program = fd.compose_opener(_row(), None)
    assert text == "Hey! How did your physics exam go? Was it easy or tough?"
    assert program.startswith("root = Stack([") and "QuickReplies" in program and "Not now" in program


def test_model_opener_used_only_when_it_looks_right():
    good = "Hey, how did the physics exam go? Was it a tough one?"
    assert fd.compose_opener(_row(), FakeLLM(good))[0] == good
    for bad in ("ok", "x" * 400, "Great news, here is a statement with no question."):
        assert fd.compose_opener(_row(), FakeLLM(bad))[0].startswith("Hey! How did your physics exam go")


def test_opener_prompt_has_source_text_but_no_phone_numbers():
    t = fu.ensure_thread(fu.detect("my chemistry exam starts today, call 9876543210", NOW),
                         "my chemistry exam starts today, call 9876543210", now=NOW)
    llm = FakeLLM("Hey, how did chemistry go? Easy?")
    fd.compose_opener(fu.get(t["id"]), llm)
    assert "chemistry" in llm.prompts[0] and "9876543210" not in llm.prompts[0]


def test_opener_program_parses_with_the_real_openui_parser(tmp_path):
    """Same contract check the other cards use: the frontend parser must accept the program."""
    import shutil
    import subprocess
    from pathlib import Path
    frontend = Path(__file__).resolve().parent.parent / "frontend"
    if not (frontend / "scripts" / "openui-contract.mjs").exists() or not shutil.which("node") \
            or not (frontend / "node_modules").exists():
        pytest.skip("openui contract script / node / frontend deps unavailable")
    specs = tmp_path / "specs.json"
    for name, row in (("opener", _row()), ("crosscheck", _row(stage="offer_crosscheck"))):
        _text, program = fd.compose_opener(row, None)
        prior = json.loads(specs.read_text()) if specs.exists() else []
        specs.write_text(json.dumps(prior + [{"name": name, "lang": program}]), encoding="utf-8")
    res = subprocess.run(["node", "scripts/openui-contract.mjs", str(specs)], cwd=str(frontend),
                         capture_output=True, text=True, timeout=180)
    assert res.returncode == 0, res.stdout + res.stderr


# ── guidance + counting ─────────────────────────────────────────────────────

def test_guidance_modes():
    row = _row()
    assert "wish them" in fd.guidance(row, "ack")
    ask = fd.guidance(row, "ask", "hard_parts", {"difficulty": "tough"})
    assert "exactly ONE question" in ask and "difficulty: tough" in ask and "hardest" in ask
    assert "NO question" in fd.guidance(row, "finish")
    stop = fd.guidance(row, "stop")
    assert "NEVER bring" in stop and "physics" in stop and "{what}" not in stop


def test_continuing_reply_counts_the_next_question_and_limit_applies():
    t = fu.ensure_thread(fu.detect("my maths exam starts today", NOW), "x", now=NOW)
    fu.mark_opened(t["id"], "c1", NOW + timedelta(hours=4))              # question 1
    for expected in (2, 3, 4, 5):
        r = fu.apply_reply(t["id"], engagement="high", now=NOW)
        assert r["state"] == "open" and r["asked_count"] == expected
    assert fu.apply_reply(t["id"], engagement="high", now=NOW)["stop_reason"] == "question limit reached"
