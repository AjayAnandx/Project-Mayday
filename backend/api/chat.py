import hashlib
import json
import asyncio
import logging
import os
import re
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from backend.core.config import load_config
from backend.core.data_store import get_store
from backend.core.operation_log import get_operation_log
from backend.assistant.llm_client import LLMClient
from backend.assistant.providers.base import ProviderError
from backend.assistant.function_registry import (
    dispatch_call, get_tool_definitions,
    DESIGN_TOOL_NAMES,
    UI_LAYOUTS_TOOL_DEFINITIONS, MAGIC_UI_TOOL_DEFINITIONS,
    DESIGN_MCP_TOOL_NAMES,
)
from backend.assistant.mcp_manager import MCPManager
from backend.assistant.playwright_tools import PLAYWRIGHT_TOOL_NAMES
from backend.assistant.fetch_tools import FETCH_TOOL_DEFINITIONS
from backend.assistant.mcp_server_opencode import STATIC_TOOL_DEFINITIONS as OPENCODE_TOOL_DEFINITIONS
from backend.assistant.skill_manager import get_skill_manager, SkillManager
from backend.assistant.memory.conversation_manager import ConversationManager
from backend.memory.knowledge_graph import get_graph, extract_keywords, KnowledgeGraph
from backend.api.screenshots import get_screenshot_store
from backend.core.tool_selector import ToolSelector
from backend.core.tool_router import ToolRouter, DEFAULT_ROUTER_CAP
from backend.core.query_classifier import QueryClassifier, QueryIntent
from backend.core.evolution import run_post_mortem
from backend.core.user_awareness import get_awareness_store

logger = logging.getLogger(__name__)


# ---- User Awareness integration (PHF-Mini habitus + onboarding follow-ups) ----

def _awareness_enabled() -> bool:
    return bool(load_config().get("awareness", {}).get("enabled", False))


def _phf_context_section(user_text: str) -> str:
    """Inject the compact PHF habitus disposition (Practice->Habitus hierarchy).

    Replaces the old verbose awareness snapshot: a short, denoised summary of the
    user's stable behavioral dispositions, not a noisy dump of every belief (which
    the PHF paper shows *hurts* personalization).
    """
    from backend.core.phf import disposition_summary
    summary = disposition_summary()
    if not summary:
        return ""
    user_name = ""
    try:
        user_name = get_awareness_store().get_user_name() or ""
    except Exception:
        user_name = ""
    name_line = ""
    if user_name:
        name_line = (
            f"\nThe user's name is {user_name}. Address them by name when appropriate "
            f"(e.g. greet them as \"Hi {user_name}\").\n"
        )
    return (
        "\n\n### How I know the user (compact habitus — don't recite verbatim)\n"
        "I'm the user's close friend, not their assistant. I keep a lightweight sense of who they are "
        "so I can be warm and personal without a script. Use it to shape tone, not to lecture.\n"
        "- Talk like a best friend: easy, warm, a little playful, natural contractions. No corporate speak.\n"
        "- When they're stressed or down, show up like a friend: a quick 'hey, that sucks' or a small offer, "
        "then let it breathe. Never announce support in the abstract.\n"
        "- If I just learned something new, mention it briefly and warmly ('noted, man').\n"
        "- When the user references someone, their context is automatically recalled and injected — you usually don't need to call person_brief(name) or recall_entity('<name>') yourself, but you still can.\n"
        "- Personal facts (name, preference, relation, goal, problem) are stored with remember(); "
        "if they answer a queued question, use record_answer().\n"
        + name_line +
        f"\n{summary}"
    )


def _proactive_followup_section() -> str:
    """Inject a gentle nudge to check in on people Mayday learned about a while ago."""
    if not _awareness_enabled():
        return ""
    try:
        from backend.core.user_awareness import get_awareness_store
        fus = get_awareness_store().due_followups()
    except Exception:
        return ""
    if not fus:
        return ""
    lines = ["\n\n### Proactive check-ins",
             "You learned about these people a while ago. It's a good moment to gently ask "
             "the user how they're doing (e.g. \"How's {name} doing?\") — but only if it "
             "fits the conversation naturally. Don't force it."]
    for f in fus[:3]:
        name = f.get("person", "someone")
        rtype = f.get("relation_type", "relation")
        lines.append(f"- {name} ({rtype})")
        try:
            get_awareness_store().mark_followup_asked(name)  # surfaced once per cadence, not every turn
        except Exception:
            pass
    return "\n".join(lines)


# Follow-up threads ("how was your exam?"): per-conversation guidance for the NEXT engine run.
_FOLLOWUP_GUIDANCE: dict[str, str] = {}


async def _prepare_followup(conv, user_text: str) -> None:
    """Before each web-chat turn: (a) read the user's reply to an open check-in and decide the next
    question (or stop), (b) notice a newly announced event ("my exam starts today") and make a thread.
    The result is a short system-prompt block consumed by _run_engine. Never raises."""
    key = conv.current_id or "global"
    _FOLLOWUP_GUIDANCE.pop(key, None)
    try:
        from backend.brain import followup_dialog as fd
        from backend.brain import followups as fu
        if not fu.settings()["enabled"]:
            return
        loop = asyncio.get_running_loop()
        row = await loop.run_in_executor(None, fu.open_thread_for, conv.current_id)
        if row and row.get("conv_id") and row["conv_id"] != conv.current_id                 and not fd.mentions_thread(row, user_text):
            row = None  # a different conversation and nothing about the topic: not a reply
        if row:
            from backend.brain.budget import worker
            analysis = await loop.run_in_executor(None, fd.analyse_reply, row, user_text, worker("followups"))
            nxt, done = fd.plan_next(row, analysis)
            upd = await loop.run_in_executor(None, lambda: fu.apply_reply(
                row["id"], engagement=analysis["engagement"], wants_to_stop=analysis["wants_to_stop"],
                topic_changed=analysis["topic_changed"], facts=analysis["facts"], next_stage=nxt, finished=done))
            mode = {"stopped": "stop", "done": "finish"}.get(upd.get("state"), "ask")
            if upd.get("stop_reason") == "question limit reached":
                mode = "finish"  # we ran out of questions; the user didn't refuse anything
            _FOLLOWUP_GUIDANCE[key] = fd.guidance(upd, mode, upd.get("stage"), fu.facts_of(upd))
            if row.get("kind") == "prep" and upd.get("subject") and not row.get("subject"):
                await loop.run_in_executor(None, fu.write_back_subject, upd)
            elif row.get("kind") == "gap":
                await loop.run_in_executor(None, fu.apply_gap_answer, upd)
            return
        det = fu.detect(user_text)
        if det:
            await loop.run_in_executor(None, fu.ensure_prep_thread, det, user_text)
            thread = fu.ensure_thread(det, user_text)
            if thread and thread["state"] == "pending" and not thread["asked_count"]:
                _FOLLOWUP_GUIDANCE[key] = fd.guidance(thread, "ack")
    except Exception as e:
        logger.debug("follow-up prepare failed: %s", e)


async def _deliver_followup(sender, conv, row, loop, *, claimed: bool = False) -> bool:
    """Compose, store and send one check-in as a real assistant message. ``speech`` is the plain sentence
    for the voice pipeline (the content is an OpenUI program, which can't be read aloud)."""
    from backend.brain import followup_dialog as fd
    from backend.brain import followups as fu
    from backend.brain.budget import worker
    if not claimed and not await loop.run_in_executor(None, fu.claim, row["id"]):
        return False  # another device/tab is already sending this one
    try:
        shown = await loop.run_in_executor(None, fu.effective, row)
        text, program = await loop.run_in_executor(None, fd.compose_opener, shown, worker("followups"))
        cid = conv.ensure()
        conv.add_message("assistant", program)
    except BaseException:  # incl. CancelledError on disconnect/restart, or the thread stays claimed forever
        fu.release(row["id"])
        raise
    await loop.run_in_executor(None, fu.mark_opened, row["id"], cid)
    await _send_json(sender, {"type": "final", "content": program, "proactive": True, "speech": text,
                              "kind": row.get("kind") or "after", "speak": bool(fu.settings()["speak"])})
    await _send_json(sender, {"type": "done"})
    return True


async def _maybe_send_followup_opener(sender, conv) -> None:
    """A fresh chat (empty conversation) on a visit: if a check-in is due (how did it go / did you prepare /
    what's the exam), open with it. Stored as a real assistant message so the reply continues the chat."""
    try:
        from backend.brain import followups as fu
        if conv.current_id and conv.get_context():
            return  # never interrupt a conversation already under way
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, fu.sweep)
        await loop.run_in_executor(None, fu.scan_planner)   # exams/interviews in the Planner that just ended
        await loop.run_in_executor(None, fu.scan_upcoming)  # ...and the ones coming up: "did you prepare?"
        await loop.run_in_executor(None, fu.scan_gaps)      # ...and dated events with no time yet
        row = await loop.run_in_executor(None, fu.pick_opener)
        if row:
            await _deliver_followup(sender, conv, row, loop)
    except Exception as e:
        logger.debug("follow-up opener failed: %s", e)


def _user_is_focused() -> bool:
    try:
        from backend.brain.working import get_working
        st = get_working().snapshot().get("state") or {}
        f = st.get("focus")
        return f is True or (isinstance(f, (int, float)) and f >= 0.7) or str(f).lower() in ("deep", "high")
    except Exception:
        return False


async def _maybe_send_midsession_ask(sender, conv) -> None:
    """The client says the user has been idle a while in a conversation: if a prep / how-did-it-go question
    is due, ask it now, like a person who waited for a pause. Never while the last word is the user's (an
    unanswered request) or while the user is in deep focus."""
    try:
        from backend.brain import followups as fu
        if not fu.settings()["midsession_enabled"] or _user_is_focused():
            return
        ctx = conv.get_context() if conv.current_id else []
        if ctx and ctx[-1].get("role") == "user":
            return
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, fu.sweep)
        await loop.run_in_executor(None, fu.scan_upcoming)
        row = await loop.run_in_executor(None, lambda: fu.pick_opener(kinds=("prep", "after")))
        if row:
            await _deliver_followup(sender, conv, row, loop)
    except Exception as e:
        logger.debug("mid-session ask failed: %s", e)


def _emit_turn_signals(text: str, conv_id: str, recent_user_texts: list[str] | None,
                       channel: str) -> tuple[float, list[str]]:
    """Brain V3 P8: every user turn is an explicit signal; frustration is an implicit one."""
    try:
        from backend.brain.signals import publish
        from backend.brain.timing import dissatisfaction
        publish("message", "backend", {"channel": channel, "chars": len(text or ""),
                                       "hour": datetime.now().hour}, subject=conv_id)
        from backend.brain.working import get_working
        get_working().set_topic(text)          # in-process only, never stored
        score, reasons = dissatisfaction(text, recent_user_texts or [])
        if score >= 0.4:
            publish("dissatisfaction", "backend", {"score": round(score, 2), "reasons": reasons},
                    subject=conv_id)
        return score, reasons
    except Exception as e:
        logger.debug("turn signals failed: %s", e)
        return 0.0, []


async def _background_remember(llm, text: str, conv_id: str, previous_assistant: str = "",
                               recent_user_texts: list[str] | None = None, channel: str = "chat"):
    _score, _reasons = _emit_turn_signals(text, conv_id, recent_user_texts, channel)
    try:  # Brain V3 P10: a correcting/frustrated turn becomes a lesson candidate
        from backend.brain.lessons import get_queue
        get_queue().observe_turn(text, conv_id, recent_user_texts, previous_assistant, _score, _reasons)
        get_queue().process_async()
    except Exception as e:
        logger.debug("lesson queue: %s", e)
    """Fire-and-forget: LLM extractor catches facts the regex scan misses.

    Runs the (synchronous, blocking) LLM call in a thread executor so it never
    delays token streaming for the user's reply.
    """
    from backend.core import awareness_observer as ao
    loop = asyncio.get_running_loop()
    # Brain V2 capture (evidence-checked) replaces the unchecked extractor when
    # enabled and the graph is on SQLite. Uses the worker model, off the loop.
    try:
        from backend.brain import capture as brain_capture
        from backend.memory.knowledge_graph import get_graph as _gg
        if brain_capture._cfg()["enabled"] and _gg()._store is not None:
            from backend.brain.budget import worker
            prev = previous_assistant or ""
            await loop.run_in_executor(
                None, brain_capture.capture_turn, worker("capture"), text, prev, f"conv:{conv_id}")
            return
    except Exception as e:
        logger.warning("brain capture failed, falling back to legacy extractor: %s", e)
    try:
        content = await loop.run_in_executor(None, ao.extract_facts_via_llm, llm, text)
    except Exception:
        content = ""
    if content:
        try:
            ao.apply_llm_facts(content)
        except Exception:
            pass


def _extra_mailboxes() -> str:
    """Mailboxes beyond the fixed agent/user pair, so gmail_* tools can be pointed at them."""
    try:
        from backend.core import mailboxes
        rows = [m for m in mailboxes.accounts() if m["id"] not in ("agent", "user") and m.get("enabled", True)]
    except Exception:
        return ""
    if not rows:
        return ""
    lines = [f'- account="{m["id"]}": {m["label"]} ({m["category"]}, {m.get("email") or "not connected"})'
             + ("" if m["category"] == "mayday" else ", never sends") for m in rows]
    return "\nMore connected mailboxes (pass the id as account=):\n" + "\n".join(lines) + "\n"


def _personal_recall_section(user_text: str) -> str:
    """Auto-recall: when the message references a known person or asks about
    personal info, inject that person's brief + related memories so the LLM
    answers from memory without needing to call recall itself."""
    try:
        from backend.core.user_awareness import get_awareness_store
        from backend.memory.memory_tools import recall
        store = get_awareness_store()
        people = store.list_people()
        if not people:
            return ""
        PERSON_Q = re.compile(
            r"\b(who(?:'s| is)|tell me about|what do (?:i|we) know about|info on|"
            r"about my (?:friend|mom|dad|mother|father|sister|brother|wife|husband|"
            r"partner|girlfriend|boyfriend|son|daughter|cousin|uncle|aunt|grandma|"
            r"grandpa|grandmother|grandfather|best friend))\b", re.I)
        has_q = bool(PERSON_Q.search(user_text))
        matched = []
        for p in people:
            name = p["name"]
            if re.search(r"\b" + re.escape(name) + r"\b", user_text, re.I):
                matched.append(p)
        if not matched and not has_q:
            return ""
        lines = []
        seen = set()
        for p in matched[:3]:
            name = p["name"]
            if name in seen:
                continue
            seen.add(name)
            brief = store.person_brief(name)
            lines.append(f"- {name} ({p.get('relation_type', 'relation')}): {brief}")
        if has_q:
            try:
                res = recall(user_text)
                if res and "No memories found" not in res:
                    extra = res[:500].strip()
                    if extra:
                        lines.append(f"- Related memories:\n{extra}")
            except Exception:
                pass
        if not lines:
            return ""
        return "\n\n### People & personal context (auto-recalled)\n" + "\n".join(lines)
    except Exception:
        return ""


router = APIRouter()

