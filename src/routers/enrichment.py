"""
Curatarr - Enrichment Router

Category-specific metadata enrichment with progress tracking.
"""

import asyncio
import json
import logging
import time
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from pydantic import BaseModel, Field

from src.config import settings
from src.database.connection import get_db_session
from src.database.runner import run_read, run_write
from src.database.models import User, WatchHistoryEntry, EnrichmentStatus
from src.routers.auth import get_current_user, require_admin
from src.services.app_state import get_state, set_state

logger = logging.getLogger(__name__)
from src.services.task_monitor import task_monitor
from src.services.activity import fmt_list
from src.services.i18n import UserError, num, spec, error_of
from src.services.ttl_memo import ttl_response
from src.services import enrichment_state as _ES
from src.services.http_client import tls_context
router = APIRouter()

CATEGORIES = ["music", "movie", "show", "anime"]




class EnrichRequest(BaseModel):
    categories: list = []       # empty = all
    source: str = "watch_history"  # watch_history / arr / both / (legacy: all)
    limit: Optional[int] = None    # None = no limit
    force: bool = False            # True = re-enrich even if already done (clears cache first)
    # Phase 2 #38b: fast-only fetch mode. Skips slow sources at fetch
    # time (MB for music, Jikan for anime, TMDB/OMDb supplements for
    # movie/show). Items land as fetch_tier='fast' + provisional=True
    # and the source-upgrade scheduler (#41) promotes them later.
    # Trade-off: thinner data per item BUT massively faster bulk pass
    # (music's MB 1-req/sec → Last.fm 5-req/sec is the headline gain).
    fast_only: bool = False
    # Phase 2 #41: explicit item targeting for the source-upgrade
    # scheduler. When set, the producer skips watch_history + ARR
    # collect entirely and builds pitems straight from these keys via
    # EnrichmentStatus + MediaIdentity. ``categories`` / ``source`` /
    # ``limit`` are ignored. Used by the hourly upgrade job to promote
    # provisional rows; no UI surface (yet).
    specific_plex_rating_keys: Optional[List[str]] = None


@router.get("/overview")
@ttl_response(10, shared=True)   # library-wide counts, identical for every user
async def enrichment_overview(user: User = Depends(get_current_user)):
    """The consolidated Knowledge-Base truth (see services/kb_overview.py):
    one denominator per category, states derived from the JOIN of status
    flags + live cache entries + vector ids, watch-history as its own
    section, plus Wikipedia/OMDb coverage, music pipeline and storage."""
    from src.services.kb_overview import build_overview
    return await build_overview()


@router.get("/custodian")
@ttl_response(10, shared=True)   # one maintenance state for the install
def custodian_status_endpoint(user: User = Depends(get_current_user)):
    """Debt-based maintenance state: last tick report + per-task due list."""
    from src.services.data_custodian import custodian_status
    return custodian_status()


@router.post("/custodian/run")
def custodian_run(
    background_tasks: BackgroundTasks,
    deep: bool = True,
    user: User = Depends(get_current_user),
):
    """Force a full maintenance cycle NOW (ignores cadences; deep = catch-up
    budgets). The one button that replaced the old zoo of specialized ones."""
    from src.services.data_custodian import custodian_tick, queues_busy
    busy = queues_busy()
    if all(busy.values()):
        return {"status": "already_running"}
    # wait=False: the background task only STARTS the idle queue(s); a model
    # run can take hours and must not hold the request's background slot.
    background_tasks.add_task(custodian_tick, first_tick=False, force=True, deep=deep, wait=False)
    return {"status": "started", "deep": deep, "busy": [q for q, b in busy.items() if b]}


@router.post("/custodian/sprint")
def custodian_sprint(
    background_tasks: BackgroundTasks,
    hours: float = 10.0,
    user: User = Depends(get_current_user),
):
    """Keep working: until now + ``hours`` the custodian looks for due work
    every two minutes with the deep budgets and keeps the PC from
    idle-sleeping; 0 stops. It also ends by itself once nothing is left."""
    from src.services.data_custodian import custodian_sprint_tick, set_sprint, sprint_status
    until = set_sprint(hours)
    if until:
        background_tasks.add_task(custodian_sprint_tick)
    return {"until": until.isoformat() if until else None, "awake": sprint_status()["awake"]}


@router.get("/status")
# Per user: the "watched titles enriched" numbers count the caller's own
# history (keyed on quick alone, one member saw another's for 10 s).
@ttl_response(10, key=lambda **kw: (kw["user"].id, bool(kw.get("quick"))))
async def enrichment_status(
    user: User = Depends(get_current_user),
    quick: bool = False,
):
    """Return enrichment progress per category. quick=true skips live ARR API calls."""
    from sqlalchemy import func as _func

    from sqlalchemy import case as _case

    user_id = user.id

    # Its own session in a worker: the non-quick path awaits the arrs, so
    # none of this may run on the event loop.
    def _count():
        with get_db_session() as db:
            # One grouped query for every category instead of two per category
            # (#106). total_raw is the row count, shown as "X plays tracked".
            # total_unique is a DISTINCT count on the canonical title — series_title
            # for shows / anime / music, title for movies — and it must stay one:
            # Pass 91a found the movie branch counting rows, so a user who re-watched
            # films read "6 pending" with one title actually unenriched, because the
            # downstream not_enriched = total_unique - enriched math ran on plays.
            # COUNT(DISTINCT …) ignores NULLs, so the old series_title IS NOT NULL
            # filter is implied.
            stats_query = db.query(
                WatchHistoryEntry.media_type,
                _func.count(WatchHistoryEntry.id).label("total_raw"),
                _func.count(_func.distinct(
                    _case(
                        ((WatchHistoryEntry.media_type == "movie", WatchHistoryEntry.title)),
                        else_=WatchHistoryEntry.series_title
                    )
                )).label("total_unique")
            ).filter(
                WatchHistoryEntry.user_id == user_id,
                WatchHistoryEntry.media_type.in_(CATEGORIES)
            ).group_by(WatchHistoryEntry.media_type).all()

            stats_by_cat = {
                row.media_type: {"total_raw": row.total_raw, "total_unique": row.total_unique}
                for row in stats_query
            }

            result = {}
            for cat in CATEGORIES:
                cat_stats = stats_by_cat.get(cat, {"total_raw": 0, "total_unique": 0})
                total_unique = cat_stats["total_unique"]
                total_raw = cat_stats["total_raw"]

                # canonical_col: the WatchHistoryEntry column that maps to EnrichmentStatus.title
                if cat in ("show", "anime", "music"):
                    # series/artist-level: canonical = series_title (artist name for music)
                    # Subquery: canonical titles this user has in their history
                    user_titles_sq = db.query(
                        _func.distinct(WatchHistoryEntry.series_title)
                    ).filter(
                        WatchHistoryEntry.user_id == user_id,
                        WatchHistoryEntry.media_type == cat,
                        WatchHistoryEntry.series_title != None,
                    ).scalar_subquery()
                else:
                    # movie: canonical = title
                    user_titles_sq = db.query(
                        _func.distinct(WatchHistoryEntry.title)
                    ).filter(
                        WatchHistoryEntry.user_id == user_id,
                        WatchHistoryEntry.media_type == cat,
                    ).scalar_subquery()

                # Count only titles this user actually has in their watch history
                enriched = db.query(
                    _func.count(_func.distinct(EnrichmentStatus.title))
                ).filter(
                    EnrichmentStatus.media_category == cat,
                    EnrichmentStatus.enriched == True,
                    EnrichmentStatus.title.in_(user_titles_sq),
                ).scalar() or 0

                vector_ready = db.query(
                    _func.count(_func.distinct(EnrichmentStatus.title))
                ).filter(
                    EnrichmentStatus.media_category == cat,
                    EnrichmentStatus.vector_ready == True,
                    EnrichmentStatus.title.in_(user_titles_sq),
                ).scalar() or 0

                result[cat] = {
                    "total_in_history": total_raw,
                    "total_unique": total_unique,
                    "enriched": enriched,
                    "not_enriched": max(0, total_unique - enriched),
                    "vector_ready": vector_ready,
                    # Clamp: a reclassified title (EnrichmentStatus.media_category moved
                    # to anime while WatchHistoryEntry.media_type stays show) can put the
                    # enriched count above this category's watch-history denominator.
                    "pct": min(100, round(100 * enriched / max(total_unique, 1))),
                    "unit": "series" if cat in ("show","anime") else "artists" if cat=="music" else "items",
                }
        return result

    result = await run_read(_count)

    if quick:
        import json as _json
        from src.services.app_state import get_state as _gs
        cached_raw = await run_read(_gs, "arr_counts_cache")
        arr_counts = _json.loads(cached_raw) if cached_raw else {}
    else:
        arr_counts = await _get_arr_counts()

    last_run = await run_read(get_state, "last_enrichment_at")
    return {
        "categories": result,
        "arr": arr_counts,
        "last_run": last_run,
        "running": await run_read(get_state, "enrichment_running") == "1",
    }


def _history_dedupe_key(cat: str, series_title, title) -> Optional[str]:
    """The enrichment run's one-per-title key (the dedupe step), or None for
    a row it drops: an episode or track with no series/artist, a movie with
    no title."""
    if cat in ("show", "anime", "music"):
        if not series_title:
            return None
        return f"{cat}:{series_title.lower().strip()}"
    if not title:
        return None
    return f"movie:{title.lower().strip()}"


_ARR_PREFIXES = ("radarr:", "sonarr:", "lidarr:")


def _twin_of_watched(item: dict, watch_keys: set) -> bool:
    """Whether an arr item is left out of a run because a watched title
    stands in for it. Only music: there the played artist IS the profile.
    A film or series from Radarr or Sonarr always runs under its own key.
    The plain name check left out films and series for good: a remake
    behind the original of the same name, a series behind a film of its
    name (the check knew no category), a watched series' Sonarr entry,
    whose row then sat at "queued" forever.
    A twin that has its profile already is a cache hit, no second polish."""
    if item.get("media_type") != "music":
        return False
    key = (item.get("series_title") or item.get("title") or "").lower().strip()
    return not key or key in watch_keys


def _run_dedupe_key(item: dict) -> Optional[str]:
    """One run, one item per work. An arr item is its own work (its arr id);
    a watched or library film goes by its TMDB id, else its name; series
    and artists by their name, per category. None drops the item."""
    cat = item["media_type"]
    prk = str(item.get("plex_rating_key") or "")
    if cat != "music" and prk.startswith(_ARR_PREFIXES):
        return prk
    if cat in ("show", "anime", "music"):
        st = item.get("series_title")
        return f"{cat}:{st.lower().strip()}" if st else None
    if item.get("tmdb_id"):
        return f"movie:tmdb:{item['tmdb_id']}"
    title = item.get("title")
    return f"movie:{title.lower().strip()}" if title else None


# A music "artist" from Plex's track tags that is really a credit line
# ("A & B", "A feat. B", "A x B", "A vs. B", "A, B", "A presents B") or a
# stray tag with no letters ("00", ".dev"). Only consulted AFTER the full
# name missed: "Artist ED" is found as itself first.
from src.services.music_credits import looks_like_credit as _looks_like_credit  # noqa: E402


def _source_answered(raw: Optional[dict]) -> bool:
    """Whether a miss came with a source that answered "ok": it found the
    entity, just nothing usable. That is no evidence of an outage."""
    state = (raw or {}).get("_sources_state") or {}
    return any(isinstance(st, dict) and st.get("status") == "ok"
               for k, st in state.items() if not str(k).startswith("_"))


def _collect_history_items(user_id: int, categories: list) -> tuple:
    """(items, watch_keys): one pitem per title from the user's watch history,
    plus the lower-cased (series_title or title) of EVERY row for the arr
    merge. Blocking: run it on a worker thread.

    This used to load every play as an ORM entity (hundreds of thousands
    on a large music history) before the dedupe collapsed them to the titles:
    a 500 MB spike on every enrichment cycle. Columns are streamed and the
    one-per-title rule is applied while reading, so only the titles are kept."""
    items: list = []
    watch_keys: set = set()
    seen: set = set()
    W = WatchHistoryEntry
    with get_db_session() as db:
        for cat in categories:
            q = (db.query(W.plex_item_id, W.title, W.series_title, W.tmdb_id)
                 .filter(W.user_id == user_id, W.media_type == cat)
                 .execution_options(yield_per=2000))
            for plex_item_id, title, series_title, tmdb_id in q:
                wk = (series_title or title or "")
                if wk:
                    watch_keys.add(wk.lower().strip())
                key = _history_dedupe_key(cat, series_title, title)
                if key is None or key in seen:
                    continue
                seen.add(key)
                items.append({
                    "plex_rating_key": plex_item_id,
                    "title": title,
                    "series_title": series_title,
                    "media_type": cat,
                    "tmdb_id": tmdb_id,
                    "tvdb_id": None,
                    "imdb_id": None,
                    "source": "watch_history",
                })
    return items, watch_keys


def _plex_music_counts(count_vectors=None) -> dict:
    """The Knowledge Base's music row when Lidarr is not configured (Lidarr
    optional): the same keys the Lidarr branch fills, from the
    Plex music index — enriched = artists whose profile exists."""
    from src.services.lyrics import plex_artists
    arts = plex_artists()
    if not arts:
        return {}
    from src.database.connection import get_db_session
    from src.database.models import EnrichmentStatus as _ES
    with get_db_session() as db:
        enriched_titles = {(t or "").lower() for (t,) in db.query(_ES.title)
                           .filter(_ES.media_category == "music", _ES.enriched == True).all()}  # noqa: E712
    names = {(a.get("name") or "").lower() for a in arts}
    enriched = len(names & enriched_titles)
    return {
        "total": len(arts),
        "total_albums": sum(a.get("albums") or 0 for a in arts),
        "downloaded": sum(1 for a in arts if (a.get("tracks") or 0) > 0),
        "monitored": len(arts),
        "enriched": enriched,
        "enriched_albums": 0,
        "vector_count": count_vectors("lidarr") if count_vectors else 0,
        "pct": min(100, round(100 * enriched / max(len(arts), 1))),
        "stale": False,
        "source": "plex",
    }


def _arr_enriched_ids(service: str) -> set:
    """arr ids of this service's enriched ArrEnrichmentStatus rows."""
    from src.database.models import ArrEnrichmentStatus
    with get_db_session() as db:
        return {aid for (aid,) in db.query(
            ArrEnrichmentStatus.arr_id).filter(
            ArrEnrichmentStatus.service == service,
            ArrEnrichmentStatus.enriched == True,
        ).all()}


# None until the first warning: time.monotonic() counts from boot, so a 0.0
# start swallowed the first one on a host up for less than the window.
_vec_count_warned_at: Optional[float] = None


_vec_counts_cache: dict = {}


def _vector_counts_by_service() -> dict:
    """Chroma doc count per arr service ({svc: n}) from ONE id scan; {} when
    Chroma is unavailable (the panel shows 0, as before). Chroma thread.

    Scanned again only after a write to the store: every write bumps the
    wrapper's write generation. The enrichment page polls every ~45 s, and
    each scan read every id and kept the collection loaded,
    so the idle release never came while the page was open."""
    global _vec_count_warned_at
    from src.vector_store import chromadb_wrapper as _cw
    gen = _cw._domain_write_gen[0]
    if _vec_counts_cache.get("gen") == gen and _vec_counts_cache.get("counts") is not None:
        return dict(_vec_counts_cache["counts"])
    try:
        from src.vector_store.chromadb_wrapper import get_chroma_db
        ids = get_chroma_db().all_ids()
    except Exception as e:
        # The panel's 0 then means "unreadable", not "nothing vectorised";
        # the status endpoint is polled, so at most once a minute.
        now = time.monotonic()
        if _vec_count_warned_at is None or now - _vec_count_warned_at > 60:
            _vec_count_warned_at = now
            logger.warning("[enrichment] vector counts unavailable (panel shows 0): %s", e)
        return {}
    out = {"radarr": 0, "sonarr": 0, "lidarr": 0}
    for i in ids:
        svc, sep, _ = str(i).partition(":")
        if sep and svc in out:
            out[svc] += 1
    _vec_counts_cache.update(gen=gen, counts=dict(out))
    return out


# The full arr listings are 15-30 MB of JSON (Lidarr the largest): parsed and
# reduced to the counts in a worker thread, so the loop never holds the list.
def _radarr_count_summary(body: bytes) -> tuple:
    movies = json.loads(body)
    return (len(movies), sum(1 for m in movies if m.get("hasFile")),
            sum(1 for m in movies if m.get("monitored")),
            {m.get("id") for m in movies})


def _sonarr_count_summary(body: bytes) -> tuple:
    series = json.loads(body)
    downloaded = sum(1 for s in series
                     if s.get("statistics", {}).get("episodeFileCount", 0) > 0)
    return (len(series), downloaded, sum(1 for s in series if s.get("monitored")),
            {s.get("id") for s in series})


def _lidarr_count_summary(body: bytes) -> tuple:
    artists = json.loads(body)
    downloaded = sum(1 for a in artists
                     if a.get("statistics", {}).get("trackFileCount", 0) > 0)
    total_albums = sum(a.get("statistics", {}).get("albumCount", 0) for a in artists)
    names = {(a.get("artistName") or "").lower() for a in artists}
    return (len(artists), total_albums, downloaded,
            sum(1 for a in artists if a.get("monitored")), names)


async def _get_arr_counts() -> dict:
    """
    Fetch item counts from ARR services.
    Results are cached in AppState (DB) -- refreshed every 5 minutes or on demand.
    """
    import json as _json
    import httpx as _httpx
    from src.config import settings
    from src.services.app_state import get_state
    from datetime import datetime, timedelta

    cached_raw = await run_read(get_state, "arr_counts_cache")
    cached_ts  = await run_read(get_state, "arr_counts_ts")
    if cached_raw and cached_ts:
        try:
            ts = datetime.fromisoformat(cached_ts)
            if datetime.utcnow() - ts < timedelta(minutes=5):
                return _json.loads(cached_raw)
        except (ValueError, TypeError):
            pass

    counts = {}

    prev_cached = {}
    if cached_raw:
        try:
            prev_cached = _json.loads(cached_raw)
        except (ValueError, TypeError):
            pass

    from src.database.connection import get_db_session
    from src.database.models import ArrEnrichmentStatus

    # Pass 65: report real per-service ChromaDB embedding coverage.
    #
    # History of this metric:
    #  - Originally: ``cache_key LIKE 'enriched:%:{svc}:%'`` against
    #    api_cache — doubly broken (no ``v2:`` prefix → matched zero
    #    current keys, AND counted profiles not vectors). Pure noise.
    #  - Pass 63: switched to ``EnrichmentStatus.vector_ready`` — correct
    #    data, but the WRONG metric for THIS column. vector_ready is the
    #    watch-history taste-vector coverage (show/artist granularity:
    #    "20 of the 20 series you've watched"). Sitting next to "Enriched"
    #    (a whole-library number) it looked broken — comparing a
    #    watched-things count to a library count.
    #  - Pass 65 (now): the column should answer "is my enriched library
    #    actually vectorised?" — that's the ChromaDB embedding count, one
    #    doc per library item, keyed "{service}:{arr_id}". It tracks
    #    "Enriched" closely (two close counts) because both are
    #    per-library-item.
    # One id scan on the Chroma thread for all three services: each
    # count_by_id_prefix call fetched EVERY id again, on the loop.
    from src.vector_store.chromadb_wrapper import run_chroma
    vec_counts = await run_chroma(_vector_counts_by_service)

    def _count_vectors(svc: str) -> int:
        return vec_counts.get(svc, 0)

    if settings.RADARR_URL and settings.RADARR_API_KEY:
        try:
            async with _httpx.AsyncClient(verify=tls_context(), timeout=8) as client:
                r = await client.get(
                    f"{settings.RADARR_URL.rstrip('/')}/api/v3/movie",
                    headers={"X-Api-Key": settings.RADARR_API_KEY},
                )
            if r.status_code == 200:
                total, downloaded, monitored, live_ids = await asyncio.to_thread(
                    _radarr_count_summary, r.content)
                enriched_ids = await run_read(_arr_enriched_ids, "radarr")
                # Split enriched rows into still-present vs ORPHANED (enriched but
                # the movie is gone from Radarr). Orphans inflated the old count
                # past 100%; surfacing them separately keeps the % honest and
                # shows what's cleanable.
                enriched = len(enriched_ids & live_ids)
                orphaned = len(enriched_ids - live_ids)
                counts["radarr"] = {
                    "total": total,
                    "downloaded": downloaded,
                    "monitored": monitored,
                    "enriched": enriched,
                    "orphaned": orphaned,
                    "vector_count": _count_vectors("radarr"),
                    # Clamp: enriched counts ALL tracked rows (incl. monitored-
                    # but-not-downloaded + stale rows for items since removed),
                    # while downloaded only counts items with files → the raw
                    # ratio can exceed 100% (the "103%" the UI showed).
                    "pct": min(100, round(100 * enriched / max(downloaded, 1))),
                    "stale": False,
                }
            else:
                raise Exception(f"HTTP {r.status_code}")
        except Exception as e:
            if "radarr" in prev_cached and not prev_cached["radarr"].get("error"):
                counts["radarr"] = {**prev_cached["radarr"], "stale": True,
                                    "stale_reason": str(e)}
            else:
                counts["radarr"] = {"error": "unreachable", "stale": True}

    if settings.SONARR_URL and settings.SONARR_API_KEY:
        try:
            async with _httpx.AsyncClient(verify=tls_context(), timeout=8) as client:
                r = await client.get(
                    f"{settings.SONARR_URL.rstrip('/')}/api/v3/series",
                    headers={"X-Api-Key": settings.SONARR_API_KEY},
                )
            if r.status_code == 200:
                total, downloaded, monitored, live_ids = await asyncio.to_thread(
                    _sonarr_count_summary, r.content)
                enriched_ids = await run_read(_arr_enriched_ids, "sonarr")
                # Still-present vs ORPHANED (enriched but the series is gone from
                # Sonarr) — orphans were the main source of the >100% sonarr bar.
                enriched = len(enriched_ids & live_ids)
                orphaned = len(enriched_ids - live_ids)
                counts["sonarr"] = {
                    "total": total,
                    "downloaded": downloaded,
                    "monitored": monitored,
                    "enriched": enriched,
                    "orphaned": orphaned,
                    "vector_count": _count_vectors("sonarr"),
                    # Clamp: enriched counts ALL tracked rows (incl. monitored-
                    # but-not-downloaded + stale rows for items since removed),
                    # while downloaded only counts items with files → the raw
                    # ratio can exceed 100% (the "103%" the UI showed).
                    "pct": min(100, round(100 * enriched / max(downloaded, 1))),
                    "stale": False,
                }
            else:
                raise Exception(f"HTTP {r.status_code}")
        except Exception as e:
            if "sonarr" in prev_cached and not prev_cached["sonarr"].get("error"):
                counts["sonarr"] = {**prev_cached["sonarr"], "stale": True,
                                    "stale_reason": str(e)}
            else:
                counts["sonarr"] = {"error": "unreachable", "stale": True}

    if not (settings.LIDARR_URL and settings.LIDARR_API_KEY):
        try:
            plex_counts = await run_read(_plex_music_counts, _count_vectors)
            if plex_counts:
                counts["lidarr"] = plex_counts
        except Exception as e:
            logger.warning("[kb] plex music counts failed: %s", e, exc_info=True)
    if settings.LIDARR_URL and settings.LIDARR_API_KEY:
        try:
            async with _httpx.AsyncClient(verify=tls_context(), timeout=8) as client:
                r = await client.get(
                    f"{settings.LIDARR_URL.rstrip('/')}/api/v1/artist",
                    headers={"X-Api-Key": settings.LIDARR_API_KEY},
                )
            if r.status_code == 200:
                (total, total_albums, downloaded, monitored,
                 lidarr_names) = await asyncio.to_thread(_lidarr_count_summary, r.content)
                # Pass 91c: Lidarr always showed 0% enriched because
                # ``ArrEnrichmentStatus`` never gets music rows — the
                # music pipeline (custodian music task + standalone
                # music_enricher.py) writes to the general
                # ``EnrichmentStatus`` table instead. To get a meaningful
                # coverage number, intersect Lidarr's artistName set with
                # the music titles that DO have enrichment data.
                # Case-insensitive match because Lidarr stores artistName
                # exactly as MB/the user typed it, but the music enricher
                # normalises through different paths (e.g. the
                # ``ext-script`` seed lowercases).
                from src.database.models import EnrichmentStatus as _ES

                def _load_music():
                    with get_db_session() as db:
                        enriched_music_titles = {
                            (t or "").lower()
                            for (t,) in db.query(_ES.title)
                            .filter(
                                _ES.media_category == "music",
                                _ES.enriched == True,
                            ).all()
                        }
                        from sqlalchemy import func
                        enriched_albums = db.query(func.count(ArrEnrichmentStatus.id)).filter(
                            ArrEnrichmentStatus.service == "lidarr",
                            ArrEnrichmentStatus.enriched == True,
                            ArrEnrichmentStatus.category == "album",
                        ).scalar()
                    return enriched_music_titles, enriched_albums

                enriched_music_titles, enriched_albums = await run_read(_load_music)
                enriched_artists = len(lidarr_names & enriched_music_titles)
                counts["lidarr"] = {
                    "total": total,
                    "total_albums": total_albums,
                    "downloaded": downloaded,
                    "monitored": monitored,
                    "enriched": enriched_artists,
                    "enriched_albums": enriched_albums,
                    "vector_count": _count_vectors("lidarr"),
                    "pct": min(100, round(100 * enriched_artists / max(total, 1))),
                    "stale": False,
                }
            else:
                raise Exception(f"HTTP {r.status_code}")
        except Exception as e:
            if "lidarr" in prev_cached and not prev_cached["lidarr"].get("error"):
                counts["lidarr"] = {**prev_cached["lidarr"], "stale": True,
                                    "stale_reason": str(e)}
            else:
                counts["lidarr"] = {"error": "unreachable", "stale": True}

    import json as _json2
    from src.services.app_state import set_state as _set
    await run_write(_set, "arr_counts_cache", _json2.dumps(counts))
    await run_write(_set, "arr_counts_ts", datetime.utcnow().isoformat())
    return counts




