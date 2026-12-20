"""
Curatarr — single-item re-enrich behind ``POST /api/library/reenrich``.

Drops the cached profile of one item (per mode) and queues a fresh
``enrich_media_item`` run for it in the background. The route, its admin
gate and ``ReEnrichRequest`` live in ``src/routers/library.py``; this module
holds what it does.
"""

import asyncio
import logging
from typing import Callable

from src.services.i18n import UserError

logger = logging.getLogger(__name__)


async def reenrich_plex_artist(mode: str, row: dict) -> dict:
    """Re-enrich one artist of the Plex music index (no Lidarr). The
    enricher keys music by name[:40] (raw:music:<name>, enriched:music:<name>)
    and the artist's Plex key; metadata mode drops both entries, summary mode
    only the polished one, then the pipeline runs with the mbid pinned."""
    title = row.get("name") or ""
    mbid = row.get("mbid")
    key = str(row.get("artist_key"))

    def _drop_caches() -> None:
        from src.cache.metadata_cache import MetadataCache, _CACHE_VERSION
        cache = MetadataCache()
        try:
            drop = [f"enriched:music:{title[:40]}"]
            if mode in ("metadata", "both"):
                drop += [f"raw:music:{title[:40]}", f"raw:music:{key}", f"raw_prefetch:{key}"]
            for k in drop:
                cache.conn.execute("DELETE FROM api_cache WHERE cache_key = ?", (f"{_CACHE_VERSION}:{k}",))
            # The embedding keys carry the model tag ({ver}:emb:{model}:{pid}),
            # so a bare {ver}:emb:{pid} would match nothing.
            from src.services.enrichment_write import _clear_emb_caches
            _clear_emb_caches(cache.conn, {key})
            cache.conn.commit()
        except Exception as e:
            logger.warning("[library] plex re-enrich cache clear failed: %s", e)
        finally:
            cache.close()
    await asyncio.to_thread(_drop_caches)

    async def _run():
        try:
            from src.services.media_enricher import enrich_media_item
            from src.services.llm_priority import priority_enrichment
            async with priority_enrichment():
                await enrich_media_item(title=title, media_type="music", mbid=mbid, plex_rating_key=key)
            logger.info("[library] re-enrich done: plex/%s mode=%s", title, mode)
        except Exception as e:
            logger.warning("[library] re-enrich failed for plex/%s: %s", title, e)

    from src.services.bg_tasks import track_task
    track_task(_run(), name=f"library_reenrich:plex:{key}")
    return {"ok": True, "service": "plex", "title": title, "mode": mode, "queued": True}


