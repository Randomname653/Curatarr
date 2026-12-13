"""
Curatarr - Memory extraction from chat threads

Turns what the user said in a chat thread into long-term memories: the
extraction prompt over the thread's user messages, the summarizer call and
its JSON parsing, the memory writes, and the per-thread debounce that runs
it once a conversation goes quiet (flushed on New chat, exit and shutdown,
caught up by the custodian). The memory store itself is episodic_memory.
"""

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta

from src.config import settings
from src.database.connection import get_db_session
from src.database.runner import run_read, run_write
from src.services.household import is_admin_user
from src.services.i18n import spec
from src.services.llm_utils import clean_llm_text, ollama_options, SUMMARIZER_KEEP_ALIVE
from src.services.ollama_hosts import ollama_for
from src.services.pc_guard import ollama_client
from src.services.protection_intent import analyze_recommendation_feedback

logger = logging.getLogger(__name__)


# ── AUTO-EXTRACT FROM CHAT ────────────────────────────────────────────────────

async def _run_memory_extraction(
    user_id: int,
    prompt: str,
    media_category: str = None,
    quiet_s: float = 0.0,
) -> None:
    """Shared core of memory extraction: send a prepared extraction prompt to
    the summarizer, parse the JSON, write the resulting memories and run
    conflict resolution on each.

    Prompt-agnostic: the caller builds the prompt (thread-level extraction
    builds it from the whole user-message sequence) and hands it here. The
    summarizer never sees the assistant's replies: the assistant sometimes
    hallucinates facts, and those must not reach long-term memory.
    """
    from src.services.episodic_memory import (
        classify_memory_category, resolve_memory_conflicts, write_memory,
    )
    # Yield to any active curator BEFORE calling the summarizer: a chat turn
    # that is still streaming would otherwise force the summarizer load into
    # contested VRAM, and the Ollama call would time out.
    #
    # make_room_for_summarizer: the debounced / catch-up runs (quiet_s > 0)
    # also wait until the user has gone quiet, and the idle curator is
    # evicted before the summarizer loads — where both do not fit at once,
    # the load would otherwise unload it under the user's next message. The
    # synchronous flushes (New chat, clear history, shutdown) pass 0: a
    # request is waiting on them.
    try:
        from src.services.llm_priority import make_room_for_summarizer
        await make_room_for_summarizer(quiet_s)
    except Exception as e:
        # wait_for_curator already proceeds after its own timeout; a raise
        # here is a bug, so say so and carry on the same way.
        logger.warning("[memory] curator priority wait failed: %s", e)

    try:
        # A generous budget: the curator may be evicting while the summarizer
        # cold-loads, and a tight one cuts legitimate slow runs off as
        # ReadTimeout.
        async with ollama_client(timeout=90) as client:
            r = await client.post(
                f"{ollama_for("enrich")}/api/chat",
                json={
                    "model": settings.SUMMARIZER_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False,
                    "format": "json",  # makes Ollama emit valid JSON
                    "keep_alive": SUMMARIZER_KEEP_ALIVE,
                    **ollama_options(temperature=0.1, num_predict=1000),
                },
            )
        if r.status_code != 200:
            logger.warning(f"⚠️ [MEMORY EXTRACTION] API returned status code {r.status_code}")
            return False

        raw_text = r.json().get("message", {}).get("content", "").strip()
        logger.debug(f"🤖 [MEMORY EXTRACTION] LLM Raw Output: {raw_text}")
        
        # With format="json" clean_llm_text is usually unnecessary, but harmless as a fallback.
        text = clean_llm_text(raw_text) 

        # Empty / null output is a valid answer. With format="json" set,
        # Ollama sometimes returns "" or "null" when the summarizer concludes
        # "no memory worth extracting" instead of emitting the literal "[]"
        # the prompt asks for. That is the SUCCESS path for arguments / chat
        # actions / corrections (rules 2, 5, 6), not a JSON parse error.
        stripped = (text or "").strip()
        if stripped in ("", "null", "[]"):
            logger.debug("[memory extraction] no memory to extract (output=%r) — treating as []", stripped)
            return True    # the model answered; its answer was "nothing"
        try:
            facts = json.loads(text)
        except json.JSONDecodeError as je:
            logger.warning(
                "[memory extraction] JSON parse failed (likely model went off-rails): %s. Raw: %r",
                je, text[:200],
            )
            return False

        if isinstance(facts, dict):
            # Empty dict / "no extractable memory" cases — silently skip.
            # Many summarizer modelfiles emit `{}` or `{"facts": []}` when
            # they correctly conclude there's nothing timeless to store
            # (e.g. user just asked "tell me about X" — that's not a
            # preference). Treating that as a warning floods the logs and
            # hides actual problems.
            if not facts:
                logger.debug("[memory] LLM returned empty dict — nothing to extract")
                return True

            # Wrapper shapes: {"facts": [...]}, {"memories": [...]}, etc.
            for wrapper_key in ("facts", "memories", "items", "data",
                                "results", "extracted", "output", "preferences"):
                inner = facts.get(wrapper_key)
                if isinstance(inner, list):
                    if not inner:
                        # {"facts": []} → also a "nothing to extract" signal
                        logger.debug("[memory] LLM returned empty list under %r", wrapper_key)
                        return True
                    facts = inner
                    break
            else:
                # Bare single-fact dict — wrap if it has the right shape, else bail.
                if facts.get("content"):
                    facts = [facts]
                else:
                    # Genuinely unknown shape — debug-level only, not warning.
                    # Log the keys so we can extend the wrapper list if a new
                    # modelfile starts using a different schema.
                    logger.debug(
                        "[memory] LLM returned dict with unknown shape; keys=%s; skipping",
                        list(facts.keys())[:8],
                    )
                    return True

        if not isinstance(facts, list):
            logger.debug("[memory] LLM did not return a list; type=%s; skipping",
                         type(facts).__name__)
            return True

        if not facts:
            logger.debug("[memory] LLM returned empty list — nothing to extract")
            return True

    except Exception as e:
        # Include the exception class: httpx timeouts often have an empty
        # str(e), which alone says nothing.
        logger.error(
            "💥 [MEMORY EXTRACTION ERROR]: %s: %s",
            type(e).__name__, e or "(no message)",
        )
        return False

    # Writing phase. A False return makes the caller re-offer the whole
    # window on the next flush — right when nothing was stored, but once a
    # memory has been written a retry would store it AGAIN (duplicates that
    # accumulate on every flush while a later item keeps failing). So a
    # malformed item is skipped instead of raising, and a failure after the
    # first write reports success: the window is consumed, the written
    # memories stand.
    wrote_any = False
    try:
        for fact in facts[:2]:  # at most 2 items (prompt rule 9)
            # Small models occasionally emit a bare string or a nested list
            # inside the JSON list — not a memory, and fact.get() on it would
            # raise and fail the whole window.
            if not isinstance(fact, dict) or not isinstance(fact.get("content"), str):
                logger.debug("[memory] skipping malformed extraction item: %r",
                             fact if not isinstance(fact, str) else fact[:80])
                continue
            if fact.get("content"):
                # Backstop against pronoun-only memories. Even with
                # the extraction prompt's rule 11 in place, the summarizer
                # sometimes still emits content like "The user wants to keep
                # the series" with title="" — a memory that names no specific
                # title is functionally useless for downstream recommendation
                # ranking (no embedding anchor, no taste-vector merge target)
                # and just pollutes the memory bank. Drop these on the way in.
                content_lc = fact["content"].lower()
                title_field = str(fact.get("title") or "").strip()
                if not title_field and any(
                    ref in content_lc
                    for ref in (
                        "the series", "the show", "the movie", "the film",
                        "the artist", "the album", "the track", "the song",
                        "this series", "this show", "this movie", "this film",
                        "this artist", "this album", "this track", "this song",
                        "this title", "this one", "this item",
                    )
                ):
                    logger.info(
                        "🧠 [MEMORY REJECTED] pronoun-only without title: %r",
                        fact["content"],
                    )
                    continue
                mem_id = await write_memory(
                    user_id=user_id,
                    memory_type=fact.get("type", "preference"),
                    content=fact["content"],
                    metadata={"title": fact.get("title", ""), "source": "chat"},
                    # a domain-less chat would mint NULL memories that leak
                    # into every taste profile — classify from the content
                    # (in a thread: a DB lookup plus a library-index
                    # rebuild per fact)
                    media_category=media_category
                    or await asyncio.to_thread(classify_memory_category,
                                               fact["content"], title_field),
                )
                if mem_id:
                    wrote_any = True
                    logger.info(f"🧠 [MEMORY SAVED] ID: {mem_id} | Type: {fact.get('type')} | Content: {fact['content']}")
                    await resolve_memory_conflicts(
                        user_id=user_id,
                        new_memory_id=mem_id,
                        new_content=fact["content"],
                        metadata={"title": fact.get("title", "")}
                    )
        return True
    except Exception as e:
        logger.error(
            "💥 [MEMORY EXTRACTION ERROR]: %s: %s",
            type(e).__name__, e or "(no message)",
        )
        return wrote_any