@router.post("/arr-pre-enrich")
def start_arr_pre_enrich(
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
):
    """
    Manually trigger the nightly ARR pre-enrichment batch.

    Enriches up to ARR_PRE_ENRICH_BATCH (default 80) unenriched ARR items so
    the deletion-proposal engine has rating and genre data before the next sync.
    Returns immediately — enrichment runs in the background.
    """
    # Atomic compare-and-set so two concurrent POSTs can't both pass the
    # check before either flips the flag. _run_enrichment claims the lock;
    # if it's already held we 409.
    from src.services.app_state import acquire_state_lock
    if not acquire_state_lock("enrichment_running"):
        raise UserError(409, "err.enrich.running")

    from src.config import settings as _s
    batch = int(getattr(_s, "ARR_PRE_ENRICH_BATCH", 80))
    background_tasks.add_task(
        _run_enrichment, user.id,
        ["movie", "show", "anime", "music"],
        "arr", batch, False,
    )
    return {"status": "started", "batch": batch, "source": "arr"}


# In-memory run guard for the OMDb backfill. Deliberately NOT an app_state
# (DB) lock: a uvicorn --reload mid-run kills the background task without its
# finally clause firing, which would leave a DB lock stuck "running" forever
# (next start → 409). A module-level flag resets to False on every reload, so
# it self-heals. Single-worker app, so in-process is sufficient.
_omdb_backfill_running = False


async def _run_omdb_backfill_bg() -> None:
    """Background runner for the OMDb bulk backfill — opens a task_monitor task,
    runs the scan + top-up, always clears the run-flag."""
    global _omdb_backfill_running
    from src.services.task_monitor import task_monitor
    from src.services.media_enricher import run_omdb_backfill
    task = task_monitor.create(name=spec("task.omdb.name"), category="enrichment")
    task_monitor.start(task)
    try:
        res = await run_omdb_backfill(task=task)
        task_monitor.done(task, spec("task.omdb.done", done=num(res["enriched"]),
                                     total=num(res["candidates"])))
    except Exception as e:
        logger.error("[omdb-backfill] failed: %s", e)
        task_monitor.done(task, spec("task.omdb.failed", error=str(e)))
    finally:
        _omdb_backfill_running = False


# In-memory run guard, same reload-self-healing rationale as the OMDb flag.
_emb_migration_running = False


async def _run_embedding_migration_bg(model: str) -> None:
    global _emb_migration_running
    from src.services.embedding_migration import run_embedding_migration
    from src.services.task_monitor import task_monitor
    task = task_monitor.create(name=spec("task.emb_migration.name", model=model), category="enrichment")
    task_monitor.start(task)
    try:
        res = await run_embedding_migration(task, model)
        if res.get("ok"):
            task_monitor.done(task, spec(
                "task.emb_migration.done", docs=num(res["docs"]), phrases=num(res["phrases"]),
                failed=num(res["failed"]), rate=f"{res['eval_rate']:.0%}",
                vectors=num(res["db_vectors"]), users=num(res["users_rebuilt"]), model=res["model"]))
        else:
            task_monitor.done(task, spec("task.emb_migration.not_flipped", result=str(res)))
    except Exception as e:
        logger.error("[emb-migration] failed: %s", e, exc_info=True)
        task_monitor.done(task, spec("task.emb_migration.failed", error=str(e)))
    finally:
        _emb_migration_running = False


class EmbeddingMigrationRequest(BaseModel):
    model: str = Field(..., min_length=1, max_length=128)


@router.post("/embedding-migration")
async def start_embedding_migration(req: EmbeddingMigrationRequest,
                                    user: User = Depends(get_current_user)):
    """Re-embed the library, the phrase index, memories and principles on
    ``model`` in parallel collections, then flip the embedding profile in
    one step (services/embedding_migration). Admin via the router-wide gate;
    progress in the Activity view. The old collections are kept for
    rollback. Refuses (creating and deleting nothing) for a model without
    calibrated thresholds, the live model, or a target that names a kept
    collection."""
    global _emb_migration_running
    from src.services.embedding_migration import target_profile
    if target_profile(req.model) is None:
        raise UserError(400, "err.enrich.no_profile", model=req.model)
    if _emb_migration_running:
        raise UserError(409, "err.enrich.migration_running")
    _emb_migration_running = True
    from src.services.bg_tasks import track_task
    track_task(_run_embedding_migration_bg(req.model), name="embedding-migration")
    return {"status": "started", "model": req.model}


@router.post("/embedding-migration/rollback")
async def rollback_embedding(user: User = Depends(get_current_user)):
    """Back to the profile that was live before the last flip: its
    collections, its memory and principle vectors, taste vectors rebuilt."""
    from src.services.embedding_migration import rollback_embedding_migration
    if _emb_migration_running:
        raise UserError(409, "err.enrich.migration_busy")
    return await rollback_embedding_migration()


# ── First-run backfill ───────────────────────────────────────────────────────
# The archive sources are filled by daily ticks, which is the right pace for a
# library that has been running for months and far too slow for one set up an
# hour ago. These endpoints expose the same walkers on demand, together with
# the coverage figure that decides whether offering them is still useful.

# source -> run token of the worker that currently owns it. A bare set let a
# stop + quick restart revive the OLD worker (it only asked "is the source
# still running?"), so two walkers ran — and whichever finished first
# discarded the source, stopping the other and showing "not running".
_backfill_running: dict = {}


async def _run_backfill_bg(source: str, token: object) -> None:
    from src.services.task_monitor import task_monitor
    from src.services.archive_backfill import run_source
    label = spec(f"kb.source.{source}.label")
    task = task_monitor.create(name=spec("task.backfill.name", source=label), category="enrichment")
    task_monitor.start(task)
    try:
        res = await run_source(source, task=task,
                               should_stop=lambda: _backfill_running.get(source) is not token)
        task_monitor.done(task, spec("task.backfill.done", source=label, added=num(res["added"]),
                                     titles=num(res["visited"])))
    except Exception as e:
        logger.error("[backfill] %s failed: %s", source, e)
        task_monitor.done(task, f"{label} failed: {e}")
    finally:
        # Only the owner clears the flag — a stopped worker finishing after a
        # restart must not unregister its successor.
        if _backfill_running.get(source) is token:
            del _backfill_running[source]


@router.get("/backfill-status")
@ttl_response(15, shared=True)   # archive coverage of the shared library
def backfill_status(user: User = Depends(get_current_user)):
    """Per-source coverage of the archive metadata, and whether a manual
    catch-up is still worth offering (see archive_backfill.THRESHOLD_PCT)."""
    from src.services.archive_backfill import coverage
    data = coverage()
    enriching = get_state("enrichment_running") == "1"
    for src in data["sources"]:
        if src.get("kind") == "summary":
            # A re-summarise IS an enrichment run and stops where enrichment
            # stops. Running only for the categories it redoes; any other
            # run (or a summariser switch) only keeps the button away.
            cat = src["key"].split(":", 1)[1]
            src["running"] = enriching and cat in _resummarising
            src["busy"] = enriching and not src["running"]
        else:
            src["running"] = src["key"] in _backfill_running
    return data


# The categories a re-summarise is redoing now (backfill_status).
_resummarising: set = set()


def _requeue_stale_summaries(stale: list) -> int:
    """Flip the status rows of stale-version summaries back to not enriched,
    so the next run's pre-filter lets them through. The polished cache rows
    STAY: the enricher reads a version mismatch as "re-polish from the raw
    cache", and until then the old summary is still there to read."""
    from src.database.models import ArrEnrichmentStatus
    n = 0
    with get_db_session() as db:
        for _key, prk, _title in stale:
            if not prk:
                continue
            es = db.query(EnrichmentStatus).filter(
                EnrichmentStatus.plex_rating_key == prk).first()
            if es:
                es.enriched, es.enriched_at, es.error = False, None, None
                n += 1
            svc, _, aid = prk.partition(":")
            if aid.isdigit():
                arr_s = db.query(ArrEnrichmentStatus).filter(
                    ArrEnrichmentStatus.service == svc,
                    ArrEnrichmentStatus.arr_id == int(aid)).first()
                if arr_s:
                    arr_s.enriched, arr_s.enriched_at = False, None
        db.commit()
    return n


async def _run_resummarise(categories, user_id: int) -> None:
    """Requeue the stale-version summaries of ``categories`` (one name or a
    list), then run enrichment over them. The caller already holds the
    enrichment_running lock; _run_enrichment releases it, and so does a
    failed requeue."""
    from src.services.archive_backfill import stale_summaries
    cats = [categories] if isinstance(categories, str) else list(categories)
    _resummarising.update(cats)
    try:
        stale = []
        for cat in cats:
            stale += await asyncio.to_thread(stale_summaries, cat)
        n = await run_write(_requeue_stale_summaries, stale)
        logger.info("[resummarise] %s: %d stale summaries, %d status rows requeued",
                    ",".join(cats), len(stale), n)
    except Exception as e:
        logger.error("[resummarise] %s: requeue failed: %s", ",".join(cats), e)
        await run_write(set_state, "enrichment_running", "0")
        _resummarising.difference_update(cats)
        return
    try:
        await _run_enrichment(user_id, cats, "both", None, False)
    finally:
        _resummarising.difference_update(cats)


@router.post("/backfill/{source}")
def start_backfill(
    source: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_admin),
):
    """Catch one metadata source up now, with no daily ceiling. Resumable:
    stopping and starting again continues where it left off. ``summary:{category}``
    re-summarises that category's stale-version summaries instead."""
    from src.services.archive_backfill import SOURCES, SUMMARY_CATEGORIES, SUMMARY_PREFIX
    if source.startswith(SUMMARY_PREFIX):
        cat = source[len(SUMMARY_PREFIX):]
        if cat not in SUMMARY_CATEGORIES:
            raise UserError(404, "err.enrich.unknown_source", source=source)
        from src.services.archive_backfill import summary_offered
        if not summary_offered():
            raise UserError(409, "err.enrich.resum_needs_switch")
        from src.services.app_state import acquire_state_lock
        if not acquire_state_lock("enrichment_running"):
            raise UserError(409, "err.enrich.running")
        background_tasks.add_task(_run_resummarise, cat, user.id)
        return {"status": "started", "source": source}
    if source not in SOURCES:
        raise UserError(404, "err.enrich.unknown_source", source=source)
    if source in _backfill_running:
        raise UserError(409, "err.enrich.backfill_running")
    token = object()
    _backfill_running[source] = token
    background_tasks.add_task(_run_backfill_bg, source, token)
    return {"status": "started", "source": source}


@router.post("/backfill/{source}/stop")
def stop_backfill(source: str, user: User = Depends(require_admin)):
    """Ask a running backfill to stop after the current title. What it has
    already written stays written."""
    _backfill_running.pop(source, None)
    return {"status": "stopping", "source": source}


@router.post("/omdb-backfill")
def start_omdb_backfill(
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
):
    """Bulk-backfill OMDb (writer, awards, extended plot) for every cached item
    that has an imdb_id but never got OMDb — OMDb needs an imdb_id and was long
    rate-limited, so only ~1/3 of the library has those fields. Idempotent: each
    title is stamped ``omdb_checked`` once and never re-queried. Fast over the
    supporter key (100k/day). Runs in the background — watch the task monitor."""
    global _omdb_backfill_running
    if _omdb_backfill_running:
        raise UserError(409, "err.enrich.omdb_running")
    _omdb_backfill_running = True
    background_tasks.add_task(_run_omdb_backfill_bg)
    return {"status": "started"}


@router.post("/start")
def start_enrichment(
    req: EnrichRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
):
    """Start enrichment for specified categories and sources."""
    # Atomic compare-and-set: two concurrent /start posts can't race past
    # the check. The flag is released in _run_enrichment's finally-block.
    from src.services.app_state import acquire_state_lock
    if not acquire_state_lock("enrichment_running"):
        raise UserError(409, "err.enrich.running")

    cats = req.categories if req.categories else CATEGORIES
    background_tasks.add_task(
        _run_enrichment, user.id, cats, req.source, req.limit, req.force,
        req.fast_only,                       # Phase 2 #38b
        req.specific_plex_rating_keys,       # Phase 2 #41
    )
    return {
        "status": "started",
        "categories": cats,
        "source": req.source,
        "fast_only": req.fast_only,
        "specific_keys_count": len(req.specific_plex_rating_keys) if req.specific_plex_rating_keys else 0,
    }


@router.post("/compute-taste")
def compute_taste(
    background_tasks: BackgroundTasks,
    categories: Optional[List[str]] = Query(None),
    user: User = Depends(get_current_user),
):
    """Recompute taste vectors from enriched data.

    Defaulting ``background_tasks`` to ``None`` would prevent FastAPI from
    injecting the real BackgroundTasks instance (the dep is only injected
    when the param has no default), causing ``add_task`` to AttributeError
    on every call.
    """
    cats = list(categories) if categories else None
    if cats:
        valid = {"music", "movie", "show", "anime"}
        cats = [c for c in cats if c in valid]
    background_tasks.add_task(_run_taste_computation, user.id, cats)
    return {"status": "started"}


# ── Pass 55: audit & requeue incomplete enrichments ─────────────────────────

def _enrichment_incomplete_reason(profile: dict, category: str | None = None) -> Optional[str]:
    """Return a short reason code if a cached enrichment profile is missing
    key metadata, else None.

    Drives the audit-requeue endpoint: lets the user fix bad profiles
    (the Pass-54 "zero rating" class, not_found sentinels) without a
    full-library force-clear. Rule-based fallbacks are deliberately NOT
    flagged here — the normal _run_enrichment(force=False) already keeps
    retrying those for an LLM upgrade (see the Step-5 pre-filter).
    """
    if not isinstance(profile, dict):
        return "malformed"
    if profile.get("source") == "not_found":
        # NOT flagged any more. Not-found rows carry their
        # own attempt counter + backoff (services/enrichment_state.py); the
        # old blind weekly requeue fought that schedule and made the row
        # read as enriched until it was reprocessed.
        return None
    # Music is exempt from the rating check. TMDB/OMDb/AniList expose a 0-10
    # score, but the music sources (Last.fm/Spotify/MusicBrainz) don't — a
    # missing rating is the NORM for music, not an incompleteness signal.
    # Flagging it requeued thousands of perfectly-good music profiles (nearly all
    # "zero_rating" hits) into a pointless drop-and-re-fetch loop that never
    # produces a rating. Only the rated domains are checked.
    cat = category or profile.get("media_type")
    if cat != "music":
        rating = profile.get("rating")
        try:
            if rating is None or float(rating) <= 0:
                # Pass 54 context: 0 is the "no rating data" sentinel, not a
                # 0/10 verdict. Re-enrich to try for a real score.
                return "zero_rating"
        except (TypeError, ValueError):
            return "zero_rating"
    return None


def _audit_norm(s: str) -> str:
    import re as _re
    return _re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _audit_title(s: str) -> str:
    """_audit_norm without a trailing "(1931)": "M" and "M (1931)" are one title."""
    import re as _re
    return _audit_norm(_re.sub(r"\s*\(\d{4}\)\s*$", "", s or ""))


_AUDIT_ID_KEYS = ("tmdb_id", "tvdb_id", "imdb_id")


def _anime_names_verdict(profile: dict, arr: dict) -> Optional[str]:
    """The offline snapshot's word on an anime profile's AniList entry: ""
    when the arr's title is one of the entry's names (title or synonym) in
    the right year, "wrong_entity:year" when it is a name but decades off
    (the same title, another work), None when the snapshot cannot say (no
    entry, or the title is not among its names - the plain check decides)."""
    from src.services.anime_offline import _norm, names_for
    got = names_for(profile.get("anilist_id"))
    if not got:
        return None
    names, year = got
    if _norm(arr.get("title") or "") not in names:
        return None
    try:
        ay = int(arr.get("year") or 0)
    except (TypeError, ValueError):
        ay = 0
    if ay and year and abs(ay - int(year)) > 1:
        return "wrong_entity:year"
    return ""


def _ids_agree(profile: dict, arr: dict) -> Optional[bool]:
    """True when an external id on both sides matches, False when one on both
    sides differs (and none matches), None when no id is on both."""
    seen = False
    for k in _AUDIT_ID_KEYS:
        a, p = arr.get(k), profile.get(k)
        if a in (None, "", 0) or p in (None, "", 0):
            continue
        if str(a).strip().lower() == str(p).strip().lower():
            return True
        seen = True
    return False if seen else None


def _entity_divergence_reason(profile: dict, category: str, arr: dict) -> Optional[str]:
    """Flag a cached profile that resolved to the WRONG same-named work — its
    title / year / MusicBrainz id diverge from the arr's ground truth (a series
    → its later spin-off, a film → the same-named film from another year, a
    synthpop act → the same-named folk band). Requeuing re-enriches it through the now
    year/MBID-aware resolution + delta-check. Best-effort: returns None when the
    fields needed for a confident call are absent."""
    from difflib import SequenceMatcher
    if category == "music":
        a_mbid = (arr.get("mbid") or "").strip()
        p_mbid = (profile.get("mbid") or "").strip()
        if a_mbid and p_mbid and a_mbid != p_mbid:
            return "wrong_entity:mbid"
        return None
    # An external id both sides carry settles it: the same TMDB / TVDB /
    # IMDb id is the same work, whatever the title or year says. Most
    # title mismatches are exactly that - a translated or romanised title,
    # a title in another script, or a regional release year - and each
    # would be escalated to Needs attention for the owner to dismiss by
    # hand. A shared id that differs is the strongest wrong-entity signal
    # there is.
    #
    # Not for anime: there the profile's title and data come from AniList,
    # resolved on their own, while its TMDB id is the arr's - an AniList
    # entry for the wrong work (a series filed under an older
    # film of the same name) still agrees on TMDB. Anime ask AniList's own names.
    if category == "anime":
        verdict = _anime_names_verdict(profile, arr)
        if verdict is not None:
            return verdict or None
    else:
        agree = _ids_agree(profile, arr)
        if agree is True:
            return None
        if agree is False:
            return "wrong_entity:id"
    a_title, p_title = arr.get("title") or "", profile.get("title") or ""
    if a_title and p_title and SequenceMatcher(
        None, _audit_title(a_title), _audit_title(p_title)
    ).ratio() < 0.5:
        return "wrong_entity:title"
    try:
        ay, py = int(arr.get("year") or 0), int(profile.get("year") or 0)
    except (TypeError, ValueError):
        ay = py = 0
    # >1 (not >5 like the resolution-time reject): the audit only REQUEUES, which
    # re-resolves to the same/correct entity anyway, so a stray re-enrich of a
    # legit release-vs-air-year gap is harmless — worth catching a film
    # mis-resolved to a same-named one two years older.
    if ay and py and abs(ay - py) > 1:
        return "wrong_entity:year"
    return None


