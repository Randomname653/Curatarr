"""What a chat turn's reply is written from besides the title's own record:
the member's taste, the library items and memories close to the message, the
conversation so far, the pillars with the learned rules, tonight's
candidates, and the language and voice to answer in. ``background_for``
gathers it.
"""
import logging
from typing import Callable, NamedTuple

from sqlalchemy.orm import Session

from src.config import settings
from src.database.models import ConversationMessage
from src.database.runner import in_session, run_read
from src.prompts import chat as prompts
from src.prompts.deletion import PILLAR_FRAMEWORK
from src.services import curator_principles, curator_voice, episodic_memory, tonight
from src.services.chat_context import _get_rag_context
from src.services.chat_timing import mark
from src.services.comment_memories import titles_of
from src.services.llm_utils import detect_user_language
from src.services.taste_context import get_user_taste_context
from src.services.user_language import user_language

logger = logging.getLogger(__name__)

CONVERSATION_WINDOW = 20             # last N messages to include as context
CONVERSATION_WINDOW_TOPIC_SWITCH = 4 # smaller window when the user pivots to a new title
_HISTORY_CHAR_BUDGET = 8000          # hard char budget for history (context diet)
_ASSISTANT_CLIP = 700                # clip OLD assistant monologues to this many chars


class Background(NamedTuple):
    taste: str
    library: str
    conversation: list    # role/content messages, oldest first
    memories: str
    language: str         # what the answer is written in
    pillars: str          # how deleting comes up in this talk, "" without a title
    tonight: str          # "" unless the turn asked for it
    voice: str


async def background_for(user_id: int, text: str, *, owner: bool, thread_id: str,
                         title: str, switched: bool, category: str | None, domain: str | None,
                         tonight_ask: bool, say: Callable[..., str], status: list[str]) -> Background:
    """Everything around the title for the reply to ``text``.

    ``title``: what the turn is about, "" for none; ``switched``: the thread
    was about another one. ``category`` is a discussion's own and scopes the
    taste: guessed from a reply it would bring in the wrong profile, so free
    chat gets all of them. ``domain`` may be guessed from the words and scopes
    the rest. Every step the user should read is added to ``status``."""
    taste = await get_user_taste_context(user_id, query=text, category=category)
    mark("taste")
    # A bare reply ("let's actually discuss this") is close to anything: the
    # title keeps the searches on the subject.
    query = f"{title}: {text}" if title else text
    library = await _get_rag_context(query, domain=domain, user_id=user_id)
    mark("rag")
    conversation = await run_read(in_session, load_conversation, user_id,
                                  thread_id=thread_id, topic_changed=switched)
    mark("history")

    status.append(say("chat.status.loading_taste"))
    found = memories_about(
        await episodic_memory.retrieve_memories(user_id, query, top_k=6, media_category=domain), title)
    memories = episodic_memory.format_memories_for_context(found)
    mark("memories")
    if found:
        status.append(say("chat.status.memories", n=len(found)))

    language = await run_read(in_session, detect_user_language, user_id,
                              thread_id=thread_id, current_message=text,
                              default=await run_read(user_language, user_id))
    if not title:
        pillars = ""
    elif thread_id.startswith("deletion_proposal:"):
        pillars = await _pillars_with_rules(user_id, title, category)
    else:
        # Any other talk is about the work: with the law in it, the curator
        # judged every title that was only mentioned.
        pillars = prompts.if_asked_to_delete(say("nav.deletions") if owner else None)
    candidates = await _tonight_candidates(user_id, domain) if tonight_ask else ""
    voice = await run_read(curator_voice.voice_for, user_id, owner)
    mark("lang+principles+tonight+voice")
    return Background(taste, library, conversation, memories, language, pillars, candidates, voice)


async def _pillars_with_rules(user_id: int, title: str, category: str | None) -> str:
    """The law the deletion judge uses, with the learned rules it applies: a
    talk can only defend or debate a verdict whose rules it has read."""
    try:
        if settings.PRINCIPLES_ENABLED:
            rules = await curator_principles.retrieve_principles(
                user_id, category=category, item_profile=title, top_k=6)
            if rules:
                return PILLAR_FRAMEWORK + "\n\n" + curator_principles.format_principles_block(rules)
    except Exception as e:
        # The discussion then argues without the rules its verdict rests on.
        logger.warning("[chat] learned-principles injection failed: %s", e)
    return PILLAR_FRAMEWORK


async def _tonight_candidates(user_id: int, domain: str | None) -> str:
    """What the member could start tonight. The library search only finds what
    is close to the words of the question."""
    try:
        return await run_read(tonight.tonight_block, user_id, domain)
    except Exception as e:  # noqa: BLE001 - the chat answers without it
        logger.warning("[chat] tonight candidates unreadable: %s", e)
        return ""


def memories_about(memories: list, title: str) -> list:
    """The memories without those about other titles only, which would pull
    the talk over to them. One that names no title is general taste and stays."""
    if not title:
        return memories
    needle = title.lower().strip()
    kept = []
    for m in memories:
        about = [str(t).lower().strip() for t in titles_of(m.get("metadata") or {})]
        if not about or any(needle in t or t in needle for t in about):
            kept.append(m)
    return kept


def load_conversation(user_id: int, db: Session, thread_id: str = "general",
                      topic_changed: bool = False) -> list:
    """The thread's last messages, oldest first, within the history budget.

    ``general`` also holds the rows stored without a thread; every other
    thread matches strictly. After a change of title only a few messages are
    read: they carry what was said about the old one."""
    limit = CONVERSATION_WINDOW_TOPIC_SWITCH if topic_changed else CONVERSATION_WINDOW
    q = db.query(ConversationMessage).filter(
        ConversationMessage.user_id == user_id,
    )
    if thread_id == "general":
        q = q.filter(
            (ConversationMessage.thread_id == "general")
            | (ConversationMessage.thread_id.is_(None))
        )
    else:
        q = q.filter(ConversationMessage.thread_id == thread_id)
    msgs = q.order_by(ConversationMessage.created_at.desc()).limit(limit).all()
    if topic_changed and msgs:
        logger.info("[chat] Topic changed — loading only %d/%d messages for thread %s",
                    len(msgs), CONVERSATION_WINDOW, thread_id)
    # Old monologues are clipped: their substance lives in the memories. The
    # newest answer stays whole, a follow-up points back at it.
    out = []
    budget = _HISTORY_CHAR_BUDGET
    for i, m in enumerate(msgs):            # newest first
        content = m.content or ""
        if m.role == "assistant" and i > 0 and len(content) > _ASSISTANT_CLIP:
            content = content[:_ASSISTANT_CLIP].rsplit(" ", 1)[0] + " … [clipped]"
        if budget - len(content) < 0 and out:
            break
        budget -= len(content)
        out.append({"role": m.role, "content": content})
    if len(out) < len(msgs):
        logger.info("[chat] history budget: kept %d/%d messages (%d chars)",
                    len(out), len(msgs), _HISTORY_CHAR_BUDGET - budget)
    return list(reversed(out))