# ── DEBOUNCED THREAD-LEVEL MEMORY EXTRACTION ─────────────────────────────────
#
# In a multi-turn conversation the user often develops or revises their
# position (defends a title → realises they only watch the clips of it →
# agrees to delete it). Extracting after every exchange would latch each
# intermediate stance as a memory and run conflict-resolution on half-formed
# ideas.
#
# So extraction is DEBOUNCED per thread. Each chat turn (re)schedules an
# extract task; a follow-up turn cancels and reschedules it. When the
# conversation goes quiet the task fires ONCE over the whole thread's user-
# message sequence, so the LLM sees the final settled position. Explicit
# end-of-conversation signals (New chat, Exit discussion, Delete & exit) and
# app shutdown flush the pending task immediately.

# Five minutes matches human deliberation pace: in a slow-paced debate (user
# reading reviews, composing long replies) a shorter window elapses BETWEEN
# turns and extraction fires mid-conversation, latching an intermediate
# stance. Explicit exits (New chat / Exit / Delete & exit) still flush
# immediately, and the custodian's catch-up covers killed debounces.
_THREAD_EXTRACT_DEBOUNCE_S = 300.0
# Debounced / catch-up runs additionally wait for this much user silence
# (llm_priority.wait_quiet) — the user may have moved on to another thread.
_POST_TURN_QUIET_S = 45.0
# keyed by f"{user_id}:{thread_id}" → the pending asyncio debounce task
_pending_thread_extracts: dict[str, asyncio.Task] = {}
# The media_category each pending extraction was scheduled with, same key.
# A flush (New chat / Exit / shutdown) cancels the debounce task and runs
# the extraction itself with this category, so memories from a music
# discussion do not fall back to content classification.
_pending_thread_categories: dict[str, str | None] = {}