def _rightful_holders(category: str, src: str, value: str, rows: list, pins: dict) -> set:
    """Cache keys of an id cluster's rows the id rightly belongs to: an
    item the owner pinned to this id, or (AniList) a row whose title is one
    of the entry's own names. Empty when nothing can say."""
    right = set()
    for cache_key, prk, _title in rows:
        pin = pins.get(prk) if prk else None
        if pin and str(pin.get(src) or "") == str(value):
            right.add(cache_key)
    if src == "anilist_id":
        try:
            from src.services.anime_offline import _norm, names_for
            got = names_for(int(value))
        except Exception:  # noqa: BLE001 - no snapshot: the pins alone decide
            got = None
        if got:
            names = got[0]
            right |= {ck for ck, _prk, title in rows if title and _norm(title) in names}
    return right


class _SkipZombieWalk(Exception):
    """Control flow only: zombie walk skipped (no ARR ground truth)."""


async def _audit_enrichments(dry_run: bool, task=None) -> dict:
    """Scan the enrichment cache for incomplete OR wrong-entity profiles and
    (unless dry_run) requeue them. ``task`` = optional Activity card.

    Requeue = delete the stale ``api_cache`` row AND flip the matching
    ``EnrichmentStatus`` / ``ArrEnrichmentStatus`` rows back to
    ``enriched=False``. Both are needed: the Step-5 pre-filter skips by
    EnrichmentStatus, the producer skips by cache presence. The next
    ``_run_enrichment(force=False)`` then picks the items up — no
    full-library force-clear.
    """
    from src.cache.metadata_cache import MetadataCache, _CACHE_VERSION
    from src.database.models import ArrEnrichmentStatus
    import json as _json

    prefix = f"{_CACHE_VERSION}:enriched:"
    scanned = 0
    by_reason: dict[str, int] = {}
    # each hit: (cache_key, plex_rating_key, title, category, reason)
    hits: list[tuple] = []
    # (category, id_field, id_value) -> [(cache_key, prk, title)] — the
    # corrupt-source-id detector's collection pass (see below).
    _id_rows: dict[tuple, list] = {}

    def _prog(msg):
        if task is None:
            return
        try:
            task_monitor.update(task, message=msg)
        except Exception:  # noqa: BLE001 - progress card only; the audit is unaffected
            pass

    # Arr ground-truth (doc-id → item) for the wrong-entity check. Best-effort:
    # if the arr is unreachable we skip that check and still audit completeness.
    truth: dict = {}
    _prog(spec("task.audit.ground_truth"))
    try:
        for _it in await _collect_arr_items(["movie", "show", "anime", "music"]):
            prk = _it.get("plex_rating_key")
            if prk:
                truth[prk] = _it
    except Exception as e:
        logger.warning("[audit] arr ground-truth fetch failed — skipping entity check: %s", e)

    # Owner pins: the entity check skips pinned items (the pin IS the answer)
    # unless the stored profile contradicts the pin — that is a finding a
    # human has to settle (``pin_violated``), never an automatic requeue.
    pins: dict = {}
    try:
        from src.database.models import MediaMatchOverride

        def _load_pins():
            with get_db_session() as db:
                for ov in db.query(MediaMatchOverride).all():
                    pins[f"{ov.service}:{ov.arr_id}"] = {
                        "tmdb_id": ov.tmdb_id, "anilist_id": ov.anilist_id, "mbid": ov.mbid}

        await run_read(_load_pins)
    except Exception as e:
        # With the pins unreadable every pinned item looked unpinned, so the
        # entity check flagged the owner's deliberate match as wrong and
        # purged/requeued it. Skip the entity check this run instead.
        logger.warning("[audit] pin lookup failed — skipping entity check this run: %r", e)
        truth = {}

    # The whole cache scan runs in a worker: thousands of profile rows read
    # and parsed would otherwise hold the event loop for seconds.
    def _scan():
        nonlocal scanned
        mc = MetadataCache()
        try:
            rows = mc.conn.execute(
                "SELECT cache_key, response FROM api_cache WHERE cache_key LIKE ?",
                (prefix + "%",),
            ).fetchall()
            _prog(spec("task.audit.auditing", n=num(len(rows))))
            for row in rows:
                scanned += 1
                cache_key = row["cache_key"]
                try:
                    profile = _json.loads(row["response"])
                except (ValueError, TypeError):
                    profile = None
                # Cache key shape: "{_CACHE_VERSION}:enriched:{category}:{id_key}"
                # — category is the 3rd colon-segment. id_key may itself
                # contain colons, hence the maxsplit=3. Resolved BEFORE the
                # incompleteness check so music can be exempted from zero_rating.
                parts = cache_key.split(":", 3)
                category = parts[2] if len(parts) > 2 else (
                    (profile or {}).get("media_type")
                )
                # Corrupt-source-id clusters (SoulSync dedupe_source_ids port,
                # MIT): the SAME external id held by differently-named entities
                # is poison — one wrong resolution leaked onto another item.
                # Collected for every row; evaluated after the scan.
                if profile:
                    for _src in ("tmdb_id", "anilist_id"):
                        _v = profile.get(_src)
                        if _v:
                            _id_rows.setdefault((category, _src, str(_v)), []).append(
                                (cache_key, profile.get("plex_rating_key"),
                                 profile.get("title") or ""))

                _prof = profile or {}
                _prk = _prof.get("plex_rating_key")
                detail: dict = {}
                reason = _enrichment_incomplete_reason(_prof, category)
                if reason:
                    detail = {"rating": _prof.get("rating"), "source": _prof.get("source")}
                elif truth:
                    _arr = truth.get(_prk)
                    _pin = pins.get(_prk) if _prk else None
                    if _arr and _pin:
                        for _k in ("tmdb_id", "anilist_id", "mbid"):
                            if _pin.get(_k) and _prof.get(_k) and str(_pin[_k]) != str(_prof[_k]):
                                reason = "pin_violated"
                                detail = {"id": _k, "pinned": _pin[_k], "profile": _prof[_k]}
                                break
                    elif _arr:
                        reason = _entity_divergence_reason(_prof, category, _arr)
                        if reason:
                            detail = {
                                "arr_title": _arr.get("title"), "arr_year": _arr.get("year"),
                                "arr_mbid": _arr.get("mbid"),
                                "profile_title": _prof.get("title"), "profile_year": _prof.get("year"),
                                "profile_mbid": _prof.get("mbid"),
                                "profile_tmdb_id": _prof.get("tmdb_id"),
                                "profile_anilist_id": _prof.get("anilist_id"),
                            }
                if not reason:
                    continue
                by_reason[reason] = by_reason.get(reason, 0) + 1
                hits.append((cache_key, _prk, _prof.get("title"), category, reason, detail))

            # Resolve the id clusters: >1 genuinely different normalized title on
            # one external id → requeue EVERY row of the cluster (re-resolution
            # runs with today's guards + any owner pin). Similar titles (year
            # suffixes, US/UK variants) are NOT conflicts.
            import difflib as _dl
            import re as _re

            def _norm_ct(t: str) -> str:
                t = _re.sub(r"\s*\(\d{4}\)\s*$", "", (t or "").lower())
                return _re.sub(r"[^a-z0-9]+", " ", t).strip()

            for (_cat, _src, _v), _rows in _id_rows.items():
                if _cat == "anime" and _src == "tmdb_id":
                    # An anime's TMDB id is the arr's (or the media server's),
                    # handed in, not resolved: two titles on it are the same
                    # series in two languages. Its AniList id is what gets
                    # resolved, and wrongly - that cluster is checked.
                    continue
                titles = [_norm_ct(t) for _, _, t in _rows if t]
                distinct = list(dict.fromkeys(t for t in titles if t))
                if len(distinct) < 2:
                    continue
                if all(_dl.SequenceMatcher(None, distinct[0], t).ratio() >= 0.8
                       for t in distinct[1:]):
                    continue   # same-ish name — alternate forms, not a leak
                reason = f"id_conflict:{_src}"
                # The holder the id belongs to is no finding: the owner's pin
                # says so, or AniList's own names for the id. Flagging every
                # holder put the right one on Needs attention; its pin closed
                # it, the wrong holder kept the id, and the next audit opened
                # it again.
                right = _rightful_holders(_cat, _src, _v, _rows, pins)
                if right and len(right) < len(_rows):
                    _rows = [r for r in _rows if r[0] not in right]
                for cache_key, prk, title in _rows:
                    by_reason[reason] = by_reason.get(reason, 0) + 1
                    hits.append((cache_key, prk, title, _cat, reason,
                                 {"source": _src, "value": _v, "titles": distinct[:4]}))
                logger.warning("[audit] corrupt source id %s=%s (%s) held by %s",
                               _src, _v, _cat, distinct[:4])
        finally:
            mc.close()

    await asyncio.to_thread(_scan)

    # ── findings inbox: persist every verdict, requeue each finding ONCE ─────
    # (SoulSync repair_findings contract, MIT). A pending finding is refreshed
    # in place, a dismissed one stays silent, a resolved one re-opens after a
    # grace week if still detected. Loop guard: the FIRST detection purges +
    # requeues (a re-resolution may fix it); a second detection means the
    # automatic path cannot — the finding escalates to Needs attention and the
    # cache row is left alone instead of being purged every week forever.
    fstats: dict = {"created": 0, "refreshed": 0, "reopened": 0, "silenced": 0,
                    "escalated": 0, "resolved_stale": 0}
    to_requeue: list = []
    if not dry_run:
        _now = datetime.utcnow()
        seen: set = set()

        def _triage():
            with get_db_session() as db:
                for hit in hits:
                    seen.add((hit[1] or f"title:{hit[3]}:{(hit[2] or '')[:40]}", hit[4]))
                    if _triage_audit_hit(db, hit, _now, fstats):
                        to_requeue.append(hit)
                fstats["resolved_stale"] = _ES.resolve_stale_findings(
                    db, seen, set(_ES.FINDING_KINDS), _now)
                db.commit()

        await run_write(_triage)

    def _finding_keys(hits: list) -> list:
        return [(prk or f"title:{category}:{(title or '')[:40]}", reason)
                for _ck, prk, title, category, reason, _detail in hits]

    async def _undo_triage_requeues(e: Exception) -> None:
        # Triage committed "requeued" before the purge and the flip ran; if
        # either failed, that one automatic chance was spent on nothing.
        logger.warning("[audit] requeue of %d finding(s) failed (%s) — their "
                       "automatic retry is kept for the next audit", len(to_requeue), e)

        def _undo():
            with get_db_session() as db:
                n = _ES.unmark_requeued(db, _finding_keys(to_requeue))
                db.commit()
                return n
        try:
            await run_write(_undo)
        except Exception as ue:  # noqa: BLE001 — logged; next audit escalates at worst
            logger.warning("[audit] could not restore the requeue chance: %s", ue)

    if not dry_run and to_requeue:
        def _purge():
            mc2 = MetadataCache()
            try:
                for cache_key, *_ in to_requeue:
                    mc2.conn.execute("DELETE FROM api_cache WHERE cache_key = ?", (cache_key,))
                mc2.conn.commit()
            finally:
                mc2.close()

        try:
            await asyncio.to_thread(_purge)
        except Exception as e:
            await _undo_triage_requeues(e)
            raise

    requeued = 0
    if not dry_run and to_requeue:
        _prog(spec("task.audit.requeue", n=num(len(to_requeue))))

        def _requeue():
            requeued = 0
            with get_db_session() as db:
                for _ck, prk, title, category, _reason, _detail in to_requeue:
                    if prk:
                        # Precise path — plex_rating_key is EnrichmentStatus's
                        # UNIQUE column, immune to AniList title normalisation.
                        es = db.query(EnrichmentStatus).filter(
                            EnrichmentStatus.plex_rating_key == prk,
                        ).first()
                        if es:
                            es.enriched = False
                            es.enriched_at = None
                            es.error = None
                            requeued += 1
                        # plex_rating_key shape from _collect_arr_items is
                        # "{service}:{arr_id}" — flip the ArrEnrichmentStatus row too.
                        svc, _, aid = (prk or "").partition(":")
                        if aid.isdigit():
                            arr_s = db.query(ArrEnrichmentStatus).filter(
                                ArrEnrichmentStatus.service == svc,
                                ArrEnrichmentStatus.arr_id == int(aid),
                            ).first()
                            if arr_s:
                                arr_s.enriched = False
                                arr_s.enriched_at = None
                    elif title and category:
                        # Legacy / chat-cascade cache entry with no
                        # plex_rating_key — best-effort title+category match.
                        matched = db.query(EnrichmentStatus).filter(
                            EnrichmentStatus.title == title,
                            EnrichmentStatus.media_category == category,
                        ).all()
                        for es in matched:
                            es.enriched = False
                            es.enriched_at = None
                            es.error = None
                            requeued += 1
                db.commit()
            return requeued

        try:
            requeued = await run_write(_requeue)
        except Exception as e:
            await _undo_triage_requeues(e)
            raise

    logger.info(
        "[audit-requeue] scanned=%d incomplete=%d requeued=%d dry_run=%s by_reason=%s",
        scanned, len(hits), requeued, dry_run, by_reason,
    )

    # ── ZOMBIE DOCS: chroma parents whose enriched cache row is GONE ─────────
    # The row scan above can only heal what still HAS a row — a doc whose
    # profile expired (deleted media, old epochs) was invisible forever:
    # a confabulated profile could survive for a year that way (many such
    # docs). arr-live zombies requeue through the normal
    # pipeline; arr-gone zombies rebuild deterministically from cached
    # prefetch data (owner call: keep the knowledge, fix the assignment —
    # never delete). Rebuilds are embed work — capped per run, the weekly
    # audit drains the backlog across runs.
    _REBUILD_CAP = 150
    zstats = {"docs_walked": 0, "arr_live_requeued": 0, "arr_gone": 0,
              "rebuilt": 0, "no_prefetch": 0, "already_rebuilt": 0,
              "merged": 0, "already_merged": 0}
    try:
        from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma
        from src.services.corpus_repair import (
            REBUILT_MARK, find_live_twins, identity_keys, merge_into_live,
            rebuild_doc_from_prefetch)
        from src.vector_store.chromadb_wrapper import MERGED_INTO
        if not truth:
            # No ARR ground truth → cannot tell live from gone; skip rather
            # than misclassify (stats stay 0, next audit retries).
            _prog(spec("task.audit.zombie_skipped"))
            raise _SkipZombieWalk
        live_keys: set = set()

        def _load_live_keys():
            mc3 = MetadataCache()
            try:
                for (k,) in mc3.conn.execute(
                    "SELECT cache_key FROM api_cache WHERE cache_key LIKE ? "
                    "AND expires_at > datetime('now')", (prefix + "%",)):
                    live_keys.add(k[len(_CACHE_VERSION) + 1:])   # strip "v2:"
            finally:
                mc3.close()

        await asyncio.to_thread(_load_live_keys)
        _prog(spec("task.audit.zombie_walk"))
        # Two-phase: CLASSIFY everything first, then act — so the stale guard
        # can veto a whole service whose "gone" share is implausible (an arr
        # that is down contributes ZERO items to `truth` and every one of its
        # docs would classify as gone; SoulSync's #828 lesson, ported).
        from src.services.stale_guard import is_implausible_mass_stale
        _cand: dict = {}          # service -> {"total": n, "live": [ids], "gone": [(id, dom)]}
        _doc_ids: set = set()     # every arr doc in the collection

        def _classify_docs():
            # The full collection walk (every doc's metadata, 500 per page)
            # runs on the Chroma thread. Fills the coroutine-local _cand /
            # zstats, which nothing touches until it returns.
            chroma = get_chroma_db()
            offset = 0
            while True:
                page = chroma.collection.get(include=["metadatas"],
                                             limit=500, offset=offset)
                ids = page.get("ids") or []
                if not ids:
                    break
                for doc_id, md in zip(ids, page.get("metadatas") or []):
                    d = str(doc_id)
                    md = md or {}
                    if "::" in d or not d.startswith(("sonarr:", "radarr:", "lidarr:")):
                        continue
                    svc = d.split(":", 1)[0]
                    _doc_ids.add(d)
                    bucket = _cand.setdefault(svc, {"total": 0, "live": [], "gone": []})
                    bucket["total"] += 1
                    dom = md.get("domain") or md.get("media_type") or ""
                    t40 = (md.get("title") or "")[:40]
                    # A profile can live under the svc:id key OR the title key
                    # (music is title-keyed) — either counts as alive.
                    cands = {f"enriched:{dom}:{d}"}
                    if t40:
                        cands.add(f"enriched:{dom}:{t40}")
                    if cands & live_keys:
                        continue
                    zstats["docs_walked"] += 1
                    if d in truth:
                        bucket["live"].append(d)
                    elif md.get(MERGED_INTO):
                        # Merged into its live twin on an earlier run.
                        zstats["already_merged"] += 1
                    elif md.get(REBUILT_MARK):
                        # Already rebuilt from prefetch on an earlier run:
                        # still gone, still profile-less, nothing new to do.
                        zstats["already_rebuilt"] += 1
                    else:
                        bucket["gone"].append((d, dom))
                offset += len(ids)

        await run_chroma(_classify_docs)

        # A gone doc whose title is live again under a new arr id (deleted
        # and re-added) is MERGED into that twin, not rebuilt beside it.
        live_index: dict = {}
        for _prk, _it in truth.items():
            if _prk not in _doc_ids:
                continue      # the twin has no doc yet: merging would hide the title
            for _k in identity_keys(_prk.split(":", 1)[0], _it):
                live_index.setdefault(_k, _prk)
        twins = await find_live_twins(
            [d for b in _cand.values() for d, _ in b["gone"]], live_index)

        requeue_ids: list = []
        for svc, bucket in _cand.items():
            if is_implausible_mass_stale(len(bucket["gone"]), bucket["total"]):
                logger.warning(
                    "[audit] zombie walk: %d/%d %s docs classify as gone — "
                    "implausible (arr down?); skipping this service's "
                    "gone-rebuilds this run", len(bucket["gone"]),
                    bucket["total"], svc)
                zstats[f"guard_skipped_{svc}"] = len(bucket["gone"])
                bucket["gone"] = []
            zstats["arr_live_requeued"] += len(bucket["live"])
            if not dry_run:
                requeue_ids.extend(bucket["live"])
            for d, dom in bucket["gone"]:
                zstats["arr_gone"] += 1
                if d in twins:
                    if dry_run or await merge_into_live(d, twins[d]):
                        zstats["merged"] += 1
                    continue
                if not dry_run and zstats["rebuilt"] < _REBUILD_CAP:
                    if await rebuild_doc_from_prefetch(d, dom):
                        zstats["rebuilt"] += 1
                    else:
                        zstats["no_prefetch"] += 1
        if requeue_ids:
            def _requeue_zombies():
                with get_db_session() as db:
                    db.query(EnrichmentStatus).filter(
                        EnrichmentStatus.plex_rating_key.in_(requeue_ids),
                    ).update({"enriched": False, "enriched_at": None, "error": None},
                             synchronize_session=False)
                    for d in requeue_ids:
                        svc, _, aid = d.partition(":")
                        if aid.isdigit():
                            db.query(ArrEnrichmentStatus).filter(
                                ArrEnrichmentStatus.service == svc,
                                ArrEnrichmentStatus.arr_id == int(aid),
                            ).update({"enriched": False, "enriched_at": None},
                                     synchronize_session=False)
                    db.commit()

            await run_write(_requeue_zombies)
        _prog(spec("task.audit.zombie_done", found=zstats["docs_walked"], requeued=zstats["arr_live_requeued"],
                   rebuilt=zstats["rebuilt"], merged=zstats["merged"]))
    except _SkipZombieWalk:
        pass
    except Exception as e:
        logger.warning("[audit] zombie walk failed: %s", e)

    return {
        "scanned":    scanned,
        "incomplete": len(hits),
        "requeued":   requeued,
        "dry_run":    dry_run,
        "by_reason":  by_reason,
        "findings":   fstats,
        "zombies":    zstats,
    }


def _triage_audit_hit(db, hit: tuple, now: datetime, fstats: dict) -> bool:
    """Persist one audit hit as a finding and decide whether to requeue it.

    True = purge + requeue (the first detection of a requeue-able kind: a
    re-resolution with today's guards may fix it). False = leave the cache
    alone: the finding is silenced (dismissed / inside the resolved grace),
    its kind is never auto-requeued (``pin_violated``), or it already had its
    one automatic chance — then it escalates to ``error`` and lands in Needs
    attention. This is what stops the audit→requeue→audit loop that ran
    invisibly every week for wrong-entity profiles."""
    cache_key, prk, title, category, reason, detail = hit
    fkey = prk or f"title:{category}:{(title or '')[:40]}"
    svc, _, aid = (prk or "").partition(":")
    row, action = _ES.record_finding(
        db, plex_rating_key=fkey, kind=reason, service=svc or None,
        arr_id=int(aid) if aid.isdigit() else None, category=category,
        title=title, detail=detail, now=now)
    key = "silenced" if action.startswith("silenced") else action
    fstats[key] = fstats.get(key, 0) + 1
    if action.startswith("silenced"):
        return False
    policy = _ES.FINDING_KINDS.get(_ES.finding_base(reason), {}).get("auto_requeue", "once")
    if policy == "never":
        return False
    if _ES.was_requeued(row):
        if row.severity != "error":
            row.severity = "error"
            fstats["escalated"] = fstats.get("escalated", 0) + 1
        return False
    _ES.mark_requeued(row, now)
    return True


