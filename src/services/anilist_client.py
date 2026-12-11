"""AniList: the shared pacing and backoff state, the by-id fetch, the title
search and the owner's candidate list.

Every AniList caller (the enricher, reception, the wrap-up openings) paces
through ``_anilist_wait`` and reports each answer to ``_anilist_note`` /
``_anilist_status`` so one budget covers them all. ``fetch_anilist_full``
answers ``{}`` only for a dead id; throttles, outages and the 403 "API
switched off" answer are ``TRANSIENT``.
"""
import asyncio
import logging
import time
from typing import Optional

import httpx

from src.services.enrichment_state import TRANSIENT, log_topup_failure
from src.services.http_client import UA, tls_context

logger = logging.getLogger(__name__)

_LOCK_ANILIST: "asyncio.Lock | None" = None  # serialises AniList; _anilist_wait isn't reentrant-safe


def _ensure_lock() -> None:
    """Lazy-init the lock on first use, so importing this module outside an
    event loop stays safe."""
    global _LOCK_ANILIST
    if _LOCK_ANILIST is None:
        _LOCK_ANILIST = asyncio.Lock()


# ── RATE-LIMIT CIRCUIT BREAKER ────────────────────────────────────────────────
# AniList allows 90 req/min. We enforce a 0.75 s floor (~80/min) and honour
# any Retry-After header from 429 responses via a shared module-level backoff.
# The wait function holds ``_LOCK_ANILIST`` so parallel producer workers
# serialise correctly through it.

_anilist_backoff_until: float = 0.0   # monotonic timestamp; 0 = not backed off
_anilist_last_req: float = 0.0        # monotonic timestamp of last request sent
_ANILIST_MIN_INTERVAL: float = 0.75   # seconds between requests


async def _anilist_wait() -> None:
    """Block until AniList is no longer backed off and the minimum interval has passed.

    Held under ``_LOCK_ANILIST`` so concurrent producer workers serialise
    through the throttle: without the lock, N parallel callers could all
    pass the ``since_last < interval`` check at the same time and
    burst-request — triggering the very 429s the throttle exists to avoid.
    """
    _ensure_lock()
    async with _LOCK_ANILIST:
        global _anilist_last_req
        now = time.monotonic()
        # Honour circuit-breaker backoff first
        backoff_wait = _anilist_backoff_until - now
        if backoff_wait > 0:
            logger.info("AniList circuit-breaker: sleeping %.0fs", backoff_wait)
            await asyncio.sleep(backoff_wait)
        # Enforce minimum per-request spacing
        since_last = time.monotonic() - _anilist_last_req
        if since_last < _ANILIST_MIN_INTERVAL:
            await asyncio.sleep(_ANILIST_MIN_INTERVAL - since_last)
        _anilist_last_req = time.monotonic()


def _anilist_note(headers) -> None:
    """Pace by what AniList says on every answer: X-RateLimit-Limit is the
    current per-minute limit (90 on paper, 30 when AniList runs degraded -
    it can say 30 while we pace at 80), X-RateLimit-Remaining
    near zero waits for X-RateLimit-Reset (epoch seconds)."""
    global _ANILIST_MIN_INTERVAL, _anilist_backoff_until
    try:
        limit = int(headers.get("x-ratelimit-limit") or 0)
    except (TypeError, ValueError):
        limit = 0
    if limit > 0:
        _ANILIST_MIN_INTERVAL = max(0.75, 60.0 / limit + 0.05)
    try:
        remaining = int(headers.get("x-ratelimit-remaining"))
    except (TypeError, ValueError):
        return
    if remaining <= 1:
        try:
            wait = float(headers.get("x-ratelimit-reset")) - time.time()
        except (TypeError, ValueError):
            wait = 60.0
        if 0 < wait <= 120:
            _anilist_backoff_until = max(_anilist_backoff_until, time.monotonic() + wait + 1.0)


_anilist_off_until = 0.0     # monotonic: AniList said its API is switched off
_ANILIST_OFF_REST_S = 600


