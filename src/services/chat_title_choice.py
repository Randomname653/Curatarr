"""Which title a free-chat turn is about, before anything is looked up.

The detector (chat_title_detect) reads the message; this decides. A pointer
back ("more about that") is resolved from the curator's last reply, a title
the user has a decision on beats one only quoted as a comparison, and a known
category goes along so the lookup starts in the right domain.
"""

import asyncio
import logging
import re
from typing import Callable, NamedTuple

from sqlalchemy.orm import Session

from src.database.models import ConversationMessage
from src.database.runner import in_session, run_read
from src.services.chat_entity import (
    _match_library_title, anchor_domain, music_artist_in, prefer_artist,
)
from src.services.chat_title_detect import (
    _detect_media_in_query, _looks_like_title_introduction, _normalize_typos,
)
from src.services.chat_title_knowledge import stance_block

logger = logging.getLogger(__name__)


class TitleChoice(NamedTuple):
    title: str | None    # None: the message looked like naming one, none was found
    year: int | None     # as said in the message, to tell namesakes apart
    domain: str | None   # the category to look in first, when it is known
    guess: str | None = None   # words that may name a title or be the rest of the sentence


async def choose_title(text: str, user_id: int, thread_id: str, *, anchored: bool,
                       say: Callable[..., str], status: list[str]) -> TitleChoice | None:
    """The title ``text`` names, or None when it does not look like naming one.

    ``anchored``: the thread already has a title, so a pointer back means that
    one. An uncertain guess is never the title, it comes back as ``guess``: a
    title is looked up on services outside, and the guess can be anything the
    user typed (docs/PRIVACY.md).
    Every step the user should read is added to ``status``."""
    # The library scan is cheap and runs on every message: a title written in
    # lower case matches no hint pattern. The hint only saves the model call.
    lib_match = await asyncio.to_thread(_match_library_title, _normalize_typos(text))
    artist = None if lib_match else await asyncio.to_thread(music_artist_in, text)
    if not (lib_match or artist or _looks_like_title_introduction(text)):
        return None

    status.append(say("chat.status.identifying"))
    title, year, guessed = await _detect_media_in_query(text)
    guess = title if guessed else None
    if guess and prefer_artist(None, artist, text):
        title = guess = None   # the household's artist is a name, the guess may be none
    title = prefer_artist(title, artist, text)
    if not title and not anchored and re.search(r"\b(?:that|it|this|more)\b", text, re.I):
        reply = await run_read(in_session, _last_reply, user_id, thread_id)
        if reply:
            title, year, guessed = await _detect_media_in_query(reply[-1500:])
            if guessed:   # the reply can repeat what the user wrote
                title = None
            if title:
                logger.info("[chat] anchor recovered from last assistant "
                            "reply: %r", title)
                status.append(say("chat.status.anchoring", title=title))

    domain: str | None = None
    if title and not await run_read(in_session, stance_block, user_id, title):
        # The detector prefers a quoted title, which may only be a comparison.
        decided = await run_read(
            in_session, _find_state_bearing_title_in_message,
            user_id, text, exclude_title=title)
        if decided:
            logger.info(
                "[chat] detector picked %r but %r has user-state (category=%s) — using %r as anchor",
                title, decided[0], decided[1], decided[0],
            )
            status.append(say("chat.status.redirecting", title=title, alt=decided[0]))
            title, domain = decided
            year = None   # it belonged to the other title
            guess = None
    if guess:
        logger.info("[chat] the title found is only a guess: not looked up")
        return TitleChoice(None, year, None, guess)
    domain = domain or await asyncio.to_thread(anchor_domain, lib_match, title)
    return TitleChoice(title, year, domain)


def _last_reply(user_id: int, thread_id: str, db: Session) -> str | None:
    """The curator's newest reply in the thread. Rows without a thread id
    belong to the general one."""
    m = (db.query(ConversationMessage)
         .filter(ConversationMessage.user_id == user_id,
                 ConversationMessage.role == "assistant",
                 (ConversationMessage.thread_id == thread_id)
                 | (ConversationMessage.thread_id.is_(None))
                 if thread_id == "general"
                 else ConversationMessage.thread_id == thread_id)
         .order_by(ConversationMessage.created_at.desc())
         .first())
    return m.content if m else None


