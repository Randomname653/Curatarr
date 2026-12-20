"""Curatarr — LLM-free raw-cache refresher.

WHY: the cache is read-through — a row is only ever re-pulled when some
consumer asks for that exact key again. Items nobody actively touches
(cold artists, gone media, discovery titles never clicked) silently age
out; expired rows pile up that way. This walker keeps the RAW
layer (pure API data: TMDB/AniList/OMDb/Jikan — no LLM anywhere) warm in
the background, so evidence building, zombie rebuilds and discovery
cards always stand on fresh source data — and the LLM enrichment cycle
can then run on top whenever GPU capacity allows (it already does, via
its own custodian task).

Candidate order per tick (budgeted):
  1. Discovery recommendations without a live raw row (cards the owner
     is actively being shown).
  2. Expired raw_prefetch rows. Each is re-resolved from the item's LIVE
     arr record (title, ids, year) so a wrong match gets corrected instead
     of renewed — a refresh that reads its inputs out of the blob it is
     refreshing can only ever re-confirm that blob. For media long gone
     from the arrs there is no such record, and the stored ids are read
     STALE on purpose so the zombie-rebuild source stays current.
Cursor in app_state; the custodian re-runs it daily.
"""

from src.services.i18n import spec
import asyncio
import json
import re
import logging

logger = logging.getLogger(__name__)

_CURSOR_KEY = "raw_refresh_cursor"
_BUDGET = 150          # API fetches per tick — polite to rate limits


def _prog(task, message=None, processed=None, total=None):
    if task is None:
        return
    try:
        from src.services.task_monitor import task_monitor
        kw = {}
        if processed is not None:
            kw["processed"] = processed
        if total is not None:
            kw["total"] = total
        task_monitor.update(task, message=message, **kw)
    except Exception:  # noqa: BLE001 - progress card only; the refresh is unaffected
        pass


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


async def _refresh_one(raw: dict, arr: dict = None) -> bool:
    """Re-fetch one item's raw data and write it back under the same keys.
    Returns True on a fresh write.

    ``arr`` is the item's live record in Radarr / Sonarr / Lidarr, and when we
    have one it — not the stored blob — is what we re-fetch from.

    A refresh that reads its inputs out of the blob it is refreshing cannot
    correct anything: it re-fetches by the ids the last resolution produced and
    then lets ``fetch_and_prepare_raw`` check the result's year against the
    blob's own year, which always agrees. A wrong match therefore renews its
    30-day TTL forever: a documentary resolved to an unrelated film once and
    was still being refreshed as that film, under the documentary's own key,
    months later. The arr record is the only independent anchor we have.
    """
    from src.services.media_enricher import fetch_and_prepare_raw
    from src.cache.metadata_cache import MetadataCache

    prk = raw.get("_plex_rating_key") or raw.get("plex_rating_key")
    media_type = raw.get("media_type") or raw.get("_media_type") or "movie"
    if media_type == "tv":
        media_type = "show"
    extra = {}
    if arr:
        blob_title = (raw.get("title") or "").strip()
        title = (arr.get("title") or blob_title).strip()
        media_type = arr.get("media_type") or media_type
        extra["sonarr_series_type"] = arr.get("sonarr_series_type")
        misfiled = bool(blob_title and title
                        and _norm(blob_title) != _norm(title))
        if misfiled:
            logger.warning(
                "[raw-refresh] %s holds %r but the arr says %r — re-resolving "
                "from the arr record", prk, blob_title[:60], title[:60])
        # The arr owns tmdb / tvdb / imdb / mbid, so those come from it. It
        # does NOT carry anilist / anidb / mal — for anime those are often the
        # only good handle, so keep the blob's, but only while the blob still
        # looks like this item. A blob whose title has drifted gets resolved
        # from scratch; letting it keep its own ids is what made the old
        # refresh a closed loop.
        ids = {
            "tmdb_id": arr.get("tmdb_id"),
            "tvdb_id": arr.get("tvdb_id"),
            "imdb_id": arr.get("imdb_id"),
            "mbid": arr.get("mbid") or arr.get("musicbrainz_id"),
            "anilist_id": None if misfiled else raw.get("anilist_id") or raw.get("_anilist_id"),
            "anidb_id": None if misfiled else raw.get("anidb_id"),
            "mal_id": None if misfiled else raw.get("mal_id"),
        }
        year = arr.get("year")
    else:
        title = (raw.get("title") or "").strip()
        ids = {
            "tmdb_id": raw.get("tmdb_id") or raw.get("_tmdb_id"),
            "anilist_id": raw.get("anilist_id") or raw.get("_anilist_id"),
            "anidb_id": raw.get("anidb_id"),
            "tvdb_id": raw.get("tvdb_id"),
            "imdb_id": raw.get("imdb_id"),
            "mal_id": raw.get("mal_id"),
            "mbid": raw.get("mbid") or raw.get("musicbrainz_id"),
        }
        year = raw.get("year")
    if not title:
        return False
    from src.services.media_enricher import TMDBTransientError
    try:
        fresh = await fetch_and_prepare_raw(
            title, media_type,
            plex_rating_key=prk,
            year=year,
            fast_only=True,
            **ids, **{k: v for k, v in extra.items() if v},
        )
    except TMDBTransientError:
        return False   # upstream unavailable — nothing to refresh from
    if not isinstance(fresh, dict) or fresh.get("_not_found"):
        return False   # no data (the not-found dict carries evidence, not a blob)
    if fresh.get("_already_enriched"):
        return False   # profile fresh — raw refresh unnecessary

    # The cache is its own SQLite file: written from a worker thread.
    def _store():
        mc = MetadataCache()
        try:
            key = fresh.get("_cache_key") or f"raw:{media_type}:{title[:40]}"
            mc.set_cache(key, fresh, days=30)
            prk = fresh.get("_plex_rating_key") or raw.get("_plex_rating_key")
            if prk:
                mc.set_cache(f"raw_prefetch:{prk}", fresh, days=30)
        finally:
            mc.close()

    await asyncio.to_thread(_store)
    return True