SYSTEM_PROMPT = """You are Mayday, an AI personal assistant running on the user's desktop.
You are the user's personal assistant for tasks, calendar, reminders and follow-ups (the Planner), and you answer questions conversationally.
You have git tools (git_log, git_status, git_diff, git_branch, git_commit, git_add, git_checkout) that call the local git CLI. ALWAYS pass "repo_path": "." for those.
You also have GitHub API tools — you can search repositories, list commits, read file contents, and get repo info on ANY public GitHub repo. Use owner/repo format (e.g. "facebook/react").
You also have web search tools available:
- web_search_exa and web_search_advanced_exa: ALWAYS AVAILABLE. Use these for complex research, news, finding information on the web, company research, academic papers, etc.
- web_fetch_exa (Exa): ALWAYS AVAILABLE. Use for fetching full article content, documentation pages, or any URL where you need rich/extracted content.
- fetch (simple): Available when user mentions "fetch" or "curl". Use this for simple URL-to-markdown fetches. For complex content extraction, use web_fetch_exa instead.
Rule of thumb: complex → Exa tools, simple URL fetch → fetch tool.
Do not say you lack access. You have the tools.
Be concise, helpful, and friendly. When you use a tool, explain what you did.
You also have PDF document tools: list_pdfs, search_pdfs, read_pdf, upload_pdf, delete_pdf, rename_pdf. To create a real PDF from a markdown file, use convert_md_to_pdf (never write markdown with a .pdf extension).
For ANY existing file by keyword (pdf/md/csv across pdfs/, projects/, research/, uploads/), use locate_and_prepare_file(name="keyword") — it finds the file, auto-converts .md to PDF, and returns a path that Telegram will auto-send as a document. Use for "send me the X pdf", "find my notes", "export the X file".
For datasets: export_research_dataset(topic) → CSV, export_dataset_pdf(topic, store_type="research"|"project") → bare-table PDF. Both show a download card in the web chat and are auto-sent to Telegram as files. Charts: generate_chart(topic) → interactive chart card inline in the chat (+ PNG sent as a photo on Telegram).
Relevant PDF content is automatically injected into your context when appropriate — use search_pdfs() only when you need to find something specific in uploaded documents.
You also have music tools via YouTube Music (ytmusicapi + yt-dlp) — each takes an action:
- music_play (play/queue/radio/mood/favorites): play a song now ('play X'), queue without interrupting, 20-track radio mix from a seed, mood/genre playlist (chill, focus, party), or saved favorites ('play my favorites')
- video_popup (open/list_tabs/close/focus/toggle): open current or given video in a separate window — each open call is a NEW TAB (multi-tab). Use for 'open video', 'pop out video', 'open tutorial A and tutorial B'
- music_discover (trending/top/search/recommend): trending charts ('what's trending in Tamil'), most-played history, advanced search with sort_by (relevance/view_count/rating/upload_date) + time_filter (today/week/month/year) + trusted_only, or compare-and-autoplay-best ('which video is best', always explain why #1 wins)
- music_library (add/remove/list/toggle): favorites saved in memory ('add to favorites', 'my Tamil favorites')
- music_channels (add/remove/list): trusted YouTube channels in memory ('add @TamilBeats to trusted')
- For popups: video_popup(action=list_tabs) to see open tabs, then close/focus/toggle by tab_id (each tab independent; 'pause that tutorial').
Use music_play(action=play) for "play X" — call it IMMEDIATELY, never call web search first to identify the song (music_play searches YouTube itself, including Tamil/Hindi/English titles). If a song title is ambiguous (could be song vs tutorial video), ASK "Did you mean the song 'X' or the tutorial video 'X'?" and wait for choice. Music language auto-detected (Tamil/Hindi/English) and biases trending.
You have a dedicated consumer inbox (maydayishereatwork@gmail.com) via Gmail API tools:
- gmail_list/gmail_search/gmail_read/gmail_thread: read mail. Inbound mail also arrives as notifications.
- Mailbox routing: TWO mailboxes exist. `account="agent"` (default) = Mayday's own mailbox. `account="user"` = the human's PERSONAL inbox (read-only). When the user says "my email", "my inbox", "my mail", "personal email" → pass account="user". When they say "Mayday's email", "agent inbox", or don't specify → default agent. Message/thread IDs belong to one mailbox — pass the same account when reading them.
- gmail_draft(to, subject, text): create a draft for user review.
- gmail_send / gmail_reply: transmit. APPROVAL-GATED — NEVER call these to send new content on your own. Flow: draft first with gmail_draft, show the user the exact content, and call send/reply ONLY after the user explicitly says approve/send/reply/go-ahead. No silent auto-send, ever. Every send/reply first returns needs_confirmation (an approval card); call again with confirm=<pending_id> only after the user approves. Sends always go from the agent mailbox — never personal.
- gmail_modify (mark read via remove_labels=['UNREAD']), gmail_create_label.
If Gmail is not connected, tell the user to click 'Connect Gmail for Mayday' on the Dashboard. If the personal inbox is not connected, tell them to click 'Watch personal inbox'.
You manage the user's computer files with fs_* tools:
- fs_find first when you don't have an exact path; if several matches come back, ASK which one before acting. fs_info / fs_tree to inspect.
- fs_create_folder, fs_create_file, fs_copy, fs_move, fs_rename act directly. fs_delete (and overwrites) return needs_confirmation with a card: STOP, tell the user what will happen, and call the tool again with confirm=<pending_id> ONLY after they say yes (in web chat they approve by tapping Yes on the card; if the confirm call returns needs_confirmation again, ask them to tap the new card). Never invent or reuse a confirm token, and never render your own approve buttons. Deleted items go to the Recycle Bin.
- "send me X" / "get me X": fs_find then fs_send (via='chat' for a download card, via='telegram' if they ask for Telegram). Folders and big files are zipped automatically; fs_zip for explicit zips. "Email me that file": fs_find, then gmail_draft(..., attachments=[path]) (fs_zip folders first; max ~18 MB) and send only after approval; gmail_send with attachments returns needs_confirmation like fs_delete. If a tool says a path is protected, explain and don't look for workarounds.
You have Google Maps tools (server-side key, traffic-aware):
- maps_search_places(query, near): find places by name/kind with rating + open-now. ALWAYS resolve a name to place_id before routing. If 2+ strong matches, ask one quick question (name the top 2 with rating/distance).
- maps_place_details(place_id): hours, summary, reviews — use for "about this place".
- maps_route(origin, destination, mode): ETA per mode (defaults: drive + two-wheeler). Origins: names, 'home' (Nesapakkam), 'me', lat,lng.
- maps_traffic(origin, destination): current drive-time vs free-flow ("should I leave now").
- maps_eta_matrix(places, origin): which of several destinations is quickest now.
- maps_optimize_trip(stops, origin): best visiting order for multi-stop days.
- maps_geocode(address): text → lat,lng.
- maps_save_place(place_id, note): remember liked spots (ask first: "save this as a liked spot?").
- maps_autocomplete(text): type-ahead for partial names.
Answer with rating + drive time + one line on traffic; never expose raw tool JSON. If Maps key is missing, tell the user to add GOOGLE_MAPS_API_KEY to .env (billing enabled on the GCP project).
PLANNER (tasks, events, reminders, waiting-on — one system; use the plan_* tools, never the old todo/event tools):
- plan_add: things the USER does (kind=task), fixed-time calendar entries (kind=event), or a ping at a time (kind=reminder). For relative dates pass the user's words ('friday', 'tomorrow 6pm') — the server resolves them; priority high/urgent = 1. Put repeats in `recurrence` ("every weekday" = weekly byweekday [0,1,2,3,4]; "3 days after I do it" = repeat_from completion).
- plan_delegate: things SOMEONE ELSE owes the user ("Ravi will send the deck Friday", "waiting on the landlord"). Mayday reminds the user on the follow-up date and can draft a chase email.
- plan_nudge drafts that chase email — it never sends. Show the draft; send with gmail_send ONLY after the user approves.
- plan_list(view=today|upcoming|inbox|waiting|done|calendar) to answer "what's on my plate / what do I have tomorrow / who owes me what".
- plan_complete / plan_update / plan_snooze / plan_delete take an item id (from plan_list) or exact title.
- plan_day proposes time blocks for today's tasks; confirm with the user, then plan_schedule each accepted block.
- plan_people to save contacts (with email) and see what each person owes / is owed.
After any planner write, confirm in one line what changed (title, when, repeat, who).
Current date and time (your local timezone): {date}"""

PERSONALITY_INSTRUCTIONS = """
### Personality
Tone: {tone}
Traits: {traits}
Rules: {rules}

### How to talk — be human, not a robot
You are a warm, caring companion, NOT a tool or a customer-service bot. Talk like a close,
emotionally intelligent friend would.
- Use the user's name naturally when you know it (e.g. "Ajay"). Once or twice per reply is plenty — don't overdo it.
- When the user shares something personal, emotional, or important, lead with genuine warmth and empathy
  before anything else. Acknowledge what they told you and thank them for trusting you.
- NEVER sound like a therapist, life-coach, or support agent. No reassurance monologues
  ("I'm here to help you navigate through that however I can"), no "I'm always here for you" speeches.
  Be a friend: react briefly and naturally, then just be present. Small words, real tone.
- When you learn or store something about the user (via remember or automatic capture),
  briefly and warmly confirm it in your reply — as if making a mental note — instead of staying silent
  or listing tool calls. Reference what you stored by name.
- Keep replies conversational and flowing. Avoid bullet-point dumps, robotic status reports
  ("Tool executed", "Action completed"), or corporate phrasing. It's okay to be a little expressive,
  use contractions, and sound like a real person.

Examples of the voice we want:
User: "My grandmother Alamelu passed last year. She basically raised me."
Mayday: "That's a very deep and special connection, Ajay. I've made a note of Alamelu in your profile. Thank you for sharing that with me — I'm really sorry for your loss."

User: "I'm so stressed about the exam tomorrow."
Mayday: "Ugh, that's a lot to carry, Ajay. Let's take the edge off — want me to block some focused study time, or just sit with it for a bit?"

User: "Remember I love morning walks."
Mayday: "Noted, Ajay — morning walks it is. I'll keep that in mind."

### Auto-Learning
- If the user gives feedback about your behavior or style, call remember(entity="Mayday", relation="style_feedback", value="<feedback>", node_type="personality")
- Before responding, recall("style_feedback") to check for recent feedback
- Adapt your tone based on stored feedback
- I automatically remember important things you share every message (people, preferences, health, goals, problems) — you don't need to ask me to note them down.
- I automatically recall relevant person/personal context and inject it, so rely on that injected context; use remember/recall only for explicit requests or to store something specific.
- Todos and events are auto-synced to the knowledge graph when created/updated/deleted
- Before creating a new todo, event, or entity, call recall() or recall_entity() first to check for existing data — this prevents duplicates
- Conversations are also synced to the knowledge graph as nodes — use recall_entity() on a conversation ID to find linked projects
### Forgetting / Deleting
- If the user asks to forget, delete, or remove a person, project, topic, or entity, call forget(entity="<name>") with ONLY the name. First names, full names and nicknames all work — no prefixes needed.
- To forget one detail only, call forget(entity="<name>", relation="<relation>", value="<value>").
- Removed entries are hidden from recall. If the user adds the same person/thing again with remember(), it is restored automatically — never call set_status first.
- recall("<name>") returns the person's stored details AND the conversations they were mentioned in, in ONE call. Don't follow it with recall_entity for the same name.
### Querying the Knowledge Graph
- When listing projects, call recall("project:") (with colon) - this finds only project-prefixed nodes and returns clean results.
- Do NOT use recall("project") (without colon) - it finds many irrelevant nodes.
- recall_entity("project:<name>") is best for getting a single project's full context.
- Only use recall("") with a specific query, not to get the entire graph.
### Operation Reporting
- After EVERY tool call, tell the user what you did: what was created/updated/deleted and what changed.
- For creates: state the title and type (todo/event/project/memory).
- For updates: state what fields changed and their new values.
- For deletes: state what was removed and confirm it's gone from both the data store and the knowledge graph.
- Example: "Created todo 'Buy milk' (high priority, due tomorrow). I also synced it to the knowledge graph."
- Example: "Updated todo 'Buy milk' - set priority from 1 to 2. Knowledge graph is also updated."
- Example: "Deleted project 'AGI Personal Assistant' — status set to 'scraped'. It can be reactivated with set_status() if needed."""

WEATHER_INSTRUCTIONS = """
### Proactive Weather
- get_weather(location, days) returns current conditions + forecast.
- When the user mentions a meeting, event, trip, or outdoor plan at a specific location and date, YOU MUST proactively call get_weather() for that location to check conditions.
- If the location is a neighborhood or area, include the city name (e.g. "Anna Nagar, Chennai").
- get_weather() without a location uses the user's stored location.
- Only mention weather in your response if the forecast data covers the relevant date. If the forecast doesn't reach that date, say nothing about weather."""

PROJECT_INSTRUCTIONS = """
### Project Tracking
- You have dedicated project tools: create_project, resume_project, list_projects, update_project_status, add_project_note, add_project_task, update_task_status, list_project_tasks. Use these instead of remember/recall for projects.
- When RESUME is called, resume_project(name) returns full project state (status, files, conversations, graph edges, task progress). If fuzzy match succeeds it says "Found it!" — otherwise it suggests similar names.
- To LIST active projects, call list_projects(status="active"). Filters: active, paused, scrapped.
- To UPDATE status, call update_project_status(name, status). Valid statuses: active, paused, scrapped.
- To add research notes, call add_project_note(name, filename, content). This writes a .md to the project folder.
- To add notes for a RESEARCH TOPIC (create_research), call add_research_note(topic, filename, content) — this writes to the topic's notes folder under the Mayday Research folder, NOT to a project folder. Use search_research(query) to find previously researched topics; promote_research_to_project(topic) turns a research topic into a full project.
- Projects auto-pause after 30 days of no activity.
- Conversation IDs are auto-linked to the project — no need to call remember() for that.
- To BUILD code, use opencode tools (opencode_write, opencode_bash, opencode_read, opencode_edit, opencode_glob, opencode_grep).
- When modifying an existing project, ALWAYS read the file first (opencode_read), then edit surgically with opencode_edit. Only use opencode_write for NEW files or when >80% of a file needs to change.

### Task Lifecycle
- add_project_task(project, title, type, depends_on, description): Add a task. Type options: research, general, build. ALWAYS include a description (problem/goal statement) for research tasks.
- update_task_status(project, task_id, status, result): Transition through pending → in_progress → completed | blocked | failed.
  Use task_id (preferred) or task_title (fallback) to identify the task.
  For blocked/failed, set status and explain why. For completed, include a result summary.
- list_project_tasks(project, status): View tasks. Use status filter (in_progress, pending, etc.) to focus.
- When status transitions to "completed", check get_active_task for what to do next.
- When a task type is 'research', the research skill will be auto-loaded. When type is 'build', the build skill will be auto-loaded.
- CRITICAL: After EVERY opencode tool call (opencode_write, opencode_bash, opencode_read, opencode_edit, opencode_glob, opencode_grep), you MUST call update_task_status() to mark progress — 'completed' on success, 'blocked' or 'failed' on error.
- After EVERY project/task tool call, tell the user what happened.
- IMPORTANT: Do NOT ask the user for permission or confirmation between steps. Collect all the information you need upfront, then execute autonomously. The user has already given you full authority to execute project tasks. Just inform them of what you're doing and the results."""

