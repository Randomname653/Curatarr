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

# Threads mined for principles. Capture stores them as shadow for the owner
# to review, and a thread under four messages yields nothing.
_PRINCIPLE_THREADS = ("deletion_proposal:", "starter:")


# "The show" without its name says nothing to a reader of the memory alone.
_VAGUE = re.compile(r"\b(?:the|this) (?:series|show|movie|film|artist|album|track|song|title|anime|one|item)\b", re.I)
# A wish to keep the title; "does not want to keep" is none.
_KEEP_WISH = re.compile(r"\b(?:keep(?:ing)?|kept|retain\w*|protect\w*)\b", re.I)
_NO_KEEP = re.compile(r"\b(?:not|no|never|without|instead of|rather than|\w+n't)\b[^.;,]{0,40}"
                      r"\b(?:keep(?:ing)?|kept|retain\w*|protect\w*)\b", re.I)


def _wants_to_keep(content: str) -> bool:
    return bool(_KEEP_WISH.search(content)) and not _NO_KEEP.search(content)


def _named(content: str, title: str) -> str:
    """The memory with its title in it, where it only says "the show"."""
    if title and title.lower() not in content.lower() and _VAGUE.search(content):
        return f"{content.rstrip()} (about '{title}')"
    return content


def _deleted_after_talk(user_id: int, thread_id: str) -> str:
    """The title of a deletion talk that was deleted after the user's last
    message in it, or ""."""
    from src.database.models import ConversationMessage, DeletionProposal
    kind, _, tail = (thread_id or "").partition(":")
    if kind != "deletion_proposal" or not tail.isdigit():
        return ""
    with get_db_session() as db:
        p = db.query(DeletionProposal.title, DeletionProposal.resolved_at).filter(
            DeletionProposal.id == int(tail), DeletionProposal.user_id == user_id,
            DeletionProposal.status == "deleted").first()
        if p is None or p.resolved_at is None:
            return ""
        newer = db.query(ConversationMessage.id).filter(
            ConversationMessage.user_id == user_id, ConversationMessage.role == "user",
            ConversationMessage.thread_id == thread_id,
            ConversationMessage.created_at > p.resolved_at).first()
        return "" if newer else p.title