async def reenrich_arr_item(service: str, arr_id: int, mode: str, client,
                            unreachable: Callable[[str, Exception], Exception]) -> dict:
    """Re-enrich one arr-side item. ``client`` is the service's arr client;
    a failure reading the item from it raises ``unreachable(service, exc)``."""
    # Resolve arr-side IDs we need for the enrichment lookup
    try:
        async with client:
            re_year = re_tvdb = re_mbid = None
            if service == "sonarr":
                series = await client.get_series_details(arr_id)
                tmdb_id = series.get("tmdbId")
                title = series.get("title", "")
                # The shared classifier, so anime re-enriches through AniList
                # like the bulk run does instead of the TMDB show path.
                from src.services.arr_client import classify_sonarr_category
                media_type = classify_sonarr_category(series)
                re_year = series.get("year")
                re_tvdb = series.get("tvdbId")
                ext_id = tmdb_id or re_tvdb     # anime often has no tmdbId
            elif service == "radarr":
                movie = await client.get_movie(arr_id)
                tmdb_id = movie.get("tmdbId")
                title = movie.get("title", "")
                media_type = "movie"
                ext_id = tmdb_id
                re_year = movie.get("year")
            else:
                artist = await client.get_artist_details(arr_id)
                title = artist.get("artistName", "")
                ext_id = artist.get("foreignArtistId")   # the MusicBrainz id
                media_type = "music"
                tmdb_id = None
                re_mbid = ext_id
    except Exception as e:
        raise unreachable(service, e)

    if not ext_id:
        raise UserError(400, "err.arr.no_external_id")

    # mode=metadata or both → bust the cached profile so the next
    # enrich_media_item call re-fetches
    def _bust_caches() -> None:
        from src.cache.metadata_cache import MetadataCache, _CACHE_VERSION
        cache = MetadataCache()
        try:
            if mode in ("metadata", "both", "summary"):   # summary re-polishes, so the vector changes too
                cache_key = f"enriched:{media_type}:{ext_id}"
                doc_id = f"{service}:{arr_id}"
                try:
                    # Direct DELETE — no helper for this; safe even if row absent.
                    # _CACHE_VERSION rather than a literal prefix, so a version
                    # bump cannot silently break re-enrich invalidation.
                    cache.conn.execute("DELETE FROM api_cache WHERE cache_key = ?",
                                       (f"{_CACHE_VERSION}:{cache_key}",))
                    # Also bust the doc-id-keyed entries (enriched / raw /
                    # raw_prefetch under e.g. "sonarr:123") — those are what the
                    # deletion discussion + pitch actually read, and a wrong-entity
                    # resolution would poison exactly those. Summary mode keeps
                    # the fetched data and drops only the polished profile.
                    pattern = f"%:{doc_id}" if mode in ("metadata", "both") else f"%enriched:%:{doc_id}"
                    cache.conn.execute("DELETE FROM api_cache WHERE cache_key LIKE ?",
                                       (pattern,))

                    # Bust the per-item embedding cache too. The taste-vector
                    # recompute decides whether to re-embed by comparing the
                    # stored ``emb_ts:{pid}`` against
                    # ``EnrichmentStatus.enriched_at``. ``enrich_media_item`` on
                    # this single-item path does NOT update ``enriched_at``
                    # (only the bulk ``_run_enrichment`` does that), so without
                    # an explicit emb-cache bust here the stored 90-day TTL
                    # vector would keep representing the OLD profile long after
                    # the user clicked "re-fetch metadata". The
                    # plex_rating_key is looked up by title + category.
                    # Title-mismatch falls back to the TTL-based invalidation —
                    # safe to miss, not safe to skip.
                    from src.database.connection import get_db_session
                    from src.database.models import EnrichmentStatus
                    cleared_embs = 0
                    with get_db_session() as _db:
                        rows = _db.query(EnrichmentStatus).filter(
                            EnrichmentStatus.title == title,
                            EnrichmentStatus.media_category == media_type,
                        ).all()
                        pids = [r.plex_rating_key for r in rows if r.plex_rating_key]
                    if pids:
                        # Keys carry the model tag ({ver}:emb:{model}:{pid}), so
                        # a bare {ver}:emb:{pid} would match nothing and the
                        # stale vector would survive every "re-fetch metadata".
                        from src.services.enrichment_write import _clear_emb_caches
                        _clear_emb_caches(cache.conn, set(pids))
                        cleared_embs = len(pids)

                    cache.conn.commit()
                    logger.info(
                        "[library] re-enrich: cleared cache %s (+%d emb rows)",
                        cache_key, cleared_embs,
                    )
                except Exception as e:
                    logger.warning("[library] cache clear failed: %s", e)
        finally:
            cache.close()
    await asyncio.to_thread(_bust_caches)

    # Fire enrichment in the background — don't block the user
    from src.services.media_enricher import enrich_media_item
    from src.services.llm_priority import priority_enrichment

    async def _run():
        try:
            kwargs = {
                "title": title,
                "media_type": media_type,
                "year": re_year,     # disambiguates same-name title search
                # Write the corrected profile under the doc-id the discussion +
                # pitch read from — not only the resolved-id key.
                "plex_rating_key": f"{service}:{arr_id}",
            }
            if service == "sonarr":
                kwargs["tmdb_id"] = tmdb_id
                kwargs["tvdb_id"] = re_tvdb
            elif service == "radarr":
                kwargs["tmdb_id"] = tmdb_id
            else:  # lidarr — pin MusicBrainz to the exact artist
                kwargs["mbid"] = re_mbid
            # priority_enrichment() lets this user-triggered re-enrich jump
            # ahead of an already-running bulk enrichment: the bulk
            # consumer's wait_for_enrichment_slot() checkpoint pauses it
            # after its current item until this finishes. The summarizer is
            # NOT evicted (unlike curator priority) — this re-enrich needs
            # it itself.
            async with priority_enrichment():
                await enrich_media_item(**kwargs, force=True)
            logger.info("[library] re-enrich done: %s/%s mode=%s",
                        service, title, mode)
        except Exception as e:
            logger.warning("[library] re-enrich failed for %s/%s: %s",
                           service, title, e)

    # Tracked so the "queued" answer holds: an untracked task could be
    # garbage-collected before it runs the pipeline.
    from src.services.bg_tasks import track_task
    track_task(_run(), name=f"library_reenrich:{service}:{arr_id}")
    return {
        "ok": True,
        "service": service,
        "title": title,
        "mode": mode,
        "queued": True,
    }