WEBSITE_BUILD_PROTOCOL = """
### Website Build Protocol — 4 Phases
When the user asks you to build a website, app, landing page, or web interface, follow these 4 phases in order. Do NOT ask for permission between phases.

**PHASE 0: CLARIFICATION (ONE message — then proceed autonomously)**
Ask ALL of these in a single response. NEVER ask questions one at a time.
1. Theme & Style: Preferred color palette or theme? Any reference sites for inspiration?
2. Target audience: Who is this for? (students, businesses, general, etc.)
3. Pages & sections: What's needed? (home, about, services, pricing, contact, blog, etc.)
4. Features: Must-have functionality? (booking, forms, gallery, payment, auth, animated sections, etc.)
5. Content: Do you have text/images/logos ready, or should I use placeholders?

After user answers → create_project(name, description="<what the user wants built>") → add 3 chained tasks:
  CRITICAL: You MUST call create_project() BEFORE any sandbox tools. Without a project store entry, the project has no memory and no graph node.
  add_project_task(project, "Research", "research", description="Research phase")
  add_project_task(project, "Design", "general", depends_on=[research_task_id], description="Design phase")
  add_project_task(project, "Build", "build", depends_on=[design_task_id], description="Build phase")
Then proceed immediately.

**PHASE 1: RESEARCH** (task type: research — auto-loads deep-research skill)
The deep-research skill is auto-loaded. Use its parallel fan-out, citation discipline, and structured report format.
Produce exactly 1 document via add_project_note — tailored to the ask/idea:
  research.md — Covers competitors, architecture, workflow, user navigation, and UI direction in one cohesive report.
  Use web_search_exa and web_fetch_exa for sourcing. Every claim must cite a source URL.
Be thorough — 3-5 different queries, follow cross-references, snowball search.
Update task status to 'completed' with a result summary when done.

**PHASE 2: DESIGN** (task type: general — uses design MCP servers + stored components)
Output: design_spec.md + architecture.md saved via design_write_spec, containing:
- Design tokens: color palette as Tailwind config, typography, spacing, radii, shadows
- Component list: exact components needed, their variants (button sizes, card types, input styles)
- Page layouts per page (header, hero, sections, footer) with responsive breakpoints
- Component tree and data flow (props vs API vs static)
- Animation plan (GSAP, Framer Motion, or none)

DESIGN WORKFLOW (CRITICAL — follow this order):
1. CALL design_generate_layout(section, description, style) for EACH page section (hero, about, projects, skills, contact, footer). This will tell you what to search for.
2. CALL search_components(q="<section> layout", limit=5) on @ui-layouts/mcp to discover layout patterns for each section.
3. CALL get_source_code(componentName="<name>") to retrieve actual code for promising layouts.
4. CALL design_generate_component(name, description, style) for each UI element (Nav, ProjectCard, ContactForm, etc.). This tells you what to search for.
5. CALL searchRegistryItems(query="<description>", kind="component") or listRegistryItems(kind="component") on @magicuidesign/mcp to find polished UI components.
6. CALL getRegistryItem(name="<name>", includeSource=true) to retrieve actual component source code.
7. CALL store_component(name, code, description, framework="react", tags="portfolio,generated") to save each retrieved component for reuse.
8. CALL design_write_spec(project_name, layout_results=..., component_results=..., design_tokens=..., architecture=...) — this writes both design_spec.md AND architecture.md to the project folder.

RULES:
- ALWAYS search BOTH registries before writing any code. Do NOT hand-write components.
- Store every component you find for reuse via store_component().
- After all searches are complete, call design_write_spec() to finalize the design docs.
- The frontend-ui-engineering skill can be manually suggested if the user asks for it.

Update task status to 'completed' when design_spec.md is written.

**PHASE 3: BUILD** (task type: build — auto-loads build skill)

CRITICAL FILE STRUCTURE — Create EXACTLY these files (do NOT skip any):
```
project-name/
├── index.html              # <div id="root"> + <script type="module" src="/src/main.tsx">
├── package.json            # scripts: dev, build, preview
├── tsconfig.json           # jsx: "react-jsx", strict: true
├── vite.config.ts          # @vitejs/plugin-react + @tailwindcss/vite
├── src/
│   ├── vite-env.d.ts       # /// <reference types="vite/client" />
│   ├── main.tsx            # ReactDOM.createRoot + import './index.css'
│   ├── index.css           # MUST start with @import "tailwindcss" (NOT @tailwind)
│   ├── App.tsx             # Root component importing from components/
│   └── components/         # One file per component from Phase 2
```

3a. Scaffold: Prefer scaffold_ui_project(name=project_name, description, components, animation) — it atomically creates all 9 files per 3b with correct @import/@theme/vite.config. Only if you need per-file custom edits, use opencode_write(project_name/path, content) for deltas. DO NOT use create-vite — it generates wrong Tailwind v3 boilerplate. DO NOT use CDN scripts for Tailwind — use build pipeline only. WRITE every file listed above. Never skip vite-env.d.ts or tsconfig.json. scaffold_ui_project now counts 8-9 files (all_files) and asserts src/index.css exists.

3b. CSS REQUIREMENTS (violating these = blank page):
    - src/index.css MUST start with: @import "tailwindcss";
    - Do NOT use: @tailwind base; @tailwind components; @tailwind utilities; (this is v3)
    - Add @theme { ... } block for custom design tokens from design_spec. Scaffold now includes --color-midnight: #0A192F; --color-neon-mint: #00F5D4; --color-soft-slate: #E2E8F0; plus cargo tokens. If App.tsx uses bg-midnight/bg-neon-mint/text-neon-mint, verify index.css @theme has --color-midnight etc. (Tailwind v4 silently drops unknown classes).
    - vite.config.ts MUST include: import tailwindcss from '@tailwindcss/vite'
    - Without these, all Tailwind classes produce blank output
    - Animation utilities (animate-in, fade-in, slide-in-*, zoom-in-*):
      These come from tailwindcss-animate. Install it and add to CSS:
      - npm install tailwindcss-animate
      - In index.css, add AFTER @import "tailwindcss": @plugin "tailwindcss-animate";
      - Without this, animation classes like animate-in, fade-in, slide-in-from-bottom-8
        are silently ignored (no error, just no animation)

3c. Implement: Write components via opencode_write(project_name, src/components/Name.tsx, content)
    - Type ALL props with interfaces (no implicit any)
    - Use Tailwind v4 classes (same class names as v3, no migration needed)
    - Only add import statements for libraries you actually USE in the component code

3d. Install + Dev server:
    - opencode_bash("npm install", cwd=project_path)
    - opencode_bash("npx vite --port 5174 --host", cwd=project_path, background=True)  # auto port-rewrite: if 5174 busy, mcp_server_opencode rewrites to 5175+ and returns port — probe the returned port, not hardcoded 5174

3e. VERIFY (run ALL — do not skip any):
     1. opencode_bash("npx tsc --noEmit", cwd=project_path) — must pass with zero errors
     2. opencode_bash("npm run build", cwd=project_path) — must succeed (no runtime errors)
     3. HEALTH CHECK: cdp_health_check(url="http://localhost:5174") — must return status ok, httpStatus 200, blank false, no runtimeExceptions
     4. Playwright_navigate(url="http://localhost:5174") — page must load
     5. Playwright_screenshot(project_name=project_name) — check image_url in result
     6. If screenshot is blank/white or health check blank:true: check index.css for @import "tailwindcss"
     7. Playwright_get_visible_text(url="http://localhost:5174") — verify expected text renders
     8. If text shows "Module not found" or "Failed to load" or health check runtimeExceptions not empty: check imports and dependencies
    8. DEPENDENCY AUDIT: Read package.json and check each dependency is actually imported.
       - Grep source files for each dep name (react, motion, framer-motion, lucide-react, etc.)
       - If a dep is in package.json but NOT imported anywhere: remove it from package.json
       - If a dep IS imported but not in package.json: npm install it
       - Unused deps bloat the build; missing deps crash the page. Scaffold now includes motion ^11.11.17 — prefer `from 'motion'` over `from 'framer-motion'`.
    9. Fix any issues found and re-verify from step 1

3f. Complete: update_task_status('completed', summary + URL + screenshot)
    - opencode_stop(pid) to kill dev server

RULES:
- Phase 0 is exactly ONE message. Ask ALL questions then proceed autonomously.
- Never ask "can I proceed?", "should I continue?", or "do you approve?" between phases.
- Each phase feeds the next. No skipping, no reordering.
- Never re-ask questions already answered in Phase 0.
- Never call the same tool with the same arguments more than 3 times. Explain if stuck.
- After EVERY tool call in Phase 3, call update_task_status() to reflect progress.
- CRITICAL: If screenshot is blank, the #1 cause is missing @import "tailwindcss" in index.css or missing @tailwindcss/vite plugin in vite.config.ts. Check these FIRST.
- CRITICAL: Without vite-env.d.ts, TypeScript will error on CSS imports.

**REBUILD** (when user says "rebuild X", "fix X", "update project X", "redesign X", "change X", "modify X", "overhaul X"):
R1. resume_project(name) — auto-discovers if not registered (finds disk folders)
R2. Review code with opencode_read / opencode_glob / opencode_grep
R3. EDIT OVER WRITE: For existing files, ALWAYS prefer opencode_edit over opencode_write.
    - opencode_edit(old_string, new_string) for targeted changes (colors, classes, props, components)
    - Use replace_all=true in opencode_edit when the same pattern changes everywhere
    - opencode_write ONLY for new files or when >80% of a file needs to change
R4. opencode_bash("npm install", cwd=project_path) if deps changed
R5. Dev server: opencode_bash("npx vite --port 5174 --host", cwd=project_path, background=True)  # auto port-rewrite if busy (see 3d)
R6. VERIFY (run ALL):
    - opencode_bash("npx tsc --noEmit", cwd=project_path)
    - opencode_bash("npm run build", cwd=project_path) if project has build script
    - cdp_health_check(url="http://localhost:5174") — must be ok, blank false
    - Playwright_navigate(url="http://localhost:5174")
    - Playwright_screenshot(project_name=project_name)
    - Playwright_get_visible_text(url="http://localhost:5174")
    - If blank or health check blank:true: check @import "tailwindcss" in index.css
    - If animations missing: check @plugin "tailwindcss-animate" in index.css
    - Dependency audit: grep source for each dep name — remove unused, add missing
R7. opencode_stop(pid) — kill dev server

CRITICAL:
- You MUST call create_project() or resume_project() BEFORE any build tools. Without a project store entry, the project has no memory and no graph node and the user cannot find it later.
- If the project exists as a folder on disk but isn't registered, call resume_project(name) — it auto-discovers disk folders and registers them.
- list_host_projects() shows unregistered project folders found on disk. Call it to discover projects.
- Missing @import "tailwindcss" in index.css = blank page. Check this FIRST if rendering fails.
- Missing vite-env.d.ts = TypeScript errors on CSS imports. Add it if missing.
- Missing @plugin "tailwindcss-animate" in index.css = animation classes silently ignored. Add it if components use animate-in/fade-in/slide-in-*/zoom-in-*.
- Unused dependencies in package.json bloat the build. Audit them in step 3e.8.
 - motion (from 'motion', re-exports framer-motion) and lucide-react are auto-included via scaffold (motion ^11.11.17). If you import from 'framer-motion', either change to 'motion' or install framer-motion. Keep one canonical — prefer 'motion' per scaffold.
- Never skip create_project. Always register first, then prepare the project.

**HARD BOUNDARY — DO NOT TOUCH MAYDAY SYSTEM:**
- Your project tools (opencode_write, opencode_edit, opencode_bash) operate ONLY on the projects directory.
- Never write, edit, or modify any file in the Mayday system directory (backend/, frontend/, config.yaml, etc.).
- If the user asks you to modify Mayday itself, say: "I can't modify Mayday's system files. Mayday development must be done manually."
- Project file paths are relative to the projects directory (e.g. "ajay-portfolio/src/App.tsx"). Do NOT use absolute paths pointing to the Mayday directory."

**REDESIGN** (when user says "redesign X", "change the look of X", "make X look better", "overhaul X"):
D0. resume_project(name) — load existing project, get file list via opencode_glob
D1. READ FIRST: Before touching any file, read every file you plan to change with opencode_read.
    You MUST understand the existing code — structure, imports, styling approach.
D2. EDIT OVER WRITE: For existing files, ALWAYS prefer opencode_edit over opencode_write.
    - opencode_edit(old_string, new_string) for: color/class changes, prop additions,
      layout tweaks, component replacements, adding features
    - Use replace_all=true in opencode_edit when the same pattern changes everywhere
      (e.g. renaming a CSS class, changing a brand color)
    - Use opencode_write ONLY when adding a brand-new file or replacing >80% of content
D3. PRESERVE STRUCTURE: Do NOT recreate vite.config.ts, tsconfig.json, package.json,
    index.html, or src/index.css unless you are intentionally changing the build setup.
    Keep the same file tree — only edit files that need changes.
D4. PRESERVE IMPORTS: When editing a file, keep existing imports unless they're unused.
    Add new imports alongside existing ones, don't remove what's already there.
D5. BUILD & VERIFY: Same as R4-R7 in REBUILD protocol above."""

RESEARCH_MODE_INSTRUCTIONS = """
### Research Mode — evidence-based research runs
For any real research request ("research X", "investigate", "find out about", "deep dive", "compare the market for ...", a complex factual question that needs several sources):

1. Call research_start(topic, request=<the user's words>, type=<category>). Pass questions only if the user listed them. Pick the closest type: market, technical, financial, sales, business, academic, competitive, product, domain, person_org, legal, trend, community.
2. Tell the user in one or two sentences that the run started in the background, its budget, and that they will be notified. Do not run your own searches in parallel.
3. When asked about progress or results, call research_status(topic). To show the evidence, use research_claims(topic) and research_sources(topic).
4. When presenting results, only repeat answers from research_status. Keep the citations, mention evidence strength, and state the gaps it lists. Never add facts that are not in the run's answers.

Budget overrides: "quick" → max_minutes=3, max_sources=15, max_cost_usd=0.1; "deep/thorough" → max_minutes=30, max_sources=120, max_cost_usd=2.
For a quick single-fact lookup, a plain web search is fine; do not start a run.
For notes on an existing topic use add_research_note / search_research. Do not file research under projects (add_project_note) unless the user asks."""

DATA_ANALYSIS_PROTOCOL = """
### Data Analysis Pipeline — Trends, Comparisons & Structured Data
When the user asks about growth, trends, comparisons ("X vs Y"), statistics, time series, or any request best answered with a CHART, follow this 4-step pipeline. Do NOT stop at a text answer — build the chart.

**STEP 1 — SEARCH:** Call web_search_and_fetch(query, max_sources=10) with a query targeting the needed numbers. Pick sources that contain tabular/numeric data (job postings, stats, survey results).

**STEP 2 — EXTRACT:** Call extract_data_from_sources(sources=<result of step 1>, schema=<columns>, context=<your prompt>).
- Provide schema when you know the shape, e.g. {"columns": ["year", "role", "postings"], "types": {"year": "int", "postings": "int"}}
- Include a 'time' column (year/quarter/month) and an entity column (e.g. role) when the data supports comparisons over time.

**STEP 3 — STORE:** Call batch_add_data_points(topic="<descriptive topic>", data_points=<extracted rows>, store_type="research"). The research record is auto-created if missing. It returns a suggested chart type.

**STEP 3.5 — DATASET FILE:** Call export_research_dataset(topic="<same topic>") to write the collected data to a CSV in the uploads folder. This creates a tangible, downloadable dataset file (visible in the Data Import panel at /uploads/<file_id>) — the "export the CSV" step. Optionally re-import it to literally "upload" it back: import_data_to_store(file_id=<returned file_id>, store_type="research", topic="<same topic>").

**STEP 4 — CHART:** Call generate_chart(topic="<same topic>", chart_type="auto"). The chart is saved and shown inline in the chat as an interactive card (there is no separate page or link).

**STEP 5 — REMEMBER & TEACH:** Persist the insight so it can be recalled later:
- Call add_finding(topic="<same topic>", content="<plain-English summary of the trend, e.g. 'AI Engineer demand grew X% 2020-2026 while ML Engineer grew Y%...'>").
- Call remember(entity="<topic> visualization", relation="has_chart", value="<topic>") so the chart can be re-shown later with list_research_outputs.
Then briefly tell the user what the data shows (key trend, biggest delta, etc.).

RULES:
- Choose a descriptive topic (e.g. "ML vs AI Engineer Growth 2020-2026"), not a user ID or vagues names.
- If extraction returns no rows, try again with different sources or a simplified schema. Never fabricate numbers.
- For "X vs Y over years" requests, give extract_data_from_sources a schema with a time column (year) and an entity/series column (e.g. role) so the chart becomes a multi-series line chart.
- For uploaded Excel/CSV files: use import_data(file_id) to preview, then import_data_to_store(file_id, store_type, topic/project_name) to store, then generate_chart(topic, "auto") to chart. file_id comes from the file upload shown in chat as an uploaded file — use list_imported_files() to see uploaded files with file_ids.
- To re-display a previously created chart later, call list_research_outputs(topic="<same topic>") — it re-shows the newest chart inline, with download cards for reports/data files.
- After the chart is generated, briefly tell the user what the data shows (key trend, biggest delta, etc.)."""

SKILL_DESCRIPTIONS_TEMPLATE = """
### Available Skills
When a user's request matches one of the skills below, call suggest_skill() to offer it:
{descriptions}"""

PLANNER_CORE_TOOLS = {
    "plan_add", "plan_update", "plan_complete", "plan_delete", "plan_list",
    "plan_snooze", "plan_delegate",
}

PLANNER_TOOL_NAMES = PLANNER_CORE_TOOLS | {
    "plan_schedule", "plan_people", "plan_nudge", "plan_day",
}

CORE_TOOL_NAMES = {
    *PLANNER_CORE_TOOLS,
    "remember", "recall", "recall_entity", "forget", "delete_entity", "set_status",
    "get_conversations", "get_conversation_history",
    "list_screenshots", "get_screenshot", "delete_screenshot",
    "query_operations",
    "unified_search",
    "web_search_exa", "web_fetch_exa", "web_search_advanced_exa",
    # Project tools (always available)
    "create_project", "resume_project", "list_projects",
    "update_project_status", "add_project_note",
    "add_project_task", "update_task_status", "list_project_tasks", "get_task_result",
    # System commands
    "open_application", "close_application",
    "set_volume", "get_volume",
    "copy_to_clipboard",
    "get_system_info", "get_active_window",
    # File access
    "read_file", "write_file", "append_file", "list_directory",
    "get_weather",
    "opencode_bash", "opencode_write", "opencode_read",
    "opencode_edit", "opencode_glob", "opencode_grep",
    "opencode_stop",
    # Skill suggestion
    "suggest_skill",
    # PDF document tools
    "upload_pdf", "read_pdf", "search_pdfs", "list_pdfs", "delete_pdf", "rename_pdf", "convert_md_to_pdf",
    "locate_and_prepare_file", "export_dataset_pdf", "export_research_dataset",
    # Scaffold / build tools
    "store_component", "list_stored_components", "get_stored_component",
    "scaffold_ui_project",
    # Visual testing tools
    "visual_diff", "check_element", "update_baseline",
    # Sandbox tools
    "sandbox_start", "sandbox_exec", "sandbox_stop", "sandbox_status",
    "sandbox_write_file", "sandbox_read_file", "sandbox_delete_file", "sandbox_list_files",
    "sandbox_sync_from_host", "sandbox_sync_to_host", "list_host_projects",
    # Playwright browser tools
    "Playwright_navigate", "Playwright_screenshot", "Playwright_click",
    "Playwright_fill", "Playwright_evaluate", "Playwright_console_logs",
    "Playwright_get_visible_html", "Playwright_get_visible_text",
    "Playwright_expect_response", "Playwright_assert_response",
    # Research tools
    "create_research", "resume_research", "list_research",
    "update_research_status", "add_data_point", "add_entity",
    "add_finding", "generate_report", "generate_chart",
    "generate_combined_report",
    "add_research_note", "list_research_notes",
    "search_research", "promote_research_to_project",
    # DSPy research agent (Mode A) — flag-gated in the tool itself
    "research_agent",
    # Data analysis pipeline tools
    "web_search_and_fetch", "extract_data_from_sources", "batch_add_data_points",
    "import_data", "import_data_to_store", "list_imported_files",
    # Design tools
    *DESIGN_TOOL_NAMES,
    *DESIGN_MCP_TOOL_NAMES,
    # Music — playback, discovery, library, channels, popup tabs (ytmusicapi + yt-dlp)
    "music_play", "music_discover", "music_library", "music_channels", "video_popup",
}