def _infer_category_for_title(user_id: int, title: str, db: Session) -> str | None:
    """The media type of a title whose own row names none, or None: the arr
    status first (always has a category), then what this user mostly played it
    as, then the enrichment status."""
    from src.database.models import (
        ArrEnrichmentStatus, WatchHistoryEntry, EnrichmentStatus,
    )
    from sqlalchemy import func

    if not title:
        return None

    try:
        arr_row = db.query(ArrEnrichmentStatus).filter(
            ArrEnrichmentStatus.title == title,
        ).first()
        if arr_row and arr_row.category:
            return arr_row.category
    except Exception as e:
        logger.warning("[chat] _infer_category arr lookup failed: %s", e)

    try:
        row = (
            db.query(
                WatchHistoryEntry.media_type,
                func.count(WatchHistoryEntry.id).label("c"),
            )
            .filter(
                WatchHistoryEntry.user_id == user_id,
                (WatchHistoryEntry.title == title) | (WatchHistoryEntry.series_title == title),
                WatchHistoryEntry.media_type.isnot(None),
            )
            .group_by(WatchHistoryEntry.media_type)
            .order_by(func.count(WatchHistoryEntry.id).desc())
            .first()
        )
        if row and row.media_type:
            return row.media_type
    except Exception as e:
        logger.warning("[chat] _infer_category history lookup failed: %s", e)

    try:
        es = db.query(EnrichmentStatus).filter(
            EnrichmentStatus.title == title,
            EnrichmentStatus.media_category.isnot(None),
        ).first()
        if es and es.media_category:
            return es.media_category
    except Exception as e:
        logger.warning("[chat] _infer_category enrichment lookup failed: %s", e)

    return None


def _find_state_bearing_title_in_message(
    user_id: int, message: str, db: Session, exclude_title: str | None = None,
) -> tuple[str, str | None] | None:
    """``(title, category)`` of the title in the message this user has a
    decision on (pending proposal, protection), or None.

    A pending proposal beats a protection, then more mentions, then the longer
    title (a short one is more often a chance substring). The category sends
    the lookup to the right domain; a title poorly indexed there would
    otherwise end at a same-named music entry."""
    from src.database.models import DeletionProposal, ProtectedMedia

    if not message:
        return None

    msg_lower = message.lower()
    exclude_lower = (exclude_title or "").lower()
    # (title, priority, mention_count, category)
    candidates: list[tuple[str, int, int, str | None]] = []

    try:
        proposals = db.query(DeletionProposal).filter(
            DeletionProposal.user_id == user_id,
            DeletionProposal.status.in_(["pending", "limbo"]),
        ).all()
        for p in proposals:
            t = p.title or ""
            if not t or t.lower() == exclude_lower:
                continue
            mentions = msg_lower.count(t.lower())
            if mentions > 0:
                candidates.append((t, 2, mentions, p.category))
    except Exception as e:
        logger.warning("[chat] state-bearing scan (deletion) failed: %s", e)

    try:
        protected = db.query(ProtectedMedia).filter(
            ProtectedMedia.user_id == user_id,
        ).all()
        for pm in protected:
            t = pm.identifier or ""
            if not t or t.lower() == exclude_lower:
                continue
            mentions = msg_lower.count(t.lower())
            if mentions > 0:
                if any(c[0].lower() == t.lower() for c in candidates):
                    continue
                candidates.append((t, 1, mentions, None))  # protected → no category
    except Exception as e:
        logger.warning("[chat] state-bearing scan (protected) failed: %s", e)

    if not candidates:
        return None

    candidates.sort(key=lambda c: (c[1], c[2], len(c[0])), reverse=True)
    winner = candidates[0]
    winner_title    = winner[0]
    winner_category = winner[3]

    # A protection has no category column, and a proposal may lack one.
    if not winner_category:
        winner_category = _infer_category_for_title(user_id, winner_title, db)

    logger.info(
        "[chat] state-bearing title found in message: %r (priority=%d, mentions=%d, "
        "category=%s%s, %d total candidates)",
        winner_title, winner[1], winner[2], winner_category,
        " inferred" if winner_category and not winner[3] else "",
        len(candidates),
    )
    return (winner_title, winner_category)