# ── Owner match overrides (SoulSync-ported durable entity pins) ──────────────
# The same-name-twins / wrong-entity-profile class: automatic guards shrink wrong-entity
# resolutions, an owner PIN closes a case for good. The pin is read at the top
# of fetch_and_prepare_raw (highest authority); applying it purges the item's
# cached rows + flips enrichment status so the pipeline rebuilds on the pin.

_SERVICES = ("radarr", "sonarr", "lidarr")
_CATEGORIES = ("movie", "show", "anime", "music")


def _derive_category(service: str, arr_id: int, hint: Optional[str] = None) -> str:
    """The item's category from what we KNOW — never a bare "movie" default
    for a series (that keyed the purge on the wrong cache rows). Order: a
    valid hint, the arr-keyed status row, the enrichment row, then the
    service's own domain (sonarr → show; the purge covers anime as well)."""
    if hint in _CATEGORIES:
        return hint
    from src.database.models import ArrEnrichmentStatus as _AES
    prk = f"{service}:{arr_id}"
    try:
        with get_db_session() as db:
            a = db.query(_AES.category).filter(
                _AES.service == service, _AES.arr_id == arr_id).first()
            if a and a.category in _CATEGORIES:
                return a.category
            e = db.query(EnrichmentStatus.media_category).filter(
                EnrichmentStatus.plex_rating_key == prk).first()
            if e and e.media_category in _CATEGORIES:
                return e.media_category
    except Exception as _e:
        logger.warning("[match] category lookup failed for %s - guessing from "
                       "service: %s", prk, _e)
    return {"radarr": "movie", "lidarr": "music"}.get(service, "show")


@router.get("/match-candidates")
async def match_candidates(
    title: str = "",
    category: str = "",
    year: Optional[int] = None,
    service: Optional[str] = None,
    arr_id: Optional[int] = None,
    user: User = Depends(require_admin),
):
    """Candidates for a manual re-match (no scoring — the owner is the
    matcher): the arr's own lookup (tvdb / tmdb / imdb / mbid — what Sonarr
    or Lidarr would resolve to), TMDB for movies and shows, AniList for
    anime. Each carries id kind, title, year and overview so same-named
    twins are distinguishable at a glance. With ``service`` + ``arr_id`` the
    category (and a missing title / year) come from the item itself."""
    import httpx as _hx
    from src.database.models import ArrEnrichmentStatus as _AES
    title = (title or "").strip()
    category = (category or "").strip().lower()
    if service and arr_id is not None:
        if service not in _SERVICES:
            return {"candidates": [], **error_of("err.match.service")}
        category = await run_read(_derive_category, service, arr_id, category or None)
        if not title or year is None:
            prk = f"{service}:{arr_id}"

            # Column rows, not ORM instances: safe to read after the session.
            def _load_item():
                with get_db_session() as db:
                    a = db.query(_AES.title).filter(
                        _AES.service == service, _AES.arr_id == arr_id).first()
                    e = db.query(EnrichmentStatus.title, EnrichmentStatus.sources_state).filter(
                        EnrichmentStatus.plex_rating_key == prk).first()
                return a, e

            a, e = await run_read(_load_item)
            title = title or (a.title if a else None) or (e.title if e else "") or ""
            if year is None and e:
                _ctx = _ES.parse_sources_state(e.sources_state).get(_ES.CONTEXT_KEY) or {}
                year = _ctx.get("arr_year") if isinstance(_ctx, dict) else None
    if not title:
        return {"candidates": [], **error_of("err.match.title")}
    if category not in _CATEGORIES:
        category = {"lidarr": "music", "sonarr": "show"}.get(service or "", "movie")

    out: list = []
    # 1. The arr's own lookup — the ids the arr itself would resolve to.
    if service in _SERVICES:
        try:
            from src.routers.library import (_get_arr_url_key, _make_client,
                                             _normalise_lookup_result)
            url, key = _get_arr_url_key(service)
            if url and key:
                client = _make_client(service, url, key)
                async with client:
                    if service == "sonarr":
                        raw = await client.lookup_series(title)
                    elif service == "radarr":
                        raw = await client.lookup_movie(title)
                    else:
                        raw = await client.lookup_artist(title)
                for m in (raw or [])[:8]:
                    n = _normalise_lookup_result(service, m)
                    n["kind"] = service
                    out.append(n)
        except Exception as e:
            _ES.log_topup_failure(logger, f"[match] {service} lookup", title, e)
    # 2. TMDB for movies and shows (anime too — many are on TMDB as tv).
    mt = "movie" if category == "movie" else "tv"
    if settings.tmdb_key and category != "music":
        params = {"query": title, "page": 1}
        if year:
            params["year" if mt == "movie" else "first_air_date_year"] = year
        try:
            from src.services.media_enricher import _tmdb_get
            async with _hx.AsyncClient(verify=tls_context(), timeout=10) as c:
                hits = await _tmdb_get(c, f"/search/{mt}", params)
            results = ((hits or {}).get("results") or [])[:8]
        except Exception as e:
            logger.warning("[match] candidate search failed for %r: %s", title, e)
            results = []
        for res in results:
            date = res.get("release_date") or res.get("first_air_date") or ""
            out.append({
                "kind": "tmdb",
                "tmdb_id": res.get("id"),
                "title": res.get("title") or res.get("name") or "",
                "year": int(date[:4]) if date[:4].isdigit() else None,
                "overview": (res.get("overview") or "")[:180],
            })
    # 3. AniList for anime.
    if category == "anime":
        try:
            from src.services.media_enricher import anilist_candidates
            out += await anilist_candidates(title)
        except Exception as e:
            _ES.log_topup_failure(logger, "[match] anilist candidates", title, e)
    if not out and category != "music" and not settings.tmdb_key:
        return {"candidates": [], "category": category, "media_type": mt,
                **error_of("err.match.no_tmdb")}
    return {"candidates": out, "category": category, "media_type": mt}


def _purge_and_requeue_item(service: str, arr_id: int, category: str) -> dict:
    """Delete the item's cached raw/prefetch/enriched rows and flip its
    enrichment status so the next cycle rebuilds — with the override active,
    on the pinned ids.

    Every key shape the item may live under is purged, both key epochs: the
    ``svc:id`` key, the ``title[:40]`` key a title-search resolution stores
    its polished profile under (the one a NEGATIVE pin must clear, or the
    wrong profile is simply reconciled back), and the arr's tmdb/tvdb ids;
    for series both the show and the anime category."""
    from src.cache.metadata_cache import MetadataCache, _CACHE_VERSION
    from src.database.models import ArrEnrichmentStatus as _AES
    prk = f"{service}:{arr_id}"
    keys = {prk}
    with get_db_session() as db:
        es = db.query(EnrichmentStatus.title).filter(
            EnrichmentStatus.plex_rating_key == prk).first()
        arr_s = db.query(_AES.title, _AES.tmdb_id, _AES.tvdb_id).filter(
            _AES.service == service, _AES.arr_id == arr_id).first()
    for t in ((es.title if es else None), (arr_s.title if arr_s else None)):
        if t:
            keys.add(t[:40])
    for v in ((arr_s.tmdb_id if arr_s else None), (arr_s.tvdb_id if arr_s else None)):
        if v:
            keys.add(str(v))
    cats = {category} | ({"show", "anime"} if category in ("show", "anime") else set())
    purged = 0
    mc = MetadataCache()
    try:
        pats = []
        for v in ("", f"{_CACHE_VERSION}:"):
            pats.append(f"{v}raw_prefetch:{prk}")
            for c in sorted(cats):
                for k in sorted(keys):
                    pats += [f"{v}raw:{c}:{k}", f"{v}enriched:{c}:{k}"]
        for p in pats:
            cur = mc.conn.execute("DELETE FROM api_cache WHERE cache_key = ?", (p,))
            purged += cur.rowcount
        mc.conn.commit()
    finally:
        mc.close()
    flipped = 0
    with get_db_session() as db:
        flipped += db.query(EnrichmentStatus).filter(
            EnrichmentStatus.plex_rating_key == prk,
        ).update({"enriched": False, "enriched_at": None, "error": None,
                  "attempt_count": 0, "next_retry_at": None},   # fresh start for the backoff
                 synchronize_session=False)
        flipped += db.query(_AES).filter(
            _AES.service == service, _AES.arr_id == arr_id,
        ).update({"enriched": False, "enriched_at": None, "error": None},
                 synchronize_session=False)
        db.commit()
    return {"purged_cache_rows": purged, "status_rows_flipped": flipped}



@router.post("/match-override")
def apply_match_override(
    payload: dict,
    user: User = Depends(require_admin),
):
    """Pin the entity an arr item really is (positive pin: any of tmdb /
    tvdb / imdb / anilist / mal / mbid) and/or exclude wrong candidates
    (``rejected``: list of ``{"tmdb_id": 123}``-shaped dicts — the negative
    pin, "Not this one"). Category is derived from the item when absent."""
    from src.database.models import MediaMatchOverride
    from src.services import kb_overview as _kb
    service = str(payload.get("service") or "").strip().lower()
    try:
        arr_id = int(payload.get("arr_id"))
    except (TypeError, ValueError):
        return {"success": False, **error_of("err.match.arr_id")}
    if service not in _SERVICES:
        return {"success": False, **error_of("err.match.service")}
    category = _derive_category(
        service, arr_id, str(payload.get("category") or "").strip().lower() or None)
    ids = {}
    for f in ("tmdb_id", "tvdb_id", "anilist_id", "mal_id"):
        v = payload.get(f)
        if v not in (None, ""):
            try:
                ids[f] = int(v)
            except (TypeError, ValueError):
                return {"success": False, **error_of("err.match.numeric", field=f)}
    for f in ("imdb_id", "mbid"):
        if payload.get(f):
            ids[f] = str(payload[f]).strip()
    rejected_new = _ES.parse_rejected_ids(payload.get("rejected") or [])
    if not ids and not rejected_new:
        return {"success": False, **error_of("err.match.one_id")}
    with get_db_session() as db:
        row = db.query(MediaMatchOverride).filter(
            MediaMatchOverride.service == service,
            MediaMatchOverride.arr_id == arr_id).first()
        if not row:
            row = MediaMatchOverride(service=service, arr_id=arr_id)
            db.add(row)
        row.category = category
        row.title = payload.get("title") or row.title
        row.note = payload.get("note") or row.note
        row.created_by = user.id
        for f, v in ids.items():
            setattr(row, f, v)
        if rejected_new:
            merged = _ES.parse_rejected_ids(row.rejected_ids)
            for k, vals in rejected_new.items():
                merged.setdefault(k, set()).update(vals)
            row.rejected_ids = json.dumps(
                [{k: v} for k in sorted(merged) for v in sorted(merged[k], key=str)])
        # A human settled the item: its pending findings close (the weekly
        # audit re-raises after the grace week if the pin did not fix it).
        _ES.resolve_item_findings(db, f"{service}:{arr_id}", by=user.id,
                                  note="pinned by the owner" if ids else "candidate excluded by the owner")
        db.commit()
    res = _purge_and_requeue_item(service, arr_id, category)
    _kb.invalidate()
    logger.info("[match] owner pinned %s:%s -> %s rejected=%s (%s)",
                service, arr_id, ids, {k: sorted(v, key=str) for k, v in rejected_new.items()}, res)
    return {"success": True, **res, "category": category,
            "message": spec("picker.pinned" if ids else "picker.excluded")}


@router.delete("/match-override/{service}/{arr_id}")
def delete_match_override(
    service: str, arr_id: int,
    user: User = Depends(require_admin),
):
    from src.database.models import MediaMatchOverride
    with get_db_session() as db:
        row = db.query(MediaMatchOverride).filter(
            MediaMatchOverride.service == service,
            MediaMatchOverride.arr_id == arr_id).first()
        if not row:
            return {"success": False, **error_of("err.match.no_override")}
        hint = row.category
        db.delete(row)
        db.commit()
    from src.services import kb_overview as _kb
    category = _derive_category(service, arr_id, hint)
    res = _purge_and_requeue_item(service, arr_id, category)
    _kb.invalidate()
    return {"success": True, **res, "message": spec("picker.unpinned")}


# ── Knowledge-base drilldown + Needs attention ──────────────
# The lists behind the KB numbers. Both read kb_overview.classified_items, the
# same per-item classification the tile is counted from, so a number and the
# list behind it cannot disagree.

def _iso(dt) -> Optional[str]:
    return dt.isoformat() + "Z" if isinstance(dt, datetime) else None


def _row_details(prks: list) -> dict:
    """Heavy columns for one page of items, by plex_rating_key."""
    out: dict = {}
    if not prks:
        return out
    with get_db_session() as db:
        for r in db.query(EnrichmentStatus.plex_rating_key, EnrichmentStatus.sources_state,
                          EnrichmentStatus.last_attempt_at, EnrichmentStatus.enriched_at).filter(
                EnrichmentStatus.plex_rating_key.in_(prks)).all():
            out[r.plex_rating_key] = r
    return out


def _pins_for(items: list) -> dict:
    """Owner pins for one page of items, by (service, arr_id)."""
    from src.database.models import MediaMatchOverride
    wanted = {(i["service"], i["arr_id"]) for i in items}
    out: dict = {}
    if not wanted:
        return out
    with get_db_session() as db:
        for ov in db.query(MediaMatchOverride).all():      # small table
            if (ov.service, ov.arr_id) not in wanted:
                continue
            pin = {k: getattr(ov, k) for k in
                   ("tmdb_id", "tvdb_id", "anilist_id", "mal_id", "imdb_id", "mbid")
                   if getattr(ov, k)}
            rej = _ES.parse_rejected_ids(ov.rejected_ids)
            if rej:
                pin["rejected"] = {k: sorted(v, key=str) for k, v in rej.items()}
            if ov.note:
                pin["note"] = ov.note
            out[(ov.service, ov.arr_id)] = pin
    return out


def _arr_link(item: dict) -> Optional[str]:
    """Deep link into the arr (as far as the ids allow)."""
    try:
        base = {"radarr": settings.effective_radarr_url,
                "sonarr": settings.effective_sonarr_url,
                "lidarr": settings.effective_lidarr_url}.get(item["service"])
    except (KeyError, TypeError, AttributeError):
        return None
    if not base:
        return None
    base = str(base).rstrip("/")
    if item["service"] == "radarr" and item.get("tmdb_id"):
        return f"{base}/movie/{item['tmdb_id']}"
    if item["service"] == "lidarr" and item.get("mbid"):
        return f"{base}/artist/{item['mbid']}"
    if item["service"] == "sonarr":
        return f"{base}/series"
    return base


def _serialize_item(i: dict, det=None, pin=None, now=None) -> dict:
    ss = _ES.parse_sources_state(det.sources_state if det is not None else None)
    ctx = ss.get(_ES.CONTEXT_KEY) if isinstance(ss.get(_ES.CONTEXT_KEY), dict) else {}
    sources = []
    for s, st in ss.items():
        if s.startswith("_"):
            continue
        st = st if isinstance(st, dict) else {"status": st}
        sources.append({"source": s, "status": st.get("status"),
                        "title": st.get("title"), "year": st.get("year")})
    state = i["state"]
    conf = i.get("match_confidence")
    needs_review = bool(state in _ES.DONE_STATES and i.get("match_basis") == "title_search"
                        and conf is not None and conf < _ES.REVIEW_THRESHOLD)
    if needs_review:
        hit = next((s for s in sources if s["status"] == "ok" and s.get("title")), None)
        pct = round(conf * 100)
        reason = ([spec("kb.why.matched_year", title=hit["title"], year=hit["year"], pct=pct)]
                  if hit and hit.get("year") else
                  [spec("kb.why.matched", title=hit["title"], pct=pct)] if hit else
                  [spec("kb.why.matched_plain", pct=pct)])
    elif state in _ES.DONE_STATES or not (i.get("error") or "").strip():
        # A row with no error is explained by its own state. open_reason
        # explains error strings, and without one it said "a full profile
        # was written" under "Never processed".
        reason = [spec(f"kb.state.{state}.explainer")]
    else:
        reason = _ES.open_reason_spec(i.get("error"), ss, attempt_count=i.get("attempt_count") or 0,
                                 next_retry_at=i.get("next_retry_at"), title=i.get("title") or "",
                                 category=i["category"], now=now)
    return {
        "plex_rating_key": i["plex_rating_key"], "service": i["service"], "arr_id": i["arr_id"],
        "category": i["category"], "title": i.get("title"), "year": i.get("year"),
        "state": state, "state_label": _ES.STATE_DEFINITIONS[state]["label"],
        "attempt_count": i.get("attempt_count") or 0,
        "next_retry_at": _iso(i.get("next_retry_at")),
        "last_attempt_at": _iso(det.last_attempt_at if det is not None else None),
        "enriched_at": _iso(det.enriched_at if det is not None else None),
        "match_basis": i.get("match_basis"), "match_confidence": conf,
        "needs_review": needs_review,
        "not_found_reason": _ES.not_found_reason(i.get("error")),
        "reason": reason,
        "sources": sources,
        "resolved": ctx.get("resolved") if isinstance(ctx.get("resolved"), dict) else None,
        "ids": {"tmdb_id": i.get("tmdb_id"), "tvdb_id": i.get("tvdb_id"),
                "imdb_id": i.get("imdb_id"), "mbid": i.get("mbid")},
        "pin": pin,
        "arr_url": _arr_link(i),
    }


@router.get("/items")
async def enrichment_items(
    category: str,
    state: str,
    offset: int = 0,
    limit: int = 50,
    user: User = Depends(get_current_user),
):
    """The list behind one KB cell: every downloaded arr item of ``category``
    in one of the comma-separated ``state``s, with its attempts, next retry,
    match basis / confidence, per-source outcomes and the one-sentence reason."""
    from src.services import kb_overview as _kb
    states = [s for s in (state or "").split(",") if s in _ES.STATES]
    if category not in _CATEGORIES or not states:
        raise UserError(400, "err.enrich.need_state")
    items = [i for i in await _kb.classified_items()
             if i["downloaded"] and i["category"] == category and i["state"] in states]
    items.sort(key=lambda i: (-(i.get("attempt_count") or 0), (i.get("title") or "").lower()))
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    page = items[offset:offset + limit]
    det = await run_read(_row_details, [i["plex_rating_key"] for i in page])
    pins = await run_read(_pins_for, page)
    now = datetime.utcnow()
    return {
        "category": category, "states": states,
        "total": len(items), "offset": offset, "limit": limit,
        "definitions": {s: _ES.STATE_DEFINITIONS[s] for s in states},
        "items": [_serialize_item(i, det.get(i["plex_rating_key"]),
                                  pins.get((i["service"], i["arr_id"])), now) for i in page],
    }


@router.get("/unmatched")
async def enrichment_unmatched(
    category: Optional[str] = None,
    reason: Optional[str] = None,
    offset: int = 0,
    limit: int = 100,
    user: User = Depends(get_current_user),
):
    """Needs attention: the items the pipeline cannot settle alone — found
    under the wrong year, refused as too far off, matched with middling
    confidence, or not found in two or more rounds. Each row carries its
    reasons, the evidence and the owner's pin if any. ``reason`` narrows the
    page to one attention reason (the filter chips); ``by_reason`` and
    ``total_all`` always describe the whole set."""
    from collections import Counter
    from src.services import kb_overview as _kb

    def _load_findings():
        with get_db_session() as db:
            pend = _ES.pending_findings(db)
            pend_dicts = {k: [_ES.finding_to_dict(f) for f in v] for k, v in pend.items()}
            # Inside the session on purpose: the rows expire when it closes, and
            # reading f.kind afterwards raised DetachedInstanceError the moment a
            # single pending finding existed (500 on the whole page).
            findings_summary = Counter(_ES.finding_base(f.kind) for v in pend.values() for f in v)
        return pend_dicts, findings_summary

    pend_dicts, findings_summary = await run_read(_load_findings)
    rows = []
    for i in await _kb.classified_items():
        if not i["downloaded"] or (category and i["category"] != category):
            continue
        prk = i["plex_rating_key"]
        reasons = _ES.attention_reasons(
            i["state"], i.get("error"), i.get("attempt_count") or 0,
            i.get("match_basis"), i.get("match_confidence"),
            has_external_id=_kb.has_external_id(i),
            findings=pend_dicts.get(prk, ()))
        if reasons:
            rows.append((reasons, i))
    order = {r: n for n, r in enumerate(_ES.ATTENTION_ORDER)}
    rows.sort(key=lambda t: (min(order.get(r, 99) for r in t[0]),
                             -(t[1].get("attempt_count") or 0),
                             (t[1].get("title") or "").lower()))
    by_reason = Counter(r for reasons, _ in rows for r in reasons)
    total_all = len(rows)
    if reason:
        rows = [t for t in rows if reason in t[0]]
    limit = max(1, min(int(limit or 100), 500))
    offset = max(0, int(offset or 0))
    page = rows[offset:offset + limit]
    det = await run_read(_row_details, [i["plex_rating_key"] for _, i in page])
    pins = await run_read(_pins_for, [i for _, i in page])
    now = datetime.utcnow()
    return {
        "total": len(rows), "total_all": total_all, "offset": offset, "limit": limit,
        "reason": reason, "by_reason": dict(by_reason),
        "reason_definitions": _ES.ATTENTION_REASONS,
        # Every pending finding by kind — including the info-level data-quality
        # ones (no rating, malformed) that do not put an item on this page.
        "findings_summary": dict(findings_summary),
        "items": [dict(_serialize_item(i, det.get(i["plex_rating_key"]),
                                       pins.get((i["service"], i["arr_id"])), now),
                       reasons=reasons,
                       findings=pend_dicts.get(i["plex_rating_key"], []))
                  for reasons, i in page],
    }



@router.post("/findings/{finding_id}/dismiss")
def dismiss_finding(finding_id: int, payload: Optional[dict] = None,
                          user: User = Depends(require_admin)):
    """Dismiss: silenced for good — the audit will not raise it again."""
    from src.database.models import EnrichmentFinding as F
    with get_db_session() as db:
        row = db.query(F).filter(F.id == finding_id).first()
        if not row:
            raise UserError(404, "err.enrich.no_finding")
        row.status, row.dismissed_at, row.resolved_by = "dismissed", datetime.utcnow(), user.id
        if (payload or {}).get("note"):
            row.note = str(payload["note"])[:500]
        db.commit()
    return {"success": True, "message": spec("kb.finding_dismissed")}