def _anilist_status(r) -> None:
    """AniList answers 403 when it has switched its API off (an outage, per
    its own considerations page). Every title would get the same answer:
    rest ten minutes instead of recording them "not on AniList"."""
    global _anilist_off_until
    if r.status_code == 403:
        if not _anilist_resting():
            logger.warning("AniList answered 403 (API switched off) - resting %d min",
                           _ANILIST_OFF_REST_S // 60)
        _anilist_off_until = time.monotonic() + _ANILIST_OFF_REST_S


def _anilist_resting() -> bool:
    return time.monotonic() < _anilist_off_until


def _anilist_set_backoff(headers) -> float:
    """Parse Retry-After from a 429 response and set the module-level backoff.

    Returns the number of seconds we will wait.
    """
    global _anilist_backoff_until
    raw = headers.get("retry-after") or headers.get("Retry-After") or ""
    try:
        seconds = max(float(raw), 1.0) if raw else 60.0
    except ValueError:
        seconds = 60.0
    seconds += 3.0  # small safety buffer
    _anilist_backoff_until = time.monotonic() + seconds
    logger.warning("AniList 429 — circuit-breaker active for %.0fs", seconds)
    return seconds


ANILIST_QUERY = """
query ($id: Int) {
  Media(id: $id, type: ANIME) {
    id
    title { romaji english native }
    description(asHtml: false)
    genres
    tags { name rank isMediaSpoiler }
    averageScore meanScore popularity
    episodes duration
    startDate { year }
    endDate { year }
    studios(isMain: true) { nodes { name } }
    staff(sort: RELEVANCE) { edges { role node { name { full } } } }
    recommendations(sort: RATING_DESC) { nodes { mediaRecommendation { title { romaji english } } } }
    demographics: tags(sort: RANK_DESC) { name rank category }
  }
}
"""


async def fetch_anilist_full(anilist_id: int) -> dict:
    """Fetch rich AniList data including tags, demographics, staff."""
    if _anilist_resting():
        return TRANSIENT
    try:
        await _anilist_wait()
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            r = await client.post(
                "https://graphql.anilist.co", headers=UA,
                json={"query": ANILIST_QUERY, "variables": {"id": anilist_id}},
            )
            _anilist_note(r.headers)
            _anilist_status(r)
            if r.status_code == 429:
                _anilist_set_backoff(r.headers)
                return TRANSIENT          # throttled — not "no such id"
            if r.status_code == 404:
                return {}                 # AniList's "Not Found.": the id is dead
            if r.status_code != 200:
                return TRANSIENT          # down, switched off (403), a query error (400)
            media = r.json().get("data", {}).get("Media")
            if not media:
                return {}
    except Exception as e:
        log_topup_failure(logger, "[anilist]", anilist_id, e)
        return TRANSIENT

    # AniList can return ``title: null`` on some entries. dict.get
    # with a default only substitutes when the KEY is missing — a present-
    # but-null value passes straight through, so ``media["title"].get(...)``
    # crashed with "'NoneType' object has no attribute 'get'". ``or {}``
    # catches the null case too.
    _mt = media.get("title") or {}
    title = _mt.get("english") or _mt.get("romaji", "")

    # Tags: filter spoilers, keep top 15 by rank
    tags = [
        t["name"] for t in sorted(
            [t for t in (media.get("tags") or []) if not t.get("isMediaSpoiler")],
            key=lambda t: t.get("rank", 0), reverse=True
        )[:15]
    ]

    # Staff: director/series director
    director = None
    for edge in (media.get("staff", {}).get("edges") or []):
        if "Director" in (edge.get("role") or ""):
            director = edge["node"]["name"]["full"]
            break

    # Recommendations
    similar = []
    for node in (media.get("recommendations", {}).get("nodes") or [])[:8]:
        # ``or {}`` (not a .get default) — AniList may send
        # mediaRecommendation: null or title: null on sparse entries.
        rec = node.get("mediaRecommendation") or {}
        t = rec.get("title") or {}
        name = t.get("english") or t.get("romaji", "")
        if name:
            similar.append(name)

    studios = [s["name"] for s in (media.get("studios", {}).get("nodes") or [])]

    return {
        "anilist_id": anilist_id,
        "media_type": "anime",
        "title": title,
        "year": (media.get("startDate") or {}).get("year"),
        "overview": (media.get("description") or "").replace("<br>", "\n")[:1000],
        "genres": media.get("genres", []),
        "tags": tags,
        "director": director,
        "studios": studios,
        # averageScore is AniList's weighted score — it stays null
        # for fresh / niche titles that haven't cleared the confidence
        # threshold yet. meanScore (plain average) is populated earlier, so
        # fall back to it before giving up. Either way it's a real user
        # rating; 0 only if AniList genuinely has neither.
        "rating": (media.get("averageScore") or media.get("meanScore") or 0) / 10,
        # popularity = users with the title on a list. Queried since forever,
        # dropped right here — the anime equivalent of the vote_count gap.
        "anilist_popularity": media.get("popularity"),
        "episodes_total": media.get("episodes"),
        "runtime_min": media.get("duration"),
        "similar_titles": similar,
        "cast": [],
        "keywords": tags,
        "source": "anilist",
    }


ANILIST_SEARCH_QUERY = """
query ($search: String) {
  Page(perPage: 5) {
    media(search: $search, type: ANIME, sort: SEARCH_MATCH) {
      id
      title { romaji english native }
      synonyms
      description(asHtml: false)
      genres
      tags { name rank isMediaSpoiler }
      averageScore meanScore popularity
      episodes duration
      startDate { year }
      studios(isMain: true) { nodes { name } }
      staff(sort: RELEVANCE) { edges { role node { name { full } } } }
      recommendations(sort: RATING_DESC) { nodes { mediaRecommendation { title { romaji english } } } }
    }
  }
}
"""


async def search_anilist_by_title(title: str, year: Optional[int] = None,
                                  rejected=None) -> Optional[dict]:
    """Search AniList by title, iterate up to 5 candidates, return first close
    match (or, when a ``year`` hint is given, the closest-year close match) or
    None. ``rejected``: AniList ids the owner excluded ("Not this one")."""
    from src.services.media_enricher import _titles_close_enough
    rejected = set(rejected or ())
    if _anilist_resting():
        return TRANSIENT
    try:
        await _anilist_wait()
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            r = await client.post(
                "https://graphql.anilist.co", headers=UA,
                json={"query": ANILIST_SEARCH_QUERY, "variables": {"search": title}},
            )
            _anilist_note(r.headers)
            _anilist_status(r)
            if r.status_code == 429:
                wait_s = _anilist_set_backoff(r.headers)
                logger.info("AniList 429 for '%s' — skipping (backed off %.0fs)", title, wait_s)
                return TRANSIENT          # throttled — not "no such title"
            if r.status_code != 200:
                return TRANSIENT          # down, switched off (403), a query error (400)
            media_list = [m for m in (r.json().get("data", {}).get("Page", {}).get("media") or [])
                          if m.get("id") not in rejected]
            if not media_list:
                return None
    except Exception as e:
        log_topup_failure(logger, "[anilist] search", title, e)
        return TRANSIENT

    # Iterate all returned candidates and pick the first one whose title is
    # close enough to the query.  Using a Page query (5 results) instead of
    # a single Media result means we don't blindly accept the top-ranked hit
    # when it doesn't actually match (e.g. a short invented name → an unrelated
    # anime that merely contains it).
    # Collect ALL close-enough candidates, then — when we have a year hint —
    # prefer the one whose start year matches. Without this, the FIRST close
    # title won: "Film B" matched a later spin-off
    # instead of the franchise entry the arr actually holds. Year breaks the tie.
    close = []
    for candidate in media_list:
        # ``or {}`` — a present-but-null "title" would otherwise
        # slip past the .get default and crash on ct.get(...) below.
        ct = candidate.get("title") or {}
        candidate_titles = [
            ct.get("english") or "",
            ct.get("romaji") or "",
            ct.get("native") or "",
        ] + (candidate.get("synonyms") or [])
        if _titles_close_enough(title, candidate_titles):
            close.append(candidate)

    media = None
    if close:
        if year:
            best = min(close, key=lambda c: abs(
                ((c.get("startDate") or {}).get("year") or 9999) - year))
            by = (best.get("startDate") or {}).get("year")
            if by and abs(by - year) <= 2:
                media = best
        if media is None:
            media = close[0]   # no year hint / no year-match → first close title
    found_title = title
    if media:
        ct = media.get("title") or {}
        found_title = ct.get("english") or ct.get("romaji") or title

    if not media:
        logger.debug(
            "AniList search '%s' → no close match in top %d results",
            title, len(media_list),
        )
        return None
    tags = [
        t["name"] for t in sorted(
            [t for t in (media.get("tags") or []) if not t.get("isMediaSpoiler")],
            key=lambda t: t.get("rank", 0), reverse=True
        )[:15]
    ]
    director = None
    for edge in (media.get("staff", {}).get("edges") or []):
        if "Director" in (edge.get("role") or ""):
            director = edge["node"]["name"]["full"]
            break
    similar = []
    for node in (media.get("recommendations", {}).get("nodes") or [])[:8]:
        # ``or {}`` (not a .get default) — AniList may send
        # mediaRecommendation: null or title: null on sparse entries.
        rec = node.get("mediaRecommendation") or {}
        t = rec.get("title") or {}
        name = t.get("english") or t.get("romaji", "")
        if name:
            similar.append(name)
    studios = [s["name"] for s in (media.get("studios", {}).get("nodes") or [])]

    return {
        "anilist_id": media["id"],
        "media_type": "anime",
        "title": found_title,
        "year": (media.get("startDate") or {}).get("year"),
        "overview": (media.get("description") or "").replace("<br>", "\n")[:1000],
        "genres": media.get("genres", []),
        "tags": tags,
        "director": director,
        "studios": studios,
        # averageScore is AniList's weighted score — it stays null
        # for fresh / niche titles that haven't cleared the confidence
        # threshold yet. meanScore (plain average) is populated earlier, so
        # fall back to it before giving up. Either way it's a real user
        # rating; 0 only if AniList genuinely has neither.
        "rating": (media.get("averageScore") or media.get("meanScore") or 0) / 10,
        # Same harvest as fetch_anilist_full — list-adds as engagement mass.
        "anilist_popularity": media.get("popularity"),
        "episodes_total": media.get("episodes"),
        "runtime_min": media.get("duration"),
        "similar_titles": similar,
        "cast": [],
        "keywords": tags,
        "source": "anilist",
    }


async def anilist_candidates(title: str, limit: int = 6) -> list[dict]:
    """Owner-facing candidate list for the match picker — no scoring, the
    owner is the matcher. Same search the resolver uses."""
    if _anilist_resting():
        return []
    try:
        await _anilist_wait()
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            r = await client.post(
                "https://graphql.anilist.co", headers=UA,
                json={"query": ANILIST_SEARCH_QUERY, "variables": {"search": title}},
            )
        _anilist_note(r.headers)
        _anilist_status(r)
        if r.status_code == 429:
            _anilist_set_backoff(r.headers)
        if r.status_code != 200:
            return []
        media = r.json().get("data", {}).get("Page", {}).get("media") or []
    except Exception as e:
        log_topup_failure(logger, "[anilist] candidates", title, e)
        return []
    out = []
    for m in media[:limit]:
        t = m.get("title") or {}
        out.append({
            "kind": "anilist",
            "anilist_id": m.get("id"),
            "title": t.get("english") or t.get("romaji") or "",
            "year": (m.get("startDate") or {}).get("year"),
            "overview": (m.get("description") or "")[:180],
        })
    return out
