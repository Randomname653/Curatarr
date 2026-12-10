"""Curatarr — nothing from TMDB older than six months.

TMDB's API terms: no caching "for longer than 6 months" of anything obtained
from TMDB. The raw API answers already live 90 days (media_enricher
``_RAW_CACHE_DAYS``, refreshed by services/raw_refresh), but two layers kept
TMDB's data for good:

* the title's profile (``enriched:{cat}:{key}``, written for 10 years: our
  product, kept until its sources change). A profile built on TMDB data
  older than REFRESH_DAYS goes back into the enrichment queue: its cached
  copy is dropped and its status row reads "not enriched", so the next
  enrichment run fetches TMDB afresh and writes it again. A budget a day
  spreads the work (about 35 titles a day for a library of 5,000);
* the credits index (``MediaWork``/``MediaCredit``/``MediaCompany``): rows
  filed under a TMDB id that no live raw answer has confirmed for
  MAX_DAYS are deleted (services/credits_index stamps every row it sees).

A title whose profile is not built on TMDB (AniList, OMDb only) is left
alone. Blocking pieces run on the read/write pools; never raises.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from src.services.i18n import num, spec

logger = logging.getLogger(__name__)

REFRESH_DAYS = 150          # a profile on TMDB data goes back into the queue after this
MAX_DAYS = 180              # TMDB's six months: nothing kept past this
BUDGET = 100                # profiles requeued per run
CATEGORIES = ("movie", "show", "anime")


def _tmdb_based(profile: dict) -> bool:
    src = str((profile or {}).get("source") or "").lower()
    return "tmdb" in src


def due(now: datetime | None = None, budget: int = BUDGET) -> list:
    """[(plex_rating_key, category)] of enriched titles whose profile is
    older than REFRESH_DAYS, oldest first. Blocking."""
    from src.database.connection import get_db_session
    from src.database.models import EnrichmentStatus as E
    cutoff = (now or datetime.utcnow()) - timedelta(days=REFRESH_DAYS)
    with get_db_session() as db:
        rows = (db.query(E.plex_rating_key, E.media_category)
                .filter(E.enriched.is_(True), E.media_category.in_(CATEGORIES),
                        E.enriched_at.isnot(None), E.enriched_at < cutoff)
                .order_by(E.enriched_at.asc()).limit(budget * 3).all())
    return [(k, c) for k, c in rows]


def requeue(keys: list, cache=None, budget: int = BUDGET) -> int:
    """Drop the cached profile of each TMDB-based title among ``keys`` and
    mark it not enriched, so the next enrichment run rebuilds it from a
    fresh TMDB answer. Returns how many went back. Blocking (writer)."""
    from src.cache.metadata_cache import MetadataCache
    from src.database.connection import get_db_session
    from src.database.models import EnrichmentStatus as E
    own = cache is None
    cache = cache or MetadataCache()
    back = []
    try:
        for prk, cat in keys:
            if len(back) >= budget:
                break
            hit = cache.get_cache(f"enriched:{cat}:{prk}")
            if not hit or not _tmdb_based(hit.get("response") or {}):
                continue
            cache.delete_cache(f"enriched:{cat}:{prk}")
            back.append(prk)
    finally:
        if own:
            cache.close()
    if back:
        with get_db_session() as db:
            (db.query(E).filter(E.plex_rating_key.in_(back))
             .update({"enriched": False, "next_retry_at": None}, synchronize_session=False))
            db.commit()
    return len(back)


def prune_credits(now: datetime | None = None) -> int:
    """Delete credits-index titles filed under a TMDB id that no raw answer
    confirmed for MAX_DAYS. Returns the titles removed. Blocking (writer)."""
    from src.database.connection import get_db_session
    from src.database.models import MediaCompany, MediaCredit, MediaWork
    cutoff = (now or datetime.utcnow()) - timedelta(days=MAX_DAYS)
    with get_db_session() as db:
        ids = [i for (i,) in db.query(MediaWork.id)
               .filter(MediaWork.id_source == "tmdb", MediaWork.indexed_at < cutoff).all()]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            db.query(MediaCredit).filter(MediaCredit.work_ref.in_(chunk)).delete(synchronize_session=False)
            db.query(MediaCompany).filter(MediaCompany.work_ref.in_(chunk)).delete(synchronize_session=False)
            db.query(MediaWork).filter(MediaWork.id.in_(chunk)).delete(synchronize_session=False)
        db.commit()
    return len(ids)


async def run_tmdb_freshness(task=None) -> bool:
    """The custodian's daily pass. Never raises."""
    from src.config import settings
    from src.database.runner import run_read, run_write
    try:
        pruned = await run_write(prune_credits)
        requeued = 0
        if settings.service_on("tmdb") and settings.tmdb_key:
            keys = await run_read(due)
            requeued = await run_write(requeue, keys)
        logger.info("[tmdb-freshness] %d profiles back in the queue, %d credit titles past %d days removed",
                    requeued, pruned, MAX_DAYS)
        if task is not None:
            from src.services.task_monitor import task_monitor
            task_monitor.update(task, message=spec("task.tmdb.done", requeued=num(requeued),
                                                   pruned=num(pruned)))
        return True
    except Exception as e:  # noqa: BLE001 - tomorrow's pass tries again
        logger.warning("[tmdb-freshness] pass failed: %s", e)
        return False