def _check_service(service: str) -> None:
    if service not in _SERVICES:
        raise UserError(400, "err.enrich.bad_service")


@router.post("/items/{service}/{arr_id}/retry")
def enrichment_item_retry(service: str, arr_id: int, user: User = Depends(require_admin)):
    """Retry now: attempts back to zero, cached rows purged, row re-queued —
    the next enrichment run picks the item up (or start one)."""
    from src.services import kb_overview as _kb
    _check_service(service)
    category = _derive_category(service, arr_id)
    res = _purge_and_requeue_item(service, arr_id, category)
    _kb.invalidate()
    return {"success": True, "category": category, **res,
            "message": spec("kb.attempts_reset")}


@router.post("/items/{service}/{arr_id}/ignore")
def enrichment_item_ignore(service: str, arr_id: int, user: User = Depends(require_admin)):
    """Ignore: the owner accepts that this item stays unenriched. Held back by
    the pre-filter, excluded from the open count, its own KB column."""
    from src.database.models import ArrEnrichmentStatus as _AES
    from src.services import kb_overview as _kb
    _check_service(service)
    category = _derive_category(service, arr_id)
    prk = f"{service}:{arr_id}"
    with get_db_session() as db:
        row = db.query(EnrichmentStatus).filter(EnrichmentStatus.plex_rating_key == prk).first()
        arr = db.query(_AES).filter(_AES.service == service, _AES.arr_id == arr_id).first()
        title = (row.title if row else None) or (arr.title if arr else None) or prk
        if not row:
            row = EnrichmentStatus(plex_rating_key=prk, title=title, media_category=category)
            db.add(row)
        row.enriched = False
        row.enriched_at = None
        row.error = _ES.IGNORED_ERROR
        row.next_retry_at = None
        if arr:
            arr.enriched = False
            arr.error = _ES.IGNORED_ERROR
        db.commit()
    _kb.invalidate()
    return {"success": True, "category": category,
            "message": spec("kb.ignored_toast")}


@router.delete("/items/{service}/{arr_id}/ignore")
def enrichment_item_unignore(service: str, arr_id: int, user: User = Depends(require_admin)):
    """Un-ignore: back into the queue (a fresh start for the backoff)."""
    from src.services import kb_overview as _kb
    _check_service(service)
    category = _derive_category(service, arr_id)
    res = _purge_and_requeue_item(service, arr_id, category)
    _kb.invalidate()
    return {"success": True, "category": category, **res, "message": spec("kb.back_in_queue")}


@router.get("/cache-inventory")
def cache_inventory(user: User = Depends(get_current_user)):
    """Cache transparency (how many Wikipedia/TVDB/OMDb entries are cached
    and how many of them are old). One SQL pass:
    per-class rows/live/expired/MB plus field-level coverage (Wikipedia
    significance, OMDb writer/awards, reception) inside the raw layer."""
    from src.cache.metadata_cache import MetadataCache

    def _cls(key: str) -> str:
        parts = key.split(":", 2)
        return parts[1] if parts[0] == "v2" and len(parts) > 1 else parts[0]

    classes: dict = {}
    cov = {"raw_total": 0, "significance_checked": 0, "significance_text": 0,
           "reception_checked": 0, "omdb_writer": 0, "omdb_awards": 0}
    mc = MetadataCache()
    try:
        for key, L, live in mc.conn.execute(
            "SELECT cache_key, length(response), "
            "expires_at > datetime('now') FROM api_cache"):
            c = classes.setdefault(_cls(key), {"rows": 0, "live": 0,
                                               "expired": 0, "mb": 0.0})
            c["rows"] += 1
            c["mb"] += (L or 0) / 1e6
            c["live" if live else "expired"] += 1
        # Field coverage inside raw rows (LIKE probes — one indexed-prefix scan)
        for (resp,) in mc.conn.execute(
            "SELECT response FROM api_cache WHERE cache_key LIKE 'v2:raw:%' "
            "OR cache_key LIKE 'raw:%'"):
            cov["raw_total"] += 1
            if '"significance_checked"' in resp:
                cov["significance_checked"] += 1
            if '"significance"' in resp:
                cov["significance_text"] += 1
            if '"reception_checked"' in resp:
                cov["reception_checked"] += 1
            if '"writer"' in resp:
                cov["omdb_writer"] += 1
            if '"awards"' in resp:
                cov["omdb_awards"] += 1
    finally:
        mc.close()
    out = [{"name": k, "rows": v["rows"], "live": v["live"],
            "expired": v["expired"], "mb": round(v["mb"], 1)}
           for k, v in sorted(classes.items(), key=lambda x: -x[1]["mb"])]
    return {"classes": out, "coverage": cov,
            "totals": {"rows": sum(c["rows"] for c in out),
                       "expired": sum(c["expired"] for c in out),
                       "mb": round(sum(c["mb"] for c in out), 1)}}


@router.post("/audit-requeue")
async def audit_requeue_enrichments(
    dry_run: bool = True,
    user: User = Depends(get_current_user),
):
    """Scan the enrichment cache for profiles with missing metadata
    (zero/absent rating, not_found sentinel) and requeue just those —
    no full-library force-clear.

    ``dry_run=true`` (default): scan + count only, change nothing — the
    frontend uses this to show a breakdown before the user commits.
    ``dry_run=false``: delete the stale cache rows + flip
    EnrichmentStatus / ArrEnrichmentStatus back to ``enriched=False``.
    The next enrichment run (scheduled or manual ``/start``) re-fetches them.
    """
    return await _audit_enrichments(dry_run=dry_run)


# ---- BACKGROUND TASKS -------------------------------------------------------


# _collect_arr_items' listing parsers. A full listing is 15-30 MB of JSON;
# parsed AND reduced to the item rows in a worker thread. They append to the
# caller's (coroutine-local) list, so a bad entry mid-list keeps the rows
# before it, as the inline loops did.
def _collect_radarr_rows(body: bytes, items: list) -> None:
    for m in json.loads(body):
        if not m.get("hasFile"):
            continue
        items.append({
            "plex_rating_key": f"radarr:{m['id']}",
            "title": m.get("title", ""),
            "series_title": None,
            "media_type": "movie",
            "tmdb_id": m.get("tmdbId"),
            "tvdb_id": None,
            "imdb_id": m.get("imdbId"),
            "year": m.get("year"),          # disambiguate same-name films
            "arr_id": m["id"],
            "service": "radarr",
        })


def _collect_sonarr_rows(body: bytes, categories: list, items: list) -> None:
    from src.services.arr_client import classify_sonarr_category
    for s in json.loads(body):
        # Pass 59: ``or {}`` — Sonarr returns "statistics": null
        # for file-less series; the .get default doesn't cover
        # a present-null value (same class as the Pass-58 fix).
        if not (s.get("statistics") or {}).get("episodeFileCount", 0):
            continue
        series_type = s.get("seriesType", "standard")
        # Pass 59: shared classifier — was ``"anime" if
        # seriesType == "anime" else "show"`` here, but the
        # deletion-proposal pipeline ALSO checked the genre
        # tag. The drift cached the same series under two
        # different category keys. One source of truth now.
        cat = classify_sonarr_category(s)
        if cat not in categories:
            continue
        items.append({
            "plex_rating_key": f"sonarr:{s['id']}",
            "title": s.get("title", ""),
            "series_title": s.get("title", ""),
            "media_type": cat,
            "tmdb_id": s.get("tmdbId"),
            "tvdb_id": s.get("tvdbId"),
            "imdb_id": None,
            "year": s.get("year"),          # disambiguate franchise entries
            "arr_id": s["id"],
            "service": "sonarr",
            "sonarr_series_type": series_type,
        })


def _collect_lidarr_rows(body: bytes, items: list) -> None:
    for a in json.loads(body):
        items.append({
            "plex_rating_key": f"lidarr:{a['id']}",
            "title": a.get("artistName", ""),
            "series_title": a.get("artistName", ""),
            "media_type": "music",
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            # Lidarr's foreignArtistId IS the MusicBrainz artist id —
            # the only reliable disambiguator for name-colliding bands
            # (several different bands share one name). Name-only lookup
            # picked the wrong artist.
            "mbid": a.get("foreignArtistId"),
            "arr_id": a["id"],
            "service": "lidarr",
        })


async def _collect_arr_items(categories: list) -> list:
    """Fetch downloaded items from configured ARR services."""
    import httpx as _httpx
    # Pass 99-fu7 (#29): reuse the diagnostic helper from library.py so an
    # aiohttp ClientConnectorError (empty str(), non-empty repr()) doesn't
    # surface as ``"ARR collect (radarr) failed: "`` with nothing after
    # the colon. The pre-fu7 logs gave zero diagnostic value when all 3
    # services failed simultaneously — could've been DNS, timeout, 401,
    # 500, the API key not being loaded, anything. Now we get the class
    # name at minimum.
    from src.routers.library import _format_arr_error
    items = []

    # Pass 99-fu7 (#29 follow-on): 60s timeout, not 10s. A large radarr
    # and lidarr library both hit ReadTimeout at 10s — the /api/v3/movie + /api/v1/artist
    # endpoints return the FULL library with per-item metadata (15-30 MB
    # JSON) which radarr/lidarr can't serialise inside 10s when under load.
    # Sonarr squeaked under the old limit, which is why it
    # sometimes worked and sometimes didn't. These are background bulk
    # fetches, so a generous timeout is correct — and 60 s was still short
    # of a big Lidarr listing, so the audit lost its Lidarr ground truth
    # every run. Now the shared read budget, with a 10 s connect.
    from src.services.arr_client import listing_timeout as _listing_timeout
    _ARR_TIMEOUT = _httpx.Timeout(_listing_timeout(), connect=10.0)
    if "movie" in categories and settings.RADARR_URL and settings.RADARR_API_KEY:
        try:
            async with _httpx.AsyncClient(verify=tls_context(), timeout=_ARR_TIMEOUT) as client:
                r = await client.get(
                    f"{settings.effective_radarr_url}/api/v3/movie",
                    headers={"X-Api-Key": settings.RADARR_API_KEY},
                )
            if r.status_code == 200:
                await asyncio.to_thread(_collect_radarr_rows, r.content, items)
        except Exception as e:
            logger.warning("ARR collect (radarr) failed: %s", _format_arr_error("radarr", e))

    if any(c in categories for c in ("show", "anime")) and settings.SONARR_URL and settings.SONARR_API_KEY:
        try:
            async with _httpx.AsyncClient(verify=tls_context(), timeout=_ARR_TIMEOUT) as client:
                r = await client.get(
                    f"{settings.effective_sonarr_url}/api/v3/series",
                    headers={"X-Api-Key": settings.SONARR_API_KEY},
                )
            if r.status_code == 200:
                await asyncio.to_thread(_collect_sonarr_rows, r.content, categories, items)
        except Exception as e:
            logger.warning("ARR collect (sonarr) failed: %s", _format_arr_error("sonarr", e))

    if "music" in categories and settings.LIDARR_URL and settings.LIDARR_API_KEY:
        try:
            async with _httpx.AsyncClient(verify=tls_context(), timeout=_ARR_TIMEOUT) as client:
                r = await client.get(
                    f"{settings.effective_lidarr_url}/api/v1/artist",
                    headers={"X-Api-Key": settings.LIDARR_API_KEY},
                )
            if r.status_code == 200:
                await asyncio.to_thread(_collect_lidarr_rows, r.content, items)
        except Exception as e:
            logger.warning("ARR collect (lidarr) failed: %s", _format_arr_error("lidarr", e))

    return items


def _library_categories_without_arr(categories: list) -> list:
    """The video categories no *arr lists: Radarr for films, Sonarr for
    series and anime. For those the media server's own library is the
    inventory. Music without Lidarr comes from its own index
    (_collect_music_index_items)."""
    out = []
    if "movie" in categories and not (settings.RADARR_URL and settings.RADARR_API_KEY):
        out.append("movie")
    if not (settings.SONARR_URL and settings.SONARR_API_KEY):
        out += [c for c in ("show", "anime") if c in categories]
    return out


def _library_sections(cats: list) -> list:
    """(section key, category) of every mapped library in ``cats``."""
    from src.database.models import LibraryConfig
    with get_db_session() as db:
        return [(c.plex_section_key, c.media_category)
                for c in db.query(LibraryConfig).filter(LibraryConfig.media_category.in_(cats)).all()]


def _collect_music_index_items() -> list:
    """The media server's music index as enrichment items, when Lidarr is
    not set up. Without this only artists someone had played got a
    profile: most of a large library's artists never had one,
    so the deletion judge knew next to nothing about exactly the
    unplayed artists it judges. Keyed like the Knowledge Base keys them
    ("lidarr:<artist key>": the index stands in Lidarr's shape), with the
    media server's MusicBrainz id where it has one. Blocking."""
    if settings.LIDARR_URL and settings.LIDARR_API_KEY:
        return []
    try:
        from src.services.lyrics import plex_artists
        arts = plex_artists()
    except Exception as e:  # noqa: BLE001 - no index: the played artists still run
        logger.warning("Music index collect failed: %s", e)
        return []
    items = []
    for a in arts or []:
        name = a.get("name") or ""
        if not name or not a.get("artist_key"):
            continue
        items.append({
            "plex_rating_key": f"lidarr:{a['artist_key']}",
            "title": name,
            "series_title": name,
            "media_type": "music",
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            "mbid": a.get("mbid") or None,
            "source": "library",
        })
    return items


async def _collect_library_items(categories: list) -> list:
    """Films and series of the media server's libraries, for the categories
    no *arr covers. Without this an install on Plex or Jellyfin alone only
    ever enriched what someone had watched: its unwatched library never got
    a profile, so recommendations from the collection had nothing to pick
    from. One item per film / series; the
    run puts these behind the watched titles."""
    cats = _library_categories_without_arr(categories)
    music = await asyncio.to_thread(_collect_music_index_items) if "music" in categories else []
    if not cats:
        return music
    sections = await run_read(_library_sections, cats)
    if not sections:
        return music
    from src.services.media_server import get_adapter
    from src.services.media_server.base import Library
    items: list = []
    try:
        ad = get_adapter()
        for key, cat in sections:
            kind = "movie" if cat == "movie" else "show"
            lib = Library(key=str(key), title="", kind=kind)
            async for it in ad.items(lib, kinds=("movie",) if kind == "movie" else ("series",)):
                ids = it.external_ids
                is_series = kind == "show"
                items.append({
                    "plex_rating_key": it.key,
                    "title": it.title,
                    "series_title": it.title if is_series else None,
                    "media_type": cat,
                    "tmdb_id": ids.tmdb_id,
                    "tvdb_id": ids.tvdb_id,
                    "imdb_id": ids.imdb_id,
                    "year": it.year,
                    "source": "library",
                })
    except Exception as e:  # noqa: BLE001 - the watched titles still run
        logger.warning("Library collect failed: %s", e)
    logger.info("Library collect (%s): %d items, %d music index artists",
                ", ".join(cats), len(items), len(music))
    return items + music


def _enrichment_order(items: list, enriched_at: dict) -> list:
    """The order a run takes its items in, before its budget cuts the list:

    1. never enriched before a refresh of an old profile;
    2. watched titles before the rest of the library - the taste vectors
       are built from what was watched, so those profiles come first;
    3. the categories in turn: the k-th film next to the k-th artist. The
       cut used to come before the turn-taking, and a library with thousands of
       listened artists filled all 2,000 places with music; not one film
       was in the first run.

    Refreshes keep oldest-first. ``enriched_at`` maps (title, category) to
    the last enrichment time."""
    rank: dict = {}
    keyed = []
    for it in items:
        key = ((it.get("series_title") or it["title"]), it["media_type"])
        ts = enriched_at.get(key)
        watched = 0 if it.get("source") == "watch_history" else 1
        if ts is None:
            slot = (0, watched)
            n = rank.get((slot, it["media_type"]), 0)
            rank[(slot, it["media_type"])] = n + 1
            keyed.append(((0, watched, n, 0.0), it))
        else:
            keyed.append(((1, 0, 0, ts.timestamp()), it))
    keyed.sort(key=lambda kv: kv[0])
    return [it for _, it in keyed]


_BATCH_SIZE = 10       # items per category per rotation slice
# Pass 99-fu3: queue depth raised from 30 → 500 so the parallel producer
# can stay well ahead of the LLM consumer. The consumer at ~5 s/item runs
# at ~12 items/min; with 8 producer workers fetching in parallel the
# producer can fill the queue inside a few seconds and then idle on
# queue.put backpressure. A 500-deep buffer means a brief LLM stall
# (model reload, etc.) doesn't make the producer waste time waiting.
_PREFETCH_DEPTH = 500
# Number of parallel producer workers. Each one independently fetches an
# item via fetch_and_prepare_raw, which internally respects per-service
# concurrency caps (TMDB 16, OMDb 4, AniList 1 via lock, Jikan 2, MB 1
# via existing semaphore). 8 workers × per-service caps means no service
# gets hammered while the slowest path (AniList sequential, MB 1 req/sec)
# keeps the queue fed for the LLM.
_PRODUCER_WORKERS = 8


def _interleave_by_cat(by_cat: dict, batch_size: int = _BATCH_SIZE) -> list:
    """Round-robin items across categories in batches so no category starves."""
    cats = [c for c in by_cat if by_cat[c]]
    offsets = {c: 0 for c in cats}
    result = []
    while True:
        added = 0
        for c in cats:
            chunk = by_cat[c][offsets[c]:offsets[c] + batch_size]
            result.extend(chunk)
            offsets[c] += len(chunk)
            added += len(chunk)
        if added == 0:
            break
    return result


def _is_rule_based(profile: dict) -> bool:
    """Return True when the profile was produced by the rule-based fallback or not-found sentinel (no LLM)."""
    src = profile.get("source") or ""
    return "rule_based" in src or src == "not_found"


def _build_not_found_sentinel(title: str, cat: str, raw: Optional[dict]) -> dict:
    """The profile-shaped record for "no usable data", built from the
    evidence ``fetch_and_prepare_raw`` returns (``_reason``, per-source
    outcomes, arr context). A legacy ``None`` yields a bare sentinel."""
    raw = raw or {}
    sentinel = {
        "source": "not_found",
        "title": title,
        "genres": [], "themes": [], "mood": [],
        "media_type": cat,
        "not_found_reason": raw.get("_reason") or _ES.REASON_NO_SOURCE,
    }
    state = dict(raw.get("_sources_state") or {})
    ctx = {k: v for k, v in (raw.get("_context") or {}).items() if v not in (None, "", [])}
    if ctx:
        state[_ES.CONTEXT_KEY] = ctx
    if state:
        sentinel["sources_state"] = state
    return sentinel


def _rollback_attempts(keys) -> int:
    """Undo this run's not-found attempts for ``keys`` — a category aborted
    on the outage guard, so those misses are suspect: one attempt back,
    due again on the next run. Returns the number of rows touched."""
    keys = [k for k in keys if k]
    n = 0
    with get_db_session() as db:
        for i in range(0, len(keys), 500):
            rows = db.query(EnrichmentStatus).filter(
                EnrichmentStatus.plex_rating_key.in_(keys[i:i + 500]),
                EnrichmentStatus.attempt_count > 0,
            ).all()
            for r in rows:
                r.attempt_count = (r.attempt_count or 1) - 1
                r.next_retry_at = None
                n += 1
        db.commit()
    return n


