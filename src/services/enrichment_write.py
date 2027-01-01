"""
Curatarr - Enrichment DB writer

What one finished enrichment item leaves behind: the status row with its
error text and not-found backoff, the *arr-keyed mirror, the series fan-out
and the metadata-cache entries with their lifetimes. Plus the outage
rollback of attempts, the raw-payload hash behind change-based
invalidation, the fetched data kept for a later run while a game holds the
GPU, and what a forced run clears before it starts.
"""

import asyncio
import json
import logging
from datetime import datetime
from typing import Optional

from src.database.connection import get_db_session
from src.database.models import AppState, EnrichmentStatus, WatchHistoryEntry
from src.database.runner import run_read, run_write
from src.services import enrichment_state as _ES
from src.services.clock import utc_now

logger = logging.getLogger(__name__)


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


_REFUNDED_KEY = "enrichment_refunded_keys"
_REFUNDED_CAP = 2000


def _rollback_attempts(keys) -> int:
    """Undo this run's not-found attempts for ``keys`` — a category aborted
    on the outage guard, so those misses are suspect: one attempt back,
    due again on the next run. A key is refunded at most once: titles no
    source knows trip the same guard on every tick, and refunding them
    forever keeps them at the head of the lane. A second abort over the
    same keys leaves their attempts counted, so the normal backoff applies.
    Returns the number of rows touched."""
    keys = [k for k in keys if k]
    n = 0
    with get_db_session() as db:
        state = db.query(AppState).filter(AppState.key == _REFUNDED_KEY).first()
        try:
            seen = list(json.loads(state.value)) if state and state.value else []
        except (TypeError, ValueError):
            seen = []
        seen_set = set(seen)
        keys = [k for k in keys if k not in seen_set]
        refunded = []
        for i in range(0, len(keys), 500):
            rows = db.query(EnrichmentStatus).filter(
                EnrichmentStatus.plex_rating_key.in_(keys[i:i + 500]),
                EnrichmentStatus.attempt_count > 0,
            ).all()
            for r in rows:
                r.attempt_count = (r.attempt_count or 1) - 1
                r.next_retry_at = None
                refunded.append(r.plex_rating_key)
                n += 1
        if refunded:
            value = json.dumps((seen + refunded)[-_REFUNDED_CAP:])
            if state:
                state.value = value
            else:
                db.add(AppState(key=_REFUNDED_KEY, value=value))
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
            # Look up by plex_rating_key, the table's UNIQUE column: a
            # (title, media_category) lookup misses rows whose title drifted
            # (arr renamed the series, category re-derived) and the add then
            # fails the unique constraint. The key also lets the title and
            # category be updated in place.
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
            # Per-item source state + tier, written only when the profile
            # carries the keys: sentinels, rule-based fallbacks and chat
            # raw saves leave the columns NULL, so the source-upgrade
            # scheduler (``WHERE fetch_tier='fast' AND provisional=1``)
            # selects exactly the items meant. For streamed items this is
            # always the FIRST write (the finalizer is spawned in
            # ``_consume_entry`` only after it commits): it stores the
            # fast/provisional snapshot that the finalizer later flips to
            # full once the slow sources are back.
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
                arr_s.error       = error          # mirrored, so the arr-keyed view agrees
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
        #   by a calendar. A time expiry would drop entries that
        #   enrichment_status still calls "enriched", and runs would skip them.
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
            with _MC() as _c:
                _write_cache_rows(_c)

        def _write_cache_rows(_c):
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


async def save_raw_for_later(item: dict, cat: str, raw: dict) -> None:
    """Keep a title's fetched data while no summariser may run: cached for the
    next run, which then needs no API call, and the status row marked as
    waiting for the summariser. A failed cache write is logged and the row
    is written all the same."""
    canonical = item.get("series_title") or item["title"]
    try:
        from src.cache.metadata_cache import acache_set
        await acache_set(f"raw_prefetch:{item['plex_rating_key']}", raw, days=7)
    except Exception as e:
        _ES.log_topup_failure(logger, "[game-mode] raw cache write", canonical, e)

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
            status.enriched_at = utc_now()
            status.error       = "api_cached — LLM pending"
            db.commit()

    for _attempt in range(5):
        try:
            await run_write(_write_status)
            break
        except Exception as e:
            if "database is locked" in str(e) and _attempt < 4:
                await asyncio.sleep(1.0 * (_attempt + 1))
            else:
                raise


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


def _clear_forced_caches(categories: list, source: str) -> None:
    """Drop the cached profiles of ``categories`` and, where watched titles are
    part of the run, their embeddings. Blocking: run it on a worker thread."""
    from src.cache.metadata_cache import _CACHE_VERSION as _CV, MetadataCache
    # One sqlite3 handle (MetadataCache.conn): two on the same file deadlock
    # as concurrent writers.
    _mc = MetadataCache()
    try:
        # Every key in api_cache carries the version prefix: a bare
        # LIKE 'enriched:{cat}:%' matches no row, and the forced run would
        # then hit the polished cache instead of fetching.
        for cat in categories:
            if source in ("watch_history", "both"):
                deleted = _mc.conn.execute(
                    "DELETE FROM api_cache WHERE cache_key LIKE ?",
                    (f"{_CV}:enriched:{cat}:%",)
                ).rowcount
                logger.info("Cleared %d cache entries for %s", deleted, cat)
            elif source == "arr":
                deleted = 0
                for svc in ("radarr", "sonarr", "lidarr"):
                    deleted += _mc.conn.execute(
                        "DELETE FROM api_cache WHERE cache_key LIKE ?",
                        (f"{_CV}:enriched:{cat}:{svc}:%",)
                    ).rowcount
                logger.info("Cleared %d ARR cache entries for %s", deleted, cat)

        # The embeddings are reused by timestamp: left in place, the next
        # taste vector would be built from the deleted profiles. Only the
        # requested categories' vectors go.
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


def _reset_forced_rows(categories: list, source: str) -> None:
    """Set the status rows of ``categories`` back to not enriched. Attempts
    and backoff stay. Runs on the DB writer thread."""
    from src.database.models import ArrEnrichmentStatus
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


async def clear_for_force(categories: list, source: str) -> None:
    """What a forced run throws away before it collects its items: the cached
    profiles first, then the status rows. ``source`` is "watch_history",
    "arr" or "both"; any other clears nothing. A failure is logged and the
    run goes on with what is left."""
    logger.info("Force re-enrichment requested -- clearing cache for %s (source=%s)", categories, source)
    try:
        await asyncio.to_thread(_clear_forced_caches, categories, source)
        await run_write(_reset_forced_rows, categories, source)
    except Exception as e:
        logger.warning("Force-clear failed: %s", e)
