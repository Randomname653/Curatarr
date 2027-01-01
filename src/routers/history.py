"""
Curatarr - Watch History Router
Sync Plex history, view history per user, trigger taste recompute.
"""

import json
import logging
from fastapi import APIRouter, Depends, BackgroundTasks, Query
from src.services.i18n import UserError, num, spec
from sqlalchemy import func
from sqlalchemy.orm import Session

from src.database import get_db
from src.database.connection import get_db_session
from src.database.runner import run_read
from src.database.models import User, WatchHistoryEntry, TasteVectorEntry
from src.routers.auth import get_current_user, require_admin
from src.services.ttl_memo import ttl_response
from src.services.translations import taste_shown
from src.services.user_language import user_language
from src.services.plex_sync import (
    sync_plex_history, get_user_taste_context,
    reattribute_watch_history, cleanup_orphan_watch_history,
)

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/sync")
def trigger_sync(
    background_tasks: BackgroundTasks,
    force: bool = False,
    user: User = Depends(get_current_user),
):
    """Kick off a Plex watch history sync. Set force=true to bypass rate limit."""
    if force and not user.is_admin:
        # The sync is household-wide and expensive; bypassing its cooldown
        # is an operator lever, not a member one.
        raise UserError(403, "err.history.admin_resync")
    from src.services import rate_limit as _rl
    # The sync itself is hourly-limited; this stops a loop from stacking
    # background tasks that each wake Plex just to learn that.
    _rl.enforce("sync", user.id, _rl.SYNC_TRIGGERS_PER_10MIN, 600)
    background_tasks.add_task(_run_sync, force)
    return {"status": "sync_started", "message": spec("hist.sync_started")}


_sync_in_flight = False   # a Sync-button / onboarding sync is running (GET /sync-state)


async def _run_sync(force: bool = False):
    global _sync_in_flight
    _sync_in_flight = True
    try:
        await _run_sync_inner(force)
    finally:
        _sync_in_flight = False


async def _run_sync_inner(force: bool = False):
    """The Sync button and the onboarding's first sync. The taste half (the
    curator writes a summary per category) goes to the custodian's model
    queue, as for the scheduled sync: run inline it held the onboarding's
    progress bar for 10 minutes on a fresh install, and the follow-up then
    wrote the same four summaries a second time."""
    from src.services.media_server import active_kind
    if active_kind() == "jellyfin":
        from src.services.media_server.jellyfin_history import sync_history
        result = await sync_history()   # leaves the follow-up flag itself
    else:
        result = await sync_plex_history(force=force, recompute_taste=False)
        if (result or {}).get("synced", 0) > 0:
            from datetime import datetime
            from src.database.runner import run_write
            from src.services.app_state import set_state
            await run_write(set_state, "plex_followup_pending", datetime.utcnow().isoformat())
    logger.info("Sync result: %s", result)
    await _first_maintenance_now()


async def _first_maintenance_now() -> None:
    """A fresh install has no users at startup, so the custodian's first
    tick never ran; its interval came 30 minutes later, and until then
    nothing was enriched. Once the first
    sync has brought plays, start the queues now."""
    from src.services import data_custodian as dc
    if any(dc._first_run_done.values()):
        return
    await dc.custodian_tick(wait=False)


@router.get("/sync-state")
def sync_state(user: User = Depends(get_current_user)):
    """Whether the sync the Sync button (or the onboarding) started is still
    running, and how many plays the member has now: the onboarding's bar
    ends with the sync, not with a taste profile that needs hours of
    enrichment first. Not cached: polled every few seconds while it runs."""
    from src.services.app_state import get_state
    with get_db_session() as db:
        count = db.query(func.count(WatchHistoryEntry.id)).filter(
            WatchHistoryEntry.user_id == user.id).scalar() or 0
    locked = get_state("plex_sync_running") not in (None, "", "0")
    # The sync's own Activity card (Plex or Jellyfin): where it is, in the
    # same words the Activity page shows. Server-wide, so an admin's only.
    card = None
    if user.is_admin:
        from src.services.task_monitor import task_monitor
        runs = [t for t in task_monitor.get_all() if t.get("category") == "sync"]
        card = max(runs, key=lambda t: t.get("started_at") or "", default=None)
    return {"running": bool(_sync_in_flight or locked), "entries": int(count), "card": card}


