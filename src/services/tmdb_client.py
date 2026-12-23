"""TMDB: the API call, its transient errors, the full title profile and the
lookups by title, IMDb id and TheTVDB id.

``_tmdb_get`` answers ``{}`` for a real miss (any 4xx but 429, or no key)
and raises ``TMDBTransientError`` for anything that says nothing about the
title (a refused key, 429, 5xx, a body that is not TMDB's, the network).
``media_enricher`` re-exports every name here for its callers and tests.
"""
import asyncio
import logging
from typing import Optional

import httpx

from src.config import settings
from src.services import key_health
from src.services.enrichment_state import log_topup_failure
from src.services.http_client import UA, tls_context

logger = logging.getLogger(__name__)

# TMDB publishes no rate cap on the free tier; 16 parallel calls stay polite
# even with every enrichment lane running. Created on first use.
_SEM_TMDB: "asyncio.Semaphore | None" = None


def _tmdb_semaphore() -> asyncio.Semaphore:
    global _SEM_TMDB
    if _SEM_TMDB is None:
        _SEM_TMDB = asyncio.Semaphore(16)
    return _SEM_TMDB


# TMDB crew jobs that name the SOURCE of an adaptation, most specific first.
# Order is the priority: "Novel" beats a generic "Story" credit when a title
# carries both.
_SOURCE_JOBS = ("Novel", "Book", "Graphic Novel", "Comic Book", "Short Story",
                "Theatre Play", "Musical", "Original Story", "Story",
                "Characters")


class TMDBTransientError(Exception):
    """Raised by ``_tmdb_get`` for 429 / 5xx / unreadable 200s / network failures.

    A silent ``return {}`` on any non-200 would be indistinguishable
    from a legitimate "TMDB has no record of this title" — the caller
    chain then collapses to ``raw=None`` and the producer writes a
    ``not_found`` sentinel. A short TMDB outage during a bulk run could
    poison thousands of rows with bogus not_found sentinels in minutes.

    Raising on transient errors lets the producer (a) sleep for the
    Retry-After window, (b) skip the item without writing a sentinel —
    the next enrichment run picks it up cleanly when TMDB recovers.

    ``retry_after_s`` carries the server's Retry-After header value when
    present (in seconds), or a sensible default the producer can use.
    """
    def __init__(self, status_code: int, retry_after_s: float = 5.0,
                 path: str = "", body_snippet: str = ""):
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        self.path = path
        self.body_snippet = body_snippet
        super().__init__(f"TMDB {path} → HTTP {status_code} (retry in {retry_after_s}s)")


async def _tmdb_get(client: httpx.AsyncClient, path: str, params: dict = None) -> dict:
    """Single TMDB API call with error handling.

    Returns:
      - ``{}`` only when TMDB_API_KEY isn't configured (caller skips TMDB entirely).
      - ``r.json()`` on HTTP 200 (may be ``{"results": []}`` for a legitimate miss).

    Raises:
      - ``TMDBTransientError`` on 429 (rate-limit), 5xx (server error), a 200
        without a JSON object, or any network-level exception. Caller should
        back off and retry, NOT treat as "title not findable".
      - On 4xx other than 429 (e.g. 404 for a stale movie ID): returns ``{}``.
        That's a real "no data" answer — caller is welcome to write a
        not_found sentinel.
    """
    if not settings.tmdb_key:
        return {}
    p = {"api_key": settings.tmdb_key, "language": "en-US", **(params or {})}
    async with _tmdb_semaphore():
        try:
            r = await client.get(f"https://api.themoviedb.org/3{path}", params=p, headers=UA)
        except Exception as e:
            # Network-level failure (DNS, connection reset, timeout). Always
            # treat as transient — the next run may well succeed.
            raise TMDBTransientError(0, retry_after_s=5.0, path=path,
                                     body_snippet=f"network: {type(e).__name__}: {e}")

    if r.status_code == 200:
        # A filter proxy or a captive portal answers 200 with its own page.
        # TMDB said nothing then, neither about the title nor about the key.
        try:
            data = r.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise TMDBTransientError(200, retry_after_s=5.0, path=path,
                                     body_snippet="not a JSON object: " + r.text[:100])
        await key_health.accepted("tmdb")
        return data

    if r.status_code in (401, 403):
        # TMDB codes 3/7/10/14: an invalid or suspended key (or the long
        # Read Access Token pasted as the key). That says nothing about the
        # title: an empty answer here stamped the whole library "not found".
        # No verdict; the bell says why.
        await key_health.refused("tmdb", f"HTTP {r.status_code}: {r.text[:120]}")
        raise TMDBTransientError(r.status_code, retry_after_s=60.0, path=path,
                                 body_snippet="key refused: " + r.text[:120])

    if r.status_code == 429 or 500 <= r.status_code < 600:
        # Honour Retry-After if present; else back off conservatively.
        # TMDB usually returns it as integer seconds; sometimes HTTP-date,
        # which we don't parse — fall back to 5s in that case.
        ra_raw = r.headers.get("retry-after", "")
        try:
            ra = float(ra_raw) if ra_raw else 5.0
        except (TypeError, ValueError):
            ra = 5.0
        ra = max(1.0, min(ra, 120.0))   # clamp to [1s, 2min] sane window
        raise TMDBTransientError(r.status_code, retry_after_s=ra, path=path,
                                 body_snippet=r.text[:120])

    # 404 (code 34) or another 4xx - a real "not found" / "bad request".
    # Caller can interpret an empty result as "TMDB really doesn't have this".
    return {}