async def _write_enrichment_db(item: dict, profile, cat: str, *,
                               fresh_attempt: bool = False) -> bool:
    """Write EnrichmentStatus + ArrEnrichmentStatus + propagate series cache.

    ``fresh_attempt`` = this write ends a real fetch round (the producer).
    Only then does a not-found sentinel count an attempt and move the
    backoff; the cache-reconcile path passes False. Returns True when an
    attempt was counted (the producer remembers those keys for the
    outage rollback)."""
    from src.database.models import ArrEnrichmentStatus
    canonical_title = item.get("series_title") or item["title"]

    is_not_found = profile is not None and profile.get("source") == "not_found"
    llm_ok       = profile is not None and not _is_rule_based(profile)
    has_data     = profile is not None
    # enriched=True  + error=None                → LLM done; never retried
    # enriched=True  + error="rule_based…"       → has data; retried for upgrade
    # enriched=True  + error="Not found: …"      → no external data; retried per backoff
    # enriched=False + error="Processing failed" → LLM/pipeline failed; always retried
    if profile is None:
        error = _ES.PROCESSING_FAILED_ERROR
    elif llm_ok:
        error = None
    elif is_not_found:
        error = _ES.not_found_error(profile.get("not_found_reason"))
    else:
        error = _ES.RULE_BASED_ERROR
    counted = False
    attempts_after = 0

    # On the DB writer thread; the helper hands back what the code below
    # needs (the attempt bookkeeping) as plain values.
    def _write_status():
        counted, attempts_after = False, 0
        with get_db_session() as db:
            # Pass 29: look up by plex_rating_key — that's the UNIQUE
            # column on the table. The previous (title, media_category)
            # lookup missed rows whose plex_rating_key was already taken
            # but whose stored title had drifted (arr renamed the series,
            # or category changed) → db.add() then crashed on
            #   UNIQUE constraint failed: enrichment_status.plex_rating_key
            # Looking up by the actual unique key fixes that AND lets us
            # update the title/category in place when they've shifted.
            status = db.query(EnrichmentStatus).filter(
                EnrichmentStatus.plex_rating_key == item["plex_rating_key"],
            ).first()
            if not status:
                status = EnrichmentStatus(
                    plex_rating_key=item["plex_rating_key"],
                    title=canonical_title,
                    media_category=cat,
                )
                db.add(status)
            else:
                # Existing row — refresh descriptive fields in case the
                # arr renamed the series or the category was re-derived.
                status.title          = canonical_title
                status.media_category = cat
            status.enriched    = has_data
            status.enriched_at = datetime.utcnow() if has_data else None
            status.error       = error
            # Healing: the attempt counter behind the not-found backoff.
            # A fresh miss counts and schedules the next try; a reconcile
            # leaves the counter alone; a real profile resets it.
            _now = datetime.utcnow()
            if is_not_found:
                if fresh_attempt:
                    status.attempt_count   = (status.attempt_count or 0) + 1
                    status.last_attempt_at = _now
                    status.next_retry_at   = _ES.next_retry_at(status.attempt_count, _now)
                    counted = True
                attempts_after = status.attempt_count or 0
            elif llm_ok:
                status.attempt_count = 0
                status.next_retry_at = None
            if profile is not None:
                if profile.get("match_basis"):
                    status.match_basis = str(profile["match_basis"])[:16]
                if profile.get("match_confidence") is not None:
                    try:
                        status.match_confidence = float(profile["match_confidence"])
                    except (TypeError, ValueError):
                        pass
            # Phase 2 #38a: persist per-item source-state + tier when
            # the profile carries them. Only writes the columns when
            # the profile actually has the keys — keeps legacy paths
            # (not_found sentinels, rule-based fallbacks, chat-cascade
            # raw saves) leaving the columns NULL so #41's scheduler
            # query (``WHERE fetch_tier='fast' AND provisional=1``)
            # still selects exactly the items we mean.
            #
            # Phase 2 #39 step 3: the consumer is now ALWAYS the
            # FIRST writer for streamed items — the finalizer is
            # spawned in ``_consume_entry`` only AFTER this
            # _write_enrichment_db commits. So the consumer writes
            # the initial fast/provisional=True snapshot, and the
            # finalizer's later UPDATE flips it to full/False once
            # slow sources are back. This is what makes the UI's
            # 🌗 provisional bucket actually light up as items
            # pass through — the previous "race-skip if already
            # full" guard prevented re-enrichment runs from
            # overwriting stale rows AND hid the provisional state.
            if profile is not None:
                if "fetch_tier" in profile:
                    status.fetch_tier = profile["fetch_tier"]
                if "sources_state" in profile:
                    try:
                        status.sources_state = json.dumps(
                            profile["sources_state"],
                            separators=(",", ":"),
                            sort_keys=True,
                        )
                    except (TypeError, ValueError) as _je:
                        logger.debug(
                            "[enrichment] sources_state JSON encode failed for "
                            "'%s': %s — skipping", canonical_title, _je,
                        )
                if "provisional" in profile:
                    status.provisional = bool(profile["provisional"])
            db.commit()
        return counted, attempts_after

    for _attempt in range(5):
        try:
            counted, attempts_after = await run_write(_write_status)
            break
        except Exception as _e:
            if "database is locked" in str(_e) and _attempt < 4:
                await asyncio.sleep(1.0 * (_attempt + 1))
            else:
                raise

    if profile and item.get("arr_id") and item.get("service"):
        def _write_arr_status():
            with get_db_session() as db:
                arr_s = db.query(ArrEnrichmentStatus).filter(
                    ArrEnrichmentStatus.service == item["service"],
                    ArrEnrichmentStatus.arr_id == item["arr_id"],
                ).first()
                if not arr_s:
                    arr_s = ArrEnrichmentStatus(
                        service=item["service"],
                        arr_id=item["arr_id"],
                        category=cat,
                        title=canonical_title,
                        tmdb_id=item.get("tmdb_id"),
                        tvdb_id=item.get("tvdb_id"),
                    )
                    db.add(arr_s)
                arr_llm_ok = not _is_rule_based(profile)
                arr_s.enriched    = arr_llm_ok
                arr_s.enriched_at = datetime.utcnow() if arr_llm_ok else None
                arr_s.error       = error          # mirrored: the arr-keyed view used to lie
                db.commit()

        await run_write(_write_arr_status)
    elif profile and canonical_title:
        def _mirror_arr_status():
            with get_db_session() as db:
                arr_match = db.query(ArrEnrichmentStatus).filter(
                    ArrEnrichmentStatus.title == canonical_title,
                    ArrEnrichmentStatus.category == cat,
                    ArrEnrichmentStatus.enriched == False,
                ).first()
                if arr_match:
                    arr_llm_ok = not _is_rule_based(profile)
                    arr_match.enriched    = arr_llm_ok
                    arr_match.enriched_at = datetime.utcnow() if arr_llm_ok else None
                    arr_match.error       = error
                    db.commit()

        try:
            await run_write(_mirror_arr_status)
        except Exception as e:
            _ES.log_topup_failure(logger, "[enrich] arr status mirror", canonical_title, e)

    if not profile:
        return counted

    if profile:
        from src.cache.metadata_cache import MetadataCache as _MC
        is_not_found = profile.get("source") == "not_found"
        # not_found sentinel: lives as long as the backoff wait (>= 3 days) so
        #   the cache and the DB row agree on when the item is due again.
        # Rule-based fallbacks: 1-day TTL so they are retried next run.
        # LLM-enriched profiles: effectively no time expiry (10y) — the profile
        #   is OUR product, invalidated by _source_hash / prompt_version, not
        #   by a calendar. The old 90d expiry silently killed entries while
        #   enrichment_status kept saying "enriched", so runs skipped exactly
        #   the items whose cache had rotted.
        cache_days = (_ES.sentinel_cache_days(attempts_after) if is_not_found
                      else (1 if _is_rule_based(profile) else 3650))
        # The series' other play rows share the profile (episodes / tracks).
        related_pids: list = []
        if cat in ("show", "anime") and item.get("series_title"):
            related_pids = await run_read(_related_play_keys, item["series_title"], cat, 1000)
        elif cat == "music" and item.get("series_title"):
            related_pids = await run_read(_related_play_keys, item["series_title"], "music", 5000)

        # The metadata cache is its own SQLite file: written from a worker,
        # never from the loop and never on the DB writer thread.
        def _write_cache():
            _c = _MC()
            # Change-based invalidation anchor: remember which raw payload this
            # polish was built from. Profiles no longer age out by TIME — the
            # pre-filter re-enriches when a future raw refresh changes this hash
            # (metadata actually changed) or when the cache entry is dead.
            try:
                _sh = _raw_source_hash(_c, cat, [
                    item.get("plex_rating_key"), item.get("tmdb_id"),
                    item.get("tvdb_id"), item.get("anilist_id"),
                    (item.get("series_title") or item.get("title") or "")[:40],
                ])
                if _sh:
                    profile["_source_hash"] = _sh
            except Exception as e:
                # No anchor only means the next raw refresh re-polishes this item.
                _ES.log_topup_failure(logger, "[enrich] source hash", canonical_title, e)
            _c.set_cache(f"enriched:{cat}:{item['plex_rating_key']}", profile, days=cache_days)
            for rpid in related_pids:
                if rpid != item["plex_rating_key"]:
                    _c.set_cache(f"enriched:{cat}:{rpid}", profile, days=cache_days)
            _c.close()

        await asyncio.to_thread(_write_cache)
        # Only mark related episodes as enriched when LLM succeeded
        if cat in ("show", "anime") and item.get("series_title") and not _is_rule_based(profile):
            def _mark_related():
                with get_db_session() as _db:
                    _db.query(EnrichmentStatus).filter(
                        EnrichmentStatus.media_category == cat,
                        EnrichmentStatus.plex_rating_key.in_(related_pids),
                    ).update({"enriched": True, "enriched_at": datetime.utcnow()},
                             synchronize_session=False)
                    _db.commit()

            await run_write(_mark_related)
    return counted


def _related_play_keys(series_title: str, media_type: str, cap: int) -> list:
    """plex_item_ids of the watch-history rows of one series / artist."""
    with get_db_session() as _db:
        return [
            r.plex_item_id
            for r in _db.query(WatchHistoryEntry).filter(
                WatchHistoryEntry.series_title == series_title,
                WatchHistoryEntry.media_type == media_type,
            ).with_entities(WatchHistoryEntry.plex_item_id).limit(cap).all()
        ]


def _raw_source_hash(cache, cat: str, keys: list) -> Optional[str]:
    """Stable hash of the first LIVE raw:* payload for this item — the anchor
    for change-based profile invalidation: polish stores it as _source_hash;
    the pre-filter re-enriches when the current raw hash differs (metadata
    genuinely changed). None when no live raw entry exists (no verdict)."""
    import hashlib
    for k in keys:
        if not k:
            continue
        try:
            row = cache.get_cache(f"raw:{cat}:{k}")
        except Exception as e:
            _ES.log_topup_failure(logger, "[enrich] raw hash read", k, e)
            continue
        resp = (row or {}).get("response")
        if isinstance(resp, dict) and resp:
            try:
                blob = json.dumps(resp, sort_keys=True, default=str)
                return hashlib.sha1(blob.encode("utf-8", "replace"),
                                    usedforsecurity=False).hexdigest()
            except (TypeError, ValueError):
                return None   # not serialisable - no anchor, no verdict
    return None


def _emb_cache_item_keys(categories: list) -> set:
    """Item keys the taste engine files embedding caches under for these
    categories: watch-history plex_item_ids (per media_type) plus the
    enrichment rows' keys (music embeds per ARTIST, keyed by the enrichment
    row's plex_rating_key, not the play row's)."""
    keys: set = set()
    with get_db_session() as db:
        for (k,) in db.query(WatchHistoryEntry.plex_item_id).filter(
                WatchHistoryEntry.media_type.in_(categories)).distinct():
            if k:
                keys.add(str(k))
        for (k,) in db.query(EnrichmentStatus.plex_rating_key).filter(
                EnrichmentStatus.media_category.in_(categories)):
            if k:
                keys.add(str(k))
    return keys


def _clear_emb_caches(conn, item_keys: set) -> tuple:
    """Delete the ``emb:`` / ``emb_ts:`` cache rows of ``item_keys`` only.

    The key (``{ver}:emb:{model}:{pid}``, legacy ``{ver}:emb:{pid}``) carries
    no category, and both the model tag and the pid may contain colons, so
    rows are matched on the ``:{pid}`` suffix. That can over-match a pid
    that is a suffix of another ("123" vs "radarr:123") — harmless, the
    other item just re-embeds once; under-matching would keep stale vectors.
    Returns (emb rows, emb_ts rows) deleted."""
    from src.cache.metadata_cache import _CACHE_VERSION as _CV
    if not item_keys:
        return 0, 0
    suffixes = tuple(f":{k}" for k in item_keys)
    emb_pre, ts_pre = f"{_CV}:emb:", f"{_CV}:emb_ts:"
    # Coarse LIKE (also hits e.g. "embed…" keys); the startswith below decides.
    rows = conn.execute(
        "SELECT cache_key FROM api_cache WHERE cache_key LIKE ?", (f"{_CV}:emb%",),
    ).fetchall()
    doomed_emb, doomed_ts = [], []
    for (key,) in rows:
        if key.startswith(ts_pre):
            rest, bucket = key[len(ts_pre) - 1:], doomed_ts
        elif key.startswith(emb_pre):
            rest, bucket = key[len(emb_pre) - 1:], doomed_emb
        else:
            continue
        if rest.endswith(suffixes):
            bucket.append(key)
    doomed = doomed_emb + doomed_ts
    for i in range(0, len(doomed), 500):
        chunk = doomed[i:i + 500]
        conn.execute(
            f"DELETE FROM api_cache WHERE cache_key IN ({','.join('?' * len(chunk))})",  # nosec B608 - placeholders are literal "?" marks, values bound below
            chunk)
    return len(doomed_emb), len(doomed_ts)


def _counts_toward_abort(te) -> bool:
    """Whether a transient failure counts toward the lane's abort streak.

    The streak is for an outage: an upstream answering 429/5xx or not at
    all. A fallback that is down while another source answered with a miss
    is not one (e.g. Jikan unreachable, AniList answering) — the item
    still stays due, but the lane goes on with the items the other source
    can serve, instead of five such items ending it for the run."""
    sources = getattr(te, "sources", None)
    if not sources:
        return True
    statuses = [st.get("status") for k, st in sources.items()
                if not str(k).startswith("_") and isinstance(st, dict)]
    return all(s in ("transient", "skipped") for s in statuses)