def _extract_key(user_id: int, thread_id: str) -> str:
    return f"{user_id}:{thread_id}"


async def _carded(coro, name: str, task_id: str) -> None:
    """Run a fire-and-forget coroutine under an Activity card. The post-chat
    curator calls (principle capture, rec-feedback analysis) are curator-tier
    runs that would otherwise occupy the GPU with no trace in the Activity
    view."""
    from src.services.task_monitor import task_monitor
    t = task_monitor.create(name=name, category="memory", task_id=task_id)
    task_monitor.start(t)
    try:
        await coro
    except Exception as e:
        task_monitor.error(t, str(e))
        raise
    task_monitor.done(t)


# Preference / judgement cues for the extraction pre-gate. Recall-leaning on
# purpose — a false hit costs one LLM call, a miss costs a memory — so it
# also matches stance verbs (keep / delete), evaluative adjectives and
# reasons. A thread of pure questions and acknowledgements matches nothing.
_PREF_CUES = re.compile(
    r"\b(?:lov(?:e|ed|es|ing)|lik(?:e|ed|es|ing)|enjoy\w*|hat(?:e|ed|es|ing)|dislike\w*"
    r"|can'?t stand|favou?rite\w*|prefer\w*|because|since|cause|bor(?:ing|ed)|annoy\w*"
    r"|overrated|underrated|masterpiece|brilliant|amazing|awesome|great|good|bad|awful"
    r"|terrible|trash|garbage|cringe|meh|mid|fun|funny|beautiful|gorgeous|ugly|dumb"
    r"|stupid|smart|clever|slow|tedious|never again|always|never|rewatch\w*|binge\w*"
    r"|guilty pleasure|comfort|nostalgi\w*|keep\w*|kept|delete|deleting|get rid"
    r"|wonderful|excellent|fantastic|incredible|perfect|best|worst|hilarious|dull"
    r"|not (?:really |quite )?(?:for me|my thing)|obsessed"
    r"|weil|mag|mochte|liebe|hasse|lieblings\w*|langweil\w*|gut|schlecht"
    r"|gefäll\w*|gefiel\w*|genial|super|schön\w*|geil\w*|klasse|grandios|gro(?:ß|ss)artig"
    r"|meisterwerk|mies|öde|scheiß\w*|lieber|gern\w*|nicht mein ding|spannend|witzig"
    r"|lustig|nervig|nervt"
    r"|toll|furchtbar|behalt\w*|lösch\w*)\b", re.I)


