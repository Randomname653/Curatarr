"""
Curatarr — Data Custodian: debt-based maintenance instead of a button zoo.

The app can run ON DEMAND on a desktop PC — nightly crons (02:00-04:30)
practically never fire there, which is how enriched profiles rot unnoticed
and OMDb/significance backfills only ever ran when a button was clicked.

The custodian is the anacron answer: every maintenance task carries a CADENCE
and a last-run timestamp (the scheduler's existing _tracked/_job_overdue
plumbing). A TICK runs 5 minutes after app start (settle window) and then
every 30 minutes: whatever is overdue runs, in priority order, as a
background trickle — yielding to the curator between items and stopping when
a game grabs the GPU. Turn the PC on and it catches up; no clicking required.

Two queues side by side: tasks that drive a model run one at a
time in the MODEL queue, everything else — syncs, walkers, backups, API
top-ups — one at a time in the BACKGROUND queue. The GPU does one thing at a
time; the rest of the house does not have to wait for it. Before, one line
ran everything: the deletion scan held the GPU for hours, every tick in
between was skipped, and the editions walk, which needs no model at all,
never ran.

Partial tasks (enrichment backlog, OMDb, significance, Spotify phases) report
done=False when work remains — the custodian then leaves them due, so the
next tick continues where they stopped. The whole state is observable in the
Knowledge-Base view (custodian status line + report).

Keep working: with the PC to itself for a night, the owner can
start a sprint. Until a set time the model queue looks for due work every
two minutes instead of every thirty, with the deep budgets, and a Windows
power request keeps the machine from idle-sleeping under it (a power plan
that sleeps after a few minutes without input would stop the work, and a
sleeping PC works through nothing). The background queue keeps its rhythm: its walkers pace
themselves against outside APIs. Beside the queue the enrichment pipeline
keeps going in large chunks while items are left, so a queue task that
mostly fetches (reception) no longer leaves the card idle. The sprint ends at that time, on Stop, or by itself once no model work
is due and no enrichment runs.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from src.database.runner import run_read, run_write
from src.services import anime_awards
from src.services.clock import utc_now
from src.services.i18n import spec, num
from src.services.translations import run_translations


def t_en(key: str, **values) -> str:
    from src.services.i18n import t
    return t(key, "en", **values)

logger = logging.getLogger(__name__)


def _short_error(e: BaseException) -> str:
    """One line for the status pill and the report: the exception class and
    the first line of its message. SQLAlchemy appends the statement and every
    parameter to str(e); that belongs in the log, not in a UI status line
    (the custodian pill used to show a full INSERT with all its parameters)."""
    msg = (str(e) or "").splitlines()[0] if str(e) else ""
    msg = msg.split(" [SQL:", 1)[0].strip()
    return f"{type(e).__name__}: {msg[:140]}" if msg else type(e).__name__

# ── the two queues ───────────────────────────────────────────────────────────
# Order across them where it matters (Task.after): a model task waits for a
# background task it depends on — the deletion scan and the post-sync taste
# run wait for the Plex sync, so the recently-watched veto sees last night's
# plays; the background queue is quick, so the wait is short and bounded. A
# background task that depends on model work never waits (that would bring
# the starvation back): it defers, stays due, and a later tick runs it.
QUEUE_BACKGROUND, QUEUE_MODEL = "background", "model"
_QUEUES = (QUEUE_BACKGROUND, QUEUE_MODEL)
_AFTER_POLL_S = 5.0
_AFTER_CAP_S = 1800.0

_queue_busy = {q: False for q in _QUEUES}
_queue_current: dict = {q: None for q in _QUEUES}    # job_id running right now
_queue_pending: dict = {q: set() for q in _QUEUES}   # due job_ids not reached yet
_queue_forced: dict = {q: False for q in _QUEUES}     # this run ignores cadence (Run maintenance now)
_first_run_done = {q: False for q in _QUEUES}

_SETTLE_SECONDS = 300          # first tick waits this long after app start
_REPORT_KEY = "custodian_report"
_STARTED = time.monotonic()

# Keep working: the sprint's end lives in app_state, so a restart (or an
# uvicorn --reload) carries on with it; the power request is per process.
_SPRINT_KEY = "custodian_sprint_until"
SPRINT_TICK_MINUTES = 2
# The regular tick (scheduler). A task whose cadence is shorter runs on every
# tick by design and is "due" between any two of them.
CUSTODIAN_TICK_MINUTES = 30
SPRINT_MAX_HOURS = 24
# A chunk takes every category: it runs beside the queue, so music's pace
# (one MusicBrainz request a second) holds no other GPU work up.
_SPRINT_CHUNK = 2000
_ES_CONTINUOUS, _ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
_awake_stop: threading.Event | None = None
_awake_lock = threading.Lock()
_sprint_seen: datetime | None = None      # the end this process last announced


def _gaming() -> bool:
    # Fails closed: an unreadable flag counts as a game (app_state.game_active).
    from src.services.app_state import game_active
    return game_active()


def _admin_id() -> int | None:
    from src.database.connection import get_db_session
    from src.database.models import User
    with get_db_session() as db:
        admin = db.query(User).filter_by(is_admin=True).first()
        return admin.id if admin else None


def _prog(task, message: str = None, processed: int = None,
          total: int = None) -> None:
    """Best-effort progress into a runner's Activity card (None-safe)."""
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
    except Exception:  # noqa: BLE001 - progress card only; the work itself is unaffected
        pass


def _report(task, summary: str = None, *, noop: bool) -> None:
    """A wrapper-carded runner states what its run did: the line the History
    and the Scheduled tab show, and whether the run was empty. Said here,
    not guessed from the wording ("+0 so far" read as work, "7 candidates"
    as empty)."""
    if task is None:
        return
    task.noop = bool(noop)
    if summary:
        _prog(task, message=summary)


# ── runners ───────────────────────────────────────────────────────────────────
# Each returns True when fully done (stamp the cadence) or False when work
# remains / the task was blocked (stay due — continue next tick).

async def _run_enrichment_cycle(deep: bool = False) -> bool:
    """New items + dead-cache revive + metadata-changed + retries, via the
    normal pipeline (source=both). Budgeted; the pre-filter does the smart
    skipping. Respects the same lock as the manual /start endpoint."""
    from src.services.app_state import acquire_state_lock
    from src.routers.enrichment import _run_enrichment, CATEGORIES
    if await run_read(sprint_until) is not None:
        # The sprint runs the pipeline beside the queue in chunks; in here a
        # chunk would only wait on its lock, or hold the queue for hours
        # behind MusicBrainz once only music is left.
        return False
    uid = await run_read(_admin_id)
    if uid is None:
        return True
    if not await run_write(acquire_state_lock, "enrichment_running"):
        logger.info("[custodian] enrichment already running — retry next tick")
        return False
    limit = 2000 if deep else 400
    await _run_enrichment(uid, list(CATEGORIES), "both", limit)
    # Done only when the budget covered the backlog. A run that stopped at
    # its limit stays due and the next tick carries on, like every other
    # partial task; it used to stamp 24 hours of silence after a few hundred
    # items.
    return await run_read(_enrichment_left) == 0


async def _run_omdb(deep: bool = False, task=None) -> bool:
    from src.services.media_enricher import run_omdb_backfill
    limit = 5000 if deep else 2000
    r = await run_omdb_backfill(task=task, limit=limit)
    cand, done = r.get("candidates", 0), r.get("enriched", 0)
    left = r.get("remaining", 0)
    _report(task, spec("task.cust.omdb_done", done=num(done), of=num(cand)) if cand
            else spec("task.cust.omdb_none"), noop=not cand)
    logger.info("[custodian] omdb top-up: %d/%d, %d remaining", done, cand, left)
    # Done only when nothing is left beyond this run's budget. ``candidates``
    # is counted after the [:limit] cut, so the old ``cand <= limit`` was
    # always true and stamped 24 hours of silence over any backlog.
    return left == 0


async def _run_significance(deep: bool = False, task=None) -> bool:
    from src.services.media_enricher import run_significance_backfill
    r = await run_significance_backfill(limit=400 if deep else 150, task=task)
    logger.info("[custodian] significance: +%d (checked %d, remaining %d)",
                r.get("added", 0), r.get("checked", 0), r.get("remaining", 0))
    return r.get("remaining", 0) == 0


async def _run_signif_sections(deep: bool = False, task=None) -> bool:
    """Significance answers read from a whole collection article, handed back
    for a new read (services/significance_sections). No model."""
    from src.config import settings
    if not settings.service_on("wikipedia"):
        _report(task, spec("task.cust.wiki_off"), noop=True)
        return True
    from src.services.significance_sections import run_section_recheck
    r = await run_section_recheck(limit=10000 if deep else 3000, task=task)
    _report(task, spec("task.cust.sections_done", checked=num(r["checked"]),
                        again=num(r["affected"]), left=num(r["remaining"])) if r["checked"]
            else spec("task.cust.sections_none"), noop=not r["affected"])
    logger.info("[custodian] significance sections: %d checked, %d to read again, %d remaining",
                r["checked"], r["affected"], r["remaining"])
    return r["remaining"] == 0


async def _run_reread_spotify_history(deep: bool = False, task=None) -> bool:
    from src.services.app_state import get_state
    from src.services.spotify_import import REREAD_KEY, reread_imported
    if (await run_read(get_state, REREAD_KEY)) == "1":
        # A one-off: every run after the first is empty.
        _report(task, spec("task.cust.reread_done"), noop=True)
        return True
    done = await reread_imported(task=task)
    if task is not None and not task.total:
        _report(task, spec("task.cust.no_spotify"), noop=True)
    return done


