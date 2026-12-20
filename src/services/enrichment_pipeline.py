"""
Curatarr - Enrichment pipeline

One enrichment run: the items it is handed (watch history, *arr listings,
the media server's library, or a fixed list of keys), the pre-filter of live
profiles, the per-category fetch lanes feeding the summarizer, the outage
abort per lane, the task cards, and the taste vectors recomputed after.
"""

import asyncio
import logging
from datetime import datetime
from typing import List, Optional

from src.database.connection import get_db_session
from src.database.models import EnrichmentStatus
from src.database.runner import run_read, run_write
from src.services import enrichment_state as _ES
from src.services.activity import fmt_list
from src.services.app_state import set_state
from src.services.enrichment_items import (
    _BATCH_SIZE, _collect_arr_items, _collect_library_items, _enrichment_order, _interleave_by_cat)
from src.services.enrichment_write import (
    _build_not_found_sentinel, _clear_emb_caches, _emb_cache_item_keys, _raw_source_hash,
    _rollback_attempts, _write_enrichment_db)
from src.services.i18n import spec
from src.services.task_monitor import task_monitor

logger = logging.getLogger(__name__)


# Queue depth per category: deep enough that the parallel producer stays
# well ahead of the LLM consumer (~12 items/min), which the fetch lanes
# can outrun within seconds. A 500-deep buffer means a brief LLM stall
# (model reload, etc.) doesn't make the producer waste time waiting.
_PREFETCH_DEPTH = 500
# Not read by the run: the lanes size their own workers (``lane_workers``
# in ``_producer``).
_PRODUCER_WORKERS = 8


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