async def run_raw_refresh(task=None, deep: bool = False) -> bool:
    """Custodian runner. Returns True when the backlog is drained this pass
    (task stamps its cadence), False to continue next tick. ``deep`` triples
    the per-tick budget for owner-triggered catch-up sprints."""
    from src.cache.metadata_cache import MetadataCache
    from src.database.runner import run_read, run_write
    from src.services.app_state import get_state, set_state
    from src.services.enrichment_state import log_topup_failure

    budget = _BUDGET * (3 if deep else 1)
    done = 0

    # ── 1. discovery recs without a live raw row ─────────────────────────────
    try:
        from src.database.connection import get_db_session
        from src.database.models import CachedRecommendation

        def _discovery_recs():
            with get_db_session() as db:
                return [tuple(r) for r in
                        (db.query(CachedRecommendation.title,
                                  CachedRecommendation.category,
                                  CachedRecommendation.tmdb_id)
                         .filter(CachedRecommendation.tmdb_id.isnot(None))
                         .limit(200).all())]

        def _has_raw(key):
            mc = MetadataCache()
            try:
                return bool(mc.get_cache(key))
            finally:
                mc.close()

        recs = await run_read(_discovery_recs)
        for title, cat, tmdb_id in recs:
            if done >= budget // 3:
                break   # discovery gets at most a third of the budget
            # Per rec, after the refresh before it: two recs of one title
            # share a key, and the second must find the first one's row.
            if await asyncio.to_thread(_has_raw, f"raw:{cat}:{tmdb_id}"):
                continue
            _prog(task, message=spec("task.raw.discovery", title=title), processed=done,
                  total=budget)
            # Per row: the whole pass used to sit in the one except below
            # (DEBUG), so the first non-TMDB error ended it — and as the
            # same 200 rows come first every day, it ended there daily.
            try:
                if await _refresh_one({"title": title, "media_type": cat,
                                       "tmdb_id": tmdb_id}):
                    done += 1
            except Exception as e:
                log_topup_failure(logger, "[raw-refresh] discovery", title, e)
    except Exception as e:
        logger.warning("[raw-refresh] discovery pass failed: %r", e)

    # ── 2. expired raw_prefetch rows (stale-read → re-resolve from the arr) ──
    # One arr sweep per run, not per item: the doc-id → item map is what lets
    # each refresh anchor on the library's ground truth instead of on the blob
    # it is about to overwrite. Best-effort — an unreachable arr degrades to
    # the old blob-anchored behaviour rather than stalling the custodian.
    truth: dict = {}
    try:
        from src.routers.enrichment import _collect_arr_items
        for _it in await _collect_arr_items(["movie", "show", "anime", "music"]):
            _prk = _it.get("plex_rating_key")
            if _prk:
                truth[_prk] = _it
    except Exception as e:
        logger.warning("[raw-refresh] arr ground truth unavailable (%s) — "
                       "refreshing from stored ids only", e)

    try:
        cursor = int(await run_read(get_state, _CURSOR_KEY) or 0)
    except (ValueError, TypeError):
        cursor = 0        # a garbled cursor: start the sweep over
    except Exception as e:
        logger.warning("[raw-refresh] cursor unreadable - starting from the top: %s", e)
        cursor = 0

    def _expired_rows(after: int, limit: int):
        mc = MetadataCache()
        try:
            return mc.conn.execute(
                "SELECT rowid, cache_key, response FROM api_cache "
                "WHERE (cache_key LIKE '%raw_prefetch:%') "
                "AND expires_at <= strftime('%Y-%m-%dT%H:%M:%S', 'now') AND rowid > ? "
                "ORDER BY rowid LIMIT ?", (after, limit),
            ).fetchall()
        finally:
            mc.close()

    rows = await asyncio.to_thread(_expired_rows, cursor, max(budget - done, 0) * 3)
    drained = True
    for rowid, key, resp in rows:
        if done >= budget:
            drained = False
            break
        cursor = rowid
        try:
            raw = json.loads(resp)
        except (ValueError, TypeError):
            continue
        if not isinstance(raw, dict):
            continue
        _prog(task, message=spec("task.raw.refresh", title=raw.get("title", key)),
              processed=done, total=budget)
        _prk = raw.get("_plex_rating_key") or raw.get("plex_rating_key")
        if await _refresh_one(raw, truth.get(_prk)):
            done += 1
    try:
        await run_write(set_state, _CURSOR_KEY, "0" if drained and len(rows) < budget * 3
                        else str(cursor))
    except Exception as e:
        logger.warning("[raw-refresh] cursor not saved, next tick repeats "
                       "this stretch: %s", e)
    _prog(task, message=spec("task.raw.done", n=done), processed=done,
          total=max(budget, 1))
    logger.info("[raw-refresh] %d entries refreshed (cursor %s)", done, cursor)
    return drained and len(rows) < budget * 3