async def _run_spotify(deep: bool = False, task=None) -> bool:
    from src.services.music_matcher import run_music_pipeline
    uid = await run_read(_admin_id)
    if uid is None:
        return True
    # Audit #7: same lock as the manual /music/start endpoint — the two
    # paths used to run the pipeline CONCURRENTLY into MusicBrainz/Last.fm.
    # The cross-process lease: scripts/music_enricher.py holds the same key
    # from another OS process.
    from src.services import state_lease
    from src.services.app_state import set_state
    if not await asyncio.to_thread(state_lease.acquire, "music_pipeline_running"):
        logger.info("[custodian] music pipeline already running — retry next tick")
        return False
    batch = 2000 if deep else 1000
    try:
        # Inside the try: a failed write here used to leave the lease held
        # under this live process until a restart.
        await run_write(set_state, "music_pipeline_owner", "")   # no member's run: only an admin may stop it
        r = await run_music_pipeline(uid, batch=batch, task=task)
    finally:
        # Off the loop, except while cancelled: an await here is skipped when
        # the drain at shutdown cancels this task a second time (release_from_loop).
        await state_lease.release_from_loop("music_pipeline_running")
    # Top-track metadata warm phase (Pass 69) — its only caller used to be
    # the retired job_music_pipeline, so the track-obsession discuss cache
    # went cold when the custodian absorbed the pipeline (audit #10).
    try:
        from src.services.scheduler import _warm_top_track_metadata
        warmed = await _warm_top_track_metadata(uid)
        if warmed:
            logger.info("[custodian] top-track metadata warmed: %d", warmed)
    except Exception as e:
        logger.warning("[custodian] track warm failed: %s", e)
    # Heuristic done-check: every phase consumed less than its batch → the
    # queues are (near) drained; otherwise stay due and continue next tick.
    # Audit #1: the keys MUST match what the phases actually return
    # (enriched_plays / tracks_queried) — the old enriched/queried read 0
    # forever and stamped the pipeline done with thousands of tracks open.
    # The MBID phase reports ATTEMPTS, not successes. Reading
    # "resolved" said "drained" while a full batch of unresolvable names had
    # just been queried and would be queried again tomorrow. What decides
    # whether the queue is empty is how many we got through, not how many
    # answered — the misses are parked by services/music_misses.py now.
    mbid = (r.get("phase1_4_mbid") or {})
    sp = (r.get("phase2_5_mb_genres") or {})
    lf = (r.get("phase2_lastfm_genres") or {})
    busy = max(
        mbid.get("queried", 0) or 0,
        sp.get("filled_plays", 0) or 0,
        lf.get("tracks_queried", 0) or 0,
    )
    # Nothing looked up in any phase: an empty run ("Done: 0 tracks queried
    # on Last.fm"), whatever its summary line says.
    _report(task, noop=busy == 0)
    return busy < batch


async def _run_taste_if_due(deep: bool = False) -> bool:
    """Trigger-based: recompute taste vectors once enough NEW profiles landed
    since the last compute (the manual button's job, automated)."""
    from sqlalchemy import func
    from src.database.connection import get_db_session
    from src.database.models import EnrichmentStatus
    from src.services.scheduler import _last_job_run

    def _fresh_profiles():
        last = _last_job_run("custodian_taste") or datetime(1970, 1, 1)
        with get_db_session() as db:
            return (db.query(func.count(EnrichmentStatus.id))
                    .filter(EnrichmentStatus.enriched == True,
                            EnrichmentStatus.enriched_at > last).scalar())

    fresh = await run_read(_fresh_profiles)
    if fresh < 100 and not deep:
        return True   # nothing meaningful to recompute — counts as done
    uid = await run_read(_admin_id)
    if uid is None:
        return True
    from src.routers.enrichment import _run_taste_computation
    logger.info("[custodian] %d new profiles since last taste compute — recomputing",
                fresh)
    await _run_taste_computation(uid, None)
    return True


async def _run_reception(deep: bool = False, task=None) -> bool:
    from src.services.reception import run_reception_backfill
    r = await run_reception_backfill(limit=150 if deep else 40, task=task)
    logger.info("[custodian] reception: +%d (checked %d, remaining %d)",
                r.get("added", 0), r.get("checked", 0), r.get("remaining", 0))
    return r.get("remaining", 0) == 0


async def _run_wikidata(deep: bool = False, task=None) -> bool:
    """Structured facts — no model, so this one never waits for the GPU."""
    from src.services.archive_backfill import coverage, run_source
    await anime_awards.refresh()          # once a month, two Wikipedia pages
    r = await run_source("wikidata", limit=400 if deep else 150, task=task)
    left = next((s["missing"] for s in (await run_read(coverage))["sources"]
                 if s["key"] == "wikidata"), 0)
    added, visited = r.get("added", 0) or 0, r.get("visited", 0) or 0
    _report(task, spec("task.cust.facts", added=num(added), n=visited, left=num(left)),
            noop=added == 0)
    logger.info("[custodian] wikidata: +%d over %d title(s), %d remaining",
                r.get("added", 0), r.get("visited", 0), left)
    return left == 0


async def _run_wikidata_artists(deep: bool = False, task=None) -> bool:
    """Wikidata's genres and the Wikipedia intro for each member's 50 most
    played artists of the last four weeks (services/wikidata_music). No
    model; an artist done once is not asked again."""
    from src.config import settings
    if not settings.service_on("wikipedia"):
        _report(task, spec("task.cust.wiki_off"), noop=True)
        return True
    from src.services.wikidata_music import topup_top_artists
    r = await topup_top_artists(task=task)
    _report(task, spec("task.cust.top_artists", artists=r["artists"], added=r["added"]),
            noop=not r["added"])
    return True


async def _run_wikidata_music(deep: bool = False, task=None) -> bool:
    """Wikidata's awards, notable works, labels and influences for the
    library's artists and albums (services/wikidata_music_facts). No model."""
    from src.config import settings
    if not settings.service_on("wikipedia"):
        _report(task, spec("task.cust.wiki_off"), noop=True)
        return True
    from src.services.wikidata_music_facts import refresh
    r = await refresh(task=task)
    _report(task, spec("task.cust.music_awards", stored=num(r["stored"]), left=num(r["left"])),
            noop=not r["stored"])
    return r["left"] == 0


async def _run_discogs_styles(deep: bool = False, task=None) -> bool:
    """Monthly CC0 masters-dump refresh (~590 MB stream, CPU-only). The
    module itself skips when the local DB is <30 days old, so the 24h task
    cadence just means 'check often, download rarely'."""
    from src.services.discogs_offline import refresh_discogs_styles
    r = await refresh_discogs_styles(task=task)
    if r.get("skipped"):
        _report(task, spec("task.cust.styles_current"), noop=True)
        return True
    logger.info("[custodian] discogs styles: %s", r)
    # An error (429, a broken stream, no library artists) stays due and backs
    # off — a permanent one no longer re-downloads every 30 minutes.
    if "error" in r:
        raise TaskFailed(spec("task.cust.styles_failed", error=r.get("error_i18n") or r.get("error")))
    return True


async def _run_mb_dump(deep: bool = False, task=None) -> bool:
    """"Lighten API load": the weekly MusicBrainz artist dump, or its file
    removed once the switch is off. Checked daily, downloaded weekly."""
    from src.services.mb_offline import refresh
    r = await refresh(task=task)
    if r.get("skipped"):
        _report(task, spec("task.cust.mbdump_off" if r["skipped"] == "off" else "task.cust.mbdump_current"),
                noop=True)
        return True
    if "error" in r:
        raise TaskFailed(spec("task.cust.mbdump_failed", error=r.get("error_i18n") or r.get("error")))
    _report(task, spec("task.cust.mbdump_built", n=num(r.get("kept", 0)), albums=num(r.get("albums", 0))), noop=False)
    return True


async def _run_imdb_details(deep: bool = False, task=None) -> bool:
    """"Lighten API load": the weekly IMDb details (crew, roles, seasons), or
    their file removed once the switch is off."""
    from src.services.imdb_details import refresh
    r = await refresh(task=task)
    if r.get("skipped"):
        _report(task, spec("task.cust.mbdump_off" if r["skipped"] == "off" else "task.cust.imdbdump_current"),
                noop=True)
        return True
    if "error" in r:
        raise TaskFailed(spec("task.cust.imdbdump_failed", error=r.get("error_i18n") or r.get("error")))
    _report(task, spec("task.cust.imdbdump_built", n=num(r.get("titles", 0))), noop=False)
    return True


async def _run_memory_catchup(deep: bool = False) -> bool:
    from src.services.episodic_memory import extract_catchup
    r = await extract_catchup()
    n = r.get("threads_caught_up", 0)
    if n:
        logger.info("[custodian] memory catch-up: %d thread(s) finished", n)
    return True


async def _run_audit(deep: bool = False, task=None) -> bool:
    from src.routers.enrichment import _audit_enrichments
    r = await _audit_enrichments(dry_run=False, task=task)
    logger.info("[custodian] audit-requeue: %s", r)
    return True


# How stale a user's rec cache may get before the weekly task regenerates it.
# 144h (6d) < the 168h task cadence, so the true weekly run refreshes every
# user, while an EARLY run (all-sampled flag cleared the job stamp) only does
# LLM work for the flagged user — everyone else short-circuits as fresh.
_RECS_FRESH_HOURS = 144


async def _run_recs(deep: bool = False) -> bool:
    """Weekly recommendation-cache refresh for ALL active users. Closes the
    old gap where recs regenerated only at startup-if-empty / manually /
    post-arr-sync — and only ever for the admin. Returns False when any user
    failed so the task stays due and resumes next tick (the freshness guard
    makes the retry skip users already done)."""
    from sqlalchemy import func

    from src.database.connection import get_db_session
    from src.database.models import CachedRecommendation, User
    from src.services.app_state import get_state
    from src.services import scheduler as sched

    def _users():
        with get_db_session() as db:
            return [(u_id, uname) for u_id, uname in
                    db.query(User.id, User.plex_username).filter(User.is_active == True).all()]

    def _user_cache_state(uid):
        """The sampled flag and the categories due: each has its own age. One
        without any recommendations joins a due one, never starts a run."""
        sampled_flag = get_state(f"recs_all_sampled:user_id={uid}") or ""
        with get_db_session() as db:
            newest = dict(db.query(CachedRecommendation.category, func.max(CachedRecommendation.cached_at))
                          .filter(CachedRecommendation.user_id == uid)
                          .group_by(CachedRecommendation.category).all())
        if sampled_flag or not newest:
            return sampled_flag, list(sched.REC_CATEGORIES)
        cutoff = utc_now() - timedelta(hours=_RECS_FRESH_HOURS)
        due = [c for c in sched.REC_CATEGORIES if not newest.get(c) or newest[c] <= cutoff]
        return sampled_flag, due if any(c in newest for c in due) else []

    users = await run_read(_users)
    all_ok = True
    for uid, uname in users:
        sampled_flag, due = await run_read(_user_cache_state, uid)
        if not due:
            continue
        try:
            logger.info("[custodian] refreshing recommendations for %s: %s%s",
                        uname, ", ".join(due), " (all sampled)" if sampled_flag else "")
            await sched._cache_recommendations(uid, due)
            if not await run_write(_clear_flag_if_unchanged,
                                   f"recs_all_sampled:user_id={uid}", sampled_flag, ""):
                logger.info("[custodian] %s sampled more recommendations during the "
                            "refresh - another early refresh follows", uname)
                all_ok = False
        except Exception as e:
            logger.warning("[custodian] rec refresh failed for %s: %s", uname, e)
            all_ok = False
    return all_ok


async def _run_playlist_push(deep: bool = False, task=None) -> bool:
    """Push/refresh every active user's Curatarr-Recommended Plex playlists.
    Users without a stored token are logged-and-skipped and do NOT hold the
    task open (it would stay due forever); a transient Plex error does."""
    from src.database.connection import get_db_session
    from src.database.models import User
    from src.services.plex_playlists import push_user_playlists

    def _users():
        with get_db_session() as db:
            rows = db.query(User.id, User.plex_username, User.plex_token, User.is_admin).filter(
                User.is_active == True).all()  # noqa: E712
            # detach the attributes we need before the session closes
            return [type("U", (), {"id": u_id, "plex_username": uname, "plex_token": token,
                                   "is_admin": bool(adm)})() for u_id, uname, token, adm in rows]

    users = await run_read(_users)
    all_ok = True
    for i, u in enumerate(users):
        _prog(task, message=spec("task.cust.push_playlists", user=u.plex_username),
              processed=i, total=len(users))
        try:
            await push_user_playlists(u)
        except Exception as e:
            logger.warning("[custodian] playlist push failed for %s: %s",
                           u.plex_username, e)
            all_ok = False
    _prog(task, processed=len(users), total=len(users))
    return all_ok


