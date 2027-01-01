"""Recommendation memory: what has the user *seen* and what do they *own*.

The shared truth layer behind the two recommendation lanes. Before this,
the discovery path leaked already-watched / already-owned titles: its
only guard was a soft prompt line truncated to the first 15 watched titles
(`list(watched)[:15]`) — useless against a long history, and ignorable by
the model anyway. There was no
owned-awareness at all.

This module replaces that with two **complete** indices and a **hard,
deterministic** classifier:

* ``seen_index``  — everything the user has played (full watch_history, not
  capped): a set of normalised titles PLUS the set of TMDB ids. Same source
  as :mod:`src.services.watch_status` (the Plex-synced ``watch_history``),
  but shaped for fast bulk membership instead of per-title status dicts.
* ``owned_index`` — everything in the ARR libraries (Radarr/Sonarr/Lidarr):
  normalised titles PLUS tmdb_id PLUS tvdb_id.
* ``classify`` / ``partition`` — label each candidate ``seen`` / ``owned`` /
  ``new`` by matching on a stable id first (tmdb_id/tvdb_id — survives any
  title spelling) and a normalised title second (catches LLM-suggested
  titles, which carry no id).

The library lane keeps only ``new`` relative to ``seen`` (owned-but-unwatched);
the discovery lane keeps only ``new`` relative to ``seen`` ∪ ``owned``
(genuinely new to acquire). Either way a watched title can no longer surface.
"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger("curatarr")

# Trailing disambiguator year in PARENTHESES only — "Film B (2014)" →
# "Film B". Deliberately NOT a bare trailing year: "Film C 2100"
# and "Anime D" → "Anime D 2019"-style real titles must survive intact, and a
# bare-year strip would collapse "Film C 2100" onto "Film C".
_PAREN_YEAR_RE = re.compile(r"\s*\((?:19|20)\d{2}\)\s*$")
_NON_WORD_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WS_RE = re.compile(r"\s+")


def normalize_title(title) -> str:
    """Canonicalise a title for cross-source matching.

    lowercase · strip a trailing "(YYYY)" · punctuation → space · collapse
    whitespace. So "Film B", "film b", "Film B (2014)" and
    "Film-B" all collapse to ``"film b"``.

    Intentionally conservative: no leading-article stripping (would risk
    merging distinct titles like "The Thing" vs "Thing"), no bare-year
    stripping (see ``_PAREN_YEAR_RE``). The goal is to absorb formatting
    drift between Plex/ARR/LLM, not to fuzzy-match different works together.
    """
    if not title:
        return ""
    s = str(title).strip().lower()
    s = _PAREN_YEAR_RE.sub("", s)
    s = _NON_WORD_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s).strip()
    return s


def _as_int(val):
    """Coerce an id to a positive int, or None. ARR/TMDB ids arrive as int,
    str, "", 0, or None depending on the source."""
    if val in (None, "", 0, "0"):
        return None
    try:
        n = int(val)
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def seen_index(user_id: int, category: str | None = None) -> dict:
    """Full watched/listened memory for the user as fast membership sets.

    Returns ``{"titles": set[str], "tmdb_ids": set[int]}`` — every play in
    ``watch_history`` (optionally scoped to one ``media_type``), NOT capped.
    Both the item title and the series title are folded into ``titles``
    (normalised). Of a music row only the artist (``series_title``): its
    title is a song, and artists share names with songs.

    ``media_type`` values in the table are exactly the recommendation
    categories — ``movie`` / ``show`` / ``anime`` / ``music`` — so the
    optional ``category`` filter lines up 1:1.
    """
    titles: set[str] = set()
    tmdb_ids: set[int] = set()
    if not user_id:
        return {"titles": titles, "tmdb_ids": tmdb_ids}

    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry
    try:
        with get_db_session() as db:
            q = db.query(
                WatchHistoryEntry.title,
                WatchHistoryEntry.series_title,
                WatchHistoryEntry.tmdb_id,
                WatchHistoryEntry.media_type,
            ).filter(WatchHistoryEntry.user_id == user_id)
            if category:
                q = q.filter(WatchHistoryEntry.media_type == category)
            for title, series_title, tmdb_id, media_type in q.all():
                for t in ((series_title,) if media_type == "music" else (title, series_title)):
                    n = normalize_title(t)
                    if n:
                        titles.add(n)
                tid = _as_int(tmdb_id)
                if tid:
                    tmdb_ids.add(tid)
    except Exception as e:
        # An empty index here disables discovery's "never pitch what was
        # already watched" guarantee for the whole run — not a DEBUG event.
        logger.warning("[memory] seen_index failed — watched titles unguarded: %r",
                       e, exc_info=True)

    return {"titles": titles, "tmdb_ids": tmdb_ids}


class OwnedUnread(Exception):
    """What the user owns could not be read, which is not "owns nothing"."""


async def owned_index(category: str) -> dict:
    """Everything the user already owns, from the live ARR libraries.

    Returns ``{"titles": set[str], "tmdb_ids": set[int], "tvdb_ids": set[int]}``.
    Reuses the cached ``fetch_arr_candidates`` (5-min TTL, stale-on-
    error) so this adds no extra ARR load on a warm cache. Imported lazily to
    avoid the ``engine → library_memory → router → engine`` import cycle.

    Raises ``OwnedUnread`` when the ARR gave no listing: with an empty index
    discovery would pitch what is already in the library.
    """
    titles: set[str] = set()
    tmdb_ids: set[int] = set()
    tvdb_ids: set[int] = set()
    try:
        from src.services.deletion_candidates import fetch_arr_candidates, listing_unread
        items = await fetch_arr_candidates(category)
        unread = not items and listing_unread(category)
    except Exception as e:
        logger.warning("[memory] owned_index fetch failed: %r", e, exc_info=True)
        raise OwnedUnread(category) from e
    if unread:
        raise OwnedUnread(category)

    for it in items or []:
        n = normalize_title(it.get("title"))
        if n:
            titles.add(n)
        tid = _as_int(it.get("tmdb_id"))
        if tid:
            tmdb_ids.add(tid)
        vid = _as_int(it.get("tvdb_id"))
        if vid:
            tvdb_ids.add(vid)
    return {"titles": titles, "tmdb_ids": tmdb_ids, "tvdb_ids": tvdb_ids}


# Proposal statuses that mean the owner chose to remove the title: executed,
# or sent with the outcome unknown (limbo). Either way discovery must not
# pitch it straight back for re-acquisition.
_REMOVED_STATUSES = ("deleted", "limbo")


def removed_index(user_id: int, category: str | None = None,
                  disliked_titles=()) -> dict:
    """Titles the owner has turned away — deleted through Curatarr, plus the
    taste blob's ``disliked_titles`` — in ``seen_index``'s shape. Deleted
    titles are usually UNWATCHED (that is why they went), so neither the
    seen nor the owned index caught them and discovery could re-pitch them.
    A title re-acquired since is owned again and lands in that bucket first."""
    titles: set[str] = {n for n in (normalize_title(t) for t in disliked_titles or ()) if n}
    tmdb_ids: set[int] = set()
    tvdb_ids: set[int] = set()
    if not user_id:
        return {"titles": titles, "tmdb_ids": tmdb_ids, "tvdb_ids": tvdb_ids}
    from src.database.connection import get_db_session
    from src.database.models import DeletionProposal
    try:
        with get_db_session() as db:
            q = db.query(DeletionProposal.title, DeletionProposal.tmdb_id,
                         DeletionProposal.tvdb_id).filter(
                DeletionProposal.user_id == user_id,
                DeletionProposal.status.in_(_REMOVED_STATUSES))
            if category:
                q = q.filter((DeletionProposal.category == category)
                             | (DeletionProposal.category.is_(None)))
            for title, tmdb_id, tvdb_id in q.all():
                n = normalize_title(title)
                if n:
                    titles.add(n)
                if _as_int(tmdb_id):
                    tmdb_ids.add(_as_int(tmdb_id))
                if _as_int(tvdb_id):
                    tvdb_ids.add(_as_int(tvdb_id))
    except Exception as e:
        # Deleted titles would be re-pitched for re-acquisition.
        logger.warning("[memory] removed_index failed — removed titles unguarded: %r",
                       e, exc_info=True)
    return {"titles": titles, "tmdb_ids": tmdb_ids, "tvdb_ids": tvdb_ids}


def _matches(item, index: dict) -> bool:
    """True if ``item`` (a rec/ARR dict) is present in ``index``.

    Id match first (tmdb_id, then tvdb_id) — survives any title spelling;
    normalised-title match second — the only signal available for an
    LLM-suggested title (which carries no id).
    """
    if not index:
        return False
    tid = _as_int(item.get("tmdb_id"))
    if tid and tid in index.get("tmdb_ids", ()):
        return True
    vid = _as_int(item.get("tvdb_id"))
    if vid and vid in index.get("tvdb_ids", ()):
        return True
    n = normalize_title(item.get("title"))
    if n and n in index.get("titles", ()):
        return True
    return False


def is_seen(item, seen: dict) -> bool:
    """Has the user already watched/listened to this item? Used by the
    library lane to drop watched items from the owned candidate pool."""
    return _matches(item, seen)


def classify(item, seen: dict, owned: dict, removed: dict | None = None) -> str:
    """Label one candidate: ``"seen"`` › ``"owned"`` › ``"removed"`` ›
    ``"new"`` (in that precedence — seen wins over owned because a watched
    title is the strongest "don't surface this" signal even though the user
    also owns it; ``removed`` is what the owner deleted or disliked)."""
    if _matches(item, seen):
        return "seen"
    if _matches(item, owned):
        return "owned"
    if _matches(item, removed or {}):
        return "removed"
    return "new"


def partition(recs: list, seen: dict, owned: dict | None = None,
              removed: dict | None = None) -> dict:
    """Split a list of recs into ``{"seen", "owned", "removed", "new"}`` lists.

    Each rec is annotated in place with ``rec["provenance"]`` = its bucket, so
    the surviving recs carry their own label for the UI ("woher kommt das").
    ``owned`` defaults to empty → everything is just ``seen`` vs ``new``
    (the library lane only cares about the watched filter).
    """
    owned = owned or {}
    out = {"seen": [], "owned": [], "removed": [], "new": []}
    for r in recs or []:
        bucket = classify(r, seen, owned, removed)
        r["provenance"] = bucket
        out[bucket].append(r)
    return out