def _abort_reason(pcat: str, ratio: float, window: int) -> tuple[str, dict]:
    """Why the outage breaker stopped a category: (log line, task-card spec).
    A busy MusicBrainz is named as such: its 503s look like misses here, and
    "not found" sent the owner looking for a fault on our side."""
    pct = int(ratio * 100)
    share = f"{pct}% of the last {window} {pcat} items got no data"
    cat = spec(f"bell.cat.{pcat}")
    if pcat == "music":
        from src.services.music_metadata import mb_shed_recently
        if mb_shed_recently():
            return (f"MusicBrainz is busy (it answered HTTP 503) — {share}; "
                    f"music stops for this run and is retried on the next",
                    spec("task.enrich.abort_mb_busy", cat=cat, pct=pct, n=window))
    return (f"{share} from any source — a source is likely down; "
            f"{pcat} stops for this run and is retried on the next",
            spec("task.enrich.abort_no_source", cat=cat, pct=pct, n=window))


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

    ``fast_only=True`` skips slow sources at fetch time
    (MB for music, Jikan for anime, supplements for movie/show). Each
    item lands fetch_tier="fast" + provisional=True; the source-upgrade
    scheduler promotes provisional rows to "full" later in the
    background.

    ``specific_plex_rating_keys`` targets a fixed list of
    rows for re-enrichment (used by the hourly source-upgrade job to
    promote provisional items). When provided, the producer skips
    watch_history + ARR collect and builds pitems directly from those
    keys via EnrichmentStatus + MediaIdentity. ``categories`` / ``source``
    / ``limit`` are then ignored.
    """
    # The lock-release finally covers the WHOLE body, the force-clear
    # block, the set_state calls and task_monitor.create included: an
    # exception before the try would strand the lock until restart.
    try:
        # The history collection and the run's dedupe rules stay with the
        # router's other per-user readers; looked up per run, so a router
        # import never waits on this module.
        from src.routers.enrichment import (
            CATEGORIES, _collect_history_items, _run_dedupe_key, _source_answered,
            _twin_of_watched)
        from src.services.music_credits import looks_like_credit as _looks_like_credit
        # Normalize legacy source value
        if source == "all":
            source = "both"

        if force:
            logger.info("Force re-enrichment requested -- clearing cache for %s (source=%s)", categories, source)
            try:
                from src.cache.metadata_cache import MetadataCache
                from src.database.models import ArrEnrichmentStatus
                # Cache file first (from a worker), then the status rows on
                # the DB writer thread.
                def _clear_cache():
                    # One sqlite3 handle (MetadataCache.conn): two pointed at
                    # the same file deadlock as concurrent writers.
                    _mc = MetadataCache()
                    try:
                        # Every key in api_cache is prefixed with the
                        # ``_CACHE_VERSION`` (e.g. "v2:") by ``MetadataCache.set_cache``.
                        # A bare LIKE 'enriched:{cat}:%' matches zero rows, and a
                        # forced run would then hit the polished cache instead of
                        # fetching fresh (and the streaming merge would not fire).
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

                        # Also wipe the per-item embedding caches.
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
            # Without these an interrupted upgrade/fast run would resume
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

        # Targeted re-enrichment for the source-upgrade job.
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
                # No magnitude check on ``tmdb_id``: plex_sync writes
                # series-level ids (via grandparent_key) and TMDB series ids
                # legitimately exceed 1 M. MediaIdentity is the canonical
                # override.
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
                    # (ARR / Plex Guid) gave us, whatever its magnitude.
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
                                # An unreadable profile or hash check is no proof
                                # the item is live-enriched: keep it in the run.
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

        # Priority sort — fresh imports (never enriched) go to the
        # front of the queue, then TTL-refresh re-queues by oldest-first.
        # The scheduler's TTL refresh PRESERVES the old enriched_at on a
        # re-queue (change-based invalidation via the custodian), so
        # ``enriched_at IS NULL`` is a reliable "never been enriched"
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
            # Without this reset the interrupted flag would stay 1 on the
            # nothing-to-do path: every server boot would see "interrupted",
            # run a resume, hit total==0 again AND pay a full taste
            # recomputation (LLM summaries) each time.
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
            name=spec("task.enrich.name"),
            category="enrichment",
            total=total,
            tags=active_cats,
        )
        task_monitor.start(main_task)

        # Per-category output queues + round-robin consumer. A single FIFO
        # queue lets the music lane (instant raw-cache hits) monopolise it —
        # movie/show/anime queue behind a huge music backlog and starve for
        # hours, and the fast lanes' producers block on queue.put (so
        # OMDb/TMDB go idle). Each category has its own queue; the consumer pulls up to _CONSUME_BATCH per category in turn,
        # skipping empties → every category gets a fair turn the moment it has
        # items, and the fast producers keep fetching at full rate.
        _CONSUME_BATCH = 10
        cat_queues: dict[str, asyncio.Queue] = {
            c: asyncio.Queue(maxsize=_PREFETCH_DEPTH) for c in active_cats
        }
        lanes_done: set = set()

        from src.services.media_enricher import fetch_and_prepare_raw, process_and_save
        # The bulk consumer waits on the combined gate: it yields to BOTH
        # the curator (chat) and a user-triggered priority re-enrich.
        from src.services.llm_priority import wait_for_enrichment_slot, make_room_for_summarizer

        # Shared progress counter — producer counts not_found sentinels
        # (which bypass the consumer), consumer counts everything that
        # reaches the LLM-polish path. asyncio is single-threaded so the
        # shared int is race-free. A consumer-only count would sit at 0%
        # while the producer writes hundreds of not_found rows directly.
        processed_total = 0
        producer_not_found = 0

        # Sliding-window not_found ratio per category. If the
        # producer writes >50% not_found sentinels in the last
        # ``_RATIO_WINDOW`` items of a given category, abort the run —
        # that's a strong signal that an upstream API is degraded (not
        # that the user genuinely has thousands of un-findable items).
        # Without it a TMDB outage could poison thousands of movies with
        # not-found sentinels in a single hour.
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
            """Per-item logic, run by N lane workers in parallel. Per-service concurrency caps inside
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
                    fast_only=fast_only,
                )
                if raw is not None and raw.get("_already_enriched"):
                    # Cache hit shows the item is already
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
                    # Streaming merge — leave the finalizer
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
                    # backoff applies. Otherwise a batch of mostly such
                    # credits aborts music as "upstream degraded" every tick,
                    # refunds them and tries the same batch again. The same
                    # holds for a miss where a source answered with the
                    # entity but nothing usable (an artist Last.fm knows
                    # without tags or bio): an API that answers is not down,
                    # and nearly all due music misses can be such answers.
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
                            reason, card = _abort_reason(pcat, ratio, _RATIO_WINDOW)
                            _producer_abort_reason[pcat] = reason
                            logger.warning(
                                "[enrichment][%s] PRODUCER ABORT: %s. "
                                "Remaining items stay at enriched=False; "
                                "next run will retry them.", pcat, reason,
                            )
                            task_monitor.log(main_task, card, level="warn")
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
                        "5 titles in a row without an answer — backing "
                        "off this category for the rest of the run"
                    )
                    _producer_abort_reason[pcat] = reason
                    logger.warning("[enrichment][%s] PRODUCER ABORT: %s", pcat, reason)
                    task_monitor.log(main_task, spec("task.enrich.abort_streak",
                                                     cat=spec(f"bell.cat.{pcat}")),
                                     level="warn")
            except Exception as e:
                logger.warning("Producer error [%s] '%s': %s", pcat, canonical, e)

        async def _producer():
            """Per-category fetch lanes feeding per-category output queues,
            drained by a round-robin consumer.

            One shared inbox for generic workers is fatal on a mostly-music
            library: most workers grab music items and block on the
            MusicBrainz ``Semaphore(1)`` (MB enforces ~1 req/sec) while the
            TMDB lanes sit idle, so throughput collapses to the music rate.

            So each category gets its OWN worker count, matched to its
            upstream's concurrency cap. A slow lane (music) cannot starve a
            fast lane (movie/show): the lanes fetch independently and each
            writes into its OWN output queue (``cat_queues[cat]``), so
            music's back-pressure stays in its own queue; movie/show/anime keep
            fetching at full rate. The consumer rotates fairly across
            ``cat_queues`` (round-robin, ``_CONSUME_BATCH=10`` per cat).
            ``_process_one``'s per-category abort / rolling-window /
            transient-streak state is order-independent, so it works
            across lanes unchanged.

            NOTE: the consumer is a single LLM coroutine (~16/min) — THAT,
            not the producer, is the throughput ceiling. (We deliberately do NOT parallelise the consumer:
            that needs OLLAMA_NUM_PARALLEL + concurrent client requests,
            which is a separate, opt-in change.)
            """
            # Worker count per lane, sized to each API's concurrency cap.
            # Kept gentle: more movie/show workers overrun TMDB (real limit
            # ~5/s) → 429 → the 5-transient guard aborts those categories.
            # The movie/show fetch goes through OMDb (supporter key), so TMDB
            # only supplements (429-safe). anime stays AniList-primary → keep it to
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
                    # Looked up by the unique key, plex_rating_key, not title.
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
                # Pop the streaming-finalizer transport fields
                # BEFORE process_and_save (we don't want them in the LLM
                # prompt) so we can spawn the finalizer AFTER the polish-
                # write commits. This ordering is what makes the UI's
                # 🌗 "Enriched (provisional)" bucket actually light up:
                # consumer writes provisional=True first, then the
                # finalizer flips it to provisional=False once all slow
                # sources are back. A finalizer spawned in _process_one
                # would race ahead and the bucket would always be 0.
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
                        # The slow-source fetches spawned for this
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
                            # Not a bare create_task: GC could collect the
                            # finalizer and leave the item provisional forever.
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
                    # Increment the SHARED counter — the producer
                    # also bumps it for not_found sentinels, so reporting
                    # ``processed_total`` reflects the real combined work
                    # done by both sides of the pipeline. ``consumed`` is
                    # still tracked locally for the "X of Y queue items"
                    # diagnostic in the done message.
                    consumed += 1
                    processed_total += 1
                    task_monitor.update(main_task, processed=processed_total, total=total)

            # Round-robin: up to _CONSUME_BATCH items per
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

            # Surface the producer-side not_found count in the
            # done message so the user can tell at a glance how much of
            # the total was "couldn't find this in any API" vs actual
            # LLM-polished work.
            msg = f"{processed_total:,} of {total:,} items processed"
            if producer_not_found:
                msg += f" ({producer_not_found} not_found by producer)"
            if game_skipped:
                msg += f" ({game_skipped} API-cached, LLM paused for game)"
            task_monitor.done(main_task, msg)
            # Return the SHARED total (producer + consumer) so the
            # downstream log line counts the producer-side not_found
            # writes too, not just ``consumed``.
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
        _live = [t for t in (locals().get("main_task"), locals().get("setup_task")) if t and t.live]
        if _live:   # a cancel before the setup card exists finds neither
            task_monitor.skip(_live[0], spec("task.cancelled"))
        await run_write(set_state, "enrichment_interrupted", "0")
    finally:
        await run_write(set_state, "enrichment_running", "0")


def _pipeline_start_line(total: int, categories: list) -> str:
    """The setup card's hand-over line. The categories read as words, never
    the str() of the list ("across ['music', 'movie']", "across []")."""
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