async def _run_enrichment(user_id: int, categories: list, source: str,
                          limit: Optional[int], force: bool = False,
                          fast_only: bool = False,
                          specific_plex_rating_keys: Optional[List[str]] = None):
    """Single-worker producer-consumer enrichment pipeline.

    Producer: fetches API metadata (TMDB/AniList/MusicBrainz) concurrently.
    Consumer: single LLM worker processes items sequentially; yields to curator calls.
    Items rotate across categories in batches so no category starves.
    Crash-safe: EnrichmentStatus.enriched is only set True after the LLM succeeds.
    Rule-based fallbacks leave enriched=False and cache for 1 day — retried next run.

    Phase 2 #38b: ``fast_only=True`` skips slow sources at fetch time
    (MB for music, Jikan for anime, supplements for movie/show). Each
    item lands fetch_tier="fast" + provisional=True; the source-upgrade
    scheduler (#41) promotes provisional rows to "full" later in the
    background.

    Phase 2 #41: ``specific_plex_rating_keys`` targets a fixed list of
    rows for re-enrichment (used by the hourly source-upgrade job to
    promote provisional items). When provided, the producer skips
    watch_history + ARR collect and builds pitems directly from those
    keys via EnrichmentStatus + MediaIdentity. ``categories`` / ``source``
    / ``limit`` are then ignored.
    """
    # Audit #4: the lock-release finally must cover the WHOLE body —
    # the force-clear block, the set_state calls and task_monitor.create
    # used to sit BEFORE the try; an exception there stranded the lock
    # until restart.
    try:
        # Normalize legacy source value
        if source == "all":
            source = "both"

        if force:
            logger.info("Force re-enrichment requested -- clearing cache for %s (source=%s)", categories, source)
            try:
                from src.cache.metadata_cache import MetadataCache
                from src.database.models import ArrEnrichmentStatus
                # Cache file first (from a worker), then the status rows on
                # the DB writer thread — the same order as before.
                def _clear_cache():
                    # One sqlite3 handle (MetadataCache.conn) instead of two pointed
                    # at the same file — concurrent writers used to deadlock here.
                    _mc = MetadataCache()
                    try:
                        # Phase 2 #39 fix: every key in api_cache is prefixed with the
                        # ``_CACHE_VERSION`` (currently "v2:") by ``MetadataCache.set_cache``.
                        # The pre-fix LIKE 'enriched:{cat}:%' matched zero rows, so
                        # ``force=True`` silently never cleared the polished cache —
                        # users hitting "🔄 Force Re-Enrich" expected a fresh fetch but
                        # got cache-hits via the polished tier-1 path. Documented as a
                        # latent bug in ARCHITECTURE.md chapter 18 since #38a; fixed now so
                        # force re-enrich actually does what its name promises +
                        # streaming-merge (#39) fires for every item.
                        from src.cache.metadata_cache import _CACHE_VERSION as _CV
                        for cat in categories:
                            if source in ("watch_history", "both"):
                                deleted = _mc.conn.execute(
                                    "DELETE FROM api_cache WHERE cache_key LIKE ?",
                                    (f"{_CV}:enriched:{cat}:%",)
                                ).rowcount
                                logger.info("Cleared %d cache entries for %s", deleted, cat)
                            elif source == "arr":
                                # Clear only ARR-sourced cache keys (radarr/sonarr/lidarr prefixes).
                                deleted = 0
                                for svc in ("radarr", "sonarr", "lidarr"):
                                    deleted += _mc.conn.execute(
                                        "DELETE FROM api_cache WHERE cache_key LIKE ?",
                                        (f"{_CV}:enriched:{cat}:{svc}:%",)
                                    ).rowcount
                                logger.info("Cleared %d ARR cache entries for %s", deleted, cat)

                        # Pass 46 (Bug 4 / B7): also wipe per-item embedding caches.
                        # ``emb:{pid}`` and ``emb_ts:{pid}`` live with a 90-day TTL
                        # and gate re-embedding by ts comparison; force-re-enrich
                        # MUST drop them or the next taste-vector recompute keeps
                        # reusing vectors built from the now-deleted old profiles.
                        # Only run on watch_history / both — emb caches are keyed
                        # by plex_rating_key, which arr-only items don't have.
                        # Scoped to the REQUESTED categories: the old blanket
                        # LIKE '%:emb:%' made a one-category force re-enrich
                        # throw away every other category's vectors too.
                        if source in ("watch_history", "both"):
                            emb_deleted, emb_ts_deleted = _clear_emb_caches(
                                _mc.conn, _emb_cache_item_keys(categories))
                            logger.info(
                                "Cleared %d emb + %d emb_ts cache rows for %s",
                                emb_deleted, emb_ts_deleted, categories,
                            )

                        _mc.conn.commit()
                    finally:
                        _mc.close()

                await asyncio.to_thread(_clear_cache)

                def _reset_status():
                    with get_db_session() as db:
                        if source in ("watch_history", "both"):
                            db.query(EnrichmentStatus).filter(
                                EnrichmentStatus.media_category.in_(categories)
                            ).update({"enriched": False, "error": None, "enriched_at": None},
                                     synchronize_session=False)
                        if source in ("arr", "both"):
                            db.query(ArrEnrichmentStatus).filter(
                                ArrEnrichmentStatus.category.in_(categories)
                            ).update({"enriched": False, "enriched_at": None},
                                     synchronize_session=False)
                        db.commit()

                await run_write(_reset_status)
            except Exception as e:
                logger.warning("Force-clear failed: %s", e)

        import json as _json
        # The route already acquired the enrichment_running lock atomically via
        # acquire_state_lock(); we don't need to set it again here. The flag
        # is released in the finally-block at the end of this function.
        await run_write(set_state, "enrichment_progress", "0")
        # Persist settings so a startup-resume uses the exact same parameters
        await run_write(set_state, "enrichment_last_settings", _json.dumps({
            "categories": categories,
            "source": source,
            "limit": limit,
            # Audit #8: without these a interrupted upgrade/fast run resumed
            # as a FULL run (or a no-op with source="upgrade")
            "fast_only": fast_only,
            "specific": bool(specific_plex_rating_keys),
        }))
        await run_write(set_state, "enrichment_interrupted", "1")
        setup_task = task_monitor.create(
            name=spec("task.enrich.setup"),
            category="enrichment",
            tags=categories,
        )
        task_monitor.start(setup_task)

        # Phase 2 #41: targeted re-enrichment for the source-upgrade job.
        # ``specific_plex_rating_keys`` short-circuits the watch_history +
        # ARR collect path — we look up each key directly in EnrichmentStatus
        # (canonical title + category) and MediaIdentity (cross-ref IDs)
        # and build pitems in one shot. ``categories`` / ``source`` /
        # ``limit`` / ``force`` are all ignored in this mode.
        if specific_plex_rating_keys:
            from src.database.models import MediaIdentity
            items = []
            # ORM rows stay inside the worker; only the item dicts come back.
            def _hydrate():
                with get_db_session() as db:
                    # Hydrate from EnrichmentStatus (gives us title + cat for
                    # the producer) joined with MediaIdentity (gives us tmdb /
                    # anilist / anidb / tvdb / imdb IDs the producer threads
                    # into fetch_and_prepare_raw).
                    es_rows = {
                        es.plex_rating_key: es for es in db.query(EnrichmentStatus).filter(
                            EnrichmentStatus.plex_rating_key.in_(specific_plex_rating_keys)
                        )
                    }
                    mi_rows = {
                        mi.plex_rating_key: mi for mi in db.query(MediaIdentity).filter(
                            MediaIdentity.plex_rating_key.in_(specific_plex_rating_keys)
                        )
                    }
                    missing = [k for k in specific_plex_rating_keys if k not in es_rows]
                    if missing:
                        logger.warning("[upgrade] %d of %d specific keys have no EnrichmentStatus row "
                                       "(will skip): %s", len(missing), len(specific_plex_rating_keys),
                                       missing[:5])
                    for prk, es in es_rows.items():
                        mi = mi_rows.get(prk)
                        items.append({
                            "plex_rating_key": prk,
                            "title": es.title,
                            # The producer uses series_title for show/anime/music
                            # canonical dedup; setting it = title is safe for
                            # the upgrade path since we're targeting one key.
                            "series_title": es.title if es.media_category in ("show","anime","music") else None,
                            "media_type": es.media_category,
                            "tmdb_id":    mi.tmdb_id    if mi else None,
                            "anilist_id": mi.anilist_id if mi else None,
                            "anidb_id":   mi.anidb_id   if mi else None,
                            "tvdb_id":    mi.tvdb_id    if mi else None,
                            "imdb_id":    mi.imdb_id    if mi else None,
                            "source": "upgrade",
                        })

            await run_read(_hydrate)
            logger.info("[upgrade] Targeted re-enrichment: hydrated %d items from %d keys",
                        len(items), len(specific_plex_rating_keys))
            # The pipeline lanes are built per category: the caller's empty
            # list made it start 0 lanes and process none of these items, every
            # hour (log: "N items across []", "0 processed").
            # Derived here, after the force-clear above: that one wipes whole
            # categories' caches and must stay a no-op for a targeted run.
            categories = sorted({i["media_type"] for i in items if i.get("media_type")})
        else:
            # Step 1: collect from watch history (skip when arr-only)
            items = []
            watch_keys: set = set()
            if source in ("watch_history", "both"):
                items, watch_keys = await run_read(
                    _collect_history_items, user_id, categories)

            # Step 2: merge ARR items when source includes arr
            if source in ("arr", "both"):
                task_monitor.update(setup_task, message=spec("task.enrich.fetching_arr"))
                arr_items = await _collect_arr_items(categories)
                for ai in arr_items:
                    if not _twin_of_watched(ai, watch_keys):
                        items.append(ai)
                        if ai["media_type"] == "music":
                            watch_keys.add((ai.get("series_title") or ai["title"]).lower().strip())
                logger.info("After ARR merge: %d total items", len(items))
                # The library itself where no *arr lists it (Plex or
                # Jellyfin alone), behind the watched titles.
                for li in await _collect_library_items(categories):
                    key = (li.get("series_title") or li["title"]).lower().strip()
                    if key and key not in watch_keys:
                        items.append(li)
                        watch_keys.add(key)

            # Step 3: deduplicate
            deduped: list = []
            seen: set = set()
            for item in items:
                key = _run_dedupe_key(item)
                if key is None:
                    continue
                # Note: previously we nullified ``tmdb_id > 200000`` here
                # as a defence against episode-level TMDB IDs leaking out
                # of older sync paths. Current plex_sync writes series-level
                # IDs (via grandparent_key) — and TMDB series IDs legitimately
                # exceed 1 M, so the magnitude heuristic now corrupts good
                # data. Removed; MediaIdentity remains the canonical override.
                if key not in seen:
                    seen.add(key)
                    deduped.append(dict(item))

            logger.info("Deduped %d -> %d unique items across %s", len(items), len(deduped), categories)
            items = deduped

            # Step 4: enrich IDs from MediaIdentity (watch history items only)
            wh_keys = [i["plex_rating_key"] for i in items if not str(i["plex_rating_key"]).startswith(("radarr:", "sonarr:", "lidarr:"))]
            if wh_keys:
                from src.database.models import MediaIdentity

                def _load_ids():
                    with get_db_session() as db:
                        return {
                            mi.plex_rating_key: {
                                "tvdb_id": mi.tvdb_id, "imdb_id": mi.imdb_id,
                                "anilist_id": mi.anilist_id, "tmdb_id": mi.tmdb_id,
                            }
                            for mi in db.query(MediaIdentity).filter(
                                MediaIdentity.plex_rating_key.in_(wh_keys)
                            ).all()
                        }

                id_map = await run_read(_load_ids)
                for item in items:
                    ids = id_map.get(item["plex_rating_key"], {})
                    if ids.get("tvdb_id"):    item["tvdb_id"]    = ids["tvdb_id"]
                    if ids.get("imdb_id"):    item["imdb_id"]    = ids["imdb_id"]
                    if ids.get("anilist_id"): item["anilist_id"] = ids["anilist_id"]
                    # MediaIdentity is the canonical resolved-IDs table — when it
                    # has a tmdb_id, prefer it over whatever the upstream
                    # (ARR / Plex Guid) gave us. (Previously gated on a magnitude
                    # heuristic ``> 200000`` that no longer holds for real TMDB IDs.)
                    if ids.get("tmdb_id"):
                        item["tmdb_id"] = ids["tmdb_id"]

            # Step 5: pre-filter already-enriched (single bulk DB query)
            # Only skip items that are FULLY LLM-enriched (enriched=True AND error IS NULL).
            # Rule-based items (enriched=True, error set) are kept for LLM upgrade retries.
            # Items with no data (enriched=False) are always retried.
            if not force:
                def _load_prefilter():
                    with get_db_session() as db:
                        enriched_set = {
                            (r.title, r.media_category)
                            for r in db.query(EnrichmentStatus.title, EnrichmentStatus.media_category)
                            .filter(
                                EnrichmentStatus.enriched == True,
                                EnrichmentStatus.error.is_(None),
                            ).all()
                        }
                        # Healing: hold back not-found rows whose backoff wait is
                        # not over and rows the owner ignored (force=True bypasses
                        # both). Keyed by plex_rating_key — arr items and their
                        # rows share the "svc:id" shape.
                        _now = datetime.utcnow()
                        held_keys: dict = {}
                        for _prk, _err, _nra in db.query(
                                EnrichmentStatus.plex_rating_key, EnrichmentStatus.error,
                                EnrichmentStatus.next_retry_at,
                        ).filter(EnrichmentStatus.error.isnot(None)).all():
                            _el = (_err or "").lower()
                            if _el.startswith("ignored"):
                                held_keys[_prk] = ("ignored", None)
                            elif _el.startswith("not found") and not _ES.is_due(_nra, _now):
                                held_keys[_prk] = ("waiting", _nra)
                    return enriched_set, held_keys

                enriched_set, held_keys = await run_read(_load_prefilter)
                # The enriched flag alone is NOT enough to skip: for months the
                # 90d cache TTL silently killed enriched:* entries while the
                # flag stayed True, so every run skipped exactly the items
                # whose profile had rotted ("no synopsis" at "100% enriched").
                # Skip only when a LIVE cache entry exists
                # under ANY historic key shape AND its source metadata hasn't
                # changed since the polish (_source_hash, user decision:
                # change-based invalidation instead of time-based).
                from src.cache.metadata_cache import MetadataCache as _PMC
                # Reads every live profile key: in a worker, off the loop.
                def _prefilter_live(items):
                    _pc = _PMC()
                    try:
                        _live = _pc.live_key_set("enriched:")

                        def _live_enriched_key(it):
                            mt = it["media_type"]
                            mts = ("show", "anime") if mt in ("show", "anime") else (mt,)
                            cands = [
                                it.get("plex_rating_key"), it.get("tmdb_id"),
                                it.get("tvdb_id"), it.get("anilist_id"),
                                (it.get("series_title") or it.get("title") or "")[:40],
                                (it.get("title") or "")[:40],
                            ]
                            for m in mts:
                                for k in cands:
                                    if k and f"enriched:{m}:{k}" in _live:
                                        return f"enriched:{m}:{k}"
                            return None

                        before = len(items)
                        kept, n_dead, n_changed, n_skipped, n_check_err = [], 0, 0, 0, 0
                        for i in items:
                            fkey = ((i.get("series_title") or i["title"]), i["media_type"])
                            if fkey not in enriched_set:
                                kept.append(i)
                                continue
                            lk = _live_enriched_key(i)
                            if lk is None:
                                n_dead += 1          # flag says enriched, cache is gone
                                kept.append(i)
                                continue
                            try:
                                prof = (_pc.get_cache(lk) or {}).get("response") or {}
                                sh = prof.get("_source_hash")
                                if sh:
                                    _, _cat, _key = lk.split(":", 2)
                                    cur = _raw_source_hash(_pc, _cat, [_key])
                                    if cur and cur != sh:
                                        n_changed += 1   # source metadata changed
                                        kept.append(i)
                                        continue
                            except Exception as _pe:
                                # This was `pass` → n_skipped: an unreadable profile
                                # or hash check counted as "live-enriched" and the
                                # item silently dropped out of the run. Keep it.
                                n_check_err += 1
                                if n_check_err == 1:
                                    logger.warning(
                                        "Pre-filter: freshness check failed for %r — keeping "
                                        "it in the run: %r", i.get("title"), _pe, exc_info=True)
                                kept.append(i)
                                continue
                            n_skipped += 1
                        items = kept
                        if n_check_err > 1:
                            logger.warning("Pre-filter: freshness check failed for %d items "
                                           "(kept in the run)", n_check_err)
                    finally:
                        _pc.close()
                    return items, before, n_skipped, n_dead, n_changed

                items, before, n_skipped, n_dead, n_changed = await asyncio.to_thread(
                    _prefilter_live, items)
                logger.info(
                    "Pre-filter: %d -> %d items (skipped %d live-enriched; revived "
                    "%d dead-cache + %d metadata-changed; kept rule-based/failed)",
                    before, len(items), n_skipped, n_dead, n_changed)
                if held_keys:
                    _n0 = len(items)
                    items = [i for i in items if i.get("plex_rating_key") not in held_keys]
                    _held = [held_keys[k] for k in held_keys]
                    _due_times = [t for kind, t in _held if kind == "waiting" and t]
                    logger.info(
                        "Pre-filter: held back %d items (%d ignored, %d waiting on the "
                        "not-found backoff%s)",
                        _n0 - len(items),
                        sum(1 for kind, _ in _held if kind == "ignored"),
                        sum(1 for kind, _ in _held if kind == "waiting"),
                        f"; earliest due {min(_due_times):%Y-%m-%d %H:%M}" if _due_times else "",
                    )

        # Pass 86: priority sort — fresh imports (never enriched) go to the
        # front of the queue, then TTL-refresh re-queues by oldest-first.
        # The scheduler's TTL refresh PRESERVES the old enriched_at on a
        # re-queue (now change-based invalidation via the custodian), so
        # ``enriched_at IS NULL`` is now a reliable "never been enriched"
        # marker — fresh items get LLM-polished within the same batch as
        # they arrive instead of waiting behind the background refresh
        # cycle that would otherwise consume the daily budget first.
        if items:
            def _load_ts_map():
                with get_db_session() as db:
                    return {
                        (r.title, r.media_category): r.enriched_at
                        for r in db.query(
                            EnrichmentStatus.title,
                            EnrichmentStatus.media_category,
                            EnrichmentStatus.enriched_at,
                        ).all()
                    }

            ts_map = await run_read(_load_ts_map)
            items = _enrichment_order(items, ts_map)
            fresh_count = sum(1 for it in items
                              if ts_map.get(((it.get("series_title") or it["title"]),
                                             it["media_type"])) is None)
            logger.info("Priority sort: %d fresh-import items moved to front of %d total",
                        fresh_count, len(items))

        # What this run's budget leaves behind: the custodian's cycle stays
        # due while it is above zero, and a sprint keeps enriching beside the
        # model queue until it is zero.
        await run_write(set_state, "enrichment_left", str(max(0, len(items) - limit) if limit else 0))
        if limit:
            items = items[:limit]

        total = len(items)
        logger.info("Enrichment start: %d items across %s (source=%s)", total, categories, source)

        if total == 0:
            task_monitor.done(setup_task, spec("task.enrich.nothing"), noop=True)
            await run_write(set_state, "last_enrichment_at", datetime.utcnow().isoformat())
            # Audit #2: without this reset the interrupted flag stayed 1
            # forever on the nothing-to-do path -- every server boot saw
            # "interrupted", ran a resume, hit total==0 again AND paid a
            # full taste recomputation (LLM summaries) each time.
            await run_write(set_state, "enrichment_interrupted", "0")
            await _run_taste_computation(user_id, categories)
            return

        # Step 6: build interleaved order and start pipeline
        by_cat = {cat: [i for i in items if i["media_type"] == cat] for cat in categories}
        active_cats = [cat for cat in categories if by_cat.get(cat)]
        interleaved = _interleave_by_cat(by_cat)

        # A hand-over, not a run of its own: the pipeline card below carries
        # the work, so the History hides this one with the other no-ops.
        task_monitor.done(setup_task, _pipeline_start_line(total, active_cats), noop=True)

        main_task = task_monitor.create(
            name="Enrichment",
            category="enrichment",
            total=total,
            tags=active_cats,
        )
        task_monitor.start(main_task)

        # Pass 99-fu12: per-category output queues + round-robin consumer.
        # A single FIFO queue let the music lane (instant raw-cache hits)
        # monopolise it — movie/show/anime queued behind a huge music backlog
        # and starved for hours, and the fast lanes' producers blocked on
        # queue.put (so OMDb/TMDB went idle). Now each category has its own
        # queue; the consumer pulls up to _CONSUME_BATCH per category in turn,
        # skipping empties → every category gets a fair turn the moment it has
        # items, and the fast producers keep fetching at full rate.
        _CONSUME_BATCH = 10
        cat_queues: dict[str, asyncio.Queue] = {
            c: asyncio.Queue(maxsize=_PREFETCH_DEPTH) for c in active_cats
        }
        lanes_done: set = set()

        from src.services.media_enricher import fetch_and_prepare_raw, process_and_save
        # Pass 60: the bulk consumer now waits on the combined gate — it
        # yields to BOTH the curator (chat) and a user-triggered priority
        # re-enrich, instead of only the curator.
        from src.services.llm_priority import wait_for_enrichment_slot, make_room_for_summarizer

        # Pass 93: shared progress counter — producer counts not_found
        # sentinels (which bypass the consumer), consumer counts everything
        # that reaches the LLM-polish path. asyncio is single-threaded so
        # the shared int is race-free. Without this, the UI sat at 0% while
        # the producer chewed through hundreds of items writing not_found
        # rows directly — invisible to the consumer-only progress update.
        processed_total = 0
        producer_not_found = 0

        # Pass 99: sliding-window not_found ratio per category. If the
        # producer writes >50% not_found sentinels in the last
        # ``_RATIO_WINDOW`` items of a given category, abort the run —
        # that's a strong signal that an upstream API is degraded (not
        # that the user genuinely has thousands of un-findable items).
        # The pre-99 silent-fail mode could poison thousands of movies in a
        # single hour during a TMDB outage; this guard catches
        # the next one early.
        from collections import deque
        from src.services.media_enricher import TMDBTransientError
        _RATIO_WINDOW = 50
        _RATIO_ABORT  = 0.5
        _rolling: dict[str, deque] = {c: deque(maxlen=_RATIO_WINDOW)
                                       for c in CATEGORIES}
        # Per-category transient-error tally — used to back off harder
        # when one upstream is degraded but the others are fine.
        _transient_streak: dict[str, int] = {c: 0 for c in CATEGORIES}
        _producer_abort_reason: dict[str, str] = {}
        # Keys whose not-found attempt THIS run counted, per category — rolled
        # back if the category aborts on the outage guard (see after lanes).
        _attempted_keys: dict[str, set] = {c: set() for c in CATEGORIES}

        async def _process_one(pitem: dict) -> None:
            """Per-item logic — same shape as the pre-99-fu3 producer body.

            Pass 99-fu3: factored out so a worker pool can run N copies
            in parallel. Per-service concurrency caps inside
            ``fetch_and_prepare_raw`` (TMDB 16, OMDb 4, AniList 1-lock,
            Jikan 2, MB 1-semaphore) keep us within each API's rate
            limits even with 8 workers in flight. The 50%-abort + 429-
            respect logic is unchanged — rolling-window ratio and per-
            category streak counters work correctly regardless of
            processing order.
            """
            nonlocal processed_total, producer_not_found
            if main_task.status.value == "skipped":
                return
            pcat = pitem["media_type"]
            canonical = pitem.get("series_title") or pitem["title"]
            if pcat in _producer_abort_reason:
                return
            try:
                raw = await fetch_and_prepare_raw(
                    title=canonical,
                    media_type=pcat,
                    tmdb_id=pitem.get("tmdb_id"),
                    anilist_id=pitem.get("anilist_id"),
                    anidb_id=pitem.get("anidb_id"),
                    tvdb_id=pitem.get("tvdb_id"),
                    imdb_id=pitem.get("imdb_id"),
                    plex_rating_key=pitem["plex_rating_key"],
                    sonarr_series_type=pitem.get("sonarr_series_type"),
                    year=pitem.get("year"),     # disambiguate same-name title search
                    mbid=pitem.get("mbid"),     # MusicBrainz id for name-colliding artists
                    fast_only=fast_only,   # #38b
                )
                if raw is not None and raw.get("_already_enriched"):
                    # Pass 99-fu: cache hit shows the item is already
                    # fully enriched (LLM-polished, or fresh cache).
                    # Reconcile the EnrichmentStatus row to reflect
                    # that — no re-fetch, no LLM polish needed.
                    cached_profile = raw["_cached_profile"]
                    if cached_profile.get("vector_pending"):
                        # Polished, but its vector never landed (embed or
                        # Chroma down at the time). Re-embed from the cache:
                        # one embedding call, no summariser call.
                        from src.services.media_enricher import store_profile_vector
                        if await store_profile_vector(
                                cached_profile,
                                media_type=cached_profile.get("media_type") or pcat,
                                fallback_title=pitem.get("title") or ""):
                            cached_profile.pop("vector_pending", None)
                            from src.cache.metadata_cache import acache_set
                            await acache_set(raw["_cache_key"], cached_profile, days=30)
                    await _write_enrichment_db(pitem, cached_profile, pcat, fresh_attempt=False)
                    processed_total += 1
                    task_monitor.update(main_task, processed=processed_total, total=total)
                    _rolling[pcat].append("ok")
                    _transient_streak[pcat] = 0
                elif raw is not None and not raw.get("_not_found"):
                    # Phase 2 #39: streaming-merge — leave the finalizer
                    # transport fields ATTACHED to raw so they ride
                    # through the queue. The consumer pops them in
                    # _consume_entry AFTER the polish-write commits, and
                    # spawns _finalize_streaming_merge then. This makes
                    # the consumer's provisional=True write LAND FIRST
                    # in the DB row, then the finalizer's
                    # provisional=False update comes later — so the
                    # provisional state is VISIBLE in the UI bucket as
                    # items pass through, instead of finalizer racing
                    # ahead and the bucket never lighting up.
                    await cat_queues[pcat].put((pitem, raw))
                    _rolling[pcat].append("ok")
                    _transient_streak[pcat] = 0   # reset on any success
                else:
                    # No usable API data: a legacy ``None`` or the evidence-
                    # carrying ``_not_found`` dict. NEVER the LLM queue — the
                    # branch above excludes ``_not_found`` explicitly, so a
                    # miss can't be polished into a confident fake profile.
                    sentinel = _build_not_found_sentinel(canonical, pcat, raw)
                    counted = await _write_enrichment_db(
                        pitem, sentinel, pcat, fresh_attempt=True)
                    # A collaboration credit or a stray tag nobody knows is
                    # expected, not an outage: it neither counts toward the
                    # abort ratio nor gets its attempt refunded, so the normal
                    # backoff applies. Before, most music items of a batch
                    # were such credits, every tick aborted music as
                    # "upstream degraded", refunded them, and tried the same
                    # batch again. The same holds for a miss
                    # where a source answered with the entity but nothing
                    # usable (an artist Last.fm knows without tags or bio):
                    # an API that answers is not down. Nearly all due music
                    # misses can be such answers (mostly Spotify imports),
                    # and the loop then ran every tick for days.
                    credit = pcat == "music" and _looks_like_credit(canonical)
                    expected = credit or _source_answered(raw)
                    if counted and not expected:
                        _attempted_keys[pcat].add(pitem["plex_rating_key"])
                    producer_not_found += 1
                    processed_total += 1
                    task_monitor.update(main_task, processed=processed_total, total=total)
                    _rolling[pcat].append("answered" if expected else "not_found")

                    if len(_rolling[pcat]) >= _RATIO_WINDOW:
                        nf = sum(1 for x in _rolling[pcat] if x == "not_found")
                        ratio = nf / len(_rolling[pcat])
                        if ratio >= _RATIO_ABORT and pcat not in _producer_abort_reason:
                            reason = (
                                f"{int(ratio*100)}% not_found in last "
                                f"{_RATIO_WINDOW} {pcat} items — upstream "
                                f"API likely degraded; aborting category"
                            )
                            _producer_abort_reason[pcat] = reason
                            logger.warning(
                                "[enrichment][%s] PRODUCER ABORT: %s. "
                                "Remaining items stay at enriched=False; "
                                "next run will retry them.", pcat, reason,
                            )
                            task_monitor.log(
                                main_task, f"⚠ {pcat}: {reason}", level="warn",
                            )
            except TMDBTransientError as te:
                if not _counts_toward_abort(te):
                    logger.info(
                        "[enrichment][%s] '%s' skipped, stays due: %s, another "
                        "source answered with a miss", pcat, canonical,
                        te.body_snippet[:80])
                    return
                _transient_streak[pcat] += 1
                logger.warning(
                    "[enrichment][%s] no source answered (HTTP %d) on '%s' — "
                    "sleeping %.1fs then skipping (streak=%d). Body: %s",
                    pcat, te.status_code, canonical, te.retry_after_s,
                    _transient_streak[pcat], te.body_snippet[:80],
                )
                await asyncio.sleep(te.retry_after_s)
                if _transient_streak[pcat] >= 5 and pcat not in _producer_abort_reason:
                    reason = (
                        f"5 titles in a row without an answer — backing "
                        f"off this category for the rest of the run"
                    )
                    _producer_abort_reason[pcat] = reason
                    logger.warning("[enrichment][%s] PRODUCER ABORT: %s", pcat, reason)
                    task_monitor.log(main_task, f"⚠ {pcat}: {reason}", level="warn")
            except Exception as e:
                logger.warning("Producer error [%s] '%s': %s", pcat, canonical, e)

        async def _producer():
            """Pass 99-fu10/fu11/fu12: per-category fetch lanes feeding
            per-category output queues, drained by a round-robin consumer.

            The pre-fu10 pool put ALL items in one inbox and let 8 generic
            workers pull from it. With a mostly-music library that was fatal:
            ~6 of 8 workers grabbed music items and blocked on the
            MusicBrainz ``Semaphore(1)`` (MB enforces ~1 req/sec) while the
            TMDB lanes (movie/show — 16 concurrent allowed) sat idle, so
            throughput collapsed to roughly the music rate (~4/min).

            Now each category gets its OWN worker count, matched to its
            upstream's concurrency cap. A slow lane (music) can no longer
            starve a fast lane (movie/show): the lanes fetch independently
            and each writes into its OWN output queue (``cat_queues[cat]``
            — Pass 99-fu12). The previous single FIFO output queue let
            instant-cache-hit music monopolise it, blocking the other
            lanes' producers on ``queue.put`` once it filled. Now music's
            back-pressure stays in its own queue; movie/show/anime keep
            fetching at full rate. The consumer rotates fairly across
            ``cat_queues`` (round-robin, ``_CONSUME_BATCH=10`` per cat).
            ``_process_one``'s per-category abort / rolling-window /
            transient-streak state is order-independent, so it works
            across lanes unchanged.

            NOTE: the consumer is still a single LLM coroutine (~16/min) —
            after this change THAT, not the producer, is the throughput
            ceiling. (We deliberately do NOT parallelise the consumer:
            that needs OLLAMA_NUM_PARALLEL + concurrent client requests,
            which is a separate, opt-in change.)
            """
            # Worker count per lane, sized to each API's concurrency cap.
            # Pass 99-fu11: GENTLED. The pre-fu11 movie=8/show=4 overran TMDB
            # (real limit ~5/s) → 429 → the 5-transient guard aborted those
            # categories (only music survived). With OMDb-primary (fu11) the
            # movie/show fetch goes through OMDb (supporter key), so TMDB only
            # supplements (429-safe). anime stays AniList-primary → keep it to
            # ONE worker so AniList's Lock(1) + rate limit can't trip the abort.
            # The single LLM consumer (~12/min) is the ceiling anyway, so a few
            # fetch workers per lane is plenty.
            lane_workers = {
                "movie": 4,   # OMDb-primary (supporter key); TMDB supplement only
                "show":  2,   # OMDb-primary
                "anime": 1,   # AniList Lock(1) — gentle, avoids the 429-abort
                "music": 1,   # MusicBrainz Semaphore(1) — hard 1/sec cap
            }
            by_cat: dict[str, list] = {}
            for p in interleaved:
                by_cat.setdefault(p["media_type"], []).append(p)

            async def _lane(cat: str, lane_items: list, n_workers: int) -> None:
                inbox: asyncio.Queue = asyncio.Queue()
                for p in lane_items:
                    inbox.put_nowait(p)

                async def _worker() -> None:
                    while True:
                        if main_task.status.value == "skipped":
                            return
                        try:
                            pitem = inbox.get_nowait()
                        except asyncio.QueueEmpty:
                            return
                        await _process_one(pitem)

                lane_tasks = [asyncio.create_task(_worker()) for _ in range(n_workers)]
                await asyncio.gather(*lane_tasks, return_exceptions=True)
                lanes_done.add(cat)

            lanes = []
            for cat, lane_items in by_cat.items():
                if not lane_items:
                    continue
                n = lane_workers.get(cat, 4)
                logger.info(
                    "[enrichment] lane '%s': %d items, %d workers", cat, len(lane_items), n,
                )
                lanes.append(asyncio.create_task(_lane(cat, lane_items, n)))

            logger.info(
                "[enrichment] Producer lanes started (%d categories, %d items total, "
                "per-cat output queue depth %d, round-robin consumer batch=%d). "
                "Consumer is the ceiling at ~16/min.",
                len(lanes), len(interleaved), _PREFETCH_DEPTH, _CONSUME_BATCH,
            )
            await asyncio.gather(*lanes, return_exceptions=True)

            # Outage guard for the attempt counter: a category that aborted
            # (not-found ratio or transient streak) was most likely NOT
            # looking at dozens of genuinely unknown titles — give those rows
            # their attempt back so an API incident cannot eat the library's
            # retry budget. All lane workers are done here, so the sets are
            # final.
            for _cat, _reason in _producer_abort_reason.items():
                _keys = _attempted_keys.get(_cat) or set()
                if not _keys:
                    continue
                try:
                    _n = await run_write(_rollback_attempts, _keys)
                    logger.warning(
                        "[enrichment][%s] rolled back %d not-found attempts after "
                        "the abort: %s", _cat, _n, _reason)
                except Exception as _re:
                    logger.warning("[enrichment][%s] attempt rollback failed: %s", _cat, _re)

            if main_task.status.value == "skipped":
                logger.warning(
                    "[enrichment] Producer lanes aborted (status=skipped). "
                    "Consumer will drain the remaining queues and exit.",
                )
            # No sentinel needed: the round-robin consumer stops when lanes_done
            # covers all active categories AND every per-category queue is empty.

        from src.services.llm_lane import CPU as _LANE_CPU, lane as _llm_lane
        from src.services.process_monitor import is_game_running

        def _llm_yields() -> bool:
            """True when this run must skip the LLM and only bank raw API
            data. A GPU held by another program no longer means that: the
            summariser keeps going on the CPU lane (slower, but the library
            stays current). A real game still parks everything."""
            return is_game_running() and _llm_lane("summarizer") != _LANE_CPU

        async def _write_game_mode_db(item: dict, cat: str, raw: dict):
            """Persist raw API data to SQLite and mark item api_cached in EnrichmentStatus.
            Next normal run hits the raw_prefetch cache — no repeated API calls needed."""
            canonical = item.get("series_title") or item["title"]

            # Persist raw dict so fetch_and_prepare_raw can return it on the next run
            try:
                from src.cache.metadata_cache import acache_set
                await acache_set(
                    f"raw_prefetch:{item['plex_rating_key']}",
                    raw,
                    days=7,
                )
            except Exception as _ce:
                _ES.log_topup_failure(logger, "[game-mode] raw cache write", canonical, _ce)

            def _write_status():
                with get_db_session() as db:
                    # Pass 29: same lookup-by-unique-key fix as the
                    # main producer — plex_rating_key, not title.
                    status = db.query(EnrichmentStatus).filter(
                        EnrichmentStatus.plex_rating_key == item["plex_rating_key"],
                    ).first()
                    if not status:
                        status = EnrichmentStatus(
                            plex_rating_key=item["plex_rating_key"],
                            title=canonical,
                            media_category=cat,
                        )
                        db.add(status)
                    else:
                        status.title          = canonical
                        status.media_category = cat
                    status.enriched    = True
                    status.enriched_at = datetime.utcnow()
                    status.error       = "api_cached — LLM pending"
                    db.commit()

            for _attempt in range(5):
                try:
                    await run_write(_write_status)
                    break
                except Exception as _e:
                    if "database is locked" in str(_e) and _attempt < 4:
                        await asyncio.sleep(1.0 * (_attempt + 1))
                    else:
                        raise

        from src.services import ollama_hosts as _oh

        def _node_takes_work() -> bool:
            """The node's consumer may pull the next item: ENRICH_ON_PC is
            on (read each time - Settings can change it mid-run) and the
            node is usable (free, same code, same bakes)."""
            return _oh.enrich_on_pc() and _oh.pc_usable()

        async def _consumer() -> int:
            nonlocal processed_total
            consumed = 0
            game_skipped = 0
            async def _consume_entry(citem, raw, ccat, where=""):
                nonlocal consumed, game_skipped, processed_total
                canonical = citem.get("series_title") or citem["title"]
                task_monitor.update(main_task, message=f"[{ccat}] '{canonical[:50]}'{where}")
                # Phase 2 #39: pop the streaming-finalizer transport fields
                # BEFORE process_and_save (we don't want them in the LLM
                # prompt) so we can spawn the finalizer AFTER the polish-
                # write commits. This ordering is what makes the UI's
                # 🌗 "Enriched (provisional)" bucket actually light up:
                # consumer writes provisional=True first, then the
                # finalizer flips it to provisional=False once all slow
                # sources are back. Pre-#39-step3 the finalizer raced
                # ahead in _process_one and the bucket was always 0.
                remaining = raw.pop("_remaining_tasks", None)
                live_ref  = raw.pop("_live_raw_ref",     None)
                raw.pop("_live_sources_state", None)
                fin_mt = raw.pop("_finalize_media_type", ccat)
                fin_ik = raw.pop("_finalize_id_key",     None)
                fin_ia = raw.pop("_finalize_is_anime",   False)
                try:
                    if _llm_yields():
                        # Persist raw API data to SQLite, skip LLM, mark for later
                        await _write_game_mode_db(citem, ccat, raw)
                        # Audit #9b: the slow-source fetches spawned for this
                        # item are never awaited on this path — cancel them
                        # or they run into the void (and the finalizer that
                        # would consume them is never spawned).
                        if remaining:
                            for _rt in (remaining.values()
                                        if isinstance(remaining, dict) else remaining):
                                try:
                                    _rt.cancel()
                                except Exception:  # noqa: BLE001 - cancel in teardown; task is abandoned anyway
                                    pass
                        game_skipped += 1
                        if game_skipped == 1:
                            logger.info("Game detected — LLM paused, unloading models, API pre-fetching only")
                            from src.services.process_monitor import unload_llm_models
                            await unload_llm_models()
                    else:
                        await wait_for_enrichment_slot()
                        # The gates above only close WHILE a curator call
                        # runs; between chat turns they are open, and the 8B
                        # load would push the idle curator out of VRAM under
                        # the user's next message. Wait for a quiet window.
                        await make_room_for_summarizer()
                        profile = await process_and_save(raw)
                        # fresh_attempt: a real round ended here. profile=None
                        # (LLM failure) writes "Processing failed" — no attempt
                        # is counted for that, only for not-found sentinels.
                        await _write_enrichment_db(citem, profile, ccat, fresh_attempt=True)
                        # AFTER the polish-write has committed
                        # provisional=True (via profile["provisional"] set
                        # by process_and_save) we can safely spawn the
                        # finalizer. It awaits slow-source tasks, merges
                        # results, then commits provisional=False +
                        # fetch_tier='full' as a SECOND DB update.
                        if remaining and live_ref is not None:
                            from src.services.media_enricher import _finalize_streaming_merge
                            from src.services.bg_tasks import track_task
                            # Audit #9a: a bare create_task violates the
                            # Pass-41 rule — GC could collect the finalizer
                            # and leave the item provisional forever.
                            track_task(_finalize_streaming_merge(
                                citem["plex_rating_key"],
                                live_ref,
                                remaining,
                                fin_mt,
                                fin_ik,
                                fin_ia,
                            ))
                except Exception as e:
                    import traceback
                    logger.warning("Consumer error [%s] '%s': %s\n%s",
                                   ccat, canonical, e, traceback.format_exc()[-400:])
                finally:
                    # Pass 93: increment the SHARED counter — the producer
                    # also bumps it for not_found sentinels, so reporting
                    # ``processed_total`` reflects the real combined work
                    # done by both sides of the pipeline. ``consumed`` is
                    # still tracked locally for the "X of Y queue items"
                    # diagnostic in the done message.
                    consumed += 1
                    processed_total += 1
                    task_monitor.update(main_task, processed=processed_total, total=total)

            # Round-robin (Pass 99-fu12): up to _CONSUME_BATCH items per
            # category per cycle, skipping empty queues — every category gets a
            # fair turn the moment it has items, instead of the music lane
            # monopolising a single FIFO queue. Stop when all lanes finished AND
            # all per-category queues drained (or the task was cancelled).
            #
            # Two cards: with ENRICH_ON_PC the node runs a second
            # drain on the same queues, pinned to its card (pin_enrich), so
            # both summarise at once - pull-based, like Tdarr's worker slots:
            # each card takes the next item when it is done with its last,
            # and a fast card simply takes more. The node's drain pulls only
            # while it is usable; between items it yields to chat and the
            # curator on its own card (the gates above read its lane), and a
            # call the node drops mid-way stays due (pc_guard).
            def _finished() -> bool:
                return len(lanes_done) >= len(active_cats) and all(
                    q.empty() for q in cat_queues.values())

            async def _drain(node: bool) -> None:
                where = f" on {pc_host.node_name()}" if node else ""
                while True:
                    if main_task.status.value == "skipped":
                        break
                    if node and not _node_takes_work():
                        if _finished():
                            break
                        await asyncio.sleep(5)
                        continue
                    progressed = False
                    for ccat in active_cats:
                        q = cat_queues[ccat]
                        for _ in range(_CONSUME_BATCH):
                            if node and not _node_takes_work():
                                break
                            try:
                                citem, raw = q.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                            progressed = True
                            await _consume_entry(citem, raw, ccat, where)
                    if not progressed:
                        if len(lanes_done) >= len(active_cats):
                            break
                        await asyncio.sleep(0.25)

            async def _node_drain() -> None:
                with _oh.pin_enrich("pc"):
                    await _drain(True)

            from src.services import pc_host
            if _oh.split():
                await asyncio.gather(_drain(False), _node_drain())
            else:
                await _drain(False)

            # Pass 93: surface the producer-side not_found count in the
            # done message so the user can tell at a glance how much of
            # the total was "couldn't find this in any API" vs actual
            # LLM-polished work.
            msg = f"{processed_total:,} of {total:,} items processed"
            if producer_not_found:
                msg += f" ({producer_not_found} not_found by producer)"
            if game_skipped:
                msg += f" ({game_skipped} API-cached, LLM paused for game)"
            task_monitor.done(main_task, msg)
            # Pass 93: return the SHARED total (producer + consumer) so
            # the downstream log line reflects the real work. Previously
            # returned ``consumed`` alone, which silently dropped the
            # producer-side not_found writes from the headline count.
            return processed_total

        _, processed = await asyncio.gather(_producer(), _consumer())

        await run_write(set_state, "last_enrichment_at", datetime.utcnow().isoformat())
        logger.info(
            "Enrichment complete: %d items processed across %s "
            "(of which %d not_found by producer)",
            processed, active_cats, producer_not_found,
        )

        # New enriched data → invalidate downstream recommendation caches.
        if processed and processed > 0:
            from src.services.app_state import set_datetime as _set_dt
            await run_write(_set_dt, "recs_invalidate_at", datetime.utcnow())

        if processed:
            await _run_taste_computation(user_id, categories)
        else:
            # Nothing new went in, so every taste input is what it was; the
            # hourly upgrade pass rebuilt all four profiles (hundreds of thousands of plays, the
            # curator's summaries) for nothing.
            logger.info("Taste vectors unchanged: no item enriched this run")

        try:
            from src.services.verification_session import start_verification_session
            await start_verification_session(user_id)
        except Exception as e:
            logger.warning("Post-enrichment verification failed: %s", e, exc_info=True)

        # Normal completion — clear interrupted flag
        await run_write(set_state, "enrichment_interrupted", "0")

    except asyncio.CancelledError:
        logger.info("Enrichment cancelled")
        # The card that is still live ends as cancelled — the setup card
        # finished long ago once the pipeline runs.
        _live = [t for t in (locals().get("main_task"), setup_task)
                 if t is not None and t.live]
        task_monitor.skip(_live[0] if _live else setup_task, "Cancelled")
        await run_write(set_state, "enrichment_interrupted", "0")
    finally:
        await run_write(set_state, "enrichment_running", "0")