# How long a tvdb -> tmdb mapping stays cached. The mapping is a fact about
# two catalogue entries, not about the file, so it is stable for a long time;
# a month keeps the nightly walk down to one lookup per series per month.
_TVDB2TMDB_TTL_DAYS = 30


async def authoritative_tv_tmdb_id(tvdb_id, tmdb_id=None, *, cache=None):
    """Return the TMDB id that TMDB itself maps ``tvdb_id`` to.

    Sonarr is TVDB-native: its ``tmdbId`` is a hand-maintained cross-reference
    living on TheTVDB's side, and it is sometimes simply mistyped. A ``tmdbId`` one number short of the correct
    entry points at an unrelated show: every lookup returns its plot, which
    is cached under the real title's keys, and the curator can then propose
    deleting the title *because* the plot on file contradicts its own genre.

    ``/find?external_source=tvdb_id`` reads the cross-reference stored on the
    TMDB entry itself. For nearly all series the two agree, a few have no mapping,
    and in a disagreement the /find answer is the right
    work — many of the wrong arr ids are literal truncations of the
    correct one (a number missing at the end). So when the two disagree,
    TMDB wins.

    Falls back to ``tmdb_id`` unchanged when there is no mapping, no API key,
    or the lookup fails: a TMDB outage must never silently re-point an entry.
    An owner pin outranks this — callers skip the check when the id is pinned.
    """
    try:
        tvdb = int(tvdb_id or 0)
    except (TypeError, ValueError):
        tvdb = 0
    if not tvdb or not settings.tmdb_key:
        return tmdb_id

    from src.services.media_enricher import _with_handle

    ck = f"tvdb2tmdb:{tvdb}"
    hit = await asyncio.to_thread(_with_handle, cache, lambda c: c.get_cache(ck))
    if hit:
        return (hit.get("response") or {}).get("tmdb_id") or tmdb_id
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            data = await _tmdb_get(client, f"/find/{tvdb}",
                                   {"external_source": "tvdb_id"})
    except Exception as e:
        # Transient by contract: the lookup deferred for now — do NOT
        # cache, do NOT re-point.
        log_topup_failure(logger, "[enricher] tvdb->tmdb", tvdb, e)
        return tmdb_id
    results = (data or {}).get("tv_results") or []
    found = results[0].get("id") if results else None

    def _remember(cache):
        cache.set_cache(ck, {"tmdb_id": found}, days=_TVDB2TMDB_TTL_DAYS)

    await asyncio.to_thread(_with_handle, cache, _remember)
    if not found:
        return tmdb_id
    try:
        disagrees = tmdb_id and int(tmdb_id) != int(found)
    except (TypeError, ValueError):
        disagrees = False
    if disagrees:
        logger.warning(
            "[enricher] arr tmdb_id %s contradicts TMDB's own tvdb %s "
            "mapping (-> %s %r) — trusting TMDB",
            tmdb_id, tvdb, found, (results[0].get("name") or "")[:60])
    return found


# TMDB crew jobs the credits index keeps, by the role it files them under.
_CREDIT_JOBS = {"Director": "director", "Screenplay": "writer", "Writer": "writer",
                "Teleplay": "writer", "Story": "writer",
                "Original Music Composer": "composer", "Music": "composer",
                **{j: "author" for j in ("Novel", "Book", "Graphic Novel", "Comic Book",
                                         "Short Story", "Theatre Play")}}
_CREDIT_CAST = 15


