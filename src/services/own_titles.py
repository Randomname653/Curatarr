"""The owner's own titles close to one under discussion: what they enjoyed and what they left.

The talk about a deletion names these instead of the general taste text, which brought the
same arguments for every title. Closeness is the centred cosine of the stored vectors, as on
the Swipe cards ("because you loved X") but stricter; no model is called.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Optional

from src.database.connection import get_db_session
from src.database.models import PostWatchVerdict, SwipeRating, TasteVectorEntry, WatchHistoryEntry
from src.database.runner import run_read
from src.prompts import deletion as prompts
from src.services import embed_models
from src.services.clock import utc_now
from src.services.swipe import _anchor_keys, corpus_mean, nearest_anchor
from src.services.taste_engine import _is_drop, _series_dropped

logger = logging.getLogger(__name__)

PER_SIDE = 2              # titles named as enjoyed, and as left
STARS_LIKED, STARS_LEFT = 8, 4      # Swipe stars, out of 10


def _stopped_early(db, user_id: int, category: str, now: datetime) -> list:
    """Titles the owner began, never finished and left early, by the rules the taste vector uses."""
    W = WatchHistoryEntry
    series = category in ("show", "anime")
    seen: dict = {}
    for name, key, done, at, long, offset in (
            db.query(W.series_title if series else W.title, W.plex_item_id, W.completed, W.viewed_at,
                     W.duration_ms, W.view_offset_ms)
            .filter(W.user_id == user_id, W.media_type == category)):
        if not name:
            continue
        play = {"completed": done, "viewed_at": at, "duration_ms": long, "view_offset_ms": offset}
        s = seen.setdefault(name, {"eps": set(), "done": 0, "partial": [], "last": None})
        s["eps"].add(key)
        s["done"] += bool(done)
        if not done:
            s["partial"].append(play)
        if at and (s["last"] is None or at > s["last"]):
            s["last"] = at
    if series:
        return [t for t, s in seen.items() if _series_dropped(s, now)]
    return [t for t, s in seen.items() if not s["done"] and s["partial"]
            and all(_is_drop(p, now) for p in s["partial"])]


def known_titles(user_id: int, category: str, now: Optional[datetime] = None) -> tuple[dict, dict]:
    """({title: why it counts as enjoyed}, {title: why as left}). What the owner
    said outranks what the history suggests. Blocking."""
    V, R = PostWatchVerdict, SwipeRating
    now = now or utc_now()
    liked: dict = {}
    left: dict = {}
    with get_db_session() as db:
        for title, verdict in db.query(V.title, V.verdict).filter(V.user_id == user_id, V.category == category):
            if verdict in ("loved", "liked"):
                liked[title] = prompts.OWN_SAID_LIKED
            elif verdict == "not_for_me":
                left[title] = prompts.OWN_SAID_NO
        for title, stars in db.query(R.title, R.stars).filter(
                R.user_id == user_id, R.category == category, R.seen.is_(True), R.stars.isnot(None)):
            if not title or title in liked or title in left:
                continue
            if stars >= STARS_LIKED:
                liked[title] = prompts.own_rated(stars)
            elif stars <= STARS_LEFT:
                left[title] = prompts.own_rated(stars)
        if category != "music":     # a skipped track says nothing about the artist
            for title in _stopped_early(db, user_id, category, now):
                if title not in liked:
                    left.setdefault(title, prompts.OWN_STOPPED)
        row = db.query(TasteVectorEntry.top_titles).filter(TasteVectorEntry.user_id == user_id).first()
    for title in (json.loads(row[0] or "{}").get(category) or []) if row else []:
        if title not in left:
            liked.setdefault(title, prompts.OWN_PLAYED_MOST)
    return liked, left


async def _vectors(ids: list) -> dict:
    from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma
    return await run_chroma(get_chroma_db().get_by_ids, ids)


async def close_titles(proposal) -> str:
    """The block for the talk about ``proposal``, "" when nothing of the owner's is close."""
    try:
        category = proposal.category or "movie"
        liked, left = await run_read(known_titles, proposal.user_id, category)
        itself = proposal.title.lower()
        why = {t: w for t, w in {**liked, **left}.items() if t.lower() != itself}
        keys = await run_read(_anchor_keys, category, list(why)) if why else {}
        mean = await corpus_mean(category) if keys else None
        if mean is None:
            return ""
        own_id = f"{proposal.service}:{proposal.media_id}"
        found = await _vectors([own_id, *keys.values()])
        own = (found.get(own_id) or {}).get("embedding")
        if own is None:
            return ""
        least = await embed_models.athreshold("close_title")

        def nearest(titles) -> list:
            pool = [(t, why[t], (found.get(keys.get(t.lower())) or {}).get("embedding"))
                    for t in titles if t in why]
            pool = [p for p in pool if p[2] is not None]
            named = []
            while len(named) < PER_SIDE and (hit := nearest_anchor(own, pool, mean, min_fit=least)):
                named.append(f"'{hit[0]}' ({hit[1]})")
                pool = [p for p in pool if p[0] != hit[0]]
            return named
        enjoyed, stopped = nearest(liked), nearest(left)
        return prompts.own_titles(enjoyed, stopped) if enjoyed or stopped else ""
    except Exception as e:  # noqa: BLE001 - the talk goes on without a comparison
        logger.warning("[chat] the owner's close titles are unreadable: %s", e)
        return ""