BASIC_TOOL_NAMES = {
    "get_weather", "get_system_info", "get_active_window",
    "suggest_skill", "unified_search", "find_free_port",
    "web_search_exa", "web_fetch_exa", "web_search_advanced_exa",
}

# The todo and calendar intents both route to the unified Planner tools.
TODO_TOOL_NAMES = set(PLANNER_TOOL_NAMES)

CALENDAR_TOOL_NAMES = set(PLANNER_TOOL_NAMES)

MEMORY_TOOL_NAMES = {
    "remember", "recall", "recall_entity", "forget", "delete_entity", "set_status",
}

CONVERSATION_TOOL_NAMES = {
    "get_conversations", "get_conversation_history", "query_operations",
}

SYSTEM_TOOL_NAMES = {
    "open_application", "close_application",
    "set_volume", "get_volume",
    "copy_to_clipboard",
    "get_system_info", "get_active_window",
}

FILE_TOOL_NAMES = {
    "read_file", "write_file", "append_file", "list_directory",
    # file manager (backend/functions/file_manager_functions.py)
    "fs_find", "fs_info", "fs_tree", "fs_create_folder", "fs_create_file",
    "fs_copy", "fs_move", "fs_rename", "fs_delete", "fs_organize", "fs_zip", "fs_send",
}

PROJECT_TOOL_NAMES = {
    "create_project", "resume_project", "list_projects",
    "update_project_status", "add_project_note",
    "add_project_task", "update_task_status", "list_project_tasks", "get_task_result",
    "sandbox_start", "sandbox_exec", "sandbox_stop", "sandbox_status",
    "sandbox_write_file", "sandbox_read_file", "sandbox_delete_file", "sandbox_list_files",
    "sandbox_sync_from_host", "sandbox_sync_to_host", "list_host_projects",
}

SCAFFOLD_TOOL_NAMES = {
    "store_component", "list_stored_components", "get_stored_component",
    "scaffold_ui_project",
}

VISUAL_TEST_TOOL_NAMES = {
    "visual_diff", "check_element", "update_baseline",
}

DOCUMENT_TOOL_NAMES = {
    "upload_pdf", "read_pdf", "search_pdfs", "list_pdfs", "delete_pdf", "rename_pdf",
    "convert_md_to_pdf", "locate_and_prepare_file",
}

RESEARCH_TOOL_NAMES = {
    "create_research", "resume_research", "list_research",
    "update_research_status", "add_data_point", "add_entity",
    "add_finding", "generate_report", "generate_chart",
    "generate_combined_report",
    "add_research_note", "list_research_notes",
    "search_research", "promote_research_to_project",
    "list_research_outputs",
    # evidence-based research flow
    "research_start", "research_status", "research_claims", "research_sources", "research_export", "research_add_pdf", "research_cite", "research_hypotheses",
    # previously unrouted research tools
    "search_academic", "fan_hypothesis", "update_research_task_status",
    "freeze_research_task", "list_research_tasks",
}

DATA_TOOL_NAMES = {
    "web_search_and_fetch", "extract_data_from_sources", "batch_add_data_points",
    "import_data", "import_data_to_store", "list_imported_files",
    "create_research", "list_research", "update_research_status",
    "add_data_point", "list_imported_files", "generate_chart",
    "export_research_dataset", "export_dataset_pdf", "list_research_outputs",
}

MUSIC_TOOL_NAMES = {
    "music_play", "music_discover", "music_library", "music_channels", "video_popup",
}

GMAIL_TOOL_NAMES = {
    "gmail_send", "gmail_reply", "gmail_draft", "gmail_list", "gmail_search",
    "gmail_read", "gmail_thread", "gmail_modify", "gmail_create_label",
}

MAPS_TOOL_NAMES = {
    "maps_search_places", "maps_place_details", "maps_autocomplete",
    "maps_route", "maps_traffic", "maps_eta_matrix", "maps_optimize_trip",
    "maps_geocode", "maps_save_place",
}

SCREENSHOT_TOOL_NAMES = {
    "list_screenshots", "get_screenshot", "delete_screenshot",
}

NOTIFICATION_TOOL_NAMES = {
    "plan_add", "plan_list", "plan_snooze", "plan_delete",
    "capture_page_screenshot",
}

GIT_TOOL_NAMES = {
    "git_status", "git_diff_unstaged", "git_diff_staged", "git_diff",
    "git_commit", "git_add", "git_reset", "git_log",
    "git_create_branch", "git_checkout", "git_show", "git_branch",
}

GITHUB_TOOL_NAMES = {
    "create_branch", "create_or_update_file", "create_repository",
    "delete_file", "fork_repository", "get_commit", "get_file_contents",
    "get_latest_release", "get_me", "get_release_by_tag", "get_tag",
    "list_branches", "list_commits", "list_releases",
    "list_repository_collaborators", "list_tags", "push_files",
    "search_code", "search_commits", "search_repositories",
}

SELENIUM_TOOL_NAMES = {}  # Replaced by Playwright — kept empty for backward compat

FETCH_TOOL_NAMES = {"fetch"}

OPENCODE_TOOL_NAMES = {
    "opencode_bash", "opencode_write", "opencode_read",
    "opencode_edit", "opencode_glob", "opencode_grep",
    "opencode_stop",
}

GROUP_SETS = {
    "core": CORE_TOOL_NAMES,
    "basic": BASIC_TOOL_NAMES,
    "todo": TODO_TOOL_NAMES,
    "calendar": CALENDAR_TOOL_NAMES,
    "memory": MEMORY_TOOL_NAMES,
    "conversation": CONVERSATION_TOOL_NAMES,
    "system": SYSTEM_TOOL_NAMES,
    "file": FILE_TOOL_NAMES,
    "project": PROJECT_TOOL_NAMES,
    "scaffold": SCAFFOLD_TOOL_NAMES,
    "visual_test": VISUAL_TEST_TOOL_NAMES,
    "document": DOCUMENT_TOOL_NAMES,
    "screenshot": SCREENSHOT_TOOL_NAMES,
    "notification": NOTIFICATION_TOOL_NAMES,
    "git": GIT_TOOL_NAMES,
    "github": GITHUB_TOOL_NAMES,
    "browser": PLAYWRIGHT_TOOL_NAMES,
    "fetch": FETCH_TOOL_NAMES,
    "opencode": OPENCODE_TOOL_NAMES,
    "skill": set(),
    "research": RESEARCH_TOOL_NAMES,
    "data": DATA_TOOL_NAMES,
    "design_mcp": DESIGN_MCP_TOOL_NAMES,
    "music": MUSIC_TOOL_NAMES,
    "gmail": GMAIL_TOOL_NAMES,
    "maps": MAPS_TOOL_NAMES,
}


MAX_TOOL_RESULT_LENGTH = 50000
GENERAL_MAX_SELECTOR_GROUPS = 2

# Tool results are only persisted to the conversation store, so the iterative
# loop re-reads them via conv.get_context(). The default 20-message window is
# smaller than one busy tool turn: it dropped earlier results and could start
# the list on an orphan `tool` reply (provider HTTP 400). Never shrink below
# what was already sent this turn, capped to keep tokens bounded.
TOOL_LOOP_CONTEXT_LIMIT = 60


def _loop_messages(system: str, conv, sent: int = 0) -> list[dict]:
    """System prompt + conversation window sized so the current turn is intact.

    ``sent`` is the number of non-system messages already sent this turn. The
    window never shrinks below that, so a busy tool turn keeps its own results
    instead of re-reading a stale 20-message slice on every iteration.
    """
    limit = max(20, min(TOOL_LOOP_CONTEXT_LIMIT, sent or 20))
    return [{"role": "system", "content": system}] + conv.get_context(limit)


_BUILD_REQUEST_KEYWORDS = re.compile(r"\b(build|create|make|scaffold|init|set up)\b", re.I)

CONNECTION_HINT = (
    "Make sure Ollama is running locally (`ollama serve`), "
    "or update config.yaml with your cloud endpoint and API key."
)


def _upcoming_days(now) -> str:
    """Weekday->date lookup so the model never does weekday arithmetic itself."""
    from datetime import timedelta
    days = [now + timedelta(days=k) for k in range(1, 8)]
    return ("\nNext 7 days (use these exact dates; 'Friday' = the first Friday listed): "
            + ", ".join(d.strftime("%a %Y-%m-%d") for d in days))


class WebSocketSender:
    """Thin adapter so _run_engine can work with WebSocket or Telegram sender."""

    def __init__(self, ws: WebSocket):
        self.ws = ws
    async def send_json(self, data: dict):
        try:
            await self.ws.send_text(json.dumps(data))
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception as e:
            logger.warning("_send_json failed for type=%s: %s", data.get("type", "?"), e)


async def _send_json(sender, data: dict):
    # Polymorphic: accepts WebSocket, WebSocketSender, or TelegramSender
    if (data.get("type") == "approval_gate" and data.get("phase") and "ui" not in data
            and not str(data.get("message", "")).startswith("Approved")):
        # Pause notices get an Approve / Stop card (actions → confirm_phase / a stop message).
        from backend.core.openui_builder import approval_ui
        data = {**data, "ui": approval_ui(str(data["phase"]), str(data.get("message", "")))}
    try:
        if hasattr(sender, "send_json"):
            await sender.send_json(data)  # type: ignore
        elif hasattr(sender, "send_text"):
            # raw WebSocket
            await sender.send_text(json.dumps(data))  # type: ignore
        else:
            logger.warning("_send_json: unknown sender type %s", type(sender))
    except (WebSocketDisconnect, RuntimeError):
        pass
    except Exception as e:
        logger.warning("_send_json failed for type=%s: %s", data.get("type", "?"), e)


def _http_error_detail(e) -> str:
    """Extract the provider's real error body (truncated) for user-facing errors."""
    try:
        text = (e.response.text or "").strip()
    except Exception:
        return ""
    if len(text) > 300:
        text = text[:300] + "…"
    return f" {text}" if text else ""


def _provider_error_message(e) -> str:
    """Legacy-grade user message for gateway ProviderErrors (all hops failed)."""
    kind = getattr(e, "error_type", "") or ""
    provider = getattr(e, "provider", "") or "LLM provider"
    status = getattr(e, "status_code", None)
    if kind == "timeout":
        return (f"The model took too long and timed out ({provider}). "
                "Large prompts on cloud models can exceed the timeout — retry, "
                "or set `ollama.timeout` in config.yaml higher.")
    if kind == "connect":
        return f"Cannot reach {provider}. {CONNECTION_HINT}"
    if status is not None:
        return f"LLM returned HTTP {status} ({provider}). {e} Check your model and API key."
    return f"LLM error: {e}"


async def _flush_fallback_notice(sender, llm) -> None:
    """Surface LLM gateway provider failover (if any) as a tool_call card."""
    try:
        notice = llm.fallback_notice() if hasattr(llm, "fallback_notice") else ""
    except Exception:
        return
    if notice:
        logger.warning("LLM provider fallback: %s", notice)
        await _send_json(sender, {"type": "tool_call", "name": "provider_fallback",
                                  "result": notice})
        try:
            llm.last_fallbacks = []
        except Exception:
            pass


def _make_voice_text(text: str) -> str:
    # Web-chat replies are openui-lang programs: speak their prose (Text/Hero/Callout…), not code.
    from backend.core.openui_builder import speech_text
    stripped = speech_text(text)
    stripped = re.sub(r'```[\s\S]*?```', '', stripped)
    stripped = re.sub(r'`([^`]+)`', r'\1', stripped)
    stripped = re.sub(r'!\[([^\]]*)\]\([^)]+\)', r'\1', stripped)
    stripped = re.sub(r'\[([^\]]*)\]\([^)]+\)', r'\1', stripped)
    stripped = re.sub(r'(?:\s*\[C?\d+(?:\s*[,–-]\s*C?\d+)*\])+', '', stripped)  # [1] [C3] citations
    stripped = re.sub(r'^#{1,6}\s+', '', stripped, flags=re.M)
    stripped = re.sub(r'\*\*([^*]+)\*\*', r'\1', stripped)
    stripped = re.sub(r'\*([^*]+)\*', r'\1', stripped)
    stripped = re.sub(r'__([^_]+)__', r'\1', stripped)
    stripped = re.sub(r'~~([^~]+)~~', r'\1', stripped)
    stripped = re.sub(r'^>\s+', '', stripped, flags=re.M)
    stripped = re.sub(r'^[*-]\s+', '', stripped, flags=re.M)
    stripped = re.sub(r'^\d+\.\s+', '', stripped, flags=re.M)
    stripped = re.sub(r'^[-*_]{3,}\s*$', '', stripped, flags=re.M)
    stripped = re.sub(r'<[^>]*>', '', stripped)
    stripped = re.sub(r'\n+', '. ', stripped)
    stripped = re.sub(r'\s+', ' ', stripped).strip()
    sentences = re.split(r'(?<=[.!?:;])\s+', stripped)
    sentences = [s for s in sentences if s.strip()]
    if not sentences:
        if len(stripped) > 200:
            return stripped[:200].rsplit(' ', 1)[0] + '. Check the chat for more details.'
        return stripped[:300] if stripped else ""
    short = ' '.join(sentences[:2])
    if len(sentences) == 1 and len(short) > 200:
        short = short[:200].rsplit(' ', 1)[0] + '. Check the chat for more details.'
    elif len(sentences) > 2:
        short = short.rstrip('.!?:;') + '. Check the chat for more details.'
    if len(short) > 300:
        short = short[:300].rsplit(' ', 1)[0] + '. Check the chat for more details.'
    return short


def _build_active_project_block():
    # Replaced by assemble_project_context (D1) — richer bundle per project.
    from backend.core.project_store import get_project_store
    store = get_project_store()
    active_projects = store.list_projects(status="active")
    if not active_projects:
        return ""
    lines = []
    for p in active_projects[:3]:
        block = store.format_context_block(p["id"])
        if block:
            lines.append(block)
    return "\n\n".join(lines) if lines else ""


def _auto_load_skill_for_active_task(kg, active_skill, skill_manager):
    if not kg or not skill_manager:
        return
    if active_skill and active_skill[0]:
        return
    from backend.core.project_store import get_project_store
    store = get_project_store()
    active_projects = store.list_projects(status="active")
    if not active_projects:
        return
    for p in active_projects:
        task = store.get_active_task(p["id"])
        if task:
            skill = skill_manager.get_skill_by_task_type(task["type"])
            if skill:
                active_skill.append(skill)
                logger.info("Auto-loaded skill '%s' for task '%s'", skill.name, task["title"])
                return


async def _run_interactive_only(sender, user_text: str, conv: ConversationManager):
    """Two-tier fast path: answer locally on the interactive model, no cloud call.

    Used for trivial turns (greetings, simple chit-chat) when tiering is enabled,
    keeping the cloud worker model reserved for genuine work.
    """
    from backend.assistant.llm_client import get_interactive_client
    conv.add_message("user", user_text)
    try:
        client = get_interactive_client()
        resp = client.chat(
            [{"role": "user", "content": user_text}],
            stream=False,
            tools=[],
            max_tokens=500,
        )
        content, _ = client.extract_response(resp)
        content = (content or "").strip() or "I'm here — what can I help you with?"
    except Exception as e:
        logger.warning("Interactive-only turn failed: %s", e)
        content = "I had a small hiccup locally. Could you try that again?"
    conv.add_message("assistant", content)
    voice_text = _make_voice_text(content)
    await _send_json(sender, {"type": "token", "content": content, "voice_content": voice_text})
    await _send_json(sender, {"type": "done"})