async def extract_memories_from_thread(
    user_id: int,
    thread_id: str,
    media_category: str = None,
    quiet_s: float = 0.0,
) -> bool:
    """Extract long-term memories from the user-message SEQUENCE of one chat
    thread, picking up where the last extraction left off (AppState cursor).

    Sees the whole conversation rather than a single exchange, so a position
    the user developed or revised across turns is captured as its final form.

    Returns False when the window was NOT extracted (runner failed — the
    cursor stays put), True when it was or there was nothing to do.
    """
    from src.database.models import ConversationMessage
    from src.services.app_state import get_state, set_state

    cursor_key = f"mem_extract_cursor:{user_id}:{thread_id}"
    try:
        since_id = int(await run_read(get_state, cursor_key) or 0)
    except (TypeError, ValueError):
        since_id = 0

    def _new_rows() -> list:
        with get_db_session() as db:
            q = db.query(ConversationMessage.id, ConversationMessage.content).filter(
                ConversationMessage.user_id == user_id,
                ConversationMessage.role == "user",
                ConversationMessage.id > since_id,
            )
            # "general" also covers legacy rows written before thread_id existed.
            if thread_id == "general":
                q = q.filter(
                    (ConversationMessage.thread_id == "general")
                    | (ConversationMessage.thread_id.is_(None))
                )
            else:
                q = q.filter(ConversationMessage.thread_id == thread_id)
            return [(r[0], r[1]) for r in q.order_by(ConversationMessage.id.asc()).all()]

    rows = await run_read(_new_rows)

    if not rows:
        logger.debug(
            "[memory] thread %s: no new user messages since cursor %d", thread_id, since_id
        )
        return True

    max_id = rows[-1][0]
    user_msgs = [r[1] for r in rows if r[1]]
    if not user_msgs:
        # Rows existed but all empty — still advance the cursor so we don't
        # re-scan the same window every flush.
        await run_write(set_state, cursor_key, str(max_id))
        return True

    logger.info(
        "🔍 [MEMORY EXTRACTION] thread=%s user=%d — %d new message(s) since id %d",
        thread_id, user_id, len(user_msgs), since_id,
    )

    # Thread ANCHOR line. The user-only view is deliberate (assistant replies
    # hallucinate), but it leaves short conversational answers contextless:
    # "the rest of the discography is triggering the same" carries ZERO
    # extractable meaning without knowing the conversation was about one
    # artist's album, so the extractor would return []. The anchor names
    # WHAT the thread is about (from trusted DB rows, not assistant prose)
    # without exposing any assistant claims.
    anchor_line = ""
    followup_ctx = None   # set for recommendation_followup threads (see below)
    # Plain columns, read INSIDE the session: get_db_session commits on exit
    # (expire_on_commit) and closes, so reading an ORM row's attributes after
    # the block raises DetachedInstanceError — and the except below would
    # swallow it, costing the anchor line and the follow-up verdict.
    try:
        if thread_id.startswith("proactive_message:"):
            from src.database.models import ProactiveMessage as _PM

            def _pm():
                with get_db_session() as db:
                    # user_id filter: the thread id comes from the client's
                    # discuss_context, so without it any user could anchor their
                    # extraction on (and have the summarizer read) another
                    # user's message.
                    return db.query(_PM.message, _PM.trigger_type, _PM.trigger_data).filter(
                        _PM.id == int(thread_id.split(":", 1)[1]),
                        _PM.user_id == user_id).first()

            pm = await run_read(_pm)
            if pm and pm.message:
                anchor_line = ("CONVERSATION SUBJECT (the assistant's opening that the "
                               "user is replying to — context ONLY, extract nothing "
                               f"from it): {pm.message[:300]}\n\n")
            if pm and pm.trigger_type == "recommendation_followup":
                try:
                    td = json.loads(pm.trigger_data or "{}")
                    if td.get("title"):
                        followup_ctx = {"title": td["title"],
                                        "category": td.get("category")}
                except (ValueError, TypeError, AttributeError) as e:
                    logger.warning("[memory] follow-up trigger data unreadable "
                                   "for %s: %s", thread_id, e)
        elif thread_id.startswith("deletion_proposal:"):
            from src.database.models import DeletionProposal as _DP

            def _dp():
                with get_db_session() as db:
                    return db.query(_DP.title, _DP.category).filter(
                        _DP.id == int(thread_id.split(":", 1)[1]),
                        _DP.user_id == user_id).first()

            dp = await run_read(_dp)
            if dp and dp.title:
                anchor_line = (f"CONVERSATION SUBJECT: the deletion of "
                               f"'{dp.title}' ({dp.category or 'title'}).\n\n")
    except Exception as e:
        logger.warning("[memory] anchor line failed for %s: %s", thread_id, e)

    numbered = "\n".join(f"{i}. {m[:600]}" for i, m in enumerate(user_msgs, 1))
    prompt = f"""[MODE: LONG-TERM MEMORY EXTRACTION]
{anchor_line}Below is the sequence of the USER's messages from one conversation, oldest first.
The assistant's replies are intentionally NOT shown — the assistant sometimes
hallucinates facts (wrong director, wrong year, invented plots) and we don't
want those polluting long-term memory.

IMPORTANT — the user may DEVELOP or REVISE their position across the
conversation: they might start by defending a title, then realise they only
ever watched clips of it, then agree it should go. Extract the user's FINAL,
SETTLED preference — the position they land on by the LAST message — NOT the
intermediate stances they moved through on the way there.

Output ONLY a valid JSON list. If there is no timeless memory to extract, output: []

Each item must be exactly: {{"content": "...", "type": "...", "title": "..."}}

CRITICAL RULES FOR EXTRACTION:
1. ATOMIC & CONSOLIDATED: Condense the core preference into a single punchy sentence.
   Do NOT split related thoughts into multiple list items. Combine them.
2. NO TRANSIENT ACTIONS: Never extract current actions, chat requests, or arguments
   with the AI ("you are wrong", "stop saying", etc.).
3. NO PLOT SUMMARIES: Do not explain the plot or premise of titles.
4. USER WORDS ONLY: Only extract what the user explicitly typed. Tolerate typos and
   informal grammar — extract the INTENT, not a verbatim quote.
5. NO 'WHY' = NO MEMORY: If the user names titles without saying *why* they like or
   dislike them, output [].
6. NO FACTUAL CORRECTIONS: A correcting frame ("actually it's from 2019 not 2001",
   "that's wrong, X is actually Y") is a fact-check on something previously
   discussed, NOT a taste signal. Skip it unless the user ALSO explicitly
   expresses a stable like/dislike about the title in the same conversation.
7. THIRD PERSON & ENGLISH: Write 'content' in English ("The user values...").
8. TITLE USAGE: General preference → 'title' EMPTY ("").
9. MAX ITEMS: Never output more than 2 items.
10. WHEN IN DOUBT: prefer [] over a vague memory. Memories are forever; bad
    memories accumulate and pollute future recommendations.
11. NO PRONOUN MEMORIES: If the content uses a vague reference like "the
    series", "the show", "the movie", "the artist", "the album", "the
    track", "this title", "it", "this", then the 'title' field MUST be
    non-empty AND must name the specific title the reference points to.
    If you cannot identify the specific title (e.g. the user only said
    "keep it" without naming the show), output []. A memory like "The
    user wants to keep the series" with title="" is USELESS — it tells
    future recommendations nothing actionable. Better no memory than a
    pronoun-only one.

USER MESSAGES (oldest → newest):
{numbered}

JSON:"""

    if not any(_PREF_CUES.search(m) for m in user_msgs):
        # Lexical pre-gate: no preference / judgement cue in any of the
        # user's messages (rule 5 of the prompt: no WHY = no memory). The
        # extractor would answer [] — skip the 1000-token call and its model
        # load; the cursor still advances and the hooks below still run.
        logger.info("[memory] thread %s: no preference cue in %d message(s) — "
                    "extraction LLM skipped", thread_id, len(user_msgs))
    else:
        # Activity card: this is a real LLM run firing minutes after a chat goes
        # quiet — GPU work the Activity view must show. Work-gated (the
        # early-outs above return before this) so idle catch-up ticks stay silent.
        # task_id per thread: a re-extraction replaces its old card.
        from src.services.task_monitor import task_monitor
        _mt = task_monitor.create(name=spec("task.memx.name"), category="memory",
                                  task_id=f"memx-{user_id}-{thread_id}")
        task_monitor.start(_mt)
        try:
            ok = await _run_memory_extraction(user_id, prompt,
                                              media_category=media_category,
                                              quiet_s=quiet_s)
        except Exception as e:
            task_monitor.error(_mt, str(e))
            raise
        if not ok:
            # The runner converts every failure — API non-200, JSON that would
            # not parse, an Ollama outage — into a normal return, so "no
            # exception" never meant "successful run". Leaving the cursor put
            # re-offers this window on the next flush; advancing it would
            # silently drop these messages from memory extraction for ever.
            task_monitor.error(_mt, spec("task.memx.failed"))
            return False
        task_monitor.done(_mt, spec("task.memx.done", n=len(user_msgs)))

    # Advance the cursor only AFTER a successful run — a crash mid-extract
    # then re-tries the same window on the next flush instead of silently
    # dropping it.
    await run_write(set_state, cursor_key, str(max_id))

    # Autonomous self-learning: mine this thread's DEBATE for lasting
    # curation principles. Gated to deletion discussions — that's where the
    # owner and curator actually argue taste into rules, and it bounds the extra
    # curator call. Fire-and-forget on purpose: this function ALSO runs inside
    # the synchronous "New chat" flush (chat.py) and the app-shutdown flush
    # (main.py) — awaiting two curator calls there would hang the user's
    # request / the shutdown. Capture has no cursor (it re-reads the
    # whole thread), so a run lost to a shutdown is self-healing: the next
    # extraction on that thread mines it again, and the novelty check turns
    # re-captures into reinforcement instead of duplicates.
    try:
        # Owner only: principles feed the owner's judge, and /principles (the
        # only place to review one) is admin-only — otherwise a member naming
        # any deletion_proposal:{id} thread would buy two curator calls per
        # flush and leave principles nobody could ever see.
        if getattr(settings, "PRINCIPLES_ENABLED", False) and \
                (thread_id or "").startswith("deletion_proposal:") and \
                await run_read(is_admin_user, user_id):
            from src.services.curator_principles import capture_principles_from_thread
            # track_task, not a silent set: done-callbacks swallow exceptions
            # and the internal failures log at debug, so a failed capture
            # would leave no trace. track_task logs any exception.
            from src.services.bg_tasks import track_task
            track_task(
                _carded(
                    capture_principles_from_thread(user_id, thread_id, media_category),
                    spec("task.mem.principles"), f"princ-{thread_id}"),
                name=f"principle_capture:{thread_id}",
            )
    except Exception as e:
        logger.warning("[principles] thread capture scheduling failed for %s: %s",
                       thread_id, e)

    # Recommendation-followup verdict bridge: the GENERIC extraction path
    # above deliberately never writes taste-vector feedback (only the
    # deletion-comment analyzer does) — so the "you watched what I
    # recommended, how was it?" thread needs its own analyzer to turn the
    # user's verdict into an ELEVATED-WEIGHT feedback entry. Fire-and-forget
    # like the principle capture: this also runs inside synchronous flushes.
    try:
        if followup_ctx:
            from src.services.bg_tasks import track_task
            track_task(
                _carded(
                    analyze_recommendation_feedback(
                        user_id, followup_ctx["title"], followup_ctx.get("category"),
                        user_msgs),
                    spec("task.mem.rec_feedback"), f"recfb-{thread_id}"),
                name=f"rec_feedback:{thread_id}",
            )
    except Exception as e:
        logger.warning("[rec-feedback] scheduling failed for %s: %s", thread_id, e)
    return True