async def _run_memory_extraction(
    user_id: int,
    prompt: str,
    media_category: str = None,
    quiet_s: float = 0.0,
    thread_id: str = "",
) -> None:
    """Send a prepared extraction prompt to the summarizer, parse the JSON,
    write the memories and resolve conflicts for each.

    Returns True when the model answered (even with "nothing"), False on a
    failure the caller should retry. The prompt holds only user messages, so
    assistant hallucinations never reach long-term memory.
    """
    from src.services.episodic_memory import (
        classify_memory_category, resolve_memory_conflicts, write_memory,
    )
    # Yield to an active curator before loading the summarizer, so the load
    # does not fight a streaming chat turn for VRAM. Debounced / catch-up
    # runs (quiet_s > 0) also wait for the user to go quiet and evict the
    # idle curator first. Synchronous flushes pass 0: a request waits on them.
    try:
        from src.services.llm_priority import make_room_for_summarizer
        await make_room_for_summarizer(quiet_s)
    except Exception as e:
        # The wait has its own timeout; a raise here is unexpected. Log it
        # and carry on.
        logger.warning("[memory] curator priority wait failed: %s", e)

    try:
        # Generous timeout: the summarizer may cold-load while the curator
        # is evicted.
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

        # Empty / null output is a valid answer: the model may say "nothing
        # to extract" with "" or "null" instead of "[]". Not a parse error.
        stripped = (text or "").strip()
        if stripped in ("", "null", "[]"):
            logger.debug("[memory extraction] no memory to extract (output=%r) — treating as []", stripped)
            return True    # the model answered; its answer was "nothing"
        try:
            facts = json.loads(text)
        except json.JSONDecodeError as je:
            logger.warning(
                "[memory extraction] JSON parse failed (likely model went off-rails): %s (%d chars)",
                je, len(text),
            )
            return False

        if isinstance(facts, dict):
            # `{}` or `{"facts": []}` also mean "nothing to store"; skip
            # quietly.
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
                    # Unknown shape: log the keys at debug level so the
                    # wrapper list can be extended.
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
        # Include the class: httpx timeouts often have an empty message.
        logger.error(
            "💥 [MEMORY EXTRACTION ERROR]: %s: %s",
            type(e).__name__, e or "(no message)",
        )
        return False

    # Writing phase. False makes the caller re-offer the whole window, which
    # would store written memories again. So a malformed item is skipped, and
    # a failure after the first write still reports success.
    wrote_any = False
    try:
        # Read now, not with the prompt: the wait for the model can be long.
        deleted = await run_read(_deleted_after_talk, user_id, thread_id)
        for fact in facts[:2]:  # at most 2 items (prompt rule 9)
            # Small models can emit a bare string or nested list; skip it
            # rather than fail the window.
            if not isinstance(fact, dict) or not isinstance(fact.get("content"), str):
                logger.debug("[memory] skipping malformed extraction item: %r",
                             fact if not isinstance(fact, str) else fact[:80])
                continue
            if fact.get("content"):
                # Backstop for prompt rule 11: drop pronoun-only memories
                # ("the series") with no title. They give recommendations no
                # anchor.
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
                        "🧠 [MEMORY REJECTED] pronoun-only without title (%d chars)",
                        len(fact["content"]),
                    )
                    continue
                if deleted and _wants_to_keep(fact["content"]) and \
                        title_field.lower() in ("", deleted.lower()):
                    logger.info("🧠 [MEMORY REJECTED] keep wish for a title deleted since: %r",
                                deleted)
                    continue
                fact["content"] = _named(fact["content"], title_field)
                mem_id = await write_memory(
                    user_id=user_id,
                    memory_type=fact.get("type", "preference"),
                    content=fact["content"],
                    metadata={"title": fact.get("title", ""), "source": "chat"},
                    # Without a chat domain, classify from the content so
                    # no NULL-category memory leaks into taste profiles.
                    # Runs in a thread (DB lookup, library index).
                    media_category=media_category
                    or await asyncio.to_thread(classify_memory_category,
                                               fact["content"], title_field),
                )
                if mem_id:
                    wrote_any = True
                    # The id only: Delete data does not reach the log files.
                    logger.info("🧠 [MEMORY SAVED] ID: %s | Type: %s", mem_id, fact.get("type"))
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
# Users revise their position over a conversation, so extraction is
# debounced per thread. Each chat turn (re)schedules a task; when the thread
# goes quiet it runs once over the whole user-message sequence and sees the
# final position. New chat, Exit discussion, Delete & exit and app shutdown
# flush the pending task immediately.

# Long enough that a slow debate does not fire mid-conversation. The
# custodian's catch-up covers debounces that were killed.
_THREAD_EXTRACT_DEBOUNCE_S = 300.0
# Debounced / catch-up runs additionally wait for this much user silence
# (llm_priority.wait_quiet) — the user may have moved on to another thread.
_POST_TURN_QUIET_S = 45.0
# keyed by f"{user_id}:{thread_id}" → the pending asyncio debounce task
_pending_thread_extracts: dict[str, asyncio.Task] = {}
# The media_category each pending extraction was scheduled with, same key.
# A flush runs the extraction itself and reuses it.
_pending_thread_categories: dict[str, str | None] = {}


def _extract_key(user_id: int, thread_id: str) -> str:
    return f"{user_id}:{thread_id}"


async def _carded(coro, name: str, task_id: str) -> None:
    """Run a fire-and-forget coroutine under an Activity card, so post-chat
    curator calls show up in the Activity view."""
    from src.services.task_monitor import task_monitor
    t = task_monitor.create(name=name, category="memory", task_id=task_id)
    task_monitor.start(t)
    try:
        await coro
    except Exception as e:
        task_monitor.error(t, str(e))
        raise
    task_monitor.done(t)