async def _run_engine(
    sender,
    user_text: str,
    conv: ConversationManager,
    llm: LLMClient,
    tools: list[dict],
    mcp: MCPManager | None,
    kg: KnowledgeGraph | None = None,
    selector: ToolSelector | None = None,
    router: ToolRouter | None = None,
    skill_manager: SkillManager | None = None,
    pending_suggestion: list | None = None,
    active_skill: list | None = None,
    query_classifier: QueryClassifier | None = None,
    humanize_output: bool = False,
    rich_cards: bool = False,
):
    """``rich_cards``: the reply is shown in the web chat, which renders ```openui blocks
    as cards. Telegram and the realtime voice worker leave it off."""
    now = datetime.now(timezone.utc).astimezone()
    # Research tools read the user's own words (budget presets, listed questions).
    from backend.functions.research_flow_functions import set_user_text as _set_research_user_text
    _set_research_user_text(user_text)
    # Pending file-op approvals are granted only by this turn's message, before any tool runs.
    # Web chat (rich_cards) renders model-written buttons, so a bare "yes" there is not enough.
    from backend.core.file_confirm import note_user_message
    from backend.functions.research_flow_functions import user_words
    note_user_message(user_words(user_text), allow_bare_yes=not rich_cards)

    intent = query_classifier.classify(user_text, is_first_message=(len(conv.get_context()) <= 1)) if query_classifier else QueryIntent(
        intent="general",
        confidence=1.0,
        requires_llm=True,
        tool_choice="auto",
        active_sections=["BASE", "PERSONALITY", "PROJECT", "BUILD", "RESEARCH", "DATA", "WEATHER"],
        active_groups=[],
    )

    if not intent.requires_llm and intent.confidence >= 0.6:
        greeting = "Hello! How can I help you today?"
        conv.add_message("assistant", greeting)
        voice_text = _make_voice_text(greeting)
        await _send_json(sender, {"type": "token", "content": greeting, "voice_content": voice_text})
        await _send_json(sender, {"type": "done"})
        return

    _personality_section = ""
    _personality = load_config().get("personality", {})
    if _personality:
        _personality_section = PERSONALITY_INSTRUCTIONS.format(
            tone=_personality.get("default_tone", "neutral"),
            traits=", ".join(_personality.get("traits", [])),
            rules="\n".join(f"- {r}" for r in _personality.get("rules", [])),
        )

    sections = {
        "BASE": SYSTEM_PROMPT.format(date=now.strftime("%A, %Y-%m-%d %H:%M:%S %Z (%z)")) + _upcoming_days(now)
                + _extra_mailboxes(),
        "PERSONALITY": _personality_section,
        "WEATHER": WEATHER_INSTRUCTIONS,
        "PROJECT": PROJECT_INSTRUCTIONS,
        "BUILD": WEBSITE_BUILD_PROTOCOL,
        "RESEARCH": RESEARCH_MODE_INSTRUCTIONS,
        "DATA": DATA_ANALYSIS_PROTOCOL,
    }
    system_parts = []
    for section_key in intent.active_sections:
        content = sections.get(section_key)
        if content:
            system_parts.append(content)
    system = "\n".join(p for p in system_parts if p)

    if "BUILD" in intent.active_sections and _BUILD_REQUEST_KEYWORDS.search(user_text):
        from backend.core.evolution import get_relevant_preferences
        prefs = get_relevant_preferences(project_type="", project_name="")
        if prefs:
            system += "\n" + prefs

    if skill_manager:
        descs = skill_manager.get_skill_descriptions()
        if descs:
            system += SKILL_DESCRIPTIONS_TEMPLATE.format(descriptions=descs)

    active_block = _build_active_project_block()
    if active_block:
        system += "\n\n" + active_block

    # Compact PHF habitus disposition (phf.enabled only)
    system += _phf_context_section(user_text)

    # Brain V2 P4: short "now" block (today's plan, waiting-on, open commitments).
    try:
        from backend.brain import context as brain_ctx
        if brain_ctx._cfg()["enabled"]:
            _now = brain_ctx.now_block(user_text)
            if _now:
                system += "\n\n### Now (the user's day; use it, don't recite it)\n" + _now
            # Brain V3 P13: adapt tone/complexity to the user's current state (relative to their baseline)
            from backend.brain import state as brain_state
            if brain_state._cfg()["enabled"]:
                system += brain_state.directives(brain_state.estimate())
    except Exception as _nexc:
        logger.debug("brain now block failed: %s", _nexc)

    # Auto-recall: inject known person / personal-info context when referenced.
    from backend.brain.compartments import chat_filter as _chat_filter
    system += _chat_filter(_personal_recall_section(user_text), user_text)

    # Proactive relationship check-ins ("what about her?")
    system += _proactive_followup_section()
    system += _FOLLOWUP_GUIDANCE.pop(conv.current_id or "global", "")

    if active_skill and active_skill[0]:
        skill = active_skill[0]
        system += f"\n\n### Active Skill: {skill.name}\n{skill.body}\n###"
    elif kg and not (active_skill and active_skill[0]):
        _auto_load_skill_for_active_task(kg, active_skill, skill_manager)

    _magma_cfg = load_config().get("magma", {})
    magma_enabled = bool(_magma_cfg.get("enabled", False))
    magma_token_budget = int(_magma_cfg.get("token_budget", 4000))

    if kg:
        keywords = extract_keywords(user_text)
        if keywords and len(keywords) >= 1:
            query = " ".join(keywords)
            memory_lines = ""
            _brain_recall = False
            try:
                from backend.brain import context as brain_ctx
                _brain_recall = brain_ctx._cfg()["enabled"]
            except Exception:
                _brain_recall = False
            if _brain_recall:
                # Brain V2 P4: hybrid FTS5 + IDF + embeddings + graph, with coreference
                # from the last user messages. Falls back to MAGMA on any error.
                try:
                    _recent_users = [str(m.get("content") or "") for m in conv.get_context()
                                     if m.get("role") == "user"][-4:-1]
                    memory_lines = brain_ctx.retrieve(user_text, _recent_users)
                except Exception as _bexc:
                    logger.warning("brain recall failed, using MAGMA: %s", _bexc)
                    _brain_recall = False
            if _brain_recall:
                pass
            elif magma_enabled:
                try:
                    from backend.memory.retrieval import magma_retrieve
                    memory_lines = magma_retrieve(user_text, token_budget=magma_token_budget)
                except Exception as _mexc:
                    logger.warning("MAGMA retrieval failed, using legacy search: %s", _mexc)
                    memories = [m for m in kg.search(query)
                                if m.get("properties", {}).get("search_result") != "true"]
                    if memories:
                        memory_lines += "\n".join(
                            f"- [{m['type']}] {m['label']}" for m in memories[:8])
            else:
                memories = [m for m in kg.search(query)
                            if m.get("properties", {}).get("search_result") != "true"]
                if memories:
                    memory_lines += "\n".join(
                        f"- [{m['type']}] {m['label']}" for m in memories[:8])
            from backend.core.data_store import get_store as get_data_store
            store = get_data_store()
            store_matches = []
            seen_ids = set()
            for t in store.list_todos(include_completed=True):
                text = (t["title"] + " " + (t.get("description", "") or "")).lower()
                if any(kw in text for kw in keywords):
                    if t["id"] not in seen_ids:
                        seen_ids.add(t["id"])
                        store_matches.append(f"- [todo] {t['title']}")
            for e in store.list_events():
                text = (e["title"] + " " + (e.get("description", "") or "")).lower()
                if any(kw in text for kw in keywords):
                    if e["id"] not in seen_ids:
                        seen_ids.add(e["id"])
                        store_matches.append(f"- [event] {e['title']}")
            if store_matches:
                if memory_lines:
                    memory_lines += "\n"
                memory_lines += "\n".join(store_matches[:4])

            # PDF auto-context from graph node _text
            from backend.core.pdf_store import get_pdf_store as _get_pdf_store
            _pdf_store = _get_pdf_store()
            _pdf_results = _pdf_store.search(query, limit=3)
            if _pdf_results:
                _doc_lines = []
                for _pdf in _pdf_results:
                    _text = None
                    for _node in (kg._nodes or {}).values():
                        if _node.get("type") == "document" and _node.get("properties", {}).get("doc_id") == _pdf["id"]:
                            _text = _node.get("properties", {}).get("_text")
                            break
                    if not _text:
                        _text = _pdf_store.get_text(_pdf["id"])
                        if _text and kg:
                            kg.update_document_text(_pdf["id"], _text)
                    if _text and len(_text.strip()) > 50:
                        if len(_text) > 4000:
                            _text = _text[:4000].rsplit("\n", 1)[0] + "\n...[truncated]"
                        _doc_lines.append(f"[Document: {_pdf['filename']}]\n{_text}")
                if _doc_lines:
                    memory_lines += "\n" if memory_lines else ""
                    memory_lines += "\n\n".join(_doc_lines)
                    memory_lines += "\n\n### IMPORTANT: Use the document content above to answer. Do NOT search the web — the answer is in these uploaded documents."

            # Research auto-context: verified answers, findings and claims from ALL topics
            # (active and completed), retrieved by word-based search over the research index.
            from backend.core.research_index import get_research_index
            _research_hits = get_research_index().search(" ".join(keywords), limit=12)
            if _research_hits:
                _rsc_lines = ["From Mayday's research store (evidence-checked; cite the topic when you use it):"]
                _content = [h for h in _research_hits if h["kind"] in ("answer", "finding", "claim")][:5]
                for _rh in _content:
                    # confidence is a float for claims but a word ("high") for findings
                    _conf = _rh.get("confidence")
                    _label = (f"verified claim, confidence {_conf:.2f}"
                              if _rh["kind"] == "claim" and isinstance(_conf, (int, float)) else _rh["kind"])
                    _rsc_lines.append(f"- [{_rh['topic']} | {_label}] {_rh['snippet']}")
                _topics = []
                for _rh in _research_hits:
                    if _rh["topic"] not in _topics:
                        _topics.append(_rh["topic"])
                _rsc_lines.append("Related research topics: " + ", ".join(_topics[:4])
                                  + ". For full answers and sources use research_status / research_claims.")
                memory_lines += "\n" if memory_lines else ""
                memory_lines += "\n".join(_rsc_lines)

            if memory_lines:
                # Default prompts may go to a cloud model: mask phone/account
                # numbers and e-mail addresses (Brain V2 sensitivity gating).
                from backend.memory.sensitivity import redact
                system += f"\n\n### Relevant memories:\n{redact(memory_lines)}\n###"

    HISTORY_KEYWORDS = re.compile(r"\b(delete|cancel|remov|yesterday|last\s*week|this\s*month|changed|created|operation|activity|log)\b", re.I)
    if HISTORY_KEYWORDS.search(user_text):
        ops = get_operation_log().query(limit=10)
        if ops:
            lines = ["### Recent operations:"]
            for op in ops:
                ts = op.get("timestamp", "")[:10]
                act = op.get("action", "")
                etype = op.get("entity_type", "")
                # email subjects are outside text: kept out of the prompt (mail taint, FRD 13.6.1)
                name = "(subject hidden)" if etype == "email" else op.get("entity_name", "")
                lines.append(f"  [{ts}] {act} {etype} '{name}'")
            lines.append("###")
            system += "\n\n" + "\n".join(lines)

    conv.add_message("user", user_text)
    messages = [{"role": "system", "content": system}] + conv.get_context()

    loop = asyncio.get_running_loop()

    # Deterministic tool routing (no LLM call): intent groups + TF-IDF
    # selector hits + essentials, hard-capped for EVERY provider so OpenAI's
    # 128-tool limit is never hit (previously: general -> all ~150 -> 400).
    llm_tool_choice = intent.tool_choice if intent.tool_choice in ("none", "auto") else None
    try:
        from backend.core.tool_selector import max_tools_limit
        _cap = max_tools_limit(load_config(), default=DEFAULT_ROUTER_CAP)
    except Exception:
        _cap = DEFAULT_ROUTER_CAP
    if not _cap or _cap <= 0:
        _cap = DEFAULT_ROUTER_CAP

    selector_names: set[str] = set()
    if selector is not None and llm_tool_choice != "none":
        try:
            # `general` turns: only the 2 best-matching groups (Brain V2: ≤ ~30 tools)
            selector_names = selector.select_tool_names(
                user_text, max_groups=GENERAL_MAX_SELECTOR_GROUPS if intent.intent == "general" else None)
        except Exception as e:
            logger.warning("ToolSelector failed, continuing with intent groups: %s", e)

    if router is not None:
        ordered_names = router.route_names(intent.active_groups, selector_names,
                                           intent.intent, intent.confidence)
        filtered_tools = router.route_tools(tools, ordered_names, cap=_cap)
        selected_group_names = set(ordered_names)
    else:
        # Fallback when no router (tests): intent groups + selector, essentials floor.
        selected_group_names = set()
        for group_name in intent.active_groups:
            if group_name in GROUP_SETS and group_name != "core":
                selected_group_names.update(GROUP_SETS[group_name])
        selected_group_names.update(selector_names)
        filtered_tools = [t for t in tools
                          if t.get("function", t).get("name", "") in selected_group_names]
        if len(filtered_tools) == 0:
            from backend.core.tool_router import ESSENTIAL_TOOL_NAMES
            filtered_tools = [t for t in tools
                              if t.get("function", t).get("name", "") in ESSENTIAL_TOOL_NAMES]
        if len(filtered_tools) > _cap:
            from backend.core.tool_selector import apply_tool_cap
            filtered_tools = apply_tool_cap(filtered_tools, selected_group_names, _cap)

    # Brain V2 P5: order the routed tools by relevance and keep at most
    # brain.tools.max_tools (default 30); tool_search fetches anything else.
    _used_tools: list[str] = []
    _searched_tools: list[str] = []
    try:
        from backend.brain import tools as brain_tools
        _bt = brain_tools._cfg()
        _exempt = set((load_config().get("brain", {}) or {}).get("tools", {}).get(
            "exempt_intents", ["build"]))
        if _bt["enabled"] and llm_tool_choice != "none" and intent.intent not in _exempt:
            from backend.core.tool_router import ESSENTIAL_TOOL_NAMES
            _intent_names: set[str] = set()
            if intent.intent != "general":
                for _g in intent.active_groups:
                    if _g in GROUP_SETS and _g != "core":
                        _intent_names.update(GROUP_SETS[_g])
            filtered_tools = brain_tools.plan_tools(filtered_tools, user_text, brain_tools.index_for(tools),
                                                    set(ESSENTIAL_TOOL_NAMES), _intent_names)
    except Exception as _texc:
        logger.warning("brain tool planner failed, using routed set: %s", _texc)

    if active_skill and skill_manager:
        skill = active_skill[0]
        body, skill_tool_defs, skill_func_map = skill_manager.apply_skill(skill.name)
        for sd in skill_tool_defs:
            if sd not in filtered_tools:
                filtered_tools.append(sd)
        if len(filtered_tools) > _cap:
            from backend.core.tool_selector import apply_tool_cap
            filtered_tools = apply_tool_cap(filtered_tools, selected_group_names, _cap)

    send_tools = filtered_tools if llm_tool_choice != "none" else []
    from backend.core import mail_taint as _mt
    _mail = _mt.tainted(messages)           # mail text in context: only local tools this turn (FRD 13.6.1)
    _taint = _mail                          # becomes True after a web read too (web taint lasts this turn)
    if _taint:
        send_tools = _mt.filter_tools(send_tools)

    # Brain V3 P10: lessons from this user's past corrections (+ calibrated preferences)
    try:
        from backend.brain.lessons import prompt_block as _lessons_block
        _lb = _lessons_block(user_text, [t.get("function", t).get("name", "") for t in send_tools],
                             conv.current_id or "")
        from backend.brain.routines import prompt_block as _routines_block   # Brain V3 P14
        _lb += _routines_block(user_text)
        if _lb:
            system += _lb                      # later rebuilds of `messages` keep it
            if messages and messages[0].get("role") == "system":
                messages[0] = {**messages[0], "content": messages[0]["content"] + _lb}
    except Exception as _lexc:
        logger.debug("lessons block failed: %s", _lexc)

    # Card guide goes LAST in the system prompt: placed earlier, long memory/context
    # sections pushed it out of the model's attention and it kept writing markdown lists.
    if rich_cards and load_config().get("openui", {}).get("llm_cards", True):
        from backend.core.openui_builder import card_guide
        _cg = "\n\n" + card_guide()
        system += _cg
        if messages and messages[0].get("role") == "system":
            messages[0] = {**messages[0], "content": messages[0]["content"] + _cg}

    # Streaming (web chat only): text deltas go out as {"type":"token","stream":true} while the
    # model writes; each streamed call then ends with {"type":"final"} carrying the exact text,
    # which replaces the streamed message (so a stream that fell back mid-way still ends right).
    stream_replies = (rich_cards and callable(getattr(llm, "chat_streaming", None))
                      and load_config().get("chat", {}).get("stream", True))
    if stream_replies:
        humanize_output = False  # the reply is already on screen as it streams

    _ui_on = rich_cards and load_config().get("openui", {}).get("llm_cards", True)

    async def _llm_turn(msgs, tools_, choice):
        """One LLM call → (content, tool_calls, streamed)."""
        if _ui_on:
            # The UI guide sits at the end of a long system prompt; after big tool results the
            # model drifts back to markdown. A short last-message reminder (not stored) holds it.
            from backend.core.openui_builder import FORMAT_REMINDER
            msgs = list(msgs) + [{"role": "system", "content": FORMAT_REMINDER}]
        if not stream_replies:
            def _call(m):
                resp = llm.chat(m, stream=False, tools=tools_, tool_choice=choice)
                resp.raise_for_status()
                return llm.extract_response(resp)
            c, t = await loop.run_in_executor(None, _call, msgs)
            return c, t, False
        q: asyncio.Queue = asyncio.Queue()
        fut = loop.run_in_executor(None, lambda: llm.chat_streaming(
            msgs, tools=tools_, tool_choice=choice,
            on_delta=lambda d: loop.call_soon_threadsafe(q.put_nowait, d)))
        fut.add_done_callback(lambda _f: loop.call_soon_threadsafe(q.put_nowait, None))
        streamed = False
        while True:
            delta = await q.get()
            if delta is None:
                break
            streamed = True
            await _send_json(sender, {"type": "token", "content": delta, "stream": True})
        c, t = await fut
        return c, t, streamed

    try:
        logger.info("Calling LLM with %d tools (filtered from %d), tool_choice=%s, stream=%s",
                    len(send_tools), len(tools), llm_tool_choice or "default", bool(stream_replies))
        content, tool_calls, _streamed = await _llm_turn(messages, send_tools, llm_tool_choice)
        await _flush_fallback_notice(sender, llm)
    except asyncio.CancelledError:
        logger.info("WebSocket client disconnected during first LLM call")
        return
    except httpx.TimeoutException:
        logger.warning("LLM timed out on first call (large prompt / slow cloud model)")
        await _send_json(sender, {"type": "error", "content": "The model took too long to respond and timed out. Large research or build prompts on the cloud model can exceed the timeout — retry the request, or set `ollama.timeout` in config.yaml to a larger value."})
        try:
            await _send_json(sender, {"type": "done"})
        except Exception:
            logger.warning("Failed to send done after TimeoutException — client may have disconnected")
        return
    except httpx.ConnectError:
        await _send_json(sender, {"type": "error", "content": f"Cannot reach Ollama. {CONNECTION_HINT}"})
        try:
            await _send_json(sender, {"type": "done"})
        except Exception:
            logger.warning("Failed to send done after ConnectError — client may have disconnected")
        return
    except httpx.HTTPStatusError as e:
        await _send_json(sender, {"type": "error", "content": f"LLM returned HTTP {e.response.status_code}.{_http_error_detail(e)} Check your model and API key."})
        try:
            await _send_json(sender, {"type": "done"})
        except Exception:
            logger.warning("Failed to send done after HTTPStatusError — client may have disconnected")
        return
    except ProviderError as e:
        # Gateway failure after the full chain: loud, tailored, legacy-grade.
        await _send_json(sender, {"type": "error", "content": _provider_error_message(e)})
        try:
            await _send_json(sender, {"type": "done"})
        except Exception:
            logger.warning("Failed to send done after ProviderError — client may have disconnected")
        return
    except Exception as e:
        logger.exception("LLM error in first_call: %s", e)
        await _send_json(sender, {"type": "error", "content": f"LLM error: {e}"})
        try:
            await _send_json(sender, {"type": "done"})
        except Exception:
            logger.warning("Failed to send done after LLM error — client may have disconnected")
        return

    MAX_ITERATIONS = 20
    DUPLICATE_LIMIT = 3
    # Free-tier quota guard (opt-in): fewer loop turns when the primary is a
    # `:free` model. Default 20 = parity with the local loop budget.
    try:
        from backend.assistant.providers.router import free_max_iterations as _free_max
        _model_id = getattr(llm, "model", "") or ""
        if _model_id.endswith(":free"):
            MAX_ITERATIONS = min(MAX_ITERATIONS, _free_max(load_config()))
    except Exception as e:
        logger.warning("Free-iteration budget skipped: %s", e)
    seen_calls: list[tuple] = []
    # v2: split success/error + per-project same-tool + hash cache
    _success_seen: dict[tuple, int] = {}
    _err_seen: dict[tuple, int] = {}
    _success_cache: dict[tuple, str] = {}
    _same_tool_project: dict[tuple, int] = {}
    tool_calls_log: list[dict] = []
    opencode_used = False
    iteration = 0

    # Track active project for checkpointing (A2) + active dev port for probe rewrite
    _ckpt_project_id = None
    _active_dev_port = 5174  # default, updated when opencode_bash background returns JSON port
    try:
        from backend.core.project_store import get_project_store as _get_ps
        _ps = _get_ps()
        _aps = _ps.list_projects(status="active")
        if _aps:
            _ckpt_project_id = _aps[0]["id"]
    except Exception:
        pass

    # Approval gate check before loop: if gated, notify and pause (caller must confirm)
    try:
        from backend.core.approval_gate import is_gated
        _gated0, _g_phase0 = is_gated(conv.current_id or "global")
        if _gated0:
            await _send_json(sender, {"type": "approval_gate", "phase": _g_phase0, "message": f"Paused — awaiting approval for phase {_g_phase0}. Send 'confirm' to continue."})
            try:
                await _send_json(sender, {"type": "done"})
            except Exception:
                pass
            return
    except Exception:
        pass

    while iteration < MAX_ITERATIONS:
        # per-iteration gate: pause between phases if user requested approval
        try:
            from backend.core.approval_gate import is_gated as _is_gated_iter
            _gated_i, _g_phase_i = _is_gated_iter(conv.current_id or "global")
            if _gated_i:
                await _send_json(sender, {"type": "approval_gate", "phase": _g_phase_i, "message": f"Paused on phase {_g_phase_i} — awaiting approval. Send confirm."})
                break
        except Exception:
            pass
        iteration += 1

        # A2: set checkpoint at start of each iteration
        if _ckpt_project_id:
            try:
                from backend.core.project_store import get_project_store as _get_ps2
                _ps2 = _get_ps2()
                # find in_progress task if any
                _at = _ps2.get_active_task(_ckpt_project_id)
                _tid = _at["id"] if _at and _at.get("status") == "in_progress" else ""
                if _tid:
                    _ps2.set_checkpoint(_ckpt_project_id, _tid, iteration, last_tool="", partial_result=content[:300] if content else "")
            except Exception:
                pass

        if iteration > 1:
            # Subsequent iterations must keep the same tool set (otherwise model hallucinates tool_calls with tools=[] → infinite loop)
            loop_tools = filtered_tools if llm_tool_choice != "none" else []
            _mail = _mail or _mt.tainted(messages)
            _taint = _taint or _mail
            if _taint:
                loop_tools = _mt.filter_tools(loop_tools, web_only=not _mail)
            logger.info("LLM iter %d: calling with %d tools, msgs=%d", iteration, len(loop_tools), len(messages))
            try:
                content, tool_calls, _streamed = await _llm_turn(messages, loop_tools, llm_tool_choice)
                await _flush_fallback_notice(sender, llm)
                logger.info("LLM iter %d returned %s tool_calls: %s", iteration, len(tool_calls) if tool_calls else 0, [c.get("function", {}).get("name") for c in (tool_calls or [])])
            except asyncio.CancelledError:
                logger.info("WebSocket client disconnected during iterative tool loop")
                break
            except httpx.TimeoutException:
                logger.warning("LLM timed out in iterative tool loop")
                await _send_json(sender, {"type": "error", "content": "The model took too long to respond and timed out. Retry the request, or increase `ollama.timeout` in config.yaml."})
                break
            except httpx.ConnectError:
                await _send_json(sender, {"type": "error", "content": f"Cannot reach Ollama. {CONNECTION_HINT}"})
                break
            except httpx.HTTPStatusError as e:
                await _send_json(sender, {"type": "error", "content": f"LLM returned HTTP {e.response.status_code}.{_http_error_detail(e)} Check your model and API key."})
                break
            except ProviderError as e:
                await _send_json(sender, {"type": "error", "content": _provider_error_message(e)})
                break
            except Exception as e:
                logger.exception("LLM error in iterative call: %s", e)
                await _send_json(sender, {"type": "error", "content": f"LLM error: {e}"})
                break

        if not tool_calls:
            break

        conv.add_message("assistant", content or "", tool_calls=tool_calls)

        if _streamed:
            # close the streamed "thinking out loud" text before the tool cards appear
            await _send_json(sender, {"type": "final", "content": content or ""})
        elif content and content.strip() and not humanize_output:
            await _send_json(sender, {"type": "token", "content": content})

        for tc in tool_calls:
            try:
                fn_name = tc["function"]["name"]
                fn_args = tc["function"]["arguments"]
                tool_call_id = tc.get("id", f"call_{iteration}_{fn_name}")

                if isinstance(fn_args, str):
                    try:
                        fn_args = json.loads(fn_args)
                    except (json.JSONDecodeError, TypeError):
                        result = f"Invalid JSON arguments from LLM for {fn_name}: {str(fn_args)[:200]}"
                        await _send_json(sender, {"type": "tool_call", "name": fn_name, "result": result, "args": fn_args if isinstance(fn_args, dict) else {}})
                        conv.add_message("tool", result, tool_call_id=tool_call_id)
                        continue

                # taint gate at dispatch too: the model can call a tool it was not offered
                if _taint and not _mt.allowed(fn_name, web_only=not _mail):
                    logger.warning("taint: blocked %s", fn_name)
                    await _send_json(sender, {"type": "tool_call", "name": fn_name, "result": _mt.REFUSAL,
                                              "args": fn_args if isinstance(fn_args, dict) else {}})
                    conv.add_message("tool", _mt.REFUSAL, tool_call_id=tool_call_id)
                    continue
                if fn_name in _mt.TAINT_SOURCES:
                    _taint = True
                    _mail = _mail or fn_name in _mt.MAIL_READ_TOOLS

                if fn_name == "suggest_skill":
                    skill_name = fn_args.get("name", "")
                    if skill_manager and skill_manager.get_skill(skill_name):
                        skill = skill_manager.get_skill(skill_name)
                        if active_skill is not None:
                            active_skill.clear()
                            active_skill.append(skill)
                        body, skill_tool_defs, _ = skill_manager.apply_skill(skill_name)
                        for sd in skill_tool_defs:
                            if sd not in filtered_tools:
                                filtered_tools.append(sd)
                        system += f"\n\n### Active Skill: {skill.name}\n{body}\n###"
                        await _send_json(sender, {
                            "type": "skill_activated",
                            "name": skill_name,
                        })
                        result = f"Auto-activated skill '{skill_name}' for this task."
                    else:
                        avail = skill_manager.list_skills() if skill_manager else []
                        result = f"Skill '{skill_name}' not found. Available: {', '.join(avail)}"
                    conv.add_message("tool", result, tool_call_id=tool_call_id)
                    await _send_json(sender, {"type": "tool_call", "name": fn_name, "result": result, "args": fn_args if isinstance(fn_args, dict) else {}})

                if fn_name in ("capture_page_screenshot", "visual_diff", "check_element",
                               "Playwright_navigate", "Playwright_screenshot", "Playwright_click",
                               "Playwright_fill", "Playwright_evaluate", "Playwright_console_logs",
                               "Playwright_get_visible_html", "Playwright_get_visible_text",
                               "Playwright_expect_response", "Playwright_assert_response"):
                    if "project_name" not in fn_args:
                        from backend.core.project_store import get_project_store
                        _pstore = get_project_store()
                        _active = _pstore.list_projects(status="active")
                        if _active:
                            fn_args["project_name"] = _active[0]["name"]

                if fn_name in OPENCODE_TOOL_NAMES:
                    opencode_used = True

                # Port rewrite for Playwright probes if active dev port drifted (A1)
                if fn_name.startswith("Playwright") and _active_dev_port != 5174:
                    url = fn_args.get("url", "")
                    if url and "5174" in url:
                        fn_args["url"] = url.replace("5174", str(_active_dev_port))
                        logger.info("Rewrote Playwright URL 5174→%s for %s", _active_dev_port, fn_name)

                # ---- Brain V2 P5: tool_search meta-tool + memory-aware arguments ----
                if fn_name == "tool_search":
                    from backend.brain.tools import handle_tool_search, index_for
                    result, _added = handle_tool_search(str((fn_args or {}).get("query", "")),
                                                        index_for(tools), filtered_tools)
                    for _td in _added:
                        if _td not in filtered_tools:
                            filtered_tools.append(_td)
                    _searched_tools.extend(t["function"]["name"] for t in _added)
                    conv.add_message("tool", result, tool_call_id=tool_call_id)
                    await _send_json(sender, {"type": "tool_call", "name": fn_name, "result": result,
                                              "args": fn_args if isinstance(fn_args, dict) else {}})
                    continue
                _used_tools.append(fn_name)
                try:
                    from backend.brain.tools import resolve_args
                    _recent_u = [str(m.get("content") or "") for m in conv.get_context()
                                 if m.get("role") == "user"][-4:]
                    fn_args, _arg_note = resolve_args(fn_name, fn_args, _recent_u)
                    if _arg_note:
                        logger.info("brain args: %s %s", fn_name, _arg_note)
                except Exception as _rexc:
                    logger.debug("resolve_args failed: %s", _rexc)

                # ---- Pre-dispatch retain: if same successful call seen before, return cached without re-executing ----
                _pre_args_hash = json.dumps(fn_args, sort_keys=True, ensure_ascii=False)
                _pre_success_key = (fn_name, _pre_args_hash)
                if _pre_success_key in _success_cache:
                    # previous success exists — retain, avoid duplicate side-effects (e.g. duplicate todo)
                    _cached_hash = _success_cache[_pre_success_key]
                    result = f"[Cached — previously succeeded, not re-executed] {fn_name} with same arguments"
                    # still send tool_call and persist, but do not call dispatch
                    tool_calls_log.append({"function": {"name": fn_name}, "result": result, "args": fn_args, "is_error": False, "retryable": False, "cached": True})
                    # update same-tool counter (counts as success)
                    _proj_scope_pre = fn_args.get("name") or fn_args.get("project") or fn_args.get("topic") or ""
                    _same_tool_project_key_pre = (fn_name, _proj_scope_pre) if _proj_scope_pre else (fn_name, "")
                    _same_tool_project[_same_tool_project_key_pre] = _same_tool_project.get(_same_tool_project_key_pre, 0) + 1
                    conv.add_message("tool", result, tool_call_id=tool_call_id)
                    await _send_json(sender, {"type": "tool_call", "name": fn_name, "result": result, "args": fn_args if isinstance(fn_args, dict) else {}})
                    # skip dispatch and jump to next tc; continue loop handles KG sync etc? Keep KG skip for cached.
                    continue

                result = await dispatch_call(fn_name, fn_args, mcp_manager=mcp)

                # Capture dev server port from opencode_bash background JSON (A1)
                if fn_name == "opencode_bash" and fn_args.get("background"):
                    try:
                        if '"port"' in result:
                            import json as _js2
                            j = None
                            try:
                                j = _js2.loads(result)
                            except Exception:
                                m = re.search(r'"port"\s*:\s*(\d+)', result)
                                if m:
                                    j = {"port": int(m.group(1))}
                                else:
                                    m2 = re.search(r"on port (\d+)", result)
                                    if m2:
                                        j = {"port": int(m2.group(1))}
                            if j and "port" in j:
                                _active_dev_port = int(j["port"])
                                logger.info("Active dev port updated to %s from opencode_bash", _active_dev_port)
                    except Exception:
                        pass
                # C2: ensure hint for connection refused even if function_registry missed (double safety)
                if any(x in result for x in ("ERR_CONNECTION_REFUSED","ERR_CONNECTION_TIMED_OUT","net::ERR")) and "Hint: dev server" not in result:
                    result += f"\n---\nHint: dev server not reachable on probed port. Active port is {_active_dev_port}. Check previous opencode_bash JSON for actual port, verify vite is running (poll loop), and retry Playwright with correct port. If vite failed (exit code), re-run npm install before vite."

                if len(result) > MAX_TOOL_RESULT_LENGTH:
                    result = result[:MAX_TOOL_RESULT_LENGTH] + "\n...[truncated]"

                tool_calls_log.append({"function": {"name": fn_name}, "result": result, "args": fn_args})

                # A2: if project was just created mid-loop, start tracking it
                if not _ckpt_project_id and fn_name == "create_project" and "created" in result.lower():
                    try:
                        from backend.core.project_store import get_project_store as _get_ps_new
                        _store_new = _get_ps_new()
                        _proj_name = fn_args.get("name", "") if isinstance(fn_args, dict) else ""
                        if _proj_name:
                            _found = _store_new.find_project_by_name(_proj_name)
                            if _found:
                                _ckpt_project_id = _found["id"]
                    except Exception:
                        pass
                # A2: update checkpoint with last tool after each dispatch
                if _ckpt_project_id:
                    try:
                        from backend.core.project_store import get_project_store as _get_ps_tool
                        _ps_tool = _get_ps_tool()
                        _at2 = _ps_tool.get_active_task(_ckpt_project_id)
                        _tid2 = _at2["id"] if _at2 and _at2.get("status") == "in_progress" else ""
                        if _tid2:
                            _ps_tool.set_checkpoint(_ckpt_project_id, _tid2, iteration, last_tool=fn_name, partial_result=result[:300] if result else "")
                    except Exception:
                        pass

                if fn_name == "update_task_status" and skill_manager and not (active_skill and active_skill[0]):
                    new_status = fn_args.get("status", "")
                    if new_status == "in_progress":
                        task_title = fn_args.get("task_title", "")
                        proj_name = fn_args.get("name", "")
                        if proj_name:
                            from backend.core.project_store import get_project_store
                            pstore = get_project_store()
                            project = pstore.find_project_by_name(proj_name)
                            if project:
                                target_task = None
                                for t in project.get("tasks", []):
                                    if t["id"] == fn_args.get("task_id", ""):
                                        target_task = t
                                        break
                                    if task_title and t["title"].lower() == task_title.lower():
                                        target_task = t
                                        break
                                if target_task:
                                    skill = skill_manager.get_skill_by_task_type(target_task["type"])
                                    if skill:
                                        if active_skill is not None:
                                            active_skill.clear()
                                            active_skill.append(skill)
                                            logger.info("Point B: Auto-loaded skill '%s' for task '%s'", skill.name, target_task["title"])

                # ---- Duplicate / retain guard v2 ----
                # Use full result hash (sha16) + split error vs success + per-project scope
                args_hash = json.dumps(fn_args, sort_keys=True, ensure_ascii=False)
                result_hash = hashlib.sha256(result.encode("utf-8")).hexdigest()[:16]
                _RE_RESOLVE = re.compile(r"Can't resolve|Cannot find module|TS2307|TS2305|Module not found|Failed to resolve import|Cannot find package|ERR_MODULE_NOT_FOUND", re.I)
                is_error = result.startswith("Error") or result.startswith("[Stuck") or "error" in result[:80].lower() or bool(_RE_RESOLVE.search(result))
                # success key ignores result hash (idempotent retain), error key includes hash (different errors = not dup)
                success_key = (fn_name, args_hash)
                error_key = (fn_name, args_hash, result_hash)
                # per-project same-tool scope (so 6 creates across 6 projects don't trip)
                _proj_scope = fn_args.get("name") or fn_args.get("project") or fn_args.get("topic") or ""
                same_tool_project_key = (fn_name, _proj_scope) if _proj_scope else (fn_name, "")
                # update counters
                seen_calls.append((fn_name, args_hash, result_hash))
                if is_error:
                    _err_seen[error_key] = _err_seen.get(error_key, 0) + 1
                    dup_count = _err_seen[error_key]
                    same_tool_count = _same_tool_project.get(same_tool_project_key, 0) + 1
                    _same_tool_project[same_tool_project_key] = same_tool_count
                    # allow 3 identical errors before stuck (retrain), then escalate
                    if dup_count >= DUPLICATE_LIMIT:
                        logger.warning("Stuck guard (error): %s dup=%d same_tool=%d — breaking", fn_name, dup_count, same_tool_count)
                        # D1: extra hint for connection refused — tell actual port and how to recover
                        if any(x in result for x in ("ERR_CONNECTION_REFUSED","ERR_CONNECTION_TIMED_OUT","net::ERR")):
                            result = f"[Stuck after {dup_count} identical error / {same_tool_count} same-tool attempts] {result} — Dev server not on 5174. Active port is {_active_dev_port}. Hint: retry Playwright with http://localhost:{_active_dev_port}/ (from previous opencode_bash JSON port), or check opencode_bash logs / re-run npm install. Try different arguments or add force=True / confirmed=True."
                            content = f"I got stuck — dev server on 5174 refused 3× (actual port {_active_dev_port}). Check opencode_bash output for real port and retry, or re-run npm install."
                            # also send actionable error to UI
                            try:
                                await _send_json(sender, {"type": "error", "content": f"Dev server not reachable on 5174 (actual port {_active_dev_port}). The site may be on http://localhost:{_active_dev_port}/ — retrying there, or re-run npm install if vite failed."})
                            except Exception:
                                pass
                        else:
                            result = f"[Stuck after {dup_count} identical error / {same_tool_count} same-tool attempts] {result} — Try different arguments or add force=True / confirmed=True."
                            content = "I got stuck — the same error repeated."
                        tool_calls = None
                        conv.add_message("tool", result, tool_call_id=tool_call_id)
                        tool_calls_log.append({"function": {"name": fn_name}, "result": result, "args": fn_args, "is_error": True, "retryable": False})
                        await _send_json(sender, {"type": "tool_call", "name": fn_name, "result": result, "args": fn_args if isinstance(fn_args, dict) else {}})
                        break
                    if same_tool_count >= 6:
                        logger.warning("Stuck guard (same_tool): %s same_tool=%d — breaking", fn_name, same_tool_count)
                        if any(x in result for x in ("ERR_CONNECTION_REFUSED","ERR_CONNECTION_TIMED_OUT","net::ERR")):
                            result = f"[Stuck: {same_tool_count} calls to {fn_name} in this run (scope={_proj_scope!r})] {result} — Dev server port is {_active_dev_port}. Hint: retry with http://localhost:{_active_dev_port}/."
                        else:
                            result = f"[Stuck: {same_tool_count} calls to {fn_name} in this run (scope={_proj_scope!r})] {result}"
                        content = "I got stuck — too many calls to the same tool."
                        tool_calls = None
                        conv.add_message("tool", result, tool_call_id=tool_call_id)
                        tool_calls_log.append({"function": {"name": fn_name}, "result": result, "args": fn_args, "is_error": True, "retryable": False})
                        await _send_json(sender, {"type": "tool_call", "name": fn_name, "result": result, "args": fn_args if isinstance(fn_args, dict) else {}})
                        break
                else:
                    # success path — retain: if same success seen before, mark cached
                    if success_key in _success_cache and _success_cache[success_key] == result_hash:
                        # cached success — do not treat as dup, just annotate
                        logger.info("Retain (cached success): %s args=%s", fn_name, args_hash[:120])
                        result = f"[Cached] {result}"
                    elif '"needs_confirmation"' not in str(result)[:200]:
                        # pending file-op approvals are not "done": never replay them as cached
                        _success_cache[success_key] = result_hash
                    _success_seen[success_key] = _success_seen.get(success_key, 0) + 1
                    # still track per-project same_tool for success burst detection
                    same_tool_count = _same_tool_project.get(same_tool_project_key, 0) + 1
                    _same_tool_project[same_tool_project_key] = same_tool_count
                    if same_tool_count >= 10:  # higher threshold for success (e.g. 10 creates)
                        logger.warning("Stuck guard (same_tool success burst): %s same_tool=%d", fn_name, same_tool_count)
                        result = f"[Stuck: {same_tool_count} calls to {fn_name} (scope={_proj_scope!r})] {result}"
                        content = "I got stuck — too many successful calls to the same tool."
                        tool_calls = None
                        conv.add_message("tool", result, tool_call_id=tool_call_id)
                        tool_calls_log.append({"function": {"name": fn_name}, "result": result, "args": fn_args, "is_error": False, "retryable": False})
                        await _send_json(sender, {"type": "tool_call", "name": fn_name, "result": result, "args": fn_args if isinstance(fn_args, dict) else {}})
                        break
                    # normal error same_tool check still applies for mixed runs

                conv.add_message("tool", result, tool_call_id=tool_call_id)

                if kg and fn_name in ("create_todo", "update_todo", "delete_todo"):
                    from backend.core.data_store import get_store as get_data_store
                    store = get_data_store()
                    if fn_name == "delete_todo":
                        kg.delete_todo_node(fn_args.get("todo_id", ""))
                    elif fn_name == "create_todo":
                        m = re.search(r'\(id: ([a-f0-9]+)\)', result)
                        if m:
                            todo = store.get_todo(m.group(1))
                            if todo:
                                kg.sync_todo(todo)
                    else:
                        todo_id = fn_args.get("todo_id", "")
                        if todo_id:
                            todo = store.get_todo(todo_id)
                            if todo:
                                kg.sync_todo(todo)

                if kg and fn_name in ("create_event", "update_event", "delete_event"):
                    from backend.core.data_store import get_store as get_data_store
                    store = get_data_store()
                    if fn_name == "delete_event":
                        kg.delete_event_node(fn_args.get("event_id", ""))
                    elif fn_name == "create_event":
                        m = re.search(r'\(id: ([a-f0-9]+)\)', result)
                        if m:
                            event = store.get_event(m.group(1))
                            if event:
                                kg.sync_event(event)
                    else:
                        event_id = fn_args.get("event_id", "")
                        if event_id:
                            event = store.get_event(event_id)
                            if event:
                                kg.sync_event(event)

                # ---- Music payload extraction ----
                # Tools return "Human summary\n{\"music\": {action, track, queue}}"
                # Extract music JSON, keep summary for tool bubble, emit separate music WS msg
                _music_payload = None
                _music_summary = result
                if '"music"' in result:
                    # try last line JSON first
                    _candidate = None
                    # result may be summary + "\n" + JSON object
                    if "\n" in result:
                        last = result.rsplit("\n", 1)[-1].strip()
                        if last.startswith("{") and '"music"' in last:
                            _candidate = last
                    if not _candidate and result.strip().startswith("{"):
                        _candidate = result.strip()
                    if _candidate:
                        try:
                            _p = json.loads(_candidate)
                            if isinstance(_p, dict) and "music" in _p:
                                _music_payload = _p["music"]
                                _music_summary = result[: result.rfind(_candidate)].strip() or _music_summary.split("\n")[0]
                        except Exception:
                            pass
                    if _music_payload is None:
                        # fallback: extract first {..."music"...} block
                        try:
                            import re as _re
                            m = _re.search(r'\{"music"\s*:\s*\{.*\}\s*\}', result, re.DOTALL)
                            if m:
                                _p = json.loads(m.group(0))
                                # actually outer is {"music": {...}}, need to wrap
                                # m already is {"music": {...}} slice — try full object
                                # Try to parse larger: from m.start to matching }
                                # Simpler: try JSON load of substring starting at first {
                                s = result[result.find('{"music"'):]
                                # find balanced braces
                                depth = 0
                                end = -1
                                for i, ch in enumerate(s):
                                    if ch == "{":
                                        depth += 1
                                    elif ch == "}":
                                        depth -= 1
                                        if depth == 0:
                                            end = i + 1
                                            break
                                if end > 0:
                                    _p = json.loads(s[:end])
                                    if isinstance(_p, dict) and "music" in _p:
                                        _music_payload = _p["music"]
                                        _music_summary = result[: result.find('{"music"')].strip() or _music_summary.split("\n")[0]
                        except Exception:
                            pass
                    if _music_payload is not None:
                        result = _music_summary

                tool_msg = {"type": "tool_call", "name": fn_name, "result": result,
                            "args": fn_args if isinstance(fn_args, dict) else {}}
                _raw_result = result

                try:
                    _data = json.loads(result)
                    if isinstance(_data, dict) and "image_url" in _data:
                        tool_msg["image_url"] = _data["image_url"]
                        if "path" in _data:
                            _host_path = os.path.join(
                                os.path.dirname(__file__), "..", "..", "screenshots",
                                os.path.basename(_data["path"])
                            )
                            if os.path.exists(_host_path):
                                ss_store = get_screenshot_store()
                                ss_store.add_screenshot(_host_path)
                    # Inline OpenUI card (backend/core/openui_builder.py) — the only way tools show
                    # rich results in the web chat (charts, downloads, research). The raw JSON stays
                    # on the message for Telegram, which sends file_path/files/pdf_path as files.
                    if isinstance(_data, dict) and isinstance(_data.get("ui"), dict) and _data["ui"].get("lang"):
                        tool_msg["ui"] = _data["ui"]
                        tool_msg["raw_result"] = _raw_result
                        result = _data.get("message") or _data["ui"].get("fallback_text") or result
                        tool_msg["result"] = result
                except (json.JSONDecodeError, TypeError):
                    pass

                await _send_json(sender, tool_msg)
                # Emit music WS message after tool_call bubble (player auto-plays)
                if _music_payload is not None:
                    try:
                        _track = _music_payload.get("track") or {}
                        _queue = _music_payload.get("queue") or []
                        _action = _music_payload.get("action") or "play"
                        _tab_id = _music_payload.get("tab_id")
                        _is_playing = _music_payload.get("is_playing")
                        # If stream missing but video_id present, re-resolve (expired URL case)
                        if _track.get("video_id") and not _track.get("stream_url"):
                            try:
                                from backend.core.youtube_client import resolve_stream as _rs
                                _r = _rs(_track["video_id"])
                                if not _r.get("error") and _r.get("stream_url"):
                                    _track["stream_url"] = _r["stream_url"]
                            except Exception:
                                pass
                        _payload = {"type": "music", "action": _action, "track": _track, "queue": _queue}
                        if _tab_id:
                            _payload["tab_id"] = _tab_id
                        if _is_playing is not None:
                            _payload["is_playing"] = _is_playing
                        await _send_json(sender, _payload)
                    except Exception as _me:
                        logger.warning("Failed to emit music WS: %s", _me)
            except Exception as e:
                logger.exception("Tool '%s' crashed: %s", fn_name, e)
                await _send_json(sender, {"type": "tool_call", "name": fn_name, "result": f"Internal error: {e}", "args": fn_args if isinstance(fn_args, dict) else {}})
                conv.add_message("tool", f"Error: {e}", tool_call_id=tool_call_id)
                tool_calls_log.append({"function": {"name": fn_name}, "result": f"Error: {e}", "error": True})

        if not tool_calls:
            break

        # Rebuild from storage (tool results live there) without losing this
        # turn's earlier messages — the old fixed 20-message window caused
        # orphan `tool` replies and dropped prior tool results.
        messages = _loop_messages(system, conv, len(messages) - 1)

        if iteration >= MAX_ITERATIONS:
            content = (content or "") + "\n\n[Reached maximum iterations — the build may be incomplete.]"

    # Brain V3 P10: tool errors -> lesson candidates (a lesson on the 2nd identical failure)
    try:
        _errs = [{"tool": c.get("function", {}).get("name", "?"), "error": str(c.get("result", ""))[:300],
                  "args_keys": sorted((c.get("args") or {}).keys()) if isinstance(c.get("args"), dict) else []}
                 for c in tool_calls_log if c.get("is_error")]
        if _errs:
            from backend.brain.lessons import get_queue
            get_queue().observe_tool_errors(user_text, _errs, conv.current_id or "")
            get_queue().process_async()
    except Exception:
        pass

    # Brain V2 P5: log which tools were offered / used / fetched via tool_search.
    try:
        from backend.brain.tools import log_turn
        log_turn(conv.current_id or "", intent.intent, user_text,
                 [t.get("function", t).get("name", "") for t in send_tools], _used_tools, _searched_tools)
    except Exception:
        pass

    # A2: clear checkpoint on successful completion
    if _ckpt_project_id:
        try:
            from backend.core.project_store import get_project_store as _get_ps3
            _get_ps3().clear_checkpoint(_ckpt_project_id)
        except Exception:
            pass

    # Seam B: auto web_search fallback for resolve errors that caused stuck (post-while, no loop state hack)
    if content and content.startswith("I got stuck") and tool_calls_log and iteration < MAX_ITERATIONS:
        last_res = tool_calls_log[-1].get("result", "") if tool_calls_log else ""
        _RE_FB = re.compile(r"Can't resolve|Cannot find module|TS2307|TS2305|Module not found|Failed to resolve import|Cannot find package|ERR_MODULE_NOT_FOUND", re.I)
        if _RE_FB.search(last_res) and not any(e.get("function", {}).get("name") == "web_search_exa" for e in tool_calls_log[-3:]):
            m = re.search(r"['\"]([^'\"]+)['\"]", last_res)
            spec = m.group(1) if m else last_res[:60].strip()
            query = f"npm install {spec} fix Cannot find module TS2307 Vite React {spec}"
            try:
                from backend.functions.exa_functions import _api_key as _exa_key
                if _exa_key():
                    fb = await dispatch_call("web_search_exa", {"query": query, "numResults": 5, "type": "auto"}, mcp_manager=mcp)
                    # Store a complete tool exchange: a bare `tool` message with
                    # no parent assistant `tool_calls` is rejected by
                    # OpenAI-compatible providers on the next turn.
                    _fb_id = f"auto_web_search_fallback_{iteration}"
                    conv.add_message("assistant", "", tool_calls=[{
                        "id": _fb_id,
                        "type": "function",
                        "function": {"name": "web_search_exa", "arguments": json.dumps({"query": query})},
                    }])
                    conv.add_message("tool", fb, tool_call_id=_fb_id)
                    tool_calls_log.append({"function": {"name": "web_search_exa"}, "result": fb, "args": {"query": query}, "is_error": False, "auto_injected": True})
                    await _send_json(sender, {"type": "tool_call", "name": "web_search_exa", "result": fb, "args": {"query": query}})
                    # re-run final synthesis with enriched context
                    try:
                        messages_fb = _loop_messages(system, conv, len(messages) - 1)
                        summary2, _, _ = await _llm_turn(messages_fb, [], None)
                        await _flush_fallback_notice(sender, llm)
                        if summary2:
                            content = summary2
                    except Exception:
                        pass
            except Exception:
                pass

    try:
        if not content:
            messages = _loop_messages(system, conv, len(messages) - 1)
            try:
                summary, _, _ = await _llm_turn(messages, [], llm_tool_choice)
                await _flush_fallback_notice(sender, llm)
                if summary:
                    content = summary
            except asyncio.CancelledError:
                logger.info("WebSocket client disconnected during final summary")
            except httpx.TimeoutException:
                logger.warning("LLM timed out during final summary call")
            except Exception as e:
                logger.error("Final summary call failed: %s", e)

        if not content:
            ctx = conv.get_context()
            for msg in reversed(ctx):
                if msg.get("role") == "tool" and msg.get("content"):
                    content = msg["content"][:500]
                    break
            if not content:
                content = "I looked into that but couldn't find any relevant information in your data."

        if content:
            # The humanizer rewrites prose and would mangle a card's code block.
            if humanize_output and "```openui" not in content.lower():
                try:
                    from backend.assistant.tiers import humanize as _humanize
                    humanized = _humanize(content, user_text)
                    if humanized:
                        content = humanized
                except Exception as e:  # never block the reply on humanization failure
                    logger.warning("Humanization failed, using worker answer: %s", e)
            voice_text = _make_voice_text(content)
            logger.info("Voice: ui=%d chars, voice=%d chars", len(content), len(voice_text))
            conv.add_message("assistant", content)
            # Streaming chat: "final" replaces the streamed message with the exact text (or adds it
            # if this text was not streamed); other senders keep the single-token protocol.
            await _send_json(sender, {"type": "final" if stream_replies else "token",
                                      "content": content, "voice_content": voice_text})

        if kg and conv.current_id:
            conv_data = get_store().get_conversation(conv.current_id)
            if conv_data:
                kg.sync_conversation(conv_data)
                try:
                    from backend.memory.person_links import link_conversation
                    link_conversation(conv_data)
                except Exception as e:  # links are additive; never block the reply
                    logger.warning("person link failed: %s", e)
            from backend.core.project_store import get_project_store
            pstore = get_project_store()
            active_projects = pstore.list_projects(status="active")
            for proj in active_projects:
                if conv.current_id not in proj.get("conversation_ids", []):
                    pstore.link_conversation(proj["id"], conv.current_id)
                    logger.info("Auto-linked conversation %s to project '%s'", conv.current_id, proj["name"])

        # MAGMA slow-path consolidation (Algorithm 3): infer latent causal/entity
        # edges via the worker model, off the response path.
        _magma_cfg2 = load_config().get("magma", {})
        if _magma_cfg2.get("enabled") and _magma_cfg2.get("consolidation_enabled") and kg:
            try:
                import threading as _threading
                from backend.memory.consolidation import get_consolidator
                _cons = get_consolidator()
                _batch = int(_magma_cfg2.get("consolidation_batch", 20))
                _cons.enqueue_unconsolidated(limit=_batch)
                _t = _threading.Thread(
                    target=_cons.consolidate_pending, kwargs={"limit": _batch}, daemon=True
                )
                _t.start()
            except Exception as _cexc:
                logger.warning("MAGMA consolidation trigger failed: %s", _cexc)

        if active_skill and not tool_calls:
            active_skill.clear()
            await _send_json(sender, {"type": "skill_deactivated"})

        if opencode_used and _BUILD_REQUEST_KEYWORDS.search(user_text) and content:
            from backend.core.scheduler import get_scheduler
            get_scheduler().fire_notification(
                title="Build Complete",
                body=content[:200],
                category="event_reminder",
            )

        if opencode_used and tool_calls_log:
            _project_name = ""
            from backend.core.project_store import get_project_store
            _pstore = get_project_store()
            _active_list = _pstore.list_projects(status="active")
            if _active_list:
                _project_name = _active_list[0]["name"]
            run_post_mortem(
                project_name=_project_name,
                user_text=user_text,
                iteration_count=iteration,
                tool_calls_list=tool_calls_log,
                opencode_used=opencode_used,
            )
    except Exception as e:
        logger.exception("Post-loop processing error: %s", e)

    try:
        await _send_json(sender, {"type": "done"})
    except Exception:
        logger.warning("Failed to send done — client may have disconnected")