async def _run_wrapup_warm(deep: bool = False, task=None) -> bool:
    """Make every member's most opened wrap-ups ready (services/wrapup_story
    .warm_all): facts, pictures, soundtrack. No model."""
    from src.services.wrapup_story import warm_all
    return await warm_all(task=task)


async def _run_wrapup_pregen(deep: bool = False, task=None) -> bool:
    """Write the household's due wrap-ups ahead (services/wrapup_story): the
    rolling month weekly, the year from 1 December, the closed year once
    more in early January."""
    from src.services.wrapup_story import pregenerate_all
    return await pregenerate_all(task=task)


async def _run_arr_ledger(deep: bool = False, task=None) -> bool:
    """The ledger's arrivals and upgrades from the Radarr / Sonarr history
    (services/arr_ledger). No model; False while the history is still being
    read, so every tick advances it."""
    from src.services.arr_ledger import run_arr_ledger
    return await run_arr_ledger(task=task)


async def _run_plex_players(deep: bool = False, task=None) -> bool:
    """The player of every stored Plex play, once, from Plex's history
    (services/plex_players). No model."""
    from src.services.plex_players import run_player_backfill
    return await run_player_backfill(task=task)


async def _run_milestones(deep: bool = False, task=None) -> bool:
    """Every member's milestones from the watch history (services/milestones). No model."""
    from src.services.milestones import run_milestones
    return await run_milestones(task=task)


async def _run_music_tags(deep: bool = False, task=None) -> bool:
    """Plex's moods and styles on the music (services/music_tags). No model."""
    from src.services.music_tags import run_music_tags
    return await run_music_tags(task=task)


async def _run_nanogenres(deep: bool = False, task=None) -> bool:
    """Titles clustered into nanogenres, built once, new titles assigned
    daily (services/nanogenres). No model."""
    from src.services.nanogenres import run_nanogenres
    return await run_nanogenres(task=task)


async def _run_nanogenre_names(deep: bool = False, task=None) -> bool:
    """The summarizer names the nanogenres, a budget a run."""
    from src.services.nanogenres import run_nanogenre_names
    return await run_nanogenre_names(task=task)


async def _run_translations(deep: bool = False, task=None) -> bool:
    """Stored English texts, translated for their readers (services/translations)."""
    from src.services.episodic_memory import ask_curator
    from src.services.task_monitor import task_monitor

    def on_text(i: int, total: int) -> None:
        if task is not None:
            task_monitor.update(task, processed=i, total=total, message=spec("task.translations.writing"))

    return await run_translations(ask_curator, on_text)


async def _run_taste_snapshots(deep: bool = False, task=None) -> bool:
    """Each month's taste as a stored mean of its item vectors
    (services/taste_snapshots). Chroma reads, no model."""
    from src.services.taste_snapshots import run_taste_snapshots
    return await run_taste_snapshots(task=task)


async def _run_title_vectors(deep: bool = False, task=None) -> bool:
    """New and changed titles as vectors, ready for the deletion scan's memory
    lookup (services/title_vectors). Embedder only."""
    from src.services.title_vectors import run_title_vectors
    return await run_title_vectors(task=task)


async def _run_credits_index(deep: bool = False, task=None) -> bool:
    """Directors, writers, cast, studios and companies out of the raw cache
    into durable, queryable tables (services/credits_index). No model."""
    from src.services.credits_index import run_credits_index
    return await run_credits_index(task=task)


async def _run_debate_outcomes(deep: bool = False, task=None) -> bool:
    """Tie resolution-log rows to their proposals and let the summarizer read
    the debates the facts cannot decide (services/debate_outcome)."""
    from src.services.debate_outcome import run_debate_outcomes
    return await run_debate_outcomes(task=task)


async def _run_keep_reasons(deep: bool = False, task=None) -> bool:
    """The owner's keep and delete reasons, read into typed aspects by the
    curator model (services/keep_aspects): 15 minutes a run, an hour when
    the PC is set to keep working."""
    from src.services.keep_aspects import run_keep_reasons
    return await run_keep_reasons(task=task, deep=deep)


async def _run_music_playlist_push(deep: bool = False, task=None) -> bool:
    """Push/refresh every active user's Curatarr-Recommended MUSIC playlist
    (one unheard album per recommended artist). Token-less users are
    logged-and-skipped, same contract as the video push."""
    from src.database.connection import get_db_session
    from src.database.models import User
    from src.services.plex_playlists import push_user_music_playlist

    def _users():
        with get_db_session() as db:
            rows = db.query(User.id, User.plex_username, User.plex_token, User.is_admin).filter(
                User.is_active == True).all()  # noqa: E712
            return [type("U", (), {"id": u_id, "plex_username": uname, "plex_token": token,
                                   "is_admin": bool(adm)})() for u_id, uname, token, adm in rows]

    users = await run_read(_users)
    all_ok = True
    for i, u in enumerate(users):
        _prog(task, message=spec("task.cust.push_music", user=u.plex_username),
              processed=i, total=len(users))
        try:
            await push_user_music_playlist(u)
        except Exception as e:
            logger.warning("[custodian] music playlist push failed for %s: %s",
                           u.plex_username, e)
            all_ok = False
    _prog(task, processed=len(users), total=len(users))
    return all_ok


async def _run_soulsync_catalog(deep: bool = False, task=None) -> bool:
    """SoulSync's whole artist catalogue into the metadata cache, page by
    page: the music enrichment then asks no per-artist searches."""
    from src.services.soulsync_client import load_catalog
    n = await load_catalog(task=task)
    if n is None:
        raise TaskFailed(spec("task.cust.soulsync_unreadable"))
    return True


async def _run_music_catalog_sync(deep: bool = False, task=None) -> bool:
    """SoulSync→Lidarr catalog sync (Modell B): SoulSync owns the files,
    Lidarr is the passive structure index — this keeps it complete
    (disarmed adds) and surfaces folder-name drift."""
    from src.services.music_catalog_sync import sync_soulsync_to_lidarr
    res = await sync_soulsync_to_lidarr(task=task)
    return bool(res.get("ok"))


async def _run_shoko_watched(task=None) -> bool:
    """Finished anime episodes reported to Shoko as watched (services/
    shoko_sync). No-op without Shoko; False while plays are still waiting."""
    from src.services.shoko_sync import sync_watched
    res = await sync_watched(task=task)
    return bool(res.get("done", True))


async def _run_shoko_metadata(task=None) -> bool:
    """Shoko's episode data and tags for the anime the household watches
    (services/shoko_meta, phase 2). Reads only; no model. False while
    series are still waiting."""
    from src.services.shoko_meta import refresh
    res = await refresh(task=task)
    return bool(res.get("done", True))


async def _run_deletion_returns(task=None) -> bool:
    """Deleted items back in the library, and SoulSync bans of deleted music
    that never held (src/services/deletion_returns.py; the retry is
    part of the daily check). Reads the arr libraries and the Plex music
    index, one SoulSync ban per missing one; no model."""
    from src.services.deletion_returns import run_daily
    res = await run_daily(task=task)
    return bool(res.get("ok"))


async def _run_tmdb_freshness(task=None) -> bool:
    """Nothing from TMDB older than six months (its API terms): profiles on
    TMDB data go back into the enrichment queue after 150 days, credit
    entries no raw answer confirmed for 180 days are removed."""
    from src.services.tmdb_freshness import run_tmdb_freshness
    return await run_tmdb_freshness(task=task)


async def _run_raw_refresh(deep: bool = False, task=None) -> bool:
    """LLM-free raw-cache warmer : the cache is read-through, so
    rows nobody queries silently age out. This re-pulls pure API data for
    discovery cards and expired prefetch rows (stale ids re-fetch even
    gone-from-arr media) — the LLM enrichment cycle then runs on top via
    its own task whenever capacity allows."""
    from src.services.raw_refresh import run_raw_refresh
    return await run_raw_refresh(task=task, deep=deep)


async def _run_lyrics_sync(task=None) -> bool:
    """Lyrics from Plex (the SoulSync sidecars): list every music track,
    fetch new lyric streams into data/cache/lyrics.db, re-check the rest so
    the trickle lands. No LLM. False while the fetch budget ran out mid-walk
    (stays due, continues next tick) — see src/services/lyrics.py."""
    from src.services.lyrics import run_lyrics_sync
    return await run_lyrics_sync(task=task)


async def _run_music_rekey(task=None) -> bool:
    """Music plays under a Plex track id the server gave up, moved to the
    track's id today (services/music_rekey). After the lyrics sync: its
    track index is what a live id is told apart by. No model."""
    from src.services.music_rekey import run_music_rekey
    await run_music_rekey(task=task)
    return True


async def _run_lyrics_profiles(task=None) -> bool:
    """One summariser call per artist with enough lyrics on file (step 2 of
    src/services/lyrics.py): profile, attach to the raw entries, re-polish
    the artist. needs_llm — waits while a game holds the GPU. False while
    eligible artists remain (stays due, continues next tick)."""
    from src.services.lyrics import run_lyrics_profiles
    return await run_lyrics_profiles(task=task)


async def _run_netflix_relink(task=None) -> bool:
    from src.services.netflix_match import run_relink
    n = await run_write(run_relink)
    if task is not None:
        try:
            from src.services.task_monitor import task_monitor
            task_monitor.update(task, processed=n, total=n,
                                message=spec("task.netflix.linked", n=n, count=n))
        except Exception:  # noqa: BLE001 - progress card only
            pass
    return True


async def _run_anime_crossref(task=None) -> bool:
    """Audit-flagged anime re-resolved via the TVDB -> AniDB -> AniList
    crossref (src/services/anime_crossref.py)."""
    from src.services.anime_crossref import run_anime_crossref
    await run_anime_crossref(task=task)
    return True


async def _run_editions_sync(task=None) -> bool:
    """Series editions: which cut is on disk (Sonarr episode files, custom
    formats) and whether AniDB knows an uncensored version. One API call per
    series, weekly, resumable — see src/services/editions.py."""
    from src.services.editions import run_editions_sync
    return await run_editions_sync(task=task)


async def _run_facet_backfill(task=None) -> bool:
    """Multi-vector items stage 1: page the corpus into theme-facet points.
    False while unfinished → the task stays due and every tick advances the
    app_state cursor; True once the done flag is stamped. ``task`` is the
    tick's Activity card — the backfill reports page progress into it."""
    from src.services.facet_index import run_facet_backfill
    return await run_facet_backfill(task=task)