async def fetch_tmdb_full(tmdb_id: int, media_type: str = "movie") -> dict:
    """
    Fetch everything TMDB knows about a title in parallel:
    - Main details (plot, runtime, genres, rating, year)
    - Credits (top cast + director)
    - Keywords / tags
    - Similar titles
    - Videos (trailer available?)
    - External IDs (IMDb)
    """
    endpoint = "movie" if media_type in ("movie", "radarr") else "tv"

    # One call instead of four: TMDB appends up to 20 sub-requests to a
    # details call, and the answer is whole - four parallel calls could
    # leave a profile without its credits for 90 days when one of them
    # failed.
    async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
        details = await _tmdb_get(client, f"/{endpoint}/{tmdb_id}",
                                  {"append_to_response": "credits,keywords,external_ids"})

    if not details:
        return {}
    credits = details.pop("credits", None) or {}
    keywords = details.pop("keywords", None) or {}
    ext_ids = details.pop("external_ids", None) or {}

    # Extract cast (top 8) and director
    cast = []
    director = None
    crew = credits.get("crew", [])
    for member in credits.get("cast", [])[:8]:
        cast.append(member.get("name", ""))
    for member in crew:
        if member.get("job") == "Director":
            director = member.get("name")
            break
    # For TV: creator instead of director
    if not director and endpoint == "tv":
        creators = details.get("created_by", [])
        if creators:
            director = creators[0].get("name")

    # Source material. TMDB files the novelist / playwright under their own
    # crew job; the flat `writer` field only carries the screenwriter.
    # For an adaptation the source author is the strongest pedigree signal
    # there is — a novelist's adaptation is not "a thriller by whoever
    # wrote the screenplay". The keyword "based on novel or book" says an
    # adaptation exists without saying whose.
    by_job = {}
    for member in crew:
        job = (member.get("job") or "").strip()
        if job in _SOURCE_JOBS and member.get("name"):
            by_job.setdefault(job, member["name"])
    source_author = source_kind = None
    for job in _SOURCE_JOBS:            # in priority order, not crew order
        if job in by_job:
            source_author, source_kind = by_job[job], job
            break

    # The same credits and details, kept with ids for the credits index
    # (services/credits_index): directors, writers, creators, the composer,
    # the billed cast, production companies, networks and the collection
    # — the same payload as the flat fields above.
    people = []
    for member in crew:
        role = _CREDIT_JOBS.get((member.get("job") or "").strip())
        if role and member.get("name"):
            people.append({"role": role, "id": member.get("id"), "name": member["name"]})
    for c in details.get("created_by") or []:
        if c.get("name"):
            people.append({"role": "creator", "id": c.get("id"), "name": c["name"]})
    for i, member in enumerate(credits.get("cast", [])[:_CREDIT_CAST]):
        if member.get("name"):
            people.append({"role": "cast", "id": member.get("id"), "name": member["name"],
                           "ord": i, "character": (member.get("character") or "")[:200] or None})
    companies = [{"kind": "production", "id": c.get("id"), "name": c["name"]}
                 for c in details.get("production_companies") or [] if c.get("name")]
    companies += [{"kind": "network", "id": n.get("id"), "name": n["name"]}
                  for n in details.get("networks") or [] if n.get("name")]
    coll = details.get("belongs_to_collection") or None
    collection = ({"id": coll.get("id"), "name": coll.get("name")}
                  if isinstance(coll, dict) and coll.get("name") else None)

    # Keywords / tags
    kw_list = keywords.get("keywords") or keywords.get("results", [])
    keyword_names = [k.get("name", "") for k in kw_list[:20]]

    # Genres
    genres = [g.get("name", "") for g in details.get("genres", [])]

    # Year
    date_str = details.get("release_date") or details.get("first_air_date") or ""
    year = int(date_str[:4]) if date_str[:4].isdigit() else None

    # Rating
    vote_avg = details.get("vote_average")
    vote_count = details.get("vote_count")

    # Runtime
    runtime = details.get("runtime") or (
        details.get("episode_run_time", [None])[0]
        if details.get("episode_run_time") else None
    )

    # Seasons (TV)
    seasons = details.get("number_of_seasons")
    episodes = details.get("number_of_episodes")

    return {
        "tmdb_id": tmdb_id,
        "media_type": media_type,
        "title": details.get("title") or details.get("name", ""),
        "original_title": details.get("original_title") or details.get("original_name", ""),
        "year": year,
        "overview": details.get("overview", ""),
        "genres": genres,
        "cast": cast,
        "director": director,
        "source_author": source_author,
        "source_kind": source_kind,
        "credits": people,
        "companies": companies,
        "collection": collection,
        "keywords": keyword_names,
        "rating": vote_avg,
        "vote_count": vote_count,
        "runtime_min": runtime,
        "seasons": seasons,
        "episodes_total": episodes,
        "imdb_id": ext_ids.get("imdb_id"),
        "original_language": details.get("original_language"),
        "tagline": details.get("tagline", ""),
        # production_countries (movies) / origin_country (TV) ride the same
        # paid-for payload — fills `country` for TMDB-only titles.
        "country": ", ".join(
            [c.get("name", "") for c in details.get("production_countries", [])
             if c.get("name")]
            or [str(c) for c in details.get("origin_country", []) if c]
        ) or None,
        "source": "tmdb",
    }


