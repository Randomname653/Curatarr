"""
Curatarr — Knowledge-Base Overview: the SINGLE SOURCE OF TRUTH for "how far is
the data collection".

Replaces three display sources that each counted DIFFERENT sets against
DIFFERENT denominators (/enrichment/status watch-history rows, the ARR-status
rows, /library/breakdown pipeline states) — which produced "1.089 of 628
tracked" and "Indexed 792/628 (100%)" style nonsense.

The three rules every number here obeys:
  1. ONE identity per item — an item counts as enriched/vectorized if ANY of
     its historic cache/vector keys matches ("{svc}:{arr_id}", tmdb, tvdb,
     title[:40]; both show+anime for sonarr items — classification drift).
  2. ONE denominator per row — arr DOWNLOADED items. Watch-history-only
     entities (Spotify artists…) are their OWN section, never mixed in.
  3. States are derived from the JOIN of the three truths (status flags,
     live cache entries, vector ids) — "enriched" with a dead cache entry is
     reported as exactly that, not as 100%.

Healing (2026-09): the per-item classification lives in ``classified_items``
and is shared by the tile, the drilldown (/enrichment/items) and the
Needs-attention page (/enrichment/unmatched), so a number and the list behind
it can never disagree. The state vocabulary is services/enrichment_state.py.

Invariants (enforced by tests/test_kb_overview.py):
  sum(states) == downloaded, every state >= 0, vectors.indexed <= downloaded.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime
from pathlib import Path

from src.database.runner import run_read
from src.paths import DATA_DIR
from src.services.enrichment_state import (STATES, STATE_DEFINITIONS, DONE_STATES,
                                            classify_enrichment_row)

logger = logging.getLogger(__name__)

# 60s payload cache — the endpoint may be polled by the KB view.
_CACHE: dict = {"at": 0.0, "payload": None}
_ITEMS: dict = {"at": 0.0, "items": None}
_CACHE_TTL = 60.0

# The state vocabulary lives in services/enrichment_state.py (one classifier
# for the KB tile, /library/breakdown and the producer). Re-exported here for
# the invariant test and older callers.
_STATES = STATES

_SERVICES = ("radarr", "sonarr", "lidarr")


def invalidate() -> None:
    """Drop both caches — every write endpoint (retry / ignore / pin) calls
    this so the tile and the lists reflect the action on the next poll."""
    _CACHE["payload"] = None
    _ITEMS["items"] = None


class _PseudoRow:
    """Row shape for ``classify_enrichment_row`` when only the arr-keyed
    status exists (title-match writes never created an EnrichmentStatus)."""
    __slots__ = ("enriched", "error", "provisional", "next_retry_at", "attempt_count",
                 "match_basis", "match_confidence")

    def __init__(self, enriched=False, error=None):
        self.enriched, self.error = bool(enriched), error
        self.provisional, self.next_retry_at, self.attempt_count = False, None, 0
        self.match_basis, self.match_confidence = None, None


def _dir_size_mb(path: str) -> float:
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
    except Exception:  # noqa: BLE001 - os.walk swallows its own errors; a size on the overview card only
        return 0.0
    return round(total / (1024 * 1024), 1)


def _file_size_mb(path) -> float:
    try:
        return round(os.path.getsize(str(path)) / (1024 * 1024), 1)
    except OSError:
        return 0.0


def _candidates(mt: str, svc: str, arr_id, tmdb_id, tvdb_id, title: str,
                mbid: str = None) -> list:
    """Every cache/vector key shape this item may have been stored under."""
    out = [f"{svc}:{arr_id}" if arr_id is not None else None,
           str(tmdb_id) if tmdb_id else None,
           str(tvdb_id) if tvdb_id else None,
           (title or "")[:40] or None,
           mbid or None]
    return [k for k in out if k]


def _is_downloaded(svc: str, raw: dict) -> bool:
    if svc == "radarr":
        return bool(raw.get("hasFile"))
    stats = raw.get("statistics") or {}
    if svc == "sonarr":
        return (stats.get("episodeFileCount") or 0) > 0 or (stats.get("sizeOnDisk") or 0) > 0
    return (stats.get("sizeOnDisk") or 0) > 0   # lidarr


def _category_of(svc: str, raw: dict) -> str:
    if svc == "radarr":
        return "movie"
    if svc == "lidarr":
        return "music"
    root = (raw.get("rootFolderPath") or "").lower()
    return "anime" if "anime" in root else "show"


_ID_FIELDS = ("tmdb_id", "tvdb_id", "imdb_id", "mbid")


def has_external_id(it: dict) -> bool:
    """Whether "No id in the arr" can apply. A Plex-index artist (Lidarr
    off) never can: Plex has no id to give, and music resolves by name - 336
    of the owner's 426 Needs-attention rows were exactly that, collaboration
    credits and stray tags included (2026-10-23). The page and the sidebar
    count call this one function."""
    return it.get("source") == "plex" or any(it.get(k) for k in _ID_FIELDS)


def _mark_credits(items: list) -> None:
    """A music item no source knew ("not found", "retry due") that is a
    credit of known artists becomes state "credit", with ``credit_of``
    naming them (services/music_credits): it is covered by their profiles,
    not open and not on Needs attention."""
    from src.services.music_credits import credit_members
    known = {it["title"].casefold(): it["title"] for it in items
             if it["category"] == "music" and it["state"] in DONE_STATES and it["title"]}
    for it in items:
        if (it["category"] == "music" and it["state"] in ("not_found", "retry_due")
                and not it.get("mbid")):
            members = credit_members(it["title"], known)
            if members:
                it["state"] = "credit"
                it["credit_of"] = members


async def classified_items() -> list[dict]:
    """Every arr item with its ONE state — the list behind every KB number.

    Each entry: category, service, arr_id, plex_rating_key, title, year, the
    arr's external ids, downloaded, state (None when not downloaded),
    has_live (a live profile under any historic key), vector (indexed), and
    the row's attempt_count / next_retry_at / error / match_basis /
    match_confidence for the drilldown and the Needs-attention page.
    Cached 60 s alongside the payload; ``invalidate()`` drops both."""
    now = time.time()
    if _ITEMS["items"] is not None and now - _ITEMS["at"] < _CACHE_TTL:
        return _ITEMS["items"]

    from src.cache.metadata_cache import MetadataCache
    from src.database.connection import get_db_session
    from src.database.models import ArrEnrichmentStatus, EnrichmentStatus
    from src.routers.library import _fetch_arr_library
    from fastapi import HTTPException

    def _live_enriched():
        mc = MetadataCache()
        try:
            return mc.live_key_set("enriched:")
        finally:
            mc.close()

    # The cache file has its own lock; asyncio.to_thread, never the DB writer.
    live_enriched = await asyncio.to_thread(_live_enriched)

    chroma_ids: set = set()
    try:
        from src.vector_store.chromadb_wrapper import ChromaDBWrapper, run_chroma
        # The wrapper reads its embedding profile from app_state on open.
        chroma_ids = set(await run_chroma(lambda: ChromaDBWrapper().all_ids()))
    except Exception as e:
        logger.warning("[kb-overview] chroma id fetch failed: %s", e)

    def _status_rows():
        # Column rows (not ORM instances): safe to read after the session.
        with get_db_session() as db:
            arr_flags = {
                (r.service, r.arr_id): (bool(r.enriched), r.error)
                for r in db.query(ArrEnrichmentStatus.service, ArrEnrichmentStatus.arr_id,
                                  ArrEnrichmentStatus.enriched, ArrEnrichmentStatus.error).all()
            }
            # The row truth, keyed the way arr items are keyed ("svc:id"). The
            # old version never read it — it looked at ArrEnrichmentStatus.error,
            # which nothing wrote, so 798 not-found rows read as "retry".
            es_rows = {
                r.plex_rating_key: r
                for r in db.query(EnrichmentStatus.plex_rating_key, EnrichmentStatus.enriched,
                                  EnrichmentStatus.error, EnrichmentStatus.provisional,
                                  EnrichmentStatus.next_retry_at, EnrichmentStatus.attempt_count,
                                  EnrichmentStatus.match_basis,
                                  EnrichmentStatus.match_confidence).all()
            }
            # A played artist's vector sits under the id of the play it came
            # from (a track's key), never under the index's "lidarr:<key>":
            # the Music card counted 1 vector for ~1,000 profiles (2026-12).
            # Music is matched by name instead.
            music_vec = {(t or "").casefold() for (t,) in db.query(EnrichmentStatus.title).filter(
                EnrichmentStatus.media_category == "music",
                EnrichmentStatus.vector_ready == True)}  # noqa: E712
            # The same for the profile itself: the card said 17 % enriched
            # while 5,175 of 6,037 index artists had a vector (2026-12-03).
            music_done = {(t or "").casefold() for (t,) in db.query(EnrichmentStatus.title).filter(
                EnrichmentStatus.media_category == "music",
                EnrichmentStatus.enriched == True,  # noqa: E712
                EnrichmentStatus.error.is_(None))}
        return arr_flags, es_rows, music_vec, music_done

    arr_flags, es_rows, music_vec, music_done = await run_read(_status_rows)
    now_dt = datetime.utcnow()

    items: list[dict] = []
    for svc in _SERVICES:
        try:
            items_raw, _tags, _ci = await _fetch_arr_library(svc)
        except HTTPException as e:
            # 400 not configured / 502 unreachable with no cached copy
            logger.debug("[kb-overview] %s not available: %s", svc, e.detail)
            continue
        except Exception as e:
            logger.warning("[kb-overview] %s library read failed: %s", svc, e,
                           exc_info=True)
            continue
        for raw in items_raw:
            cat = _category_of(svc, raw)
            arr_id = raw.get("id")
            title = raw.get("title") or raw.get("artistName") or ""
            item = {
                "category": cat, "service": svc, "arr_id": arr_id,
                "plex_rating_key": f"{svc}:{arr_id}",
                "source": raw.get("_source") or svc,
                "title": title, "year": raw.get("year"),
                "tmdb_id": raw.get("tmdbId"), "tvdb_id": raw.get("tvdbId"),
                "imdb_id": raw.get("imdbId"), "mbid": raw.get("foreignArtistId"),
                "downloaded": _is_downloaded(svc, raw),
                "state": None, "has_live": False, "vector": False,
                "attempt_count": 0, "next_retry_at": None, "error": None,
                "match_basis": None, "match_confidence": None,
            }
            if not item["downloaded"]:
                items.append(item)
                continue

            cands = _candidates(cat, svc, arr_id, raw.get("tmdbId"), raw.get("tvdbId"),
                                title, raw.get("foreignArtistId"))
            mts = ("show", "anime") if cat in ("show", "anime") else (cat,)
            item["vector"] = any(f"{m}:{k}" in chroma_ids or k in chroma_ids
                                 for m in mts for k in cands)
            if cat == "music" and not item["vector"]:
                item["vector"] = title.casefold() in music_vec
            has_live = any(f"enriched:{m}:{k}" in live_enriched
                           for m in mts for k in cands)
            if cat == "music" and not has_live:
                has_live = title.casefold() in music_done   # profiled from a play, by name
            item["has_live"] = has_live

            row = es_rows.get(item["plex_rating_key"])
            if row is None:
                flag = arr_flags.get((svc, arr_id))
                if flag is not None:
                    row = _PseudoRow(enriched=flag[0], error=flag[1])
            if row is None:
                # Rule 1: a live profile under ANY historic key counts.
                state = "enriched" if has_live else "never_processed"
            else:
                # Status-derived state first; cache liveness only decides
                # enriched vs enriched_dead. A live not-found sentinel can no
                # longer masquerade as an enriched item.
                state = classify_enrichment_row(row, has_live_cache=has_live, now=now_dt)
                item.update(
                    attempt_count=getattr(row, "attempt_count", 0) or 0,
                    next_retry_at=getattr(row, "next_retry_at", None),
                    error=getattr(row, "error", None),
                    match_basis=getattr(row, "match_basis", None),
                    match_confidence=getattr(row, "match_confidence", None),
                )
            item["state"] = state
            items.append(item)

    # Films and series no arr app lists: the media server's own library is
    # the denominator, as it is the enrichment's source (a Plex- or
    # Jellyfin-only install showed an empty coverage, 2026-11-14).
    for li in await _library_items():
        cat, key = li["media_type"], li["plex_rating_key"]
        title = li.get("series_title") or li["title"]
        item = {
            "category": cat, "service": "plex", "arr_id": None, "plex_rating_key": key,
            "source": "plex", "title": title, "year": li.get("year"),
            "tmdb_id": li.get("tmdb_id"), "tvdb_id": li.get("tvdb_id"), "imdb_id": li.get("imdb_id"),
            "mbid": None, "downloaded": True, "state": None, "has_live": False, "vector": False,
            "attempt_count": 0, "next_retry_at": None, "error": None,
            "match_basis": None, "match_confidence": None,
        }
        cands = [key, *_candidates(cat, "plex", None, li.get("tmdb_id"), li.get("tvdb_id"), title)]
        mts = ("show", "anime") if cat in ("show", "anime") else (cat,)
        item["vector"] = any(f"{m}:{k}" in chroma_ids or k in chroma_ids for m in mts for k in cands)
        item["has_live"] = any(f"enriched:{m}:{k}" in live_enriched for m in mts for k in cands)
        row = es_rows.get(key)
        if row is None:
            item["state"] = "enriched" if item["has_live"] else "never_processed"
        else:
            item["state"] = classify_enrichment_row(row, has_live_cache=item["has_live"], now=now_dt)
            item.update(attempt_count=getattr(row, "attempt_count", 0) or 0,
                        next_retry_at=getattr(row, "next_retry_at", None),
                        error=getattr(row, "error", None),
                        match_basis=getattr(row, "match_basis", None),
                        match_confidence=getattr(row, "match_confidence", None))
        items.append(item)

    _mark_credits(items)

    _ITEMS.update(at=now, items=items)
    return items


_LIB: dict = {"at": 0.0, "items": None}
_LIB_TTL = 600.0


async def _library_items() -> list[dict]:
    """The media server's films and series for the categories no arr app
    covers (the enrichment's own collector), kept ten minutes: the KB polls
    every minute and a library walk is a few seconds."""
    now = time.time()
    if _LIB["items"] is not None and now - _LIB["at"] < _LIB_TTL:
        return _LIB["items"]
    try:
        from src.routers.enrichment import _collect_library_items
        items = await _collect_library_items(["movie", "show", "anime"])
    except Exception as e:  # noqa: BLE001 - the arr rows still show
        logger.warning("[kb-overview] library items unreadable: %s", e)
        items = []
    _LIB.update(at=now, items=items)
    return items


def _empty_category() -> dict:
    return {
        "denominator": {"arr_total": 0, "downloaded": 0},
        "states": {s: 0 for s in _STATES},
        "vectors": {"indexed": 0},
        # Why-not-100%: what the open rows are waiting for.
        "open": {"due_now": 0, "waiting": 0, "next_due_at": None,
                 "needs_attention": 0, "ignored": 0},
    }


def _mbid_parked() -> dict:
    """How much of the artist queue is parked on a recorded miss."""
    try:
        from src.services.music_misses import stats
        return stats()
    except Exception as e:                                   # pragma: no cover
        logger.warning("[kb-overview] music miss stats unreadable - shown as 0: %s", e)
        return {"missed": 0, "waiting": 0, "due": 0, "next_retry_at": None}


async def build_overview() -> dict:
    """Assemble the full consolidated payload. Read-only; ~1-2s cold."""
    now = time.time()
    if _CACHE["payload"] is not None and now - _CACHE["at"] < _CACHE_TTL:
        return _CACHE["payload"]

    from src.config import settings
    from src.cache.metadata_cache import MetadataCache
    from src.database.connection import get_db_session
    from src.database.models import EnrichmentStatus, WatchHistoryEntry

    def _marker_counts():
        mc = MetadataCache()
        try:
            wiki_counts = {c: mc.count_raw_with_marker(c, '"significance"')
                           for c in ("movie", "show", "anime", "music")}
            omdb_counts = {c: mc.count_raw_with_marker(c, '"omdb_checked"')
                           for c in ("movie", "show", "anime", "music")}
            reception_counts = {c: mc.count_raw_with_marker(c, '"reception"')
                                for c in ("movie", "show", "anime")}
        finally:
            mc.close()
        return wiki_counts, omdb_counts, reception_counts

    # The cache file has its own lock; asyncio.to_thread, never the DB writer.
    wiki_counts, omdb_counts, reception_counts = await asyncio.to_thread(_marker_counts)

    # ── per-category aggregation over the classified items ────────────────────
    # needs_attention counts exactly what the Needs-attention page lists —
    # the same attention_reasons() call, pending findings included — so the
    # sidebar badge and the page never disagree.
    from src.database.connection import get_db_session
    from src.services.enrichment_state import attention_reasons, finding_to_dict, pending_findings
    def _pending():
        with get_db_session() as db:
            return {k: [finding_to_dict(f) for f in v] for k, v in pending_findings(db).items()}

    pend = await run_read(_pending)
    categories: dict = {}
    for it in await classified_items():
        c = categories.setdefault(it["category"], _empty_category())
        c["denominator"]["arr_total"] += 1
        if not it["downloaded"]:
            continue
        c["denominator"]["downloaded"] += 1
        if it["vector"]:
            c["vectors"]["indexed"] += 1
        state = it["state"]
        c["states"][state] += 1

        o = c["open"]
        if attention_reasons(state, it.get("error"), it.get("attempt_count") or 0,
                             it.get("match_basis"), it.get("match_confidence"),
                             has_external_id=has_external_id(it),
                             findings=pend.get(it["plex_rating_key"], ())):
            o["needs_attention"] += 1
        if state in ("not_found", "retry_due"):
            if state == "retry_due":
                o["due_now"] += 1
            else:
                o["waiting"] += 1
                nra = it.get("next_retry_at")
                if nra and (o["next_due_at"] is None or nra < o["next_due_at"]):
                    o["next_due_at"] = nra
        elif state in ("queued", "processing_error", "enriched_dead",
                       "rule_based", "awaiting_llm"):
            o["due_now"] += 1
        elif state == "ignored":
            o["ignored"] += 1

    for cat, c in categories.items():
        nda = c["open"]["next_due_at"]
        c["open"]["next_due_at"] = nda.isoformat() + "Z" if isinstance(nda, datetime) else None
        c["vectors"]["of"] = c["denominator"]["downloaded"]
        c["wikipedia"] = {"significance_cached": wiki_counts.get(cat, 0)}
        c["omdb"] = {"covered": omdb_counts.get(cat, 0)}
        c["reception"] = {"covered": reception_counts.get(cat, 0)}

    # ── watch-history-only section (its OWN set, never mixed into the above) ──
    from sqlalchemy import func, distinct, case

    def _history_counts():
        with get_db_session() as db:
            wh_rows = {}
            # "enriched" here means a real profile (error IS NULL) — a not-found
            # sentinel also carries enriched=True and used to be counted as done.
            grouped = db.query(
                EnrichmentStatus.media_category,
                func.count(EnrichmentStatus.id).label("rows"),
                func.sum(case(((EnrichmentStatus.enriched == True) & EnrichmentStatus.error.is_(None), 1),
                              else_=0)).label("enriched"),
                func.sum(case((EnrichmentStatus.error.like("Not found%"), 1), else_=0)).label("not_found"),
            ).group_by(EnrichmentStatus.media_category).all()

            for r in grouped:
                cat = r.media_category or "?"
                b = wh_rows.setdefault(cat, {"rows": 0, "enriched": 0, "not_found": 0})
                b["rows"] += r.rows
                b["enriched"] += (r.enriched or 0)
                b["not_found"] += (r.not_found or 0)

            # ── music pipeline (Spotify cascade) ──────────────────────────────────
            # ⚡ Bolt: Fast path - combined 5 individual aggregate queries into a single
            # database query using conditional logic to eliminate 4 DB round trips.
            music_stats = db.query(
                func.sum(case(((WatchHistoryEntry.source == "spotify"), 1), else_=0)).label("spotify_total"),
                func.sum(case(((WatchHistoryEntry.source == "spotify") & ~WatchHistoryEntry.plex_item_id.like("spotify%"), 1), else_=0)).label("spotify_matched"),
                func.sum(case(((WatchHistoryEntry.source == "spotify") & WatchHistoryEntry.genres.isnot(None) & (WatchHistoryEntry.genres != ""), 1), else_=0)).label("genre_covered"),
                func.count(distinct(case(((WatchHistoryEntry.media_type == "music") & WatchHistoryEntry.series_title.isnot(None), WatchHistoryEntry.series_title), else_=None))).label("artists_total"),
                func.count(distinct(case(((WatchHistoryEntry.media_type == "music") & WatchHistoryEntry.series_title.isnot(None) & WatchHistoryEntry.artist_mbid.isnot(None), WatchHistoryEntry.series_title), else_=None))).label("artists_mbid"),
            ).first()

            spotify_total = int(music_stats.spotify_total or 0)
            spotify_matched = int(music_stats.spotify_matched or 0)
            genre_covered = int(music_stats.genre_covered or 0)
            artists_total = int(music_stats.artists_total or 0)
            artists_mbid = int(music_stats.artists_mbid or 0)
        return (wh_rows, spotify_total, spotify_matched, genre_covered,
                artists_total, artists_mbid)

    (wh_rows, spotify_total, spotify_matched, genre_covered,
     artists_total, artists_mbid) = await run_read(_history_counts)
    mbid_parked = await run_read(_mbid_parked)

    # ── storage ────────────────────────────────────────────────────────────────
    storage = {
        "enrichment_cache_mb": _file_size_mb(settings.ENRICHMENT_CACHE),
        "main_db_mb": _file_size_mb(DATA_DIR / "curatarr.db"),
        "chromadb_mb": _dir_size_mb(str(settings.CHROMADB_PATH)),
    }
    storage["total_mb"] = round(sum(storage.values()), 1)

    payload = {
        "generated_at": int(now),
        "categories": categories,
        # The vocabulary, served: label / explainer / next_step per state so
        # the tile, the drilldown and the chat never carry their own copy.
        "state_definitions": STATE_DEFINITIONS,
        "done_states": list(DONE_STATES),
        "watch_history_only": wh_rows,
        "music_pipeline": {
            "plex_match": {"done": spotify_matched, "of": spotify_total},
            "mbid_resolve": {"done": artists_mbid, "of": artists_total},
            "genre_coverage": {"done": genre_covered, "of": spotify_total},
            # Names MusicBrainz had no answer for, waiting out their backoff
            # (services/music_misses.py). Without this the MBID bar looks
            # stuck a few percent short forever with nothing to explain it.
            "mbid_parked": mbid_parked,
        },
        "storage": storage,
    }
    _CACHE.update(at=now, payload=payload)
    return payload