async def _run_facet_phrases(task=None) -> bool:
    """The facet index as one point per phrase (services/facet_index.migrate_facets)."""
    from src.services.facet_index import migrate_facets
    return await migrate_facets(task=task)


# The shelves wait until Curatarr knows enough of the library: a push
# DELETES the old shelves before it creates new ones, and on a fresh install
# the queue reached it with next to nothing enriched (fresh-install test
# test) - shelves designed from bare titles, replacing the owner's.
COLLECTIONS_MIN_ENRICHED = 200


def _collections_ready() -> tuple[bool, int, int]:
    """(ready, enriched video titles, needed): enough films and series have
    a profile - COLLECTIONS_MIN_ENRICHED, or half of a smaller library."""
    from src.database.models import EnrichmentStatus, MediaTechProfile
    from src.database.connection import get_db_session
    video = ("movie", "show", "anime")
    with get_db_session() as db:
        enriched = db.query(EnrichmentStatus).filter(
            EnrichmentStatus.media_category.in_(video), EnrichmentStatus.enriched == True,  # noqa: E712
            EnrichmentStatus.error.is_(None)).count()
        library = db.query(MediaTechProfile).filter(MediaTechProfile.media_type.in_(video)).count()
    need = min(COLLECTIONS_MIN_ENRICHED, max(20, library // 2))
    return enriched >= need, enriched, need


async def _run_collections(deep: bool = False, task=None) -> bool:
    """Design + push the household's "Curatarr · " collection shelves."""
    from src.services.collection_designer import design_collections
    from src.services.plex_collections import push_collections
    ready, have, need = await run_read(_collections_ready)
    if not ready:
        _report(task, spec("task.cust.shelves_wait", need=need, have=have), noop=True)
        logger.info("[custodian] collections wait: %d of %d video titles enriched", have, need)
        return False
    _prog(task, message=spec("task.cust.shelves_design"))
    designs, undesigned = await design_collections()
    if not designs:
        raise TaskFailed(spec("task.cust.shelves_none"))
    _prog(task, message=spec("task.cust.shelves_push", n=len(designs)))
    res = await push_collections(designs, keep=undesigned)
    _prog(task, message=spec("task.cust.shelves_pushed", res=str(res)))
    # push_collections deletes the old shelves before it creates new ones, so
    # a run whose creates failed (Plex down mid-push) left the household with
    # no shelves — and returning True stamped that as done until next week.
    if (res or {}).get("created", 0) < len(designs):
        logger.warning("[custodian] collections: only %s of %d shelves created — "
                       "task stays due: %s", (res or {}).get("created", 0),
                       len(designs), res)
        raise TaskFailed(spec("task.cust.shelves_partial", created=(res or {}).get("created", 0),
                              of=len(designs)))
    logger.info("[custodian] collections pushed: %s", res)
    return True


async def _run_cache_prune(task=None) -> bool:
    """Drop cache rows nothing can read any more.

    Cheap, exact, and the only maintenance here that removes rather than
    fetches — so it runs every day regardless of whether a game holds the GPU.
    """
    from src.cache.metadata_cache import MetadataCache
    from src.services.task_monitor import task_monitor

    def _prune():
        cache = MetadataCache()
        try:
            return cache.prune_expired()
        finally:
            cache.close()

    # The cache is its own SQLite file: a worker thread, not the DB writer.
    removed = await asyncio.to_thread(_prune)
    if task is not None:
        task_monitor.update(task, message=spec("task.prune.done", n=removed, count=removed))
    logger.info("[custodian] pruned %d expired cache rows", removed)
    return True


async def _run_retention(task=None) -> bool:
    from src.services.retention import run_retention
    return await run_retention(task=task)


async def _run_limbo_reconcile(task=None) -> bool:
    from src.services.limbo_reconcile import reconcile_limbo
    await reconcile_limbo(task=task)
    return True


async def _run_vector_reconcile(task=None) -> bool:
    from src.services.vector_reconcile import reconcile_vectors
    return await reconcile_vectors(task=task)


async def _run_chat_starters(task=None) -> str:
    """Top up every active user's conversation-starter pool.

    needs_llm gates it off while a game holds the GPU; the per-user skip
    below keeps it from regenerating pools that are still healthy, so a
    normal tick is one cheap COUNT per user and no model call at all.
    """
    from src.database.connection import get_db_session
    from src.database.models import User
    from src.services.chat_starters import (generate_starters,
                                            pool_fresh_count, POOL_TARGET)
    from src.services.task_monitor import task_monitor

    def _users():
        with get_db_session() as db:
            return [u_id for (u_id,) in db.query(User.id).filter_by(is_active=True).all()]

    users = await run_read(_users)
    if task:
        task_monitor.update(task, total=len(users))
    made = skipped = 0
    for i, uid in enumerate(users):
        if await run_read(pool_fresh_count, uid) >= POOL_TARGET:
            skipped += 1
        else:
            made += await generate_starters(uid)
        if task:
            task_monitor.update(task, processed=i + 1)
    return spec("task.starters.done", made=made, skipped=skipped)


_FOLLOWUP_FLAG = "plex_followup_pending"
# A taste rebuild loads the server for minutes: it starts after this long
# without a sign of anybody chatting, and after the second at the latest.
_CHAT_QUIET_S = 300
_CHAT_WAIT_MAX_S = 900


def _active_user_ids() -> list:
    from src.database.connection import get_db_session
    from src.database.models import User
    with get_db_session() as db:
        return [u for (u,) in db.query(User.id).filter(User.is_active == True).all()]  # noqa: E712


async def _run_plex_sync() -> bool:
    """The Plex sync without its model half. New plays leave a flag; the
    model queue's plex_followup does the taste and recommendation work, so
    the background queue never waits for the card."""
    from src.services import scheduler as sched
    return await sched.job_plex_sync(chain_llm=False)


def _clear_flag_if_unchanged(key: str, seen, cleared: str) -> bool:
    """Compare-and-clear, called through ONE run_write. The work behind a
    flag runs for minutes; clearing it unconditionally lost a flag set again
    meanwhile (new plays, more recs sampled). False = it changed, kept."""
    from src.services.app_state import get_state, set_state
    if (get_state(key) or "") != (seen or ""):
        return False
    set_state(key, cleared)
    return True


_TASTE_CATEGORIES = ("music", "movie", "show", "anime")
_MARKS_KEY = "taste_play_marks:{}"


def _play_marks(user_id: int) -> dict:
    """Per category, the member's play count and newest play id: what the
    taste vectors were last built from. One grouped read on the user +
    family index."""
    from sqlalchemy import func

    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    with get_db_session() as db:
        rows = (db.query(W.media_type, func.count(W.id), func.max(W.id))
                .filter(W.user_id == user_id, W.media_type.in_(_TASTE_CATEGORIES))
                .group_by(W.media_type).all())
    return {mt: [int(n), int(top or 0)] for mt, n, top in rows}


def _changed_categories(user_id: int, marks: dict) -> list:
    """The categories whose plays moved since the last follow-up for this
    member; all of them when there is no record yet."""
    from src.services.app_state import get_state
    try:
        seen = json.loads(get_state(_MARKS_KEY.format(user_id)) or "null")
    except ValueError:
        seen = None
    if not isinstance(seen, dict):
        return list(_TASTE_CATEGORIES)
    return [c for c in _TASTE_CATEGORIES if marks.get(c) != seen.get(c)]


async def _run_plex_followup() -> bool:
    """After a sync with new plays: taste vectors (the curator writes the
    taste summary), then the admin's recommendation cache and verification
    questions, only for the members and categories whose plays moved. A
    no-op unless the sync left the flag; stays due while a game holds the
    card."""
    from src.services.app_state import get_state, set_state
    flag = await run_read(get_state, _FOLLOWUP_FLAG)
    if flag in (None, "", "0"):
        return True
    from src.services import scheduler as sched
    if await run_read(sched._gaming):
        return False
    from src.services import llm_priority
    await llm_priority.wait_quiet(_CHAT_QUIET_S, _CHAT_WAIT_MAX_S)
    flag = await run_read(get_state, _FOLLOWUP_FLAG)     # plays that came meanwhile count now
    from src.services.taste_engine import compute_all_taste_vectors
    admin = await run_read(_admin_id)
    users = [u for u in await run_read(_active_user_ids) if u != admin]
    users += [admin] if admin is not None else []     # the admin last
    for uid in users:
        # read before the rebuild: plays arriving meanwhile count next time
        marks = await run_read(_play_marks, uid)
        cats = await run_read(_changed_categories, uid, marks)
        if not cats:
            continue
        if uid == admin:
            # the admin's taste + recs + verification
            if await sched._recompute_and_cache_recs(admin, categories=cats) is False:
                continue
        else:
            await compute_all_taste_vectors(uid, categories=cats)
        await run_write(set_state, _MARKS_KEY.format(uid), json.dumps(marks))
    if not await run_write(_clear_flag_if_unchanged, _FOLLOWUP_FLAG, flag, "0"):
        logger.info("[custodian] new plays arrived during the follow-up - it runs again next tick")
        return False
    return True


@dataclass
class Task:
    job_id: str
    label: str
    cadence_h: float
    runner: object
    needs_llm: bool = False      # yields while a game or another program holds the GPU
    # Which model the runner drives. "summarizer" (5.3 GB) keeps working on
    # the CPU lane while another program holds the card; "curator" (19.9 GB)
    # cannot load at all there and waits — see src/services/llm_lane.py.
    llm_role: str = "curator"
    settle_only: bool = False    # only in the first tick after app start
    takes_deep: bool = False     # runner accepts the deep= budget flag
    takes_task: bool = False     # runner accepts task= (the Activity card) for progress
    # True = the runner (or the code it calls) creates its own task_monitor
    # card(s), so the tick must NOT add a wrapper card on top (double-carding
    # the same work looks like a bug). False = the tick wraps the run in a
    # generic Activity card — the DEFAULT, so newly added maintenance work is
    # visible in the Activity view without remembering to instrument it.
    reports_own: bool = False
    # job_ids in the OTHER queue this task must not overtake within a run —
    # see the two-queue notes above. Empty for almost everything.
    after: tuple = ()
    # Services the task only makes sense with (_NEEDS). Without one of them
    # the task is not in the registry at all: it neither runs nor shows in
    # the Scheduled tab. A fresh install listed Shoko, SoulSync and arr
    # work as "due now" and queued an "arr prefetch" ahead of its first
    # enrichment (found in a fresh-install test).
    needs: tuple = ()


def _arr_any() -> bool:
    from src.config import settings
    return any(getattr(settings, f"{s}_URL", None) and getattr(settings, f"{s}_API_KEY", None)
               for s in ("RADARR", "SONARR", "LIDARR"))


def _need_met(need: str) -> bool:
    from src.config import settings
    if need == "arr":
        return bool(_arr_any())
    if need in ("radarr", "sonarr", "lidarr"):
        s = need.upper()
        return bool(getattr(settings, f"{s}_URL", None) and getattr(settings, f"{s}_API_KEY", None))
    if need == "shoko":
        from src.services.shoko_client import _configured
        return _configured()
    if need == "soulsync":
        from src.services.soulsync_client import _configured
        return _configured()
    return True


def _available(t: "Task") -> bool:
    try:
        return all(_need_met(n) for n in t.needs)
    except Exception:  # noqa: BLE001 - unsure: keep the task, as before
        return True


# A settle-only task (the weekly VACUUM: minutes holding the write lock)
# prefers the first tick after a start, when nothing else writes yet. A box
# that is never restarted never had that tick again, so VACUUM and PRAGMA
# optimize stopped after week one (found in a lifecycle audit). Past this many
# cadences without a run it goes on any tick; its own busy check still
# postpones it while a long job writes.
_SETTLE_ESCAPE = 2.0


def _settle_waits(t: Task, queue: str) -> bool:
    """True when a settle-only task must wait for the next start. Reads the
    task's stamp: off the event loop."""
    if not (t.settle_only and _first_run_done[queue]):
        return False
    from src.services.scheduler import _job_overdue
    return not _job_overdue(t.job_id, t.cadence_h * _SETTLE_ESCAPE)


def queue_of(t: Task) -> str:
    """Model work (the task drives a model) or background work."""
    return QUEUE_MODEL if t.needs_llm else QUEUE_BACKGROUND


def _registry() -> list[Task]:
    # Priority order — first overdue runs first.
    # reports_own=True marks runners whose inner code already creates its own
    # Activity cards (scheduler jobs, the enrichment pipeline, taste compute,
    # the rec-cache refresh, memory extraction) — everything else gets the
    # tick's generic wrapper card so NO maintenance work runs invisibly.
    from src.services import scheduler as sched
    from src.services.media_server import active_kind
    srv = "Jellyfin" if active_kind() == "jellyfin" else "Plex"   # labels only; job ids stay
    tasks = [
        Task("db_backup",        "DB backup",            24.0,  sched.job_db_backup,
             reports_own=True),
        Task("plex_sync",        f"{srv} sync",            24.0,  _run_plex_sync,
             reports_own=True),
        # The model half of a sync that brought new plays (taste vectors with
        # the curator's summary, the admin's recs cache). A no-op without the
        # flag, so the short cadence costs nothing; after=plex_sync lets it
        # run in the same tick as the sync that set the flag.
        Task("plex_followup",    "Taste + recommendations after new plays", 0.4,
             _run_plex_followup, needs_llm=True, reports_own=True, after=("plex_sync",)),
        # after=plex_sync: the recently-watched veto must see the plays the
        # sync is fetching right now, not the ones from before it.
        Task("arr_sync",         "Arr sync + deletion candidates", 24.0,
             sched.job_arr_sync, needs_llm=True, reports_own=True, after=("plex_sync",)),
        # Runs the full enrichment pipeline (the summariser) on an ARR batch:
        # model work, although it was filed as a prefetch.
        Task("arr_pre_enrich",   "Arr metadata prefetch", 24.0, sched.job_arr_pre_enrich,
             needs_llm=True, reports_own=True, llm_role="summarizer", needs=("arr",)),
        # 0.4h cadence — a wrapper card every 24 min would drown the Activity
        # view, so extract_memories_from_thread cards itself only when a
        # thread actually gets extracted.
        Task("memory_catchup",   "Memory-extraction catch-up", 0.4,
             _run_memory_catchup, needs_llm=True, takes_deep=True,
             reports_own=True, llm_role="summarizer"),
        Task("custodian_enrich", "Enrichment cycle",     24.0,  _run_enrichment_cycle,
             needs_llm=True, takes_deep=True, reports_own=True, llm_role="summarizer"),
        Task("custodian_omdb",   "OMDb top-up",          24.0,  _run_omdb,
             takes_deep=True, takes_task=True),
        Task("custodian_signif", "Wikipedia significance", 24.0, _run_significance,
             needs_llm=True, takes_deep=True, takes_task=True, llm_role="summarizer"),
        # The answers the significance read took from a whole collection
        # article, found and handed back to the task above. No model.
        Task("signif_sections",  "Wikipedia section re-check", 24.0, _run_signif_sections,
             takes_deep=True, takes_task=True),
        Task("custodian_recept", "Community reception",  24.0,  _run_reception,
             needs_llm=True, takes_deep=True, takes_task=True, llm_role="summarizer"),
        Task("custodian_wikidata", "On-record facts",    24.0,  _run_wikidata,
             takes_deep=True, takes_task=True),
        Task("chat_starters",    "Conversation starters", 12.0, _run_chat_starters,
             needs_llm=True, takes_task=True),
        Task("cache_prune",      "Expired cache rows",   24.0,  _run_cache_prune,
             takes_task=True),
        # Retired rows past their horizon (old superseded proposals, read
        # bubbles, used starters, day counters) — see services/retention.py.
        Task("retention",        "Retired rows",         24.0,
             _run_retention, takes_task=True),
        # A database restored without its vector store (or with an older
        # one): enriched rows whose doc is gone are re-embedded from the
        # cache, or re-queued when the profile is gone too. CPU embeds only;
        # returns False while a backlog remains, so ticks continue it.
        Task("vector_reconcile", "Vector store vs database", 24.0,
             _run_vector_reconcile, takes_task=True),
        # Once: the already imported Spotify files read again for the skips,
        # albums and platforms earlier imports dropped (a no-op afterwards).
        Task("spotify_reread",   "Spotify history re-read", 24.0, _run_reread_spotify_history,
             takes_task=True),
        Task("music_pipeline",   "Spotify pipeline",     24.0,  _run_spotify,
             takes_deep=True, takes_task=True),
        Task("discogs_styles",   "Discogs styles dump",  24.0,  _run_discogs_styles,
             takes_deep=True, takes_task=True),
        Task("mb_dump",          "MusicBrainz dump",     24.0,  _run_mb_dump, takes_task=True),
        Task("imdb_details",     "IMDb details",         24.0,  _run_imdb_details, takes_task=True),
        Task("wikidata_artists", "Top artists from Wikidata", 24.0, _run_wikidata_artists,
             takes_task=True),
        Task("wikidata_music", "Music awards from Wikidata", 24.0, _run_wikidata_music,
             takes_task=True),
        Task("custodian_taste",  "Taste vectors",        24.0,  _run_taste_if_due,
             needs_llm=True, takes_deep=True, reports_own=True, llm_role="summarizer"),
        # Curatarr-Recommended pipeline: taste feeds recs, recs feed the Plex
        # playlists — this order means one weekly tick does taste → recs →
        # playlists. Early refresh: the all-sampled hook in plex_sync clears
        # both job stamps, so the next 30-min tick reruns just these two
        # (the 144h per-user freshness guard shields everyone already done).
        # The pushes run daily: recs are also rewritten between the weekly
        # runs (recs written midweek would otherwise wait days for the push),
        # and a push with nothing newer than the last one reads no Plex.
        Task("custodian_recs",   "Recommendation cache refresh", 168.0,
             _run_recs, needs_llm=True, reports_own=True),
        Task("plex_rec_playlist", "Curatarr Recommended playlists", 24.0,
             _run_playlist_push, takes_task=True, after=("custodian_recs",)),
        # Music variant: one unheard album per recommended artist, per user.
        # Plex reads/writes only — no LLM gate.
        Task("plex_music_playlist", "Curatarr music playlists", 24.0,
             _run_music_playlist_push, takes_task=True, after=("custodian_recs",)),
        # Wrap-ups written ahead, so the page opens with the curator's story
        # instead of a "write it" button. Curator work — waits for a game.
        Task("wrapup_pregen", "Wrap-ups written ahead", 24.0,
             _run_wrapup_pregen, needs_llm=True, takes_task=True),
        # The facts, pictures and music of the periods a member opens most.
        # No model: it was the tail of wrapup_pregen and waited with it
        # whenever a game held the card.
        Task("wrapup_warm", "Wrap-ups made ready", 24.0, _run_wrapup_warm, takes_task=True),
        # Who convinced whom in each deletion debate: the summarizer reads
        # the debates a rule cannot decide, old and new alike.
        Task("debate_outcomes", "Debate outcomes", 24.0, _run_debate_outcomes,
             needs_llm=True, takes_task=True, llm_role="summarizer"),
        # Why the owner keeps or deletes: keep-memories, delete reasons and
        # the deletion debates, read into typed aspects a batch at a time
        # while the card is free (phase A of the aspect design).
        Task("keep_reasons", "Keep and delete reasons", 24.0, _run_keep_reasons,
             needs_llm=True, takes_task=True, takes_deep=True),
        # The stored English texts a member with another language reads.
        Task("text_translations", "Translations", 6.0, _run_translations,
             needs_llm=True, takes_task=True),
        # The deletion scan compares every title with the owner's memories: the
        # titles' vectors, made ahead. Embedder only, 15 minutes a run.
        Task("title_vectors", "Title vectors", 24.0, _run_title_vectors, takes_task=True),
        # Who made what, kept past the raw cache's TTL: the wrap-up's
        # director and studio constellations read it. No model.
        Task("credits_index", "Credits index", 24.0, _run_credits_index, takes_task=True),
        # The taste profile had no history: one snapshot per user, category
        # and month, back-filled from the watch history, the running month
        # rewritten daily. Chroma reads, no model.
        Task("taste_snapshots", "Taste snapshots", 24.0, _run_taste_snapshots, takes_task=True),
        # How the music feels: Plex's moods and styles per artist, album and
        # track, for the wrap-up's moods by time of day. No model.
        Task("music_tags", "Music moods and styles", 72.0, _run_music_tags, takes_task=True),
        # The 100th film, 1,000 hours: fixed rules over the history, reached
        # dates and the title that crossed them (services/milestones). No model.
        Task("milestones", "Milestones", 24.0, _run_milestones, takes_task=True),
        # The Wrap-Up's rhythm clock: the device of every play ("phone after
        # midnight"). Plex only, no model.
        Task("plex_players", f"Players of the {srv} plays", 24.0, _run_plex_players, takes_task=True),
        # The Wrap-Up's taste river: nanogenres of titles, then their names.
        Task("nanogenres", "Nanogenres", 24.0, _run_nanogenres, takes_task=True),
        Task("nanogenre_names", "Nanogenre names", 24.0, _run_nanogenre_names,
             needs_llm=True, llm_role="summarizer", takes_task=True, after=("nanogenres",)),
        # GB in for the wrap-up's balance: Plex's addedAt moves with every
        # replaced file and re-added library, the arrs' history does not.
        Task("arr_ledger", "Library arrivals from the Arr history", 6.0, _run_arr_ledger,
             takes_task=True, needs=("arr",)),
        # Catalog mode: nightly SoulSync→Lidarr index completion (disarmed
        # adds + folder-drift report). No-op without SoulSync configured.
        # SoulSync's artist catalogue, read in pages for the music
        # enrichment (services/soulsync_client.load_catalog). No model.
        Task("soulsync_catalog", "SoulSync artist catalogue", 24.0,
             _run_soulsync_catalog, takes_task=True, needs=("soulsync",)),
        Task("music_catalog_sync", "SoulSync→Lidarr catalog sync", 24.0,
             _run_music_catalog_sync, takes_task=True, needs=("soulsync", "lidarr")),
        # Anime watched here goes to Shoko as watched, with its own date.
        # No-op without Shoko configured; no model.
        Task("shoko_watched", "Anime watched, reported to Shoko", 6.0,
             _run_shoko_watched, takes_task=True, needs=("shoko",)),
        # What Shoko knows per episode of the anime watched here: type,
        # rating with votes, tags (phase 2). Reads only, no model.
        Task("shoko_metadata", "Anime episode data from Shoko", 24.0,
             _run_shoko_metadata, takes_task=True, needs=("shoko",)),
        # Deleted items that came back (an arr list, a request, SoulSync's
        # playlist sync), shown in the Deletions view; first the SoulSync
        # bans a music delete could not set.
        Task("deletion_returns", "Deleted items back in the library", 24.0,
             _run_deletion_returns, takes_task=True),
        # Deletions with an unknown outcome (limbo, and orphaned "deleting"
        # claims): recorded as deleted once the service answers 404 for
        # them, otherwise left for the owner. Never re-sends a DELETE for an
        # item that still exists.
        Task("limbo_reconcile",  "Deletions with an unknown outcome", 24.0,
             _run_limbo_reconcile, takes_task=True),
        # Household collections: the 27B designs rotating themed shelves from
        # the OWNED library (section-global — one set via the owner token).
        Task("plex_collections", "Curatarr collections", 168.0,
             _run_collections, needs_llm=True, takes_task=True),
        # Multi-vector items stage 1: backfill theme-facet points for the
        # existing corpus (CPU embeds only, resumable via app_state cursor;
        # returns False until complete so every tick continues the run,
        # then becomes a stamped no-op). takes_task: page progress lands in
        # the wrapper card (N/total + ETA) instead of console-only logs.
        # Lyrics collector: cheap (LAN page listings + one text fetch per new
        # sidecar), no GPU; the profile walker of step 2 reads its cache.
        Task("lyrics_sync",      f"Lyrics from {srv}",     24.0,  _run_lyrics_sync,
             takes_task=True),
        Task("music_rekey",      "Music plays under old track ids", 24.0, _run_music_rekey,
             takes_task=True),
        Task("lyrics_profile",   "Lyrics profiles",      24.0,  _run_lyrics_profiles,
             needs_llm=True, takes_task=True, llm_role="summarizer"),
        # Daily look, weekly per-row recheck (editions._RECHECK_DAYS): a walk
        # the budget cut short continues next tick regardless, but a FINISHED
        # walk used to stamp seven days of silence — a series added to Sonarr
        # or a classification corrected in between waited a week (a
        # disc-source correction sat behind the stamp).
        Task("editions_sync",    "Series editions",      24.0,  _run_editions_sync,
             takes_task=True, needs=("sonarr",)),
        Task("facet_backfill",   "Facet index backfill", 24.0,
             _run_facet_backfill, takes_task=True),
        # One point per phrase: moves the old per-title facet collection
        # over once (vectors reused), then drops phrase points no title
        # carries. A no-op check after that.
        Task("facet_phrases",    "Facet index: one point per phrase", 168.0,
             _run_facet_phrases, takes_task=True),
        # LLM-free raw-cache warmer: keeps API source data fresh in the
        # background (discovery cards, expired prefetch incl. gone media)
        # so evidence/zombie-rebuilds never stand on cold rows.
        Task("raw_refresh",      "Raw-cache refresh",    24.0,
             _run_raw_refresh, takes_deep=True, takes_task=True),
        Task("tmdb_freshness",   "TMDB data under six months", 24.0,
             _run_tmdb_freshness, takes_task=True),
        Task("custodian_audit",  "Profile audit",        168.0, _run_audit,
             takes_deep=True, takes_task=True),
        # Anime the audit flagged, settled by the TVDB -> AniDB -> AniList
        # crossref when it names one entry: an automatic pin, then a
        # re-enrichment. Two local SQLite files, no model, no network.
        Task("anime_crossref",   "Anime re-resolution",  24.0,
             _run_anime_crossref, takes_task=True),
        # Netflix plays whose title has arrived in the library since the
        # import: linked by TMDB id or title (no network).
        Task("netflix_relink",   "Netflix plays to library", 24.0,
             _run_netflix_relink, takes_task=True),
        Task("memory_decay",     "Memory decay",         168.0, sched.job_memory_decay,
             reports_own=True),
        Task("orphan_check",     "Orphaned sections",    168.0, sched.job_orphan_check,
             reports_own=True),
        Task("db_vacuum",        "DB vacuum",            168.0, sched.job_db_vacuum,
             settle_only=True, reports_own=True),
    ]
    return tasks


def active_registry() -> list[Task]:
    """The tasks this install runs and shows: _registry() without those whose
    service is not set up (Task.needs). _registry() itself stays complete -
    a job id must keep resolving for its stamps and stored reports."""
    return [t for t in _registry() if _available(t)]


def custodian_status() -> dict:
    """Pure read: the merged report of the latest queue runs, per-task due
    state, and what each queue is doing right now."""
    from src.services.app_state import get_state
    from src.services.scheduler import _last_job_run, _job_overdue
    report = None
    try:
        raw = get_state(_REPORT_KEY)
        report = json.loads(raw) if raw else None
    except Exception as e:
        logger.warning("[custodian] stored report unreadable: %s", e)
    tasks = []
    for t in active_registry():
        last = _last_job_run(t.job_id)
        tasks.append({
            "job_id": t.job_id,
            "label": t.label,
            "label_i18n": label_spec(t),
            "cadence_h": t.cadence_h,
            "last_run": last.isoformat() if last else None,
            "due": _job_overdue(t.job_id, t.cadence_h),
            # Runs on every tick: due between two ticks, which says nothing -
            # the "tasks due" badge leaves these out.
            "every_tick": t.cadence_h * 1.1 * 60 <= CUSTODIAN_TICK_MINUTES,
            "queue": queue_of(t),
        })
    return {"report": report, "tasks": tasks, "ticking": any(_queue_busy.values()),
            "queues": {q: {"busy": _queue_busy[q], "current": _queue_current[q]}
                       for q in _QUEUES},
            "sprint": sprint_status()}


def queues_busy() -> dict:
    """{queue: busy}. "Run maintenance now" is refused only when both are."""
    return dict(_queue_busy)


def _ahead_in(queue: str) -> set:
    ahead = set(_queue_pending[queue])
    if _queue_current[queue]:
        ahead.add(_queue_current[queue])
    return ahead


async def _wait_for(queue: str, job_ids: tuple, waiter: str) -> None:
    """Hold a model-queue task until the background tasks it depends on are
    through in this run. Bounded: a stuck background task must not park the
    model queue for good."""
    deadline = time.monotonic() + _AFTER_CAP_S
    announced = False
    while set(job_ids) & _ahead_in(queue):
        blocking = ", ".join(sorted(set(job_ids) & _ahead_in(queue)))
        if time.monotonic() >= deadline:
            logger.warning("[custodian] %s stopped waiting for %s after %.0f s",
                           waiter, blocking, _AFTER_CAP_S)
            return
        if not announced:
            logger.info("[custodian] %s waits for %s in the %s queue", waiter, blocking, queue)
            announced = True
        await asyncio.sleep(_AFTER_POLL_S)


def _merge_reports(reports: list, busy=()) -> dict:
    reports = [r for r in reports if r]
    if not reports:
        return {"skipped": "busy"}
    return {
        "ts": max(r["ts"] for r in reports),
        "duration_s": max(r.get("duration_s", 0) for r in reports),
        "forced": any(r.get("forced") for r in reports),
        "deep": any(r.get("deep") for r in reports),
        "actions": [a for r in reports for a in r.get("actions", [])],
        "queues": {r["queue"]: {k: r.get(k) for k in ("ts", "duration_s", "actions")}
                   for r in reports if r.get("queue")},
        "busy": list(busy),
    }


def _store_report(queue: str, report: dict) -> None:
    """The queue's own report, plus the merged view the Knowledge Base shows:
    the latest run of each queue side by side."""
    from src.services.app_state import get_state, set_state
    try:
        set_state(f"{_REPORT_KEY}:{queue}", json.dumps(report))
        latest = []
        for q in _QUEUES:
            raw = get_state(f"{_REPORT_KEY}:{q}")
            if raw:
                latest.append(json.loads(raw))
        set_state(_REPORT_KEY, json.dumps(_merge_reports(latest)))
    except Exception as e:
        logger.warning("[custodian] could not store the %s report: %s", queue, e)


def _cancel_requested() -> bool:
    """A cancel this queue's task received that a runner swallowed.
    _run_enrichment catches CancelledError and returns, so a
    reload could cancel the ARR prefetch and the queue went on with three more
    tasks after "shutting down"; uvicorn's reloader waits for the old worker
    without a limit on Windows, and the app stayed down until it was killed."""
    task = asyncio.current_task()
    return bool(task is not None and task.cancelling())


class TaskFailed(Exception):
    """A runner's way to say "this run FAILED", as opposed to returning False
    for "made progress, more is left". Both leave the task due; only a failure
    (this, or any other exception) backs the task off. Raised with a spec
    (services/i18n.spec): the card shows it in the UI language, ``str()`` (the
    log, the report) is English."""

    def __init__(self, what):
        from src.services.i18n import word
        self.spec = what if isinstance(what, dict) else None
        super().__init__(word(what, "en") if self.spec else what)


def _fail_key(job_id: str) -> str:
    return f"job_fail:{job_id}"


def _read_failures(job_id: str) -> dict:
    """{"n": consecutive failures, "at": iso time of the last one}. app_state
    holds TEXT, so the record is JSON; anything unreadable counts as none."""
    from src.services.app_state import get_state
    raw = get_state(_fail_key(job_id))
    if not raw:
        return {}
    try:
        rec = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return rec if isinstance(rec, dict) else {}


def _backoff_due(job_id: str, cadence_h: float) -> bool:
    """False while a failing task waits out its backoff: 30 min after the
    first failure (the next tick, as before), doubling after each further one,
    never longer than the task's own cadence. A failing task used to rerun
    every 30 minutes for good — the weekly shelf design reran the big model
    and re-pushed Plex all day, a broken Discogs stream re-fetched ~590 MB."""
    rec = _read_failures(job_id)
    n, at = int(rec.get("n") or 0), rec.get("at")
    if n <= 0 or not at:
        return True
    try:
        last = datetime.fromisoformat(at)
    except (TypeError, ValueError):
        return True
    wait_h = min(float(cadence_h), 0.5 * 2 ** (n - 1))
    return datetime.utcnow() >= last + timedelta(hours=wait_h)


def _record_failure(job_id: str) -> int:
    from src.services.app_state import set_state
    n = int(_read_failures(job_id).get("n") or 0) + 1
    set_state(_fail_key(job_id), json.dumps(
        {"n": n, "at": datetime.utcnow().isoformat(timespec="seconds")}))
    return n


def _clear_failures(job_id: str) -> None:
    """A run that returned (done or partial) ends the failure streak. Writes
    only when a streak exists, so a healthy tick costs no write."""
    if _read_failures(job_id):
        from src.services.app_state import set_state
        set_state(_fail_key(job_id), "")


_RESULT_KEY = "job_last_result"


def _store_result(job_id: str, rec: dict) -> None:
    """The last run of one task — what the Activity view's Scheduled tab shows
    as Last duration / Last result. Written only for runs that ran (done,
    partial, error), not for the skips a tick decides on (those are judged
    live), so an idle tick costs no write."""
    from src.services.app_state import set_state
    try:
        set_state(f"{_RESULT_KEY}:{job_id}", json.dumps(rec))
    except Exception as e:  # noqa: BLE001 - display only
        logger.warning("[custodian] could not store the %s result: %s", job_id, e)


def last_result(job_id: str) -> dict:
    from src.services.app_state import get_state
    try:
        raw = get_state(f"{_RESULT_KEY}:{job_id}")
        rec = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        rec = {}
    return rec if isinstance(rec, dict) else {}


def label_spec(t: "Task") -> dict:
    """The task's name by key (job.<job_id>), for the reader's language;
    ``t.label`` is its English."""
    from src.services.media_server import active_kind
    return spec(f"job.{t.job_id}", server="Jellyfin" if active_kind() == "jellyfin" else "Plex")


def _said(returned) -> bool:
    """A runner's return value that says what it did: English or a spec."""
    if isinstance(returned, str):
        return bool(returned.strip())
    return isinstance(returned, (dict, list)) and bool(returned)


def _summary_of_run(mon, t0: float, returned) -> tuple:
    """(summary, noop, spec) of a finished run: the runner's own words, the
    wrapper card's summary, or — for a self-carding runner — the card(s) it
    finished meanwhile. ``spec`` is the summary's key (None: plain text)."""
    from src.services.task_monitor import _split, task_monitor
    if _said(returned):
        text, said = _split(returned)
        return text.strip(), None, said
    if mon is not None:
        return mon.summary or "", mon.is_noop, mon.summary_i18n
    runs = task_monitor.runs_since(t0 - 0.5)
    if not runs:
        return "", None, None
    last = runs[-1]
    return (last.get("summary") or "", (all(r.get("noop") for r in runs) if runs else None),
            last.get("summary_i18n"))


# Run-now requests (the Activity view's Scheduled tab), per queue: run once
# the queue is through with what it is on, cadence ignored.
_run_requests: dict = {q: [] for q in _QUEUES}


async def _run_one(queue: str, t: "Task", force: bool, deep: bool, actions: list) -> None:
    """One task of a queue run — the body of _run_queue's loop."""
    from src.services.scheduler import _job_overdue, _record_job_run
    from src.services.task_monitor import task_monitor
    other = QUEUE_MODEL if queue == QUEUE_BACKGROUND else QUEUE_BACKGROUND
    mon = None
    t0 = None
    # The task leaves the pending set only where it did when the reads
    # below ran inline: while one waits on a worker thread, the other
    # queue's after-check must still count the task as ahead.
    try:
        if (t.settle_only and not force
                and await run_read(_settle_waits, t, queue)):
            return
        if not force and not await run_read(_job_overdue, t.job_id, t.cadence_h):
            return
        if not force and not await run_read(_backoff_due, t.job_id, t.cadence_h):
            actions.append({"task": t.job_id,
                            "result": "backing off (failed last run)"})
            return
        blocking = set(t.after) & _ahead_in(other)
        if blocking and queue == QUEUE_BACKGROUND:
            # Never wait on the GPU from here — that is the
            # starvation the two queues exist to end. Stay due; a
            # later tick runs it once the model work is through.
            actions.append({"task": t.job_id,
                            "result": f"deferred (after {', '.join(sorted(blocking))})"})
            return
        if blocking:
            _queue_pending[queue].discard(t.job_id)
            await _wait_for(other, t.after, t.job_id)
        if t.needs_llm and await run_read(_gaming):
            # Not a stop any more: summariser-class work moves to the
            # CPU while another program holds the card, curator-class
            # work waits (its model cannot even load there).
            from src.services.llm_lane import CPU as _CPU, lane as _lane
            _placement = _lane(t.llm_role)
            if _placement != _CPU:
                actions.append({"task": t.job_id, "result": "skipped (GPU busy)"})
                return
            logger.info("[custodian] %s runs on the CPU lane — the GPU is busy",
                        t.job_id)
        logger.info("[custodian] running %s …", t.job_id)
        _queue_pending[queue].discard(t.job_id)
        _queue_current[queue] = t.job_id
        t0 = time.time()
        # Activity card for every runner that doesn't card itself.
        # Stable task_id: each run REPLACES the previous card instead
        # of stacking (a still-backfilling task runs every tick — 48
        # same-named cards a day would bury the rest of the view).
        if not t.reports_own:
            mon = task_monitor.create(name=label_spec(t), category="custodian",
                                      task_id=f"cust-{t.job_id}")
            task_monitor.start(mon)
        kwargs = {}
        if t.takes_deep:
            kwargs["deep"] = deep
        if t.takes_task:
            kwargs["task"] = mon
        returned = await t.runner(**kwargs)
        done = True if returned is None else bool(returned)
        await run_write(_clear_failures, t.job_id)
        if done:
            await run_write(_record_job_run, t.job_id)
        if mon is not None:
            if _said(returned):
                task_monitor.update(mon, message=returned.strip() if isinstance(returned, str) else returned)
            task_monitor.done(mon, spec("task.complete" if done else "task.partial"),
                              partial=not done)
        seconds = round(time.time() - t0, 1)
        summary, noop, said = _summary_of_run(mon, t0, returned)
        if not done and mon is None and not summary and seconds < 2:
            result = "waiting"
            said = spec("task.waiting")
            summary = t_en("task.waiting")
        else:
            result = "done" if done else "partial"
        actions.append({
            "task": t.job_id,
            "result": "done" if done else "partial (continues next tick)",
            "seconds": seconds,
        })
        await run_write(_store_result, t.job_id, {
            "at": datetime.utcnow().isoformat(timespec="seconds"),
            "seconds": seconds, "result": result,
            "summary": summary[:240], "summary_i18n": said, "noop": noop})
    except Exception as e:
        logger.warning("[custodian] task %s failed: %s", t.job_id, e,
                       exc_info=not isinstance(e, TaskFailed))
        if mon is not None:
            task_monitor.error(mon, e.spec if isinstance(e, TaskFailed) and e.spec else _short_error(e))
        actions.append({"task": t.job_id, "result": f"error: {_short_error(e)}"})
        try:
            await run_write(_record_failure, t.job_id)
            await run_write(_store_result, t.job_id, {
                "at": datetime.utcnow().isoformat(timespec="seconds"),
                "seconds": round(time.time() - t0, 1) if t0 else 0,
                "result": "error", "summary": _short_error(e)})
        except Exception as fe:  # noqa: BLE001 — the run's error is logged above
            logger.warning("[custodian] could not record %s failure: %s",
                           t.job_id, fe)
    finally:
        _queue_pending[queue].discard(t.job_id)
        _queue_current[queue] = None
        if t0 is not None:
            # the task's working set is garbage now: hand the pages back
            from src.services.memory_reclaim import reclaim_after_job
            await reclaim_after_job()


async def _run_queue(queue: str, tasks: list, force: bool, deep: bool,
                     regular: bool = True) -> dict:
    """One queue's run: its overdue tasks in priority order, one at a time,
    then whatever Run-now requests arrived meanwhile.

    ``regular=False`` is a Run-now run of its own (request_run on an idle
    queue): it does not count as the queue's first run, so a settle-only
    task (the VACUUM) still waits for the first regular tick after a start."""
    actions = []
    started = time.time()
    by_id = {t.job_id: t for t in _registry()}
    try:
        for t in tasks:
            if _cancel_requested():
                raise asyncio.CancelledError
            if t.job_id in _run_requests[queue]:
                _run_requests[queue].remove(t.job_id)
                await _run_one(queue, t, True, deep, actions)
            else:
                await _run_one(queue, t, force, deep, actions)
        while _run_requests[queue]:
            if _cancel_requested():
                raise asyncio.CancelledError
            t = by_id.get(_run_requests[queue].pop(0))
            if t is not None:
                await _run_one(queue, t, True, deep, actions)
        if regular:
            _first_run_done[queue] = True
    finally:
        _queue_pending[queue] = set()
        _queue_current[queue] = None
        _queue_forced[queue] = False
        _queue_busy[queue] = False
    report = {
        "queue": queue,
        "ts": datetime.utcnow().isoformat(),
        "duration_s": round(time.time() - started, 1),
        "forced": force, "deep": deep,
        "actions": actions,
    }
    await run_write(_store_report, queue, report)
    if actions:
        logger.info("[custodian] %s queue done in %.0fs: %s", queue, report["duration_s"],
                    ", ".join(f"{a['task']}={a['result']}" for a in actions))
    return report


def job_state(job_id: str, due: bool | None = None) -> str:
    """running | queued | idle — for one custodian task.

    "queued" only for a task this run will really reach: asked for with Run
    now, or still ahead in a run that ignores cadence, or ahead and due.
    ``due`` is the caller's reading of the task's stamp (it reads the
    database, so it is passed in); a task ahead in the run but not due is
    skipped when its turn comes, so it is "idle". The pending set used to
    say "queued" for every task of a busy queue — a weekly job run five
    days ago read "Queued" with Run now locked."""
    for q in _QUEUES:
        if _queue_current[q] == job_id:
            return "running"
        if job_id in _run_requests[q]:
            return "queued"
        if (_queue_busy[q] and job_id in _queue_pending[q]
                and (_queue_forced[q] or due is not False)):
            return "queued"
    return "idle"


def request_run(job_id: str) -> str:
    """Run one task now, cadence ignored: at once when its queue is idle,
    otherwise right after what the queue is on. Returns "started",
    "queued", "running" (already) or raises KeyError for an unknown id.
    Must be called on the event loop (it starts the queue's run)."""
    from src.services.scheduler import _track_task
    t = next((x for x in active_registry() if x.job_id == job_id), None)
    if t is None:
        raise KeyError(job_id)
    q = queue_of(t)
    if _queue_current[q] == job_id:
        return "running"
    if job_id in _run_requests[q]:
        return "queued"
    if _queue_busy[q]:
        # Also for a task already ahead in this run: the request makes it
        # run at its turn whether due or not, and only once.
        _run_requests[q].append(job_id)
        return "queued"
    _queue_busy[q] = True
    _queue_forced[q] = False
    _queue_pending[q] = set()
    _run_requests[q].append(job_id)
    try:
        _track_task(asyncio.create_task(_run_queue(q, [], False, False, regular=False)))
    except Exception:
        _queue_busy[q] = False
        _run_requests[q].remove(job_id)
        raise
    return "started"


async def custodian_tick(first_tick: bool = False, force: bool = False,
                         deep: bool = False, wait: bool = True,
                         quiet: bool = False, queues: tuple = _QUEUES) -> dict:
    """Start every idle queue on its overdue tasks.

    ``first_tick`` sleeps the settle window first (called once at startup);
    ``force`` ignores cadence (the "Run maintenance now" button);
    ``deep`` raises the partial-task budgets for a catch-up sprint;
    ``wait`` returns the merged report once the started queues are through —
    False returns at once (the interval job: a queue may run for hours, and
    a job that waited for it would block its own next run). A queue still
    busy from an earlier tick is left alone and the other starts anyway —
    that is the point of having two. ``quiet`` drops the "still running"
    lines, which a sprint would otherwise write every two minutes; ``queues``
    limits the tick to some of them (the sprint starts the model queue).
    """
    if first_tick:
        await asyncio.sleep(_SETTLE_SECONDS)
        # The start tick is the interval job's first run: the Scheduled tab
        # records it like the others (it read "never" until the 30-min tick).
        from src.services.scheduler import _watched
        return await _watched("data_custodian")(custodian_tick)(
            force=force, deep=deep, wait=wait, quiet=quiet, queues=queues)
    from src.services.scheduler import _job_overdue, _track_task
    registry = active_registry()

    def _overdue_by_job() -> dict:
        # A job whose stamp cannot be read is left out: the lookup below
        # then fails for its queue, as the inline call used to.
        out = {}
        for t in registry:
            try:
                out[t.job_id] = (_job_overdue(t.job_id, t.cadence_h)
                                 and not _settle_waits(t, queue_of(t)))
            except Exception:  # noqa: BLE001 — handled per queue below
                pass
        return out

    # Read before the claim loop: between a queue's busy check and its claim
    # there must be no await, or two ticks could both start it.
    overdue = {} if force else await run_read(_overdue_by_job)
    started, busy = [], []
    for q in queues:
        if _queue_busy[q]:
            busy.append(q)
            continue
        tasks = [t for t in registry if queue_of(t) == q]
        try:
            due = {t.job_id for t in tasks if force or overdue[t.job_id]}
        except Exception:  # noqa: BLE001 — unknown due state: count them all as ahead
            due = {t.job_id for t in tasks}
        # Claimed before the first await, so two ticks can never both start it.
        _queue_busy[q] = True
        _queue_forced[q] = bool(force)
        _queue_pending[q] = due
        try:
            started.append(_track_task(asyncio.create_task(_run_queue(q, tasks, force, deep))))
        except Exception:
            _queue_busy[q] = False
            _queue_pending[q] = set()
            raise
    for q in busy if not quiet else ():
        logger.info("[custodian] %s queue still on %s — the other queue is not held up by it",
                    q, _queue_current[q] or "its run")
    if not started:
        if not quiet:
            logger.info("[custodian] tick skipped — both queues still running")
        return {"skipped": "busy"}
    if not wait:
        return {"started": [q for q in queues if q not in busy], "busy": busy}
    reports = await asyncio.gather(*started)
    return _merge_reports(list(reports), busy)


async def custodian_tick_background() -> dict:
    """The 30-minute interval job: start whichever queue is idle and return."""
    return await custodian_tick(wait=False)


# ── keep working ─────────────────────────────────────────────────────────────

def _sprint_end(hours: float) -> datetime | None:
    hours = max(0.0, min(float(hours), SPRINT_MAX_HOURS))
    return datetime.utcnow() + timedelta(hours=hours) if hours else None


def _local(dt: datetime) -> str:
    return dt.replace(tzinfo=timezone.utc).astimezone().strftime("%H:%M")


def sprint_until() -> datetime | None:
    """When the running sprint ends (naive UTC), or None."""
    from src.services.app_state import get_state
    try:
        raw = get_state(_SPRINT_KEY)
        until = datetime.fromisoformat(raw) if raw else None
    except Exception:  # noqa: BLE001 — unreadable is no sprint
        return None
    return until if until and until > datetime.utcnow() else None


def sprint_status() -> dict:
    until = sprint_until()
    return {"until": until.isoformat() if until else None,
            "awake": _awake_stop is not None}


def set_sprint(hours: float, why: str = "") -> datetime | None:
    """Start a sprint of ``hours`` (at most SPRINT_MAX_HOURS), or stop it
    with 0. Returns its end (naive UTC) or None."""
    global _sprint_seen
    from src.services.app_state import set_state
    until = _sprint_end(hours)
    set_state(_SPRINT_KEY, until.isoformat() if until else "")
    _keep_awake(until is not None)
    logger.info("[sprint] %s", f"keep working until {_local(until)}" if until
                else "stopped" + (f": {why}" if why else ""))
    _sprint_seen = until
    return until


def _keep_awake(on: bool) -> None:
    """While a sprint runs, ask Windows not to idle-sleep. A power request
    held by a thread of its own: SetThreadExecutionState with ES_CONTINUOUS
    lasts until that thread clears it or ends, so it ends with the sprint or
    with the process. No setting changes; ``powercfg /requests`` lists it.
    Elsewhere a no-op."""
    if sys.platform != "win32":
        return
    with _awake_lock:   # reached from the loop, the DB writer and a route thread
        _keep_awake_locked(on)


def _keep_awake_locked(on: bool) -> None:
    global _awake_stop
    if on == (_awake_stop is not None):
        return
    if not on:
        _awake_stop.set()
        _awake_stop = None
        return
    stop = threading.Event()

    def hold() -> None:
        import ctypes
        request = ctypes.windll.kernel32.SetThreadExecutionState
        request.argtypes, request.restype = [ctypes.c_uint32], ctypes.c_uint32
        request(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
        try:
            stop.wait()
        finally:
            request(_ES_CONTINUOUS)

    threading.Thread(target=hold, name="custodian-keep-awake", daemon=True).start()
    _awake_stop = stop


def _enrichment_running() -> bool:
    """An unreadable lock reads as RUNNING: the sprint then neither starts a
    second enrichment beside it nor ends itself on a guess."""
    from src.services.app_state import get_state
    try:
        return get_state("enrichment_running") == "1"
    except Exception as e:
        logger.warning("[sprint] enrichment lock unreadable - treated as running: %s", e)
        return True


def _enrichment_left() -> int:
    """Items the last enrichment run's budget left behind; 0 when it got to
    all of them (or none was recorded)."""
    from src.services.app_state import get_state
    try:
        return max(0, int(get_state("enrichment_left") or 0))
    except (TypeError, ValueError):
        return 0


async def _sprint_enrichment() -> None:
    """One chunk of the enrichment pipeline beside the model queue. It has
    its own lock and yields to curator calls (llm_priority); without it the
    card waited whenever the queue was on a task that mostly fetches (a few
    percent for minutes while reception ran). A chunk that leaves nothing
    behind stamps the cycle: the backlog is covered, the next run is due in
    a day as usual."""
    from src.services.app_state import acquire_state_lock
    from src.routers.enrichment import CATEGORIES, _run_enrichment
    from src.services.scheduler import _record_job_run
    uid = await run_read(_admin_id)
    if uid is None or not await run_write(acquire_state_lock, "enrichment_running"):
        return
    await _run_enrichment(uid, list(CATEGORIES), "both", _SPRINT_CHUNK)
    if await run_read(_enrichment_left) == 0:
        await run_write(_record_job_run, "custodian_enrich")
        logger.info("[sprint] enrichment backlog covered")


def _enrichment_due() -> bool:
    from src.services.scheduler import _job_overdue
    try:
        t = next(t for t in _registry() if t.job_id == "custodian_enrich")
        return _job_overdue(t.job_id, t.cadence_h)
    except Exception as e:
        # Not due = no sprint chunk: the safe side, but never a silent one.
        logger.warning("[sprint] enrichment due check failed - no chunk this tick: %s", e)
        return False


def _launch_sprint_enrichment() -> None:
    from src.services.scheduler import _track_task
    _track_task(asyncio.create_task(_sprint_enrichment()))


def _model_work_due() -> bool:
    from src.services.scheduler import _job_overdue
    try:
        return any(_job_overdue(t.job_id, t.cadence_h) for t in active_registry()
                   if queue_of(t) == QUEUE_MODEL
                   and not _settle_waits(t, QUEUE_MODEL))
    except Exception:  # noqa: BLE001 — unknown due state: keep going
        return True


async def custodian_sprint_tick() -> dict:
    """The SPRINT_TICK_MINUTES job. Outside a sprint it only lets go of a
    power request left from one. Inside, it starts the model queue when idle
    on what is due, with the deep budgets, and ends the sprint once the model
    queue is idle, no model work is due and no enrichment holds its lock. It
    leaves the settle window after a start to the first tick."""
    global _sprint_seen
    until = await run_read(sprint_until)
    if until is None:
        _sprint_seen = None
        if _awake_stop is not None:
            _keep_awake(False)
            logger.info("[sprint] over, back to the 30-minute rhythm")
        return {"sprint": None}
    if until != _sprint_seen:
        _sprint_seen = until
        logger.info("[sprint] keep working until %s%s", _local(until),
                    ", the PC stays awake" if sys.platform == "win32" else "")
    _keep_awake(True)
    if time.monotonic() - _STARTED < _SETTLE_SECONDS:
        return {"sprint": until.isoformat()}
    left = await run_read(_enrichment_left)
    chunk = (not await run_read(_enrichment_running)
             and (left > 0 or await run_read(_enrichment_due)))
    if chunk:
        logger.info("[sprint] enrichment chunk beside the model queue (%s)",
                    f"{left} item(s) left" if left else "the cycle is due")
        _launch_sprint_enrichment()
    if _queue_busy[QUEUE_MODEL]:
        return {"sprint": until.isoformat(), "enrichment": chunk}
    if not (chunk or await run_read(_enrichment_running)
            or await run_read(_model_work_due)):
        await run_write(set_sprint, 0, "no model work due, no enrichment running")
        return {"sprint": None, "done": True}
    return await custodian_tick(deep=True, wait=False, quiet=True, queues=(QUEUE_MODEL,))


def _cli(argv: list) -> int:
    """python -m src.services.data_custodian --sprint HOURS   (0 stops)

    Writes the sprint's end into app_state directly; the running app's
    two-minute job picks it up and holds the power request itself."""
    import argparse
    ap = argparse.ArgumentParser(prog="python -m src.services.data_custodian")
    ap.add_argument("--sprint", type=float, required=True, metavar="HOURS",
                    help="keep working for HOURS (at most 24); 0 stops")
    args = ap.parse_args(argv)
    from src.services.app_state import force_set_state
    until = _sprint_end(args.sprint)
    if not force_set_state(_SPRINT_KEY, until.isoformat() if until else ""):
        print("[sprint] app_state not writable")
        return 1
    print(f"[sprint] keep working until {_local(until)}" if until else "[sprint] stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