async def _debounced_thread_extract(
    user_id: int, thread_id: str, media_category: str = None
) -> None:
    """Sleep out the debounce window, then run the thread extraction.
    Cancelled + rescheduled by ``schedule_thread_extraction`` on every new
    turn within the window."""
    key = _extract_key(user_id, thread_id)
    try:
        await asyncio.sleep(_THREAD_EXTRACT_DEBOUNCE_S)
        await extract_memories_from_thread(user_id, thread_id, media_category=media_category,
                                           quiet_s=_POST_TURN_QUIET_S)
    except asyncio.CancelledError:
        # Rescheduled by a newer turn (or flushed) — expected, not an error.
        raise
    except Exception as e:
        logger.error("💥 [MEMORY EXTRACTION] debounced thread extract failed: %s", e)
    finally:
        # Only clear the registry slot if WE are still the registered task —
        # a reschedule may have replaced us between the sleep ending and here.
        if _pending_thread_extracts.get(key) is asyncio.current_task():
            _pending_thread_extracts.pop(key, None)
            _pending_thread_categories.pop(key, None)


def schedule_thread_extraction(
    user_id: int, thread_id: str, media_category: str = None
) -> None:
    """Called after each chat turn. (Re)schedules a debounced extraction for
    the thread — a follow-up turn within the debounce window cancels the
    pending task and starts a fresh timer, so extraction fires only once the
    conversation goes quiet."""
    key = _extract_key(user_id, thread_id)
    existing = _pending_thread_extracts.get(key)
    if existing and not existing.done():
        existing.cancel()
    try:
        task = asyncio.create_task(
            _debounced_thread_extract(user_id, thread_id, media_category)
        )
    except RuntimeError:
        # No running loop (sync test harness) — skip silently.
        return
    _pending_thread_extracts[key] = task
    _pending_thread_categories[key] = media_category