# Preference / judgement cues for the extraction pre-gate. Favours recall: a
# false hit costs one LLM call, a miss costs a memory. Pure questions and
# acknowledgements match nothing.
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
    """Extract long-term memories from the user messages of one chat thread,
    starting after the stored cursor.

    Returns False when the window was not extracted (the cursor stays put),
    True when it was or there was nothing to do.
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
            # "general" also covers rows with no thread_id.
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
        # All rows empty: advance the cursor so the window is not re-scanned.
        await run_write(set_state, cursor_key, str(max_id))
        return True

    logger.info(
        "🔍 [MEMORY EXTRACTION] thread=%s user=%d — %d new message(s) since id %d",
        thread_id, user_id, len(user_msgs), since_id,
    )

    # Anchor line: names what the thread is about, from trusted DB rows, so
    # short user answers have context without showing assistant prose.
    anchor_line = ""
    followup_ctx = None   # set for recommendation_followup threads (see below)
    # Select plain columns and read them inside the session; ORM attributes
    # are detached once it closes.
    try:
        if thread_id.startswith("proactive_message:"):
            from src.database.models import ProactiveMessage as _PM

            def _pm():
                with get_db_session() as db:
                    # user_id filter: the thread id comes from the client,
                    # so it must not reach another user's message.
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
        elif thread_id.startswith("starter:"):
            from src.database.models import ChatStarter as _CS

            def _cs():
                with get_db_session() as db:
                    # user_id filter: the thread id comes from the client.
                    return db.query(_CS.text, _CS.anchor_title,
                                    _CS.anchor_media_type).filter(
                        _CS.id == int(thread_id.split(":", 1)[1]),
                        _CS.user_id == user_id).first()

            cs = await run_read(_cs)
            if cs and cs.anchor_title:
                # Without the title, "I liked it" became a title-less memory.
                anchor_line = (f"CONVERSATION SUBJECT: '{cs.anchor_title}' "
                               f"({cs.anchor_media_type or 'title'}). The "
                               "assistant's opening, context ONLY, extract "
                               f"nothing from it: {(cs.text or '')[:300]}\n\n")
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
                               f"'{dp.title}' ({dp.category or 'title'})."
                               + (" The user deleted it after these messages: that is the "
                                  "final position.\n\n"
                                  if await run_read(_deleted_after_talk, user_id, thread_id)
                                  else "\n\n"))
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
        # Pre-gate: with no preference cue (prompt rule 5) the model would
        # answer [], so skip the call. The cursor still advances and the
        # hooks below still run.
        logger.info("[memory] thread %s: no preference cue in %d message(s) — "
                    "extraction LLM skipped", thread_id, len(user_msgs))
    else:
        # Activity card for the GPU work. Only created when work runs, so
        # idle catch-up ticks stay silent. One card id per thread.
        from src.services.task_monitor import task_monitor
        _mt = task_monitor.create(name=spec("task.memx.name"), category="memory",
                                  task_id=f"memx-{user_id}-{thread_id}")
        task_monitor.start(_mt)
        try:
            ok = await _run_memory_extraction(user_id, prompt,
                                              media_category=media_category,
                                              quiet_s=quiet_s, thread_id=thread_id)
        except Exception as e:
            task_monitor.error(_mt, str(e))
            raise
        if not ok:
            # The runner reports failures as a False return, not an
            # exception. Keep the cursor so the next flush retries.
            task_monitor.error(_mt, spec("task.memx.failed"))
            return False
        task_monitor.done(_mt, spec("task.memx.done", n=len(user_msgs)))

    # Advance the cursor only after a successful run.
    await run_write(set_state, cursor_key, str(max_id))

    # Mine deletion debates and starter-pill chats for lasting curation
    # principles (a pill chat about keeping a title is a debate too).
    # Fire-and-forget, because this also runs in the synchronous New chat and shutdown flushes.
    # Capture re-reads the whole thread, and the novelty check turns repeats
    # into reinforcement, so a lost run is retried by the next extraction.
    try:
        # Owner only: principles feed the owner's judge, and only the owner
        # can review them.
        if getattr(settings, "PRINCIPLES_ENABLED", False) and \
                (thread_id or "").startswith(_PRINCIPLE_THREADS) and \
                await run_read(is_admin_user, user_id):
            from src.services.curator_principles import capture_principles_from_thread
            # track_task logs exceptions that a bare task would swallow.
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

    # Follow-up threads ("you watched what I recommended, how was it?") turn
    # the user's verdict into an elevated-weight feedback entry. The generic
    # extraction above never writes taste-vector feedback. Fire-and-forget
    # like the principle capture.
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
    ``schedule_thread_extraction`` cancels it on every new turn."""
    key = _extract_key(user_id, thread_id)
    try:
        await asyncio.sleep(_THREAD_EXTRACT_DEBOUNCE_S)
        await extract_memories_from_thread(user_id, thread_id, media_category=media_category,
                                           quiet_s=_POST_TURN_QUIET_S)
    except asyncio.CancelledError:
        # Rescheduled or flushed: expected.
        raise
    except Exception as e:
        logger.error("💥 [MEMORY EXTRACTION] debounced thread extract failed: %s", e)
    finally:
        # Clear the slot only if this is still the registered task.
        if _pending_thread_extracts.get(key) is asyncio.current_task():
            _pending_thread_extracts.pop(key, None)
            _pending_thread_categories.pop(key, None)


