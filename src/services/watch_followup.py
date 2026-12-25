"""Curatarr - "how did it land?": which play is asked about, and how often.

Two bell messages ask it: ``recommendation_followup`` about something
Curatarr suggested, ``first_episode`` about a series the member found alone.
Both share one budget. The words are composed in proactive_messages.
"""
import json
import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func

from src.database.connection import get_db_session
from src.database.models import ProactiveMessage, WatchHistoryEntry as W
from src.services.clock import utc_now
from src.services.series_progress import normalize_title

logger = logging.getLogger(__name__)

TYPES = ("recommendation_followup", "first_episode")
WINDOW = timedelta(days=7)        # after a week nobody remembers the first episode
PER_DAY = 2
_FIRST_EPISODES = 3               # more in a week is a binge, which has its own question
_VIDEO = ("movie", "show", "anime")


def may_ask(db, user_id: int, now: datetime) -> bool:
    """Whether another follow-up may go out: none waits, fewer than two
    within a day."""
    mine = db.query(ProactiveMessage.id).filter(
        ProactiveMessage.user_id == user_id, ProactiveMessage.trigger_type.in_(TYPES))
    waiting = mine.filter(ProactiveMessage.read == False,  # noqa: E712 - SQL comparison
                          (ProactiveMessage.expires_at == None)  # noqa: E711 - SQL comparison
                          | (ProactiveMessage.expires_at > now)).first()
    return waiting is None and mine.filter(
        ProactiveMessage.created_at > now - timedelta(days=1)).count() < PER_DAY


def _was_asked(title: str, asked: dict) -> bool:
    n = normalize_title(title)
    return not n or n in (asked.get("titles") or ()) or n in (asked.get("series") or ())


def _queue(user_id: int) -> list:
    from src.services.app_state import get_state
    try:
        queue = json.loads(get_state(f"rec_watch_hits:user_id={user_id}") or "[]")
        return [h for h in queue if isinstance(h, dict)]
    except Exception as e:  # noqa: BLE001 - no follow-up this pass; the queue stays as it is
        logger.warning("[proactive] rec_watch_hits for user %d unreadable - "
                       "no follow-up this pass: %s", user_id, e)
        return []


def _seen_through(db, user_id: int, title: str, category: str) -> bool:
    """A finished film, or at least one finished episode."""
    movie = category == "movie"
    return db.query(W.id).filter(
        W.user_id == user_id, W.completed == True,  # noqa: E712 - SQL comparison
        W.media_type.in_(("movie",) if movie else ("show", "anime")),
        func.lower(W.title if movie else W.series_title) == title.lower()).first() is not None


def _trigger(kind: str, title: str, category: str, watched_at, **more) -> dict:
    return {"type": kind, "trigger_type": kind, "title": title, "category": category,
            "media_type": category, "watched_at": watched_at, **more}


def detect_recommendation(user_id: int, asked: Optional[dict] = None,
                          now: Optional[datetime] = None) -> Optional[dict]:
    """The newest suggestion the member played (queued by
    plex_sync._process_rec_watch_hits), film and series before music. Peeks:
    the message sent is what keeps a title from being asked about twice."""
    now = now or utc_now()
    oldest = (now - WINDOW).isoformat()
    hits = [h for h in _queue(user_id)
            if h.get("title") and (h.get("watched_at") or "") >= oldest
            and not _was_asked(h["title"], asked or {})]
    hits.sort(key=lambda h: (h.get("category") in _VIDEO, h["watched_at"]), reverse=True)
    with get_db_session() as db:
        for h in hits:
            cat = h.get("category")
            if cat in _VIDEO and not _seen_through(db, user_id, h["title"], cat):
                continue
            return _trigger("recommendation_followup", h["title"], cat, h["watched_at"],
                            rec_id=h.get("rec_id"), via=h.get("via"))
    return None


def detect_first_episode(user_id: int, asked: Optional[dict] = None,
                         now: Optional[datetime] = None) -> Optional[dict]:
    """The newest series begun within the week with an episode finished,
    unless Curatarr suggested it."""
    now = now or utc_now()
    suggested = {normalize_title(h.get("title") or "") for h in _queue(user_id)}
    with get_db_session() as db:
        rows = (db.query(W.series_title, W.media_type, func.max(W.viewed_at))
                .filter(W.user_id == user_id, W.media_type.in_(("show", "anime")),
                        W.series_title.isnot(None))
                .group_by(W.series_title, W.media_type)
                .having(func.min(W.viewed_at) >= now - WINDOW)
                .order_by(func.max(W.viewed_at).desc()).all())
        for title, category, last in rows:
            if _was_asked(title, asked or {}) or normalize_title(title) in suggested:
                continue
            done = (db.query(W.season, W.episode).distinct()
                    .filter(W.user_id == user_id, W.series_title == title, W.media_type == category,
                            W.completed == True).count())  # noqa: E712 - SQL comparison
            if 1 <= done <= _FIRST_EPISODES:
                return _trigger("first_episode", title, category, last.isoformat())
    return None


def collection_suggestions() -> list:
    """[{title, category, plex_rating_key, via}] of Curatarr's collections on
    the server, as the last push stored them."""
    from src.services.app_state import get_state
    from src.services.plex_collections import COLLECTION_PREFIX
    try:
        designs = json.loads(get_state("curatarr_collections") or "{}").get("designs") or []
        return [{"id": None, "title": i["title"], "category": d.get("category"), "tmdb_id": None,
                 "plex_rating_key": i.get("key"), "via": d["title"].removeprefix(COLLECTION_PREFIX)}
                for d in designs for i in d.get("items") or []]
    except (ValueError, TypeError, AttributeError, KeyError) as e:
        logger.warning("[rec-hits] stored collections unreadable: %s", e)
        return []


def _from_where(trigger: dict) -> str:
    via = trigger.get("via")
    if via == "because":
        return "You suggested it because of something else they had watched"
    if via and via != "playlist":
        return f"You put it into the collection \"{via}\" you built for them"
    return "You put it on the user's Curatarr Recommended playlist"


def prompt(trigger: dict, taste: str, prog_line: str) -> str:
    """The user-turn prompt for either question."""
    title, kind = trigger["title"], trigger.get("category") or "title"
    if trigger["type"] == "recommendation_followup":
        head = f"\"{title}\" ({kind}): {_from_where(trigger)} - and they actually played it."
        ask = "you suggested it, they tried it - ask how it landed. Invite a real verdict, good or bad."
    else:
        head = f"The user just began \"{title}\" ({kind}) and finished the first of it."
        ask = "ask how the start landed. Invite a real verdict, good or bad."
    if prog_line:
        ask += (" They are at the beginning: ask whether it grabbed them, never why they stopped. "
                "If episodes are missing from the library, say in passing that there is no more of it yet.")
    return f"{head}{taste}{prog_line}\n\nWrite ONE short message (max 2 sentences): {ask}"