async def flush_thread_extraction(user_id: int, thread_id: str,
                                  media_category: str = None) -> bool:
    """Fire a thread's pending extraction NOW instead of waiting out the
    debounce. Called on explicit end-of-conversation signals (New chat,
    Exit discussion, Delete & exit). Safe to call when nothing is pending —
    the cursor means a no-op extraction just returns immediately.
    ``media_category`` defaults to the one the pending run was scheduled with.

    Returns True when the thread's memories are saved (or there was nothing
    to save), False when extraction failed — "New chat" must not delete a
    thread whose memories were never extracted.
    """
    key = _extract_key(user_id, thread_id)
    pending = _pending_thread_extracts.pop(key, None)
    scheduled_category = _pending_thread_categories.pop(key, None)
    if pending and not pending.done():
        pending.cancel()
    try:
        ok = await extract_memories_from_thread(
            user_id, thread_id,
            media_category=media_category or scheduled_category)
    except Exception as e:
        logger.error("💥 [MEMORY EXTRACTION] flush failed for thread %s: %s", thread_id, e)
        return False
    return ok is not False


async def extract_catchup(min_quiet_minutes: int = 15) -> dict:
    """Custodian task: finish extraction for threads whose debounce task died
    (app restart, crash, killed console). The debounce lives only in RAM — a
    thread whose USER messages are newer than its persisted cursor and that
    has been quiet for a while is unfinished business. Cheap when there is
    nothing to do (one grouped query)."""
    from src.services.app_state import get_state
    from src.database.models import ConversationMessage
    from sqlalchemy import func
    cutoff = datetime.utcnow() - timedelta(minutes=min_quiet_minutes)
    def _threads() -> list:
        with get_db_session() as db:
            return (db.query(ConversationMessage.user_id, ConversationMessage.thread_id,
                             func.max(ConversationMessage.id).label("max_uid"),
                             func.max(ConversationMessage.created_at).label("last"))
                    .filter(ConversationMessage.role == "user",
                            ConversationMessage.thread_id.isnot(None))
                    .group_by(ConversationMessage.user_id, ConversationMessage.thread_id)
                    .all())

    rows = await run_read(_threads)
    done = 0
    for uid, tid, max_uid, last in rows:
        if last and last > cutoff:
            continue   # recent activity — the live debounce owns this thread
        try:
            cur = int(await run_read(get_state, f"mem_extract_cursor:{uid}:{tid}") or 0)
        except (TypeError, ValueError):
            cur = 0
        if max_uid and max_uid > cur:
            logger.info("[memory] catch-up: %s has unextracted messages "
                        "(cursor %d < %d)", tid, cur, max_uid)
            try:
                await extract_memories_from_thread(uid, tid, quiet_s=_POST_TURN_QUIET_S)
                done += 1
            except Exception as e:
                logger.warning("[memory] catch-up failed for %s: %s", tid, e)
    return {"threads_caught_up": done}


async def flush_all_pending_extractions() -> None:
    """App-shutdown hook: flush every pending thread extraction so a restart
    inside the debounce window doesn't drop the last conversation."""
    keys = list(_pending_thread_extracts.keys())
    if not keys:
        return
    logger.info("[memory] shutdown flush: %d pending thread extraction(s)", len(keys))
    for key in keys:
        pending = _pending_thread_extracts.pop(key, None)
        category = _pending_thread_categories.pop(key, None)
        if pending and not pending.done():
            pending.cancel()
        try:
            uid_str, _, tid = key.partition(":")
            await extract_memories_from_thread(int(uid_str), tid,
                                               media_category=category)
        except Exception as e:
            logger.error("💥 [MEMORY EXTRACTION] shutdown flush failed for %s: %s", key, e)