@router.get("/status")
@ttl_response(10, key=lambda **kw: kw["user"].id)
def sync_status(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return history count + taste vector summary for the current user."""
    # ⚡ Bolt: Avoids subquery generation SELECT count(*) FROM (SELECT id FROM watch_history) by querying func.count directly
    count = db.query(func.count(WatchHistoryEntry.id)).filter(WatchHistoryEntry.user_id == user.id).scalar()
    tv = db.query(TasteVectorEntry).filter(TasteVectorEntry.user_id == user.id).first()

    # Aggregate completion stats per type via SQL instead of loading all rows
    from sqlalchemy import case
    completion_stats = {}

    # ⚡ Bolt: Fast path - calculate all media type statistics in a single query
    # instead of doing 4 iterations * 2 queries per iteration.
    grouped = db.query(
        WatchHistoryEntry.media_type,
        func.count(WatchHistoryEntry.id).label("total"),
        func.sum(case(((WatchHistoryEntry.completed == True), 1), else_=0)).label("completed"),
        func.sum(case((
            (WatchHistoryEntry.completed == False) &
            WatchHistoryEntry.view_offset_ms.isnot(None) &
            WatchHistoryEntry.duration_ms.isnot(None) &
            (WatchHistoryEntry.duration_ms > 0), 1), else_=0)).label("in_progress"),
        func.sum(case((
            (WatchHistoryEntry.completed == False) &
            WatchHistoryEntry.view_offset_ms.isnot(None) &
            WatchHistoryEntry.duration_ms.isnot(None) &
            (WatchHistoryEntry.duration_ms > 0) &
            (WatchHistoryEntry.view_offset_ms * 1.0 < 0.4 * WatchHistoryEntry.duration_ms), 1), else_=0)).label("dropped"),
        func.sum(case((
            (WatchHistoryEntry.completed == False) &
            WatchHistoryEntry.view_offset_ms.isnot(None) &
            WatchHistoryEntry.duration_ms.isnot(None) &
            (WatchHistoryEntry.duration_ms > 0) &
            (WatchHistoryEntry.view_offset_ms * 1.0 >= 0.8 * WatchHistoryEntry.duration_ms), 1), else_=0)).label("nearly_done"),
    ).filter(
        WatchHistoryEntry.user_id == user.id,
        WatchHistoryEntry.media_type.in_(["music", "movie", "show", "anime"])
    ).group_by(WatchHistoryEntry.media_type).all()

    for r in grouped:
        if not r.total:
            continue
        completion_stats[r.media_type] = {
            "total": r.total,
            "completed": r.completed or 0,
            "in_progress": r.in_progress or 0,
            "dropped": r.dropped or 0,
            "nearly_done": r.nearly_done or 0,
        }

    per_type = {}
    if tv and tv.genre_affinity:
        type_data = json.loads(tv.genre_affinity)
        top_titles_by_type = json.loads(tv.top_titles or "{}")
        for mtype, ts in type_data.items():
            if isinstance(ts, dict) and ts.get("watch_count", 0) > 0:
                per_type[mtype] = {
                    "watch_count": ts["watch_count"],
                    "avg_completion": ts["avg_completion"],
                    "top_genres": list((ts.get("genre_affinity") or {}).keys())[:5],
                    "top_titles": (top_titles_by_type.get(mtype) or ts.get("top_titles") or [])[:5],
                    "completion_breakdown": completion_stats.get(mtype, {}),
                }

    return {
        "watch_history_entries": count,
        "taste_vector": {
            "computed": tv is not None,
            "watch_count": tv.watch_count if tv else 0,
            "covers_all": (tv.watch_count == count) if tv else False,
            "avg_completion": tv.avg_completion if tv else 0,
            "avg_completion_note": (
                "100% means Plex only tracks completion for fully-watched items. "
                "In-progress items are synced separately and show real completion %."
            ) if tv and tv.avg_completion >= 0.99 else None,
            "summary": taste_shown(db, user.id, tv.summary_text, user_language(user.id)) if tv else None,
            "computed_at": tv.computed_at.isoformat() if tv else None,
            "by_type": per_type,
            "note": (spec("history.note.partial", n=num(tv.watch_count), of=num(count))
                     if tv and tv.watch_count != count else None),
        },
    }


@router.get("/taste")
async def get_taste(
    user: User = Depends(get_current_user),
):
    """Return the full taste context string (same as injected into chat)."""
    ctx = await get_user_taste_context(user.id)
    if not ctx:
        raise UserError(404, "err.history.no_vector")
    return {"taste_context": ctx}


# Posters ride along only on small pages — the frontend's recent-widget asks
# for 8; the classic 100-row history view stays exactly as cheap as it was.
_POSTER_PAGE_MAX = 12


def _pinned_ids(keys: list) -> dict:
    """{(title, media_type): (tmdb_id, tvdb_id)} from the owner's match pins
    (Knowledge Base -> Fix match) for the given play titles, matched by
    name (alphanumerics only) and category; a show pin also answers for an
    anime play and the other way round (one Sonarr serves both). Blocking."""
    from src.database.models import MediaMatchOverride as O
    from src.services.external_ids import _norm
    want: dict = {}
    for title, mt in keys:
        want.setdefault(_norm(title), []).append((title, mt))
    out: dict = {}
    series = {"show", "anime"}
    with get_db_session() as db:
        rows = (db.query(O.title, O.category, O.tmdb_id, O.tvdb_id)
                .filter((O.tmdb_id.isnot(None)) | (O.tvdb_id.isnot(None))).all())
    for title, cat, tmdb, tvdb in rows:
        for key in want.get(_norm(title or ""), []):
            mt = key[1]
            if not cat or cat == mt or {cat, mt} <= series:
                out.setdefault(key, (tmdb, tvdb))
    return out


def _plex_ids(keys: list) -> dict:
    """{(title, media_type): (tmdb_id, tvdb_id)} from Plex's own ids for the
    library item of that name (the tech sync files each show's and movie's
    Guid ids in media_tech_profiles). Only an unambiguous name answers: two
    library items of one name with different ids leave the title search to
    decide. A show answers for an anime play and the other way round.
    Blocking."""
    from src.database.models import MediaTechProfile as P
    from src.services.external_ids import _norm
    want: dict = {}
    for title, mt in keys:
        want.setdefault(_norm(title), []).append((title, mt))
    series = {"show", "anime"}
    found: dict = {}
    with get_db_session() as db:
        rows = (db.query(P.title, P.media_type, P.tmdb_id, P.tvdb_id)
                .filter((P.tmdb_id.isnot(None)) | (P.tvdb_id.isnot(None))).all())
    for title, cat, tmdb, tvdb in rows:
        for key in want.get(_norm(title or ""), []):
            mt = key[1]
            if cat == mt or {cat, mt} <= series:
                found.setdefault(key, set()).add((tmdb or None, tvdb or None))
    return {k: next(iter(v)) for k, v in found.items() if len(v) == 1}


@router.get("/recent")
async def recent_history(
    # ge=1: SQLite reads a negative LIMIT as none, and -1 also passed the
    # poster page check below (one TMDB lookup per title ever watched).
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    category: str = None,
    user: User = Depends(get_current_user),
):
    """Return recent watch history, optionally filtered by category.

    For small pages (limit <= 12) each entry also carries ``poster_url``,
    resolved through the recommendations poster path (24h in-memory cache,
    id-first: a stored tmdb_id / artist_mbid beats a title search — the
    franchise lesson). Deduped per series, so a binge of one show costs one
    lookup. Large pages skip resolution entirely and return ``None``.
    """
    user_id = user.id

    # Its own session in a worker: the poster lookups below await, so the
    # query must not run on the loop (rows are column tuples, not ORM rows).
    def _load():
        with get_db_session() as db:
            q = db.query(
                WatchHistoryEntry.id,
                WatchHistoryEntry.title,
                WatchHistoryEntry.series_title,
                WatchHistoryEntry.media_type,
                WatchHistoryEntry.viewed_at,
                WatchHistoryEntry.completed,
                WatchHistoryEntry.genres,
                WatchHistoryEntry.season,
                WatchHistoryEntry.episode,
                WatchHistoryEntry.tmdb_id,
                WatchHistoryEntry.artist_mbid,
            ).filter(WatchHistoryEntry.user_id == user_id)
            if category and category != "all":
                q = q.filter(WatchHistoryEntry.media_type == category)
            return q.order_by(WatchHistoryEntry.viewed_at.desc()).offset(offset).limit(limit).all()

    entries = await run_read(_load)

    poster_by_key: dict = {}
    if entries and limit <= _POSTER_PAGE_MAX:
        import asyncio
        from src.services.rec_art import fetch_tmdb

        lookups = {}
        for e in entries:
            key = (e.series_title or e.title, e.media_type)
            lookups.setdefault(key, (e.tmdb_id, e.artist_mbid, None))
        # A play row without an id fell back to a title search, and a short
        # title found the wrong show (a one-word title drew another series' poster)
        # although the owner had pinned the right one: the pin
        # comes first.
        need = [k for k, ids in lookups.items() if not ids[0] and not ids[1] and k[1] != "music"]
        if need:
            try:
                for key, (tmdb, tvdb) in (await run_read(_pinned_ids, need)).items():
                    lookups[key] = (tmdb, None, tvdb)
            except Exception as _pe:  # noqa: BLE001 - the title search stays the fallback
                logger.warning("[history] match pins unreadable for posters: %s", _pe)
        # No pin either: Plex's own ids for the library item of that name.
        # A show that is in Plex but not in Sonarr can have no pin,
        # and its plays carry no series id.
        need = [k for k in need if lookups[k] == (None, None, None)]
        if need:
            try:
                for key, (tmdb, tvdb) in (await run_read(_plex_ids, need)).items():
                    lookups[key] = (tmdb, None, tvdb)
            except Exception as _xe:  # noqa: BLE001 - the title search stays the fallback
                logger.warning("[history] Plex ids unreadable for posters: %s", _xe)

        async def _one(key, ids):
            lookup_title, cat = key
            try:
                poster, _ = await fetch_tmdb(lookup_title, cat or "movie",
                                              tmdb_id=ids[0], mbid=ids[1], tvdb_id=ids[2])
                return key, poster
            except Exception as _e:
                from src.services.enrichment_state import log_topup_failure
                log_topup_failure(logger, "[history] poster", lookup_title, _e)
                return key, None

        poster_by_key = dict(await asyncio.gather(
            *(_one(k, v) for k, v in lookups.items())))

    return {
        "offset": offset,
        "limit": limit,
        "entries": [
            {
                # id lets the frontend hand a precise watched_title
                # discuss-context anchor back (history_id) instead of
                # title-matching hints.
                "id": e.id,
                "title": e.title,
                "series_title": e.series_title,
                "media_type": e.media_type,
                "viewed_at": e.viewed_at.isoformat(),
                "completed": e.completed,
                "genres": e.genres,
                "season": e.season,
                "episode": e.episode,
                "poster_url": poster_by_key.get(
                    (e.series_title or e.title, e.media_type)),
            }
            for e in entries
        ],
    }


@router.post("/recompute-taste")
def recompute_taste(
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
):
    """Recompute taste vectors from current enrichment data.

    Each run is embeddings plus an LLM summary per category and a
    calibration pass on the shared GPU, so — like ``/recommendations/
    refresh-cache`` — a per-user budget and one run per user at a time
    (a second click while one runs → 409)."""
    from src.services import rate_limit as _rl
    _rl.enforce("taste-recompute", user.id, _rl.TASTE_RECOMPUTES_PER_10MIN, 600,
                "err.rate.taste")
    token = _rl.TASTE_RECOMPUTE_IN_FLIGHT.enter_or_409(user.id)
    background_tasks.add_task(_run_taste_bg, user.id, token)
    return {"status": "started"}


async def _run_taste_bg(user_id: int, token: int | None = None):
    from src.services.taste_engine import compute_all_taste_vectors
    from src.services import rate_limit as _rl
    try:
        await compute_all_taste_vectors(user_id)
    finally:
        _rl.TASTE_RECOMPUTE_IN_FLIGHT.leave(user_id, token)


# ─────────────────────────────────────────────────────────────────────────────
# ADMIN-ONLY MAINTENANCE ACTIONS
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/admin/re-attribute")
async def admin_re_attribute(_admin: User = Depends(require_admin)):
    """Re-pull Plex history and fix per-user attribution on existing rows.

    Idempotent. Run once after a new user has logged in via Plex OAuth so
    their pre-existing plays (which were parked on the admin during sync)
    get moved over to their account. Spotify entries are skipped.
    """
    result = await reattribute_watch_history()
    return result


@router.post("/admin/cleanup-orphans")
async def admin_cleanup_orphans(force: bool = False,
                                _admin: User = Depends(require_admin)):
    """Hide watch_history rows whose Plex item no longer exists in any library.

    Walks every configured library section for the item type history keeps
    there (movies, episodes, tracks), collects all live ratingKeys, and marks
    WatchHistoryEntry rows whose plex_item_id is a numeric ratingKey not
    present anymore with ``orphaned_at``: hidden from the live app, kept for
    the Wrap-Up (database/orphaned). Spotify entries (``plex_item_id`` starts
    with ``spotify:``) are never marked. Hides nothing when any section can't
    be read in full or answers empty, or when more than a fifth of the rows
    would go — ``?force=true`` lifts only that last guard.
    """
    result = await cleanup_orphan_watch_history(force=force)
    return result