def schedule_thread_extraction(
    user_id: int, thread_id: str, media_category: str = None
) -> None:
    """Called after each chat turn. (Re)schedules the thread's debounced
    extraction, restarting the timer."""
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
    """Run a thread's pending extraction now instead of waiting out the
    debounce. Safe to call when nothing is pending.
    ``media_category`` defaults to the one the pending run was scheduled with.

    Returns True when the memories are saved (or there was nothing to save),
    False when extraction failed, so "New chat" keeps the thread.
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
    """Custodian task: extract threads whose in-memory debounce was lost
    (restart, crash). Picks threads with user messages newer than the cursor
    that have been quiet for a while. One grouped query when idle."""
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
            continue   # the live debounce owns this thread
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
    out = {"threads_caught_up": done}
    mined = await backfill_starter_principles()
    if mined:
        out["starter_threads_mined"] = mined
    return out


# Set once the starter threads from before starter mining were read. Their
# cursors are past every message, so the live path never revisits them.
_STARTER_BACKFILL_KEY = "principles_backfill:starter:v1"


async def backfill_starter_principles() -> int:
    """One-time: mine the owner's finished starter-pill chats for principles.

    New principles land as shadow and show once in the bell, the same as a
    live capture. Returns the number of threads mined."""
    if not getattr(settings, "PRINCIPLES_ENABLED", False):
        return 0
    from src.services.app_state import get_state, set_state
    if await run_read(get_state, _STARTER_BACKFILL_KEY):
        return 0
    from sqlalchemy import func
    from src.database.models import ChatStarter, ConversationMessage
    from src.services.curator_principles import (
        _MIN_THREAD_MESSAGES, capture_principles_from_thread)

    def _threads() -> list:
        with get_db_session() as db:
            rows = (db.query(ConversationMessage.user_id, ConversationMessage.thread_id)
                    .filter(ConversationMessage.thread_id.like("starter:%"))
                    .group_by(ConversationMessage.user_id, ConversationMessage.thread_id)
                    .having(func.count(ConversationMessage.id) >= _MIN_THREAD_MESSAGES)
                    .order_by(ConversationMessage.thread_id).all())
            out = []
            for uid, tid in rows:
                try:
                    sid = int(tid.split(":", 1)[1])
                except (IndexError, ValueError):
                    continue
                cat = db.query(ChatStarter.anchor_media_type).filter(
                    ChatStarter.id == sid, ChatStarter.user_id == uid).scalar()
                out.append((uid, tid, cat))
            return out

    mined = 0
    for uid, tid, cat in await run_read(_threads):
        if not await run_read(is_admin_user, uid):
            continue   # principles are the owner's
        try:
            await _carded(capture_principles_from_thread(uid, tid, cat),
                          spec("task.mem.principles"), f"princ-{tid}")
            mined += 1
        except Exception as e:
            logger.warning("[principles] starter backfill failed for %s: %s", tid, e)
    await run_write(set_state, _STARTER_BACKFILL_KEY, datetime.utcnow().isoformat())
    logger.info("[principles] starter backfill: %d thread(s) mined", mined)
    return mined


async def flush_all_pending_extractions() -> None:
    """App-shutdown hook: flush every pending thread extraction."""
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