async def _tmdb_search_and_fetch(
    title: str,
    endpoint: str,
    year: Optional[int] = None,
    rejected=None,
) -> Optional[dict]:
    """Search TMDB by title (with optional year hint) and fetch full details.
    ``rejected``: TMDB ids the owner excluded ("Not this one") — never picked.

    The ``year`` hint disambiguates same-name titles released in different
    years (e.g. two films both called *Film B*, a recent sci-fi and an
    older drama). When set, we ask TMDB to filter
    by primary release year first; if that returns nothing, we fall back to
    the unfiltered search and prefer the result whose release year matches
    the hint.
    """
    if not settings.tmdb_key:
        return None
    from src.services.media_enricher import _titles_close_enough

    params: dict = {"query": title}
    if year:
        # TMDB uses different param names per endpoint
        params["year" if endpoint == "movie" else "first_air_date_year"] = year

    async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
        r = await _tmdb_get(client, f"/search/{endpoint}", params)
    results = r.get("results", [])

    # Year-filtered search came back empty? Retry without the year filter and
    # prefer year-matching candidates manually.
    if not results and year:
        logger.debug("TMDB search '%s' year=%d → 0 results, retrying without year",
                     title, year)
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            r = await _tmdb_get(client, f"/search/{endpoint}", {"query": title})
        results = r.get("results", [])

    if rejected:
        results = [res for res in results if res.get("id") not in set(rejected)]
    if not results:
        return None

    # Find best-matching result rather than blindly taking the first
    title_key = "title" if endpoint == "movie" else "name"
    alt_key = "original_title" if endpoint == "movie" else "original_name"
    date_key = "release_date" if endpoint == "movie" else "first_air_date"

    def _result_year(res: dict) -> Optional[int]:
        d = (res.get(date_key) or "")[:4]
        return int(d) if d.isdigit() else None

    # Pass 1: prefer a year-matching candidate when we have a hint
    found_id = None
    if year:
        for result in results[:5]:
            candidates = [result.get(title_key, ""), result.get(alt_key, "")]
            if _titles_close_enough(title, candidates) and _result_year(result) == year:
                found_id = result.get("id")
                logger.info("TMDB '%s' → year-exact match id=%s (%d)",
                            title, found_id, year)
                break

    # Pass 2: best title match regardless of year
    if not found_id:
        for result in results[:5]:
            candidates = [result.get(title_key, ""), result.get(alt_key, "")]
            if _titles_close_enough(title, candidates):
                found_id = result.get("id")
                if year and _result_year(result) and _result_year(result) != year:
                    logger.warning(
                        "TMDB '%s' → title match id=%s but year mismatch "
                        "(hint=%d, found=%d) — using anyway",
                        title, found_id, year, _result_year(result),
                    )
                break

    if not found_id:
        logger.debug("TMDB search '%s' → no close match in top 5 results, skipping", title)
        return None

    media_type = "movie" if endpoint == "movie" else "tv"
    return await fetch_tmdb_full(found_id, media_type)


async def _tmdb_fetch_by_external_id(imdb_id: str, media_type: str) -> Optional[dict]:
    """Fetch TMDB item using an external IMDb ID — more reliable than title search."""
    if not settings.tmdb_key or not imdb_id:
        return None
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            r = await _tmdb_get(client, f"/find/{imdb_id}",
                                {"external_source": "imdb_id"})
        results = (
            r.get("movie_results", []) if media_type == "movie"
            else r.get("tv_results", [])
        )
        if not results:
            # Try the other type
            results = r.get("tv_results", []) if media_type == "movie" else r.get("movie_results", [])
        if not results:
            return None
        found_id = results[0].get("id")
        fetch_type = "movie" if media_type == "movie" else "tv"
        return await fetch_tmdb_full(found_id, fetch_type)
    except Exception as e:
        log_topup_failure(logger, "[tmdb] external-id", imdb_id, e)
        return None