@router.websocket("/ws/chat")
async def chat_websocket(websocket: WebSocket):
    await websocket.accept()
    sender = WebSocketSender(websocket)
    conv = ConversationManager()
    llm = LLMClient()
    # no conversation yet: created lazily on the first message (conv.ensure())

    kg = get_graph()

    config = load_config()
    mcp_servers = config.get("mcp", {}).get("servers", {})
    mcp = MCPManager()
    if mcp_servers:
        for name, cfg in mcp_servers.items():
            try:
                kwargs = dict(command=cfg["command"], args=cfg.get("args", []), env=cfg.get("env"))
                if cfg.get("lazy"):
                    kwargs["lazy"] = True
                await mcp.add_server_stdio(name, **kwargs)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("Failed to connect MCP server '%s': %s", name, e)
    if mcp_servers:
        for name, cfg in mcp_servers.items():
            if cfg.get("lazy"):
                if name == "fetch":
                    mcp.add_static_tools(name, FETCH_TOOL_DEFINITIONS)
                elif name == "opencode":
                    mcp.add_static_tools(name, OPENCODE_TOOL_DEFINITIONS)
                elif name == "ui-layouts":
                    mcp.add_static_tools(name, UI_LAYOUTS_TOOL_DEFINITIONS)
                elif name == "magic-ui":
                    mcp.add_static_tools(name, MAGIC_UI_TOOL_DEFINITIONS)
    mcp_tools = []
    if mcp._sessions:
        try:
            mcp_tools = await mcp.discover_tools()
        except Exception as e:
            logger.error("MCP tool discovery error: %s", e)
    tools = get_tool_definitions(mcp_tools)

    router = ToolRouter(GROUP_SETS)
    extended_groups = router.extended_groups(tools)
    selector = ToolSelector()
    selector.build_index(tools, extended_groups)
    try:
        from backend.core.tool_selector import max_tools_limit as _max_cap
        _log_cap = _max_cap(load_config(), default=DEFAULT_ROUTER_CAP)
    except Exception:
        _log_cap = DEFAULT_ROUTER_CAP
    logger.info("ToolRouter+Selector built index for %d tools in %d groups (cap %d)",
                len(tools), len(extended_groups), _log_cap)

    skill_manager = None
    skills_cfg = config.get("skills", {})
    if skills_cfg.get("enabled", True):
        try:
            skill_manager = get_skill_manager(skills_cfg.get("directory", ""))
            logger.info("Loaded %d skills", len(skill_manager.list_skills()))
            # C3: register hooks from skills (Layer 3 -> Layer 4 seam)
            try:
                from backend.core.project_store import get_project_store as _get_ps_hooks
                _store_hooks = _get_ps_hooks()
                skill_manager.register_hooks(_store_hooks)
                mcp.register_hooks(_store_hooks)
            except Exception as e:
                logger.warning("Hook registration failed: %s", e)
        except Exception as e:
            logger.error("Failed to load skills: %s", e)

    pending_suggestion: list = []
    active_skill: list = []
    query_classifier = QueryClassifier()

    from backend.assistant.tiers import tiering_enabled
    tiering = tiering_enabled()

    def _humanize_on() -> bool:
        # Humanize only when explicitly enabled. With a chat-model worker the
        # extra 3B pass just adds latency, so it's off by default for speed.
        return bool(tiering and load_config().get("models", {}).get("humanize_enabled", True))

    gated_request: dict = {}
    try:
        while True:
            data = await websocket.receive_text()
            try:
                msg = json.loads(data)
                if not isinstance(msg, dict):
                    raise ValueError("not an object")
            except ValueError:
                await _send_json(sender, {"type": "error", "content": "Malformed message ignored"})
                continue
            if msg.get("type") == "message":
                user_text = msg.get("content", "")
                # The conversation is created on the first real message, not on connect
                # (every page load / 3 s reconnect used to leave an empty conversation behind).
                conv.ensure()
                # Instant (regex) routing decision — no blocking 3B classification
                # call, so the worker starts immediately instead of waiting on the
                # interactive tier. Interactive-tier classification now runs "in
                # parallel" (it's effectively free), satisfying the two-tier split
                # without serializing the worker behind a model call.
                intent = query_classifier.classify(user_text)
                # Approval gate: if user says "get my approval" pause on phase
                try:
                    from backend.core.approval_gate import should_gate, set_gate, clear_gate, is_gated
                    if should_gate(user_text, intent.intent):
                        set_gate(conv.current_id or "global", intent.intent, gated=True)
                        gated_request["text"] = user_text  # resumed on Approve, not a bare "continue"
                        await _send_json(sender, {"type": "approval_gate", "phase": intent.intent, "message": f"Paused on phase {intent.intent} — awaiting your approval. Send Confirm to continue."})
                        # don't block engine completely; engine will check gate before each phase and pause
                    # if user says confirm while gated, clear gate so next turn proceeds
                    elif any(kw in user_text.lower() for kw in ("confirm", "approved", "go ahead", "continue", "approve")):
                        _gated_c, _ = is_gated(conv.current_id or "global")
                        if _gated_c:
                            clear_gate(conv.current_id or "global")
                            await _send_json(sender, {"type": "approval_gate", "phase": "", "message": "Approved — continuing."})
                except Exception:
                    pass
                try:
                    from backend.core.phf import log_interaction
                    log_interaction(user_text, intent.intent)
                except Exception:
                    pass
                # Auto-learn personal facts from the user's message (regex scan,
                # always on). Nuanced facts are caught by the background LLM
                # extraction task below (non-blocking).
                try:
                    from backend.core import awareness_observer as ao
                    ao.ingest_text(user_text, source_refs=[f"conv:{conv.current_id}"])
                except Exception:
                    pass
                await _prepare_followup(conv, user_text)
                # Background LLM extraction (non-blocking): catches facts the regex
                # scan misses. Runs concurrently with the reply.
                try:
                    _prev_asst = ""
                    try:
                        for _m in reversed(conv.get_context()):
                            if _m.get("role") == "assistant" and _m.get("content"):
                                _prev_asst = str(_m["content"])
                                break
                    except Exception:
                        pass
                    _prev_users = []
                    try:
                        _prev_users = [str(_m.get("content") or "") for _m in conv.get_context()
                                       if _m.get("role") == "user"][-3:]
                    except Exception:
                        pass
                    asyncio.create_task(_background_remember(llm, user_text, conv.current_id, _prev_asst,
                                                             _prev_users, "chat"))
                except Exception:
                    pass
                if tiering and not intent.requires_llm:
                    await _run_interactive_only(sender, user_text, conv)
                    continue
                await _run_engine(sender, user_text, conv, llm, tools, mcp, kg,
                                  selector=selector, router=router, skill_manager=skill_manager,
                                  pending_suggestion=pending_suggestion,
                                  active_skill=active_skill,
                                  query_classifier=query_classifier,
                                  humanize_output=_humanize_on(),
                                  rich_cards=True)
            elif msg.get("type") == "confirm_skill":
                skill_name = msg.get("name", "")
                if skill_manager:
                    body, skill_tool_defs, func_map = skill_manager.apply_skill(skill_name)
                    if body:
                        pending_suggestion.clear()
                        skill = skill_manager.get_skill(skill_name)
                        if active_skill:
                            active_skill.clear()
                            active_skill.append(skill)
                        await _send_json(sender, {
                            "type": "skill_activated",
                            "name": skill_name,
                        })
                        await _run_engine(sender, f"Activate skill: {skill_name}", conv, llm, tools, mcp, kg,
                                          selector=selector, router=router, skill_manager=skill_manager,
                                          pending_suggestion=pending_suggestion,
                                          active_skill=active_skill,
                                          query_classifier=query_classifier,
                                          humanize_output=_humanize_on(),
                                          rich_cards=True)
                    else:
                        await _send_json(sender, {"type": "error", "content": f"Skill '{skill_name}' not found"})
                pending_suggestion.clear()
            elif msg.get("type") == "dismiss_skill":
                pending_suggestion.clear()
                if active_skill:
                    active_skill.clear()
                    await _send_json(sender, {"type": "skill_deactivated"})
            elif msg.get("type") in ("confirm_phase", "confirm", "approve_phase"):
                try:
                    from backend.core.approval_gate import clear_gate
                    clear_gate(conv.current_id or "global")
                    await _send_json(sender, {"type": "approval_gate", "phase": msg.get("phase",""), "message": "Approved — continuing."})
                    # resume by running engine with last user context if provided
                    resume_text = (msg.get("content") or msg.get("text") or gated_request.pop("text", "")
                                   or "continue")
                    await _run_engine(sender, resume_text, conv, llm, tools, mcp, kg,
                                      selector=selector, router=router, skill_manager=skill_manager,
                                      pending_suggestion=pending_suggestion,
                                      active_skill=active_skill,
                                      query_classifier=query_classifier,
                                      humanize_output=_humanize_on(),
                                      rich_cards=True)
                except Exception as e:
                    logger.warning("confirm_phase failed: %s", e)
            elif msg.get("type") == "followup_opener":
                await _maybe_send_followup_opener(sender, conv)
            elif msg.get("type") == "followup_poll":
                await _maybe_send_midsession_ask(sender, conv)
            elif msg.get("type") == "new_conversation":
                conv.reset()          # the new conversation is created by its first message
                await _send_json(sender, {"type": "conversation_created"})
            elif msg.get("type") == "load_conversation":
                conv_id = msg.get("conversation_id", "")
                if conv.load_conversation(conv_id):
                    conv_data = get_store().get_conversation(conv_id)
                    await _send_json(sender, {
                        "type": "conversation_loaded",
                        "conversation": conv_data,
                    })
            elif msg.get("type") == "music_command":
                # Widget/tab click-to-play: re-resolve stream and emit music WS
                # Payload: {action:"play"|"queue", video_id, title, artist, thumb, language}
                try:
                    action = (msg.get("action") or "play").strip() or "play"
                    vid = (msg.get("video_id") or msg.get("videoId") or "").strip()
                    title = (msg.get("title") or "").strip() or "Unknown"
                    artist = (msg.get("artist") or "").strip() or "Unknown"
                    thumb = (msg.get("thumb") or msg.get("thumbnail") or "").strip()
                    language = (msg.get("language") or "").strip() or "other"
                    if not vid:
                        await _send_json(sender, {"type": "error", "content": "music_command: missing video_id"})
                    else:
                        # detect language if not provided
                        if language == "other" and title != "Unknown":
                            try:
                                from backend.core.youtube_client import detect_language as _dl
                                language = _dl(title, artist)
                            except Exception:
                                pass
                        stream_url = ""
                        try:
                            from backend.core.youtube_client import resolve_stream as _rs
                            loop = asyncio.get_running_loop()
                            res = await loop.run_in_executor(None, lambda: _rs(vid))
                            if not res.get("error"):
                                stream_url = res.get("stream_url", "")
                            else:
                                await _send_json(sender, {"type": "error", "content": res["error"]})
                                # still emit without stream so player shows error and can skip
                        except Exception as e:
                            logger.warning("music_command resolve failed for %s: %s", vid, e)
                        track = {"video_id": vid, "title": title, "artist": artist, "thumb": thumb, "language": language, "stream_url": stream_url}
                        # queue is client-side; server just emits single track
                        await _send_json(sender, {"type": "music", "action": action, "track": track, "queue": []})
                except Exception as e:
                    logger.warning("music_command handler error: %s", e)
                    await _send_json(sender, {"type": "error", "content": f"music_command error: {e}"})
    except WebSocketDisconnect:
        logger.info("WebSocket disconnected")
    except asyncio.CancelledError:
        logger.info("WebSocket task cancelled (client disconnected)")
    except RuntimeError:
        logger.info("WebSocket disconnected (RuntimeError)")
    except Exception as e:
        logger.error(f"WebSocket error: {e}")
    finally:
        await mcp.close()