def _pipeline_start_line(total: int, categories: list) -> str:
    """The setup card's hand-over line. The categories read as words — it
    printed the str() of the list ("across ['music', 'movie']", "across []")."""
    return (f"Starting pipeline: {total:,} items across {fmt_list(categories)} "
            f"({_BATCH_SIZE}-item category rotation)")


async def _run_taste_computation(user_id: int, categories: list = None):
    """Background: compute taste vectors for the enriched categories only."""
    from src.services.taste_engine import compute_all_taste_vectors
    if categories is not None and not categories:
        # [] is "no category", not "all of them" (None): compute_all_taste_vectors
        # reads an empty list as everything.
        logger.info("Taste vectors unchanged: no category to recompute")
        return
    logger.info("Computing taste vectors for user %d categories=%s...", user_id, categories)
    await compute_all_taste_vectors(user_id, categories=categories)
    logger.info("Taste vectors updated for user %d", user_id)


# ---- PROFILE BROWSER + MAPPING STATS ----------------------------------------

@router.get("/mapping-stats")
async def get_mapping_stats(user: User = Depends(get_current_user)):
    """Return anime ID mapping statistics."""
    from src.services.anime_mapping import get_mapping_stats
    stats = await get_mapping_stats()
    return stats


@router.get("/profiles")
def browse_profiles(
    category: str = "movie",
    limit: int = 10,
    offset: int = 0,
    search: str = "",
    source: str = "all",   # "all" | "watch_history" | "arr"
    user: User = Depends(get_current_user),
):
    """Browse enriched profiles from watch history and/or ARR libraries."""
    from src.cache.metadata_cache import MetadataCache
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry, EnrichmentStatus, ArrEnrichmentStatus
    from sqlalchemy import func as _func

    # Paged like /items and /findings: a negative offset or limit sliced
    # the list into nonsense instead of a page.
    limit = max(1, min(int(limit or 10), 100))
    offset = max(0, int(offset or 0))
    # Each entry: (cache_key, title, enriched_at, profile_source_label)
    raw: list[tuple] = []

    with get_db_session() as db:

        # ── Watch-history profiles ────────────────────────────────────────────
        if source in ("all", "watch_history"):
            if category in ("show", "anime"):
                q = db.query(
                    WatchHistoryEntry.series_title,
                    _func.max(EnrichmentStatus.plex_rating_key).label("plex_rating_key"),
                    _func.max(EnrichmentStatus.enriched_at).label("enriched_at"),
                ).join(
                    EnrichmentStatus,
                    EnrichmentStatus.plex_rating_key == WatchHistoryEntry.plex_item_id,
                ).filter(
                    WatchHistoryEntry.media_type == category,
                    EnrichmentStatus.enriched == True,
                    WatchHistoryEntry.series_title != None,
                ).group_by(WatchHistoryEntry.series_title)
                if search:
                    q = q.filter(WatchHistoryEntry.series_title.ilike(f"%{search}%"))
                for r in q.all():
                    raw.append((f"enriched:{category}:{r.plex_rating_key}",
                                r.series_title, r.enriched_at, "watch_history"))
            else:
                q = db.query(
                    EnrichmentStatus.title,
                    _func.max(EnrichmentStatus.plex_rating_key).label("plex_rating_key"),
                    _func.max(EnrichmentStatus.enriched_at).label("enriched_at"),
                ).filter(
                    EnrichmentStatus.media_category == category,
                    EnrichmentStatus.enriched == True,
                ).group_by(EnrichmentStatus.title)
                if search:
                    q = q.filter(EnrichmentStatus.title.ilike(f"%{search}%"))
                for r in q.all():
                    raw.append((f"enriched:{category}:{r.plex_rating_key}",
                                r.title, r.enriched_at, "watch_history"))

        # ── ARR library profiles ──────────────────────────────────────────────
        if source in ("all", "arr"):
            q = db.query(ArrEnrichmentStatus).filter(
                ArrEnrichmentStatus.category == category,
                ArrEnrichmentStatus.enriched == True,
            )
            if search:
                q = q.filter(ArrEnrichmentStatus.title.ilike(f"%{search}%"))
            for row in q.all():
                raw.append((f"enriched:{category}:{row.service}:{row.arr_id}",
                            row.title, row.enriched_at, f"arr:{row.service}"))

    # Deduplicate by normalised title — keep the entry with the most recent enriched_at
    seen: dict[str, tuple] = {}
    for entry in raw:
        key = entry[1].lower().strip()
        existing = seen.get(key)
        if not existing:
            seen[key] = entry
        else:
            ts_new = entry[2]
            ts_old = existing[2]
            if ts_new and (not ts_old or ts_new > ts_old):
                seen[key] = entry

    merged = sorted(seen.values(),
                    key=lambda e: e[2] or datetime.min,
                    reverse=True)
    total = len(merged)
    page  = merged[offset: offset + limit]

    profiles = []
    # Opened for the page only and closed on every path: an error between
    # open and close used to leak the cache connection.
    cache = MetadataCache()
    try:
        _profile_rows(cache, page, profiles)
    finally:
        cache.close()
    return {"profiles": profiles, "total": total, "category": category}


def _profile_rows(cache, page, profiles: list) -> None:
    for cache_key, title, enriched_at, profile_source in page:
        cached  = cache.get_cache(cache_key)
        profile = cached["response"] if cached else None
        profiles.append({
            "plex_rating_key":  cache_key,
            "title":            title,
            "enriched_at":      enriched_at.isoformat() if enriched_at else None,
            "profile_source":   profile_source,   # "watch_history" | "arr:radarr" etc.
            "has_profile":      profile is not None,
            "genres":           profile.get("genres", []) if profile else [],
            "themes":           profile.get("themes", []) if profile else [],
            "mood":             profile.get("mood", []) if profile else [],
            "plot_summary":     (profile.get("plot_summary") or
                                 (profile.get("overview") or "")[:300]) if profile else None,
            "embedding_text":   profile.get("embedding_text", "") if profile else None,
            "similar_to":       profile.get("similar_to",
                                            profile.get("similar_titles", []))[:5] if profile else [],
            "rating":           profile.get("rating") if profile else None,
            "source":           profile.get("source", "unknown") if profile else None,
        })


@router.get("/mapping-coverage")
async def check_mapping_coverage(
    user: User = Depends(get_current_user),
):
    """Check how many Sonarr anime series are covered by the anime-lists mapping."""
    from src.services.anime_mapping import get_anime_mapping
    from src.config import settings
    import httpx as _httpx

    mapping = await get_anime_mapping()

    if not settings.SONARR_URL or not settings.SONARR_API_KEY:
        return error_of("err.svc.not_configured", service="Sonarr")

    try:
        async with _httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            r = await client.get(f"{settings.SONARR_URL.rstrip('/')}/api/v3/series",
                headers={"X-Api-Key": settings.SONARR_API_KEY})
        if r.status_code != 200:
            return error_of("err.svc.http", service="Sonarr", code=r.status_code)
        # The full series listing: parsed off the loop.
        series = await asyncio.to_thread(json.loads, r.content)
    except Exception as e:
        return {"error": str(e)}

    anime_series = [s for s in series if
                    s.get("seriesType") == "anime" or "Anime" in s.get("genres", [])]

    covered = []
    missing = []
    # The AniList id a series carries is its enriched profile's (title +
    # year, the offline snapshot, a pin): the mapping file's own AniList
    # column is never filled (see anime_mapping.get_mapping_stats).
    def _profile_ids() -> dict:
        from src.cache.metadata_cache import MetadataCache
        keys = {s["id"]: f"enriched:anime:sonarr:{s['id']}" for s in anime_series if s.get("id")}
        with MetadataCache() as cache:
            got = cache.get_cache_many(list(keys.values()))
        return {sid: (got.get(k) or {}).get("response", {}).get("anilist_id") for sid, k in keys.items()}
    try:
        profile_anilist = await asyncio.to_thread(_profile_ids)
    except Exception as e:  # noqa: BLE001 - the coverage still answers from the mapping
        logger.warning("[mapping] profile AniList ids not read: %s", e)
        profile_anilist = {}

    for s in anime_series:
        tvdb_id = s.get("tvdbId")
        if tvdb_id and tvdb_id in mapping.tvdb_to_anidb:
            anidb_id = mapping.tvdb_to_anidb[tvdb_id]
            anilist_id = profile_anilist.get(s.get("id")) or mapping.anidb_to_anilist.get(anidb_id)
            covered.append({
                "title": s["title"],
                "tvdb_id": tvdb_id,
                "anidb_id": anidb_id,
                "anilist_id": anilist_id,
                "anilist_resolved": anilist_id is not None,
            })
        else:
            missing.append({
                "title": s["title"],
                "tvdb_id": tvdb_id,
                "reason": spec("kb.miss.not_in_lists") if tvdb_id else spec("kb.miss.no_tvdb"),
            })

    return {
        "total_anime": len(anime_series),
        "covered": len(covered),
        "missing": len(missing),
        "coverage_pct": round(100 * len(covered) / max(len(anime_series), 1)),
        "anilist_resolved": sum(1 for c in covered if c["anilist_resolved"]),
        "covered_sample": covered[:10],
        "missing_sample": missing[:10],
    }
