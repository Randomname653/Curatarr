"""
Curatarr - Background Scheduler

All scheduled jobs in one place. Started at app startup.

Schedule:
  Every 24h  — Plex sync (if new items found: recompute taste + cache recs)
  Every 24h  — ARR incremental sync
  Every 30m  — Check for proactive messages (binge/marathon/completion detection)
  Every 7d   — Memory decay (reduce importance of old memories)
  Every 7d   — Orphaned section check (notify admin if Plex sections are unmapped)
  02:30      — ARR pre-enrichment batch (fills rating/genre cache before deletion sync)
  03:30      — Enrichment TTL refresh (queues stale items for re-enrichment)
  04:00      — Music pipeline (Plex match + Last.fm genre enrichment)
  On demand  — Triggered after enrichment completes: recompute taste + cache recs
"""

import asyncio
import functools
import json
import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.cron import CronTrigger

from src.config import settings
from src.database.loop_guard import sqlite_connect
from src.services.bg_tasks import _BG_TASKS
from src.services.clock import household_now, to_household, utc_now
from src.services.i18n import category as cat_name
from src.services.i18n import num, spec, word

logger = logging.getLogger(__name__)

scheduler = AsyncIOScheduler()
_started = False


# ── Pass 15a: missed-job replay infrastructure ──────────────────────────────
#
# Curatarr is a self-hosted app, not a 24/7 service. APScheduler skips
# missed firings by default — daily-sync, music-pipeline and weekly jobs
# silently lose their slots when the laptop is off. We persist the last
# successful run timestamp per job in AppState and check on startup
# whether each job is overdue. If yes: fire ONCE (catch-up consolidates
# multiple missed intervals into a single run — running 5 daily syncs
# back-to-back wouldn't produce 5× the value).

def _record_job_run(job_id: str) -> None:
    """Persist last successful run timestamp for a scheduled job."""
    from src.services.app_state import set_state
    set_state(f"job_last_run:{job_id}", datetime.utcnow().isoformat())


def _last_job_run(job_id: str) -> datetime | None:
    """Return last successful run timestamp for a job, or None."""
    from src.services.app_state import get_state
    raw = get_state(f"job_last_run:{job_id}")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return None


# Daily jobs move towards this hour of the household's clock.
_NIGHT_RUN = timedelta(hours=4, minutes=3)


def _next_due(last: datetime, interval_hours: float, grace_factor: float = 1.1) -> datetime:
    """When a job that last ran at ``last`` (naive UTC) is due again: after
    its interval x grace factor. A daily job is due a day later, moved
    towards _NIGHT_RUN the shorter way round. It starts on the half-hourly
    tick after that, so these limits put 23 to 25 hours between two runs."""
    if interval_hours != 24:
        return last + timedelta(hours=interval_hours * grace_factor)
    day, half = timedelta(days=1), timedelta(hours=12)
    local = to_household(last + day)
    clock = timedelta(hours=local.hour, minutes=local.minute, seconds=local.second)
    shift = (_NIGHT_RUN - clock + half) % day - half
    return last + day + max(timedelta(hours=-1.5), min(shift, timedelta(hours=0.5)))


def _job_overdue(job_id: str, interval_hours: float, grace_factor: float = 1.1) -> bool:
    """True when the job never ran or its next run is due (``_next_due``)."""
    last = _last_job_run(job_id)
    if not last:
        return True   # never ran → fire once
    return utc_now() > _next_due(last, interval_hours, grace_factor)


def _tracked(job_id: str):
    """Decorator: record successful run timestamp after the job completes.

    Failed runs DON'T record — that way the next startup catch-up still
    triggers and we get another chance. A job reports failure by raising
    or by returning False (the jobs catch their own exceptions to close
    their Activity card, so returning False is the usual signal) — the
    same contract the data custodian applies to these jobs.
    """
    def decorator(fn):
        @functools.wraps(fn)
        async def wrapped(*args, **kwargs):
            result = await fn(*args, **kwargs)
            if result is not False:
                from src.database.runner import run_write
                await run_write(_record_job_run, job_id)
            return result
        return wrapped
    return decorator

def _watched(job_id: str):
    """Decorator for the scheduler's own jobs: the Activity view's Scheduled
    tab shows whether one runs right now, and how its last run went. A
    heartbeat (every 30 s) keeps that in memory; any other job also stores
    it, so the tab still knows after a restart."""
    from src.services import activity

    def decorator(fn):
        @functools.wraps(fn)
        async def wrapped(*args, **kwargs):
            import time as _time
            # Known to bg_tasks.drain() while it runs: the scheduler's
            # shutdown(wait=False) only cancels a running job and never
            # awaits it, so its finally (lock release, result write) ran
            # after the DB writer had stopped and started a new one.
            me = asyncio.current_task()
            mine = me is not None and me not in _background_tasks
            if mine:
                _background_tasks.add(me)
                me.add_done_callback(_background_tasks.discard)
            activity.job_started(job_id)
            t0 = _time.time()
            result, summary, said = "error", "", None
            try:
                out = await fn(*args, **kwargs)
                result = "partial" if out is False else "done"
                if isinstance(out, str):
                    summary = out
                elif isinstance(out, dict) and "i18n" in out:
                    summary, said = word(out, "en"), out
                elif isinstance(out, dict) and out.get("skipped"):
                    result, summary = "skipped", f"skipped ({out['skipped']})"
                elif isinstance(out, dict) and out.get("started") is not None:
                    summary = ("started " + ", ".join(out["started"])) if out["started"] else ""
                return out
            except Exception as e:
                summary = f"{type(e).__name__}: {str(e)[:160]}"
                raise
            finally:
                rec = activity.job_finished(job_id, _time.time() - t0, result, summary, said)
                if job_id not in activity.HEARTBEAT_JOBS and _time.time() - t0 > 2:
                    from src.services.memory_reclaim import reclaim_after_job
                    await reclaim_after_job()
                if job_id not in activity.HEARTBEAT_JOBS:
                    try:
                        from src.database.runner import run_write
                        from src.services.data_custodian import _store_result
                        await run_write(_store_result, job_id, rec)
                    except Exception as e:  # noqa: BLE001 - display only
                        logger.debug("[scheduler] %s result not stored: %s", job_id, e)
        return wrapped
    return decorator


# Module-level set of fire-and-forget background tasks. Without retaining a
# reference, asyncio's GC may cancel a still-running task at any time. Tasks
# add themselves on creation and remove themselves on completion via
# add_done_callback, so the set never grows unbounded.
# One set with bg_tasks, whose drain() stops them all on shutdown.
_background_tasks = _BG_TASKS


def _track_task(task: asyncio.Task) -> asyncio.Task:
    """Retain a reference to *task* until it completes, log any exception."""
    _background_tasks.add(task)
    def _on_done(t: asyncio.Task):
        _background_tasks.discard(t)
        if not t.cancelled():
            exc = t.exception()
            if exc:
                logger.error("[scheduler] background task raised: %s", exc, exc_info=exc)
    task.add_done_callback(_on_done)
    return task


def _gaming() -> bool:
    """True when the game watcher has flagged a game as running. LLM-heavy
    scheduler jobs check this and skip — no point fighting the game for VRAM
    (Pass 75). An unreadable flag counts as a game: the jobs behind this
    check load the LLM, and guessing "no game" is the guess that can OOM one."""
    from src.services.app_state import game_active
    return game_active()


async def job_ollama_watch():
    """Probe this server's Ollama (host_watch): the bell says when it stops
    answering, the log when it goes and comes back."""
    from src.services import host_watch
    try:
        await asyncio.to_thread(host_watch.check)
    except Exception as e:  # noqa: BLE001 - a watcher never takes the scheduler down
        logger.warning("[hosts] Ollama probe failed: %s", e)
    # Its bakes against the code (services/node_match): read again at most
    # every 10 min, in the background; the bell offers Rebuild when they drift.
    # The node's are read from its poll (pc_host.poll_once).
    if host_watch.down_since() is None:
        from src.services import node_match
        node_match.refresh("main")


async def job_game_watcher():
    """Pass 75: server-side game-mode enforcement — frontend-independent.

    Runs every ~30 s. The old design only unloaded models on the
    not-running→running transition detected by the FRONTEND polling
    ``/api/processes/status`` — so if the web UI wasn't open, or the
    ``game_was_running`` flag had gone stale (Curatarr restart mid-game, a
    running→stopped transition the UI never observed), the unload never
    fired; and even when it did it was a one-shot that any later LLM call
    reloaded past.

    This watcher owns the truth: it sets the ``game_active`` AppState flag
    the LLM-heavy jobs check, and while a game runs it re-unloads every tick.
    ``unload_llm_models`` is /api/ps-aware, so a tick with VRAM already clear
    is just one cheap GET.
    """
    from src.database.runner import run_write
    from src.services.process_monitor import is_game_running, pc_unreachable, unload_llm_models
    from src.services.app_state import set_states_if_changed
    from src.services.llm_lane import status as lane_status
    # Both readings block: nvidia-smi (up to 4 s), a synchronous GET of
    # Ollama's /api/ps (2 s), psutil's process walk. On the event loop
    # they froze every request and SSE stream once per tick — the 30 s
    # caches inside expire on the same 30 s cadence, so nearly every tick
    # paid in full. A worker thread does the waiting now.
    try:
        running = await asyncio.to_thread(is_game_running)
    except Exception as e:
        logger.warning("[game watcher] game probe failed: %s", e, exc_info=True)
        return
    # The eviction comes first and stands alone. It sat behind the lane
    # reading and the flag write in one try with a DEBUG except, so a failing
    # UI-only lane probe or a locked database switched game-mode enforcement
    # off, silently, every 30 s.
    # A PC that is off holds nothing to evict - and asking it every 30 s
    # would only log a failure each time.
    if running and not pc_unreachable():
        try:
            unloaded = await unload_llm_models()
            if unloaded:
                logger.info("[game watcher] game active — evicted from VRAM: %s",
                            ", ".join(unloaded))
        except Exception as e:
            logger.warning("[game watcher] VRAM eviction failed: %s", e)
    # Split install: the gaming PC is a host of its own. A game there takes
    # it out of the routing (pc_host.busy, judged every poll); what Curatarr
    # left loaded on its card goes too.
    from src.services import pc_host
    from src.services.ollama_hosts import pc_host as pc_ollama
    _pc = pc_ollama()
    # Outside its working hours the card is the user's too.
    if _pc is not None and pc_host.available() and (pc_host.busy() or pc_host.off_hours()):
        try:
            unloaded = await unload_llm_models(_pc.url)
            if unloaded:
                logger.info("[game watcher] PC %s — evicted from its VRAM: %s",
                            f"busy ({pc_host.status().get('busy_reason')})" if pc_host.busy()
                            else ("paused from its tray" if pc_host.paused()
                                  else "outside its working hours"), ", ".join(unloaded))
        except Exception as e:
            logger.warning("[game watcher] PC VRAM eviction failed: %s", e)
    # The lane is a switch, so it gets watched like the game flag: one
    # reading per tick, persisted for the UI and logged on every change,
    # so the log tells the story afterwards instead of only the moment.
    # Its probe is for the UI only: a failing one must not hold back the
    # game_active write below (every LLM job checks that flag; it kept its
    # old value while the probe failed - a stale "1" skipped every job).
    values = {"game_active": "1" if running else "0"}
    mode = None
    try:
        st = await asyncio.to_thread(lane_status)
        if st["gpu_pressed"]:
            mode = "game" if st["game"] else ("cpu" if st["summarizer"] == "cpu" else "paused")
        else:
            mode = "game" if running else "free"
        # The reason carries live numbers, so it moves while the card is
        # held and settles to "" once it is free.
        values.update({
            "llm_lane": mode,
            "llm_lane_reason": st["reason"] or "",
        })
    except Exception as e:
        logger.warning("[game watcher] lane probe failed: %s", e, exc_info=True)
    try:
        # All keys go in ONE transaction on the DB writer thread, and only
        # the ones whose value changed are written: game_active used to be
        # written every tick, 2,880 write transactions a day into an idle row.
        changed = await run_write(set_states_if_changed, values)
        if "llm_lane" in changed:   # logged on transition, not every 30 s
            reason = values.get("llm_lane_reason")
            logger.info("[lane] %s -> %s%s", changed["llm_lane"] or "unknown", mode,
                        f" ({reason})" if reason else "")
    except Exception as e:
        # game_active is what every LLM job checks: a write that keeps
        # failing must be visible.
        logger.warning("[game watcher] lane/flag update failed: %s", e, exc_info=True)


def start_scheduler():
    global _started
    if _started:
        return
    _started = True

    # ── Data Custodian (debt-based maintenance) ──────────────────────────────
    # This app runs ON DEMAND — the old 02:00-04:30 crons practically never
    # fired when the app is mostly used in the evening (which is how enriched
    # profiles rotted unnoticed). The custodian replaces them: every absorbed job
    # carries a cadence + last-run stamp; a tick every 30 minutes runs
    # whatever is OVERDUE, in priority order, as a background trickle
    # (gaming-aware, curator-yielding, partial tasks continue next tick).
    # Absorbed: plex_sync, arr_sync, arr_pre_enrich, music_pipeline,
    # memory_decay, orphan_check, db_vacuum, db_backup + the previously
    # button-only OMDb backfill / significance backfill / audit / taste
    # recompute / enrichment cycle. enrichment_ttl_refresh is RETIRED —
    # change-based invalidation (_source_hash + dead-cache revive in the
    # pre-filter) replaced its purpose.
    # custodian_tick_background returns once the idle queues are started:
    # the model queue may run for hours, and an interval job that waited for
    # it would block its own next run — and with it the background queue.
    from src.services.data_custodian import CUSTODIAN_TICK_MINUTES, custodian_tick_background
    scheduler.add_job(
        _watched("data_custodian")(custodian_tick_background),
        IntervalTrigger(minutes=CUSTODIAN_TICK_MINUTES),
        id="data_custodian",
        name="Data custodian tick (debt-based maintenance)",
        replace_existing=True,
        misfire_grace_time=900,
    )
    # Keep working: a no-op unless a sprint runs; then the
    # queues restart every two minutes instead of every thirty.
    from src.services.data_custodian import SPRINT_TICK_MINUTES, custodian_sprint_tick
    scheduler.add_job(
        _watched("custodian_sprint")(custodian_sprint_tick),
        IntervalTrigger(minutes=SPRINT_TICK_MINUTES),
        id="custodian_sprint",
        name="Data custodian sprint (keep working)",
        replace_existing=True,
        misfire_grace_time=60,
    )
    scheduler.add_job(
        _watched("proactive_messages")(_tracked("proactive_messages")(job_proactive_messages)),
        IntervalTrigger(minutes=30),
        id="proactive_messages",
        name="Proactive message cache fill",
        replace_existing=True,
        misfire_grace_time=600,
    )
    # Phase 2 #41: hourly source-upgrade pass.
    # Promotes a small batch of provisional (fast-tier) rows to full-tier
    # by re-running the canonical fetch path. Sized to be gentle (30/hr,
    # ~720/day) — the slow APIs (MB 1-req/s, Jikan 3-req/s) set the
    # natural ceiling anyway. Cleanly no-ops on game-mode + main-run
    # contention. Starts on the half-hour so it doesn't fight with the
    # 02:30 ARR pre-enrich or the 03:30 TTL refresh head-to-head.
    scheduler.add_job(
        _watched("source_upgrade")(_tracked("source_upgrade")(job_source_upgrade)),
        CronTrigger(minute=15),     # every hour at :15
        id="source_upgrade",
        name="Hourly source-upgrade pass (Phase 2 #41)",
        replace_existing=True,
        misfire_grace_time=1800,
    )
    # music_pipeline / db_vacuum / db_backup crons: absorbed by the custodian
    # (see block above) — they never fired at 02:00-04:30 on an on-demand box.
    # Pass 16o: keep Library Manager arr cache warm. Catches recovery
    # windows for a flaky Lidarr without the user having to click.
    scheduler.add_job(
        _watched("arr_cache_refresh")(_tracked("arr_cache_refresh")(job_arr_cache_refresh)),
        IntervalTrigger(minutes=30),
        id="arr_cache_refresh",
        name="Arr library cache refresh",
        replace_existing=True,
        misfire_grace_time=900,
    )
    # Pass 75: server-side game-mode watcher. Frequent + lightweight (one
    # psutil scan + one Ollama /api/ps GET). NOT _tracked — catch-up makes no
    # sense for a 30 s heartbeat. This is what actually keeps VRAM clear for
    # the game; /api/processes/status is now just a UI read.
    # Model updates: does the registry carry new weights for a
    # model in use? Network only, a few manifest reads; the old-vs-new test
    # is the admin's click, never automatic.
    scheduler.add_job(
        _watched("model_update_check")(_tracked("model_update_check")(job_model_update_check)),
        IntervalTrigger(hours=24),
        id="model_update_check",
        name="Model update check (registry vs running weights)",
        replace_existing=True,
        misfire_grace_time=3600,
        # An interval restarts with every app start, and this box restarts
        # more often than daily: overdue -> first check five minutes in.
        # (Only passed when due: next_run_time=None would PAUSE the job.)
        **({"next_run_time": household_now() + timedelta(minutes=5)}
           if _job_overdue("model_update_check", 24) else {}),
    )
    # A model-update test cut off by a restart left a pin and maybe new
    # weights behind: roll it back once, two minutes after the start.
    from apscheduler.triggers.date import DateTrigger
    from src.services.model_updates import recover_interrupted
    scheduler.add_job(
        _watched("model_update_recover")(recover_interrupted),
        DateTrigger(run_date=household_now() + timedelta(minutes=2)),
        id="model_update_recover",
        name="Model update test: roll back an interrupted run",
        replace_existing=True,
        misfire_grace_time=600,
    )
    scheduler.add_job(
        _watched("game_watcher")(job_game_watcher),
        IntervalTrigger(seconds=30),
        id="game_watcher",
        name="Game-mode VRAM watcher",
        replace_existing=True,
        misfire_grace_time=30,
    )
    scheduler.add_job(
        _watched("ollama_watch")(job_ollama_watch),
        IntervalTrigger(seconds=30),
        id="ollama_watch",
        name="This server's Ollama answering?",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=30,
    )
    # A loaded HNSW index stays resident for the life of the Chroma client
    # (the facets alone ~1.2 GB): let go of it after 10 idle minutes.
    from src.vector_store.chromadb_wrapper import release_idle_indexes
    scheduler.add_job(
        _watched("chroma_idle_release")(release_idle_indexes),
        IntervalTrigger(minutes=2),
        id="chroma_idle_release",
        name="Release idle vector indexes (RAM)",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
    )
    # A token counter holds 35-60 MB (services/token_count): let go of it
    # after 30 minutes without a chat.
    from src.services.token_count import release_idle_job as release_token_counters
    scheduler.add_job(
        _watched("token_counter_release")(release_token_counters),
        IntervalTrigger(minutes=5),
        id="token_counter_release",
        name="Release idle token counters (RAM)",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
    )
    from src.services import pc_host
    if pc_host.configured():
        # The gaming PC's agent: seconds, not the watcher's 30, so a PC that
        # goes away stops getting work before a request would time out.
        scheduler.add_job(
            _watched("pc_agent_poll")(pc_host.poll_once),
            IntervalTrigger(seconds=pc_host.POLL_S),
            id="pc_agent_poll",
            name="PC agent poll",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=pc_host.POLL_S,
        )

    scheduler.start()
    logger.info("Scheduler started: data_custodian(30min tick, debt-based — "
                "sync/enrich/omdb/significance/spotify/taste/audit/decay/orphans/"
                "vacuum/backup), proactive(30min), source_upgrade(hourly), "
                "arr_cache_refresh(30min), game_watcher(30s)")

    # Run startup check — cache recommendations if missing, sync if overdue.
    # Retained via _track_task so asyncio's GC can't cancel it mid-flight.
    _track_task(asyncio.create_task(_startup_check(), name="startup_check"))


def stop_scheduler():
    if scheduler.running:
        scheduler.shutdown(wait=False)


# ── JOBS ──────────────────────────────────────────────────────────────────────

async def _startup_check():
    """On startup: cache recommendations if empty, sync if overdue."""
    import asyncio
    await asyncio.sleep(5)  # wait for DB to be ready

    # Pass 76: do NOT do startup LLM work while a game is running. Both the
    # rec-cache generation below and the overdue catch-ups (job_arr_sync ->
    # deletion-proposal pitches, job_plex_sync -> proactive messages) load
    # the curator model — on top of a game's VRAM use that can OOM the GPU
    # and crash the game. Direct is_game_running() check, NOT the game_active
    # flag: at this point the flag may still be "0" (lifespan just seeded it,
    # the watcher's first tick is ~30 s out). The normal schedule + the
    # watcher pick all of this up once the game exits.
    try:
        from src.services.process_monitor import is_game_running
        # On a worker: on the loop it answers from the probe cache, which
        # 5 s after boot may not have been filled yet.
        if await asyncio.to_thread(is_game_running):
            logger.info("[startup] Game running — skipping rec-cache + overdue catch-ups")
            return
    except Exception as _e:
        # Not knowing is not "no game": the work below loads the LLM.
        logger.warning("[startup] game check failed - skipping rec-cache + "
                       "catch-ups; the schedule picks them up: %s", _e)
        return

    try:
        from src.database.connection import get_db_session
        from src.database.models import User, CachedRecommendation
        from src.database.runner import run_read

        def _admin_recs():
            with get_db_session() as db:
                admin = db.query(User).filter_by(is_admin=True).first()
                if not admin:
                    return None
                user_id = admin.id
                # ⚡ Bolt: Fast existence check avoiding full table counts
                has_recs = db.query(CachedRecommendation.id).filter(
                    CachedRecommendation.user_id == user_id
                ).first() is not None
                return user_id, has_recs

        found = await run_read(_admin_recs)
        if found is None:
            return
        user_id, has_recs = found

        # Cache recommendations if none exist
        if not has_recs:
            logger.info("[startup] No cached recommendations — generating now")
            await _cache_recommendations(user_id)

        # Pass 15a evolved into the Data Custodian: the old startup catch-up
        # loop is now the custodian's FIRST TICK — same debt semantics
        # (_job_overdue over persisted last-run stamps), but it also covers
        # the previously button-only work (OMDb, significance, audit, taste,
        # enrichment cycle), runs as a background trickle instead of blocking
        # startup, and repeats every 30 minutes while the app is up. The
        # first tick sleeps a settle window so the user's first clicks never
        # compete with maintenance.
        from src.services.data_custodian import custodian_tick
        _track_task(asyncio.create_task(custodian_tick(first_tick=True, wait=False)))

        # Resume enrichment if there are unfinished items (stopped mid-run or
        # game-mode items waiting for LLM). Runs in background after a short delay
        # so the API is fully ready before the first LLM call.
        await _resume_enrichment_if_needed(user_id)

        # Resume music pipeline if it was interrupted before completing
        await _resume_music_pipeline_if_needed(user_id)

    except Exception as e:
        logger.warning("[startup] Startup check failed: %s", e, exc_info=True)


async def _resume_music_pipeline_if_needed(user_id: int):
    """Resume music pipeline if it was interrupted (e.g. server shutdown mid-run)."""
    import asyncio
    try:
        from src.database.runner import run_read, run_write
        from src.services.app_state import get_state, set_state
        if await run_read(get_state, "music_pipeline_interrupted") != "1":
            return
        logger.info("[startup] Music pipeline was interrupted — resuming automatically")
        await asyncio.sleep(15)  # give the API a moment to be fully ready

        # Take the lease before resuming: this used to check the flag and
        # then run WITHOUT holding it, so the custodian (or an out-of-process
        # enricher) could start beside the resumed run. _run_music_pipeline
        # releases it in its finally.
        from src.services import state_lease
        if not await asyncio.to_thread(state_lease.acquire, "music_pipeline_running"):
            logger.info("[startup] Music pipeline held by another runner — not resuming")
            return

        # Until the task exists, the lease is ours to give back: a failed
        # write here left it held under this live process (custodian and
        # /music/start refused until a restart). From then on
        # _run_music_pipeline releases it in its finally.
        try:
            await run_write(set_state, "music_pipeline_stop_requested", "0")
            await run_write(set_state, "music_pipeline_owner", str(user_id))
            _track_task(asyncio.create_task(
                _run_music_pipeline_bg(user_id),
                name=f"music_pipeline_resume_user_{user_id}",
            ))
        except BaseException:
            await state_lease.release_from_loop("music_pipeline_running")
            raise
    except Exception as e:
        logger.warning("[startup] Music pipeline resume check failed: %s", e, exc_info=True)


async def _run_music_pipeline_bg(user_id: int):
    """Thin wrapper so the scheduler can fire _run_music_pipeline without importing router."""
    try:
        from src.routers.music import _run_music_pipeline
        await _run_music_pipeline(user_id, batch=300)
    except Exception as e:
        logger.error("[music_pipeline] Background run failed: %s", e)


async def _resume_enrichment_if_needed(user_id: int):
    """Auto-resume enrichment only when a previous run was interrupted (not completed).
    Uses the exact same categories/source/limit as the interrupted run."""
    import asyncio
    import json as _json
    try:
        from src.database.runner import run_read, run_write
        from src.services.app_state import get_state

        if await run_read(get_state, "enrichment_interrupted") != "1":
            return  # last run finished normally — nothing to resume

        raw_settings = await run_read(get_state, "enrichment_last_settings")
        if not raw_settings:
            return

        saved = _json.loads(raw_settings)
        # Audit #8: an interrupted UPGRADE / targeted run must not resume as
        # a normal run — source="upgrade" collects nothing (no-op) and the
        # hourly upgrade job re-picks its rows anyway. Same for fast_only:
        # resuming it as a full run silently changes semantics.
        if saved.get("specific") or saved.get("source") == "upgrade":
            from src.services.app_state import set_state as _ss
            await run_write(_ss, "enrichment_interrupted", "0")
            logger.info("[startup] interrupted run was a targeted/upgrade pass — "
                        "not resuming (the hourly job re-picks its rows)")
            return
        categories = saved.get("categories") or ["music", "movie", "show", "anime"]
        source     = saved.get("source") or "both"
        limit      = saved.get("limit")   # None = no limit
        fast_only  = bool(saved.get("fast_only"))

        logger.info(
            "[startup] Enrichment was interrupted — resuming with categories=%s source=%s limit=%s",
            categories, source, limit,
        )
        await asyncio.sleep(10)  # let the API finish initialising

        from src.routers.enrichment import _run_enrichment
        # Atomic compare-and-set: lose the race, return; win it, schedule.
        from src.services.app_state import acquire_state_lock, release_state_lock
        if not await run_write(acquire_state_lock, "enrichment_running"):
            return  # already started by something else (route or another resume)

        # Pass 46 (Bug 3): release the lock if we crash BEFORE handing it
        # off to ``_run_enrichment``'s own finally-block. Once the task is
        # successfully created the ownership transfers — releasing here
        # would pull the lock out from under the running task. Hence the
        # ``handed_off`` flag.
        handed_off = False
        try:
            _track_task(asyncio.create_task(
                _run_enrichment(user_id, categories, source, limit, False,
                                fast_only=fast_only),
                name=f"enrichment_resume_user_{user_id}",
            ))
            handed_off = True
        finally:
            if not handed_off:
                await run_write(release_state_lock, "enrichment_running")
    except Exception as e:
        logger.warning("[startup] Enrichment resume check failed: %s", e, exc_info=True)


def _every_user_failed(result: dict) -> bool:
    users = result.get("users") or {}
    return bool(users) and all(isinstance(u, dict) and u.get("error") for u in users.values())


async def _note_media_health(ok: bool, error: str = "") -> None:
    """The media-server sync's outcome for sync_health (the bell's "not
    answering" notice after six hours of failures). Never raises."""
    from src.database.runner import run_write
    from src.services import sync_health
    try:
        if ok:
            await run_write(sync_health.ok, "media_server")
        else:
            await run_write(sync_health.failed, "media_server", error)
    except Exception as e:  # noqa: BLE001 - the notice is best-effort; logged
        logger.warning("[scheduler] sync health not recorded: %s", e)


async def job_plex_sync(chain_llm: bool = True):
    """Daily Plex sync. If new items found, chains taste recompute + recs cache.

    ``chain_llm=False`` (the custodian's background queue) leaves the model
    half — taste vectors with the curator's summary, the recs cache — to the
    model queue's plex_followup: it sets the flag instead of running it, and
    the sync itself skips its inline taste recompute.

    Returns False when the sync failed, errored out or found another sync
    running, so the custodian keeps the task due and retries next tick —
    swallowing the exception and returning None stamped a failed day as
    done, and the next attempt waited a full cadence."""
    from src.services.media_server import active_kind
    jellyfin = active_kind() == "jellyfin"
    logger.info("[scheduler] Starting daily %s sync", "Jellyfin" if jellyfin else "Plex")
    ok = True
    try:
        from src.services.plex_sync import sync_plex_history

        if jellyfin:
            # Tiers C and D (docs/JELLYFIN_DESIGN.md §4): no taste work inside,
            # so both chain_llm paths below apply unchanged.
            from src.services.media_server.jellyfin_history import sync_history
            result = await sync_history(followup=False)
        else:
            result = (await sync_plex_history(force=False) if chain_llm
                      else await sync_plex_history(force=False, recompute_taste=False))
        if result.get("error"):
            # Not configured yet (no address, no libraries): a setup step,
            # not an outage, so sync_health hears nothing.
            logger.warning("[scheduler] Plex sync not run: %s", result["error"])
            ok = False
        elif result.get("busy"):
            # Another sync holds the single-flight lock: this run did
            # nothing, so it must not count as today's sync.
            logger.info("[scheduler] Plex sync skipped: %s", result.get("reason"))
            ok = False
        elif jellyfin and _every_user_failed(result):
            # Jellyfin's sync catches each member's error itself: a server
            # that is down shows as every member failing, not as a raise.
            ok = False
            await _note_media_health(False, "every member's history failed: "
                                     + ", ".join(sorted({u["error"] for u in result["users"].values()})))
        else:
            await _note_media_health(True)
        synced = result.get("synced", 0)
        if ok and not result.get("skipped"):
            logger.info("[scheduler] Plex sync complete: %d new entries", synced)

        if synced > 0:
            if chain_llm:
                # Chain: taste recompute → recommendations cache
                await _recompute_and_cache_recs()
            else:
                # The model half runs in the custodian's model queue.
                from src.database.runner import run_write
                from src.services.app_state import set_state
                # A fresh value per sync, not "1": the follow-up clears the
                # flag only if it still holds what it read, so plays that
                # arrive while it runs are not lost.
                await run_write(set_state, "plex_followup_pending",
                                datetime.utcnow().isoformat())
    except Exception as e:
        logger.error("[scheduler] Plex sync failed: %s", e)
        ok = False
        await _note_media_health(False, str(e) or type(e).__name__)

    # Size-outlier intelligence: refresh per-item tech profiles (resolution /
    # codec / size / runtime) for the whole library, then recompute the
    # MB-per-minute class norms. Rate-limited (12h) inside sync_tech_profiles.
    try:
        from src.services.size_norms import compute_size_norms
        if jellyfin:
            # The same tables from Jellyfin's MediaSources, plus the id memory
            # a server switch runs on (media_server/jellyfin_tech).
            from src.services.media_server.jellyfin_tech import sync_tech_profiles
        else:
            from src.services.plex_sync import sync_tech_profiles
        tech = await sync_tech_profiles(force=False)
        if not tech.get("skipped"):
            from src.database.runner import run_write
            await run_write(compute_size_norms)
            logger.info("[scheduler] tech profiles: %s → size norms recomputed", tech)
    except Exception as e:
        logger.error("[scheduler] tech sync / norms failed: %s", e)
        ok = False
    return ok


async def job_arr_sync():
    """Daily ARR sync — refreshes deletion proposal candidates."""
    logger.info("[scheduler] Starting daily ARR sync")
    from src.services.task_monitor import task_monitor
    from src.database.runner import run_read, run_write
    if await run_read(_gaming):
        # Not run, so not done: False keeps the custodian task due. No card
        # for the wait — the custodian retries every tick, and a game
        # evening would otherwise leave one skipped card per 30 minutes.
        logger.info("[scheduler] ARR sync waits: game running, VRAM stays with the game")
        return False
    # Split install: deletion verdicts run on the gaming PC only. While it is
    # off or busy the run waits - due, no card - like it waits for a game.
    from src.services.ollama_hosts import judge_ready
    if not judge_ready():
        logger.info("[scheduler] ARR sync waits: the gaming PC is off or busy")
        return False
    task = task_monitor.create(name=spec("job.arr_sync"), category="arr_sync",
                               tags=["movie", "show", "anime", "music"])
    task_monitor.start(task)
    _dr_locked = False   # guards release: never clear a lock we don't hold
    try:
        from src.database.connection import get_db_session
        from src.database.models import User, DeletionProposal
        from src.services.deletion_candidates import fetch_arr_candidates, unread_arrs
        from src.services.recommendations_engine import generate_deletion_proposals
        from src.services.app_state import set_state

        def _admin_id():
            with get_db_session() as db:
                admin = db.query(User).filter_by(is_admin=True).first()
                return admin.id if admin else None

        user_id = await run_read(_admin_id)
        if user_id is None:
            task_monitor.skip(task, spec("task.no_admin"))
            return

        task_monitor.update(task, message=spec("task.arr.fetching"))
        arr_items = await fetch_arr_candidates()
        unread = unread_arrs(arr_items)
        if unread and not arr_items:
            # Nothing was scanned: False keeps the custodian task due.
            task_monitor.error(task, spec("task.arr.unread", arrs=unread))
            logger.warning("[scheduler] ARR sync: no listing from %s — nothing scanned", unread)
            return False
        if unread:
            task_monitor.update(task, message=spec("task.arr.unread_some", arrs=unread), level="warn")
        if not arr_items:
            task_monitor.skip(task, spec("task.arr.none"))
            logger.info("[scheduler] ARR sync: no items or no ARR configured")
            return

        # Same mutex as the manual Analyze endpoint — the two used to run
        # CONCURRENTLY, interleaving judge calls and superseding each
        # other's proposals. Returning False keeps the custodian task due,
        # so the scan simply retries next tick once the manual run is done.
        from src.services.app_state import acquire_state_lock, release_state_lock
        if not await run_write(acquire_state_lock, "deletion_run"):
            task_monitor.skip(task, spec("task.arr.manual_running"))
            return False
        _dr_locked = True

        # Pass 99-fu4: per-category progress ticks so the UI shows
        # movement during the long analysis loop. Pre-fu4 the task bar
        # sat at 0% for the entire run (many minutes on a large
        # library) because ``processed`` was never incremented —
        # ``generate_deletion_proposals`` is opaque from the scheduler's
        # POV, so we bump in chunks of category-size: 4 visible jumps
        # is enough to confirm "yes, it's working".
        task_monitor.update(task, total=len(arr_items),
                            message=spec("task.arr.analysing", n=len(arr_items),
                                         count=num(len(arr_items))))
        all_proposals = []
        ran_cats: list = []
        processed = 0
        for cat in ["movie", "show", "anime", "music"]:
            cat_items = [i for i in arr_items if i.get("category") == cat]
            if not cat_items:
                continue
            ran_cats.append(cat)
            # The category's items as one step: the judging loop inside
            # reports its own progress (substep), so the bar moves through
            # the minutes one category takes instead of sitting at 0%.
            task_monitor.begin_step(
                task, len(cat_items),
                message=spec("task.arr.analysing_cat", cat=cat_name(cat), n=len(cat_items),
                             count=num(len(cat_items)), done=num(processed),
                             total=num(len(arr_items))),
            )
            # Pass 99-fu5: thread the task through so the function can update
            # the message at its own phase boundaries (scoring → pitch X/10).
            cat_proposals = await generate_deletion_proposals(
                user_id, cat_items, cat, monitor_task=task,
            )
            # Poster/synopsis/genres enrichment — the SAME step the manual
            # Analyse endpoint runs. The engine dict carries no poster_url,
            # so without this every scheduler-written proposal had no image.
            if cat_proposals:
                import asyncio as _aio
                from src.services.deletion_candidates import (
                    enrich_proposal, build_proposal_item_map)
                _imap = build_proposal_item_map(cat_items)
                cat_proposals = list(await _aio.gather(*[
                    enrich_proposal(p, _imap, cat) for p in cat_proposals]))
            all_proposals.extend(cat_proposals)
            processed += len(cat_items)
            task_monitor.update(
                task, processed=processed,
                message=spec("task.arr.cat_done", cat=cat_name(cat), n=len(cat_proposals),
                             count=num(len(cat_proposals)), done=num(processed),
                             total=num(len(arr_items))),
            )

        # A pool run that judged nothing new still saves: it retires the
        # proposals that are no longer candidates (_replace_scope).
        from src.services.recommendations_engine import pool_kept
        if not all_proposals and not any(pool_kept(c) is not None for c in ran_cats):
            await run_write(release_state_lock, "deletion_run")
            _dr_locked = False
            task_monitor.done(task, spec("task.arr.no_proposals"))
            return

        # Per category: retire what the run may (the same rule as the manual
        # Analyze, routers/recommendations._replace_scope), then insert the
        # new rows with their category column set.
        from src.services.music_source import music_service
        # music_service opens a SQLite file - keep it off the loop.
        _music_svc = await asyncio.to_thread(music_service)
        _CAT_TO_SVC = {"movie": "radarr", "show": "sonarr", "anime": "sonarr",
                       "music": _music_svc or "lidarr"}
        by_cat: dict[str, list] = {c: [] for c in ran_cats}
        for p in all_proposals:
            by_cat.setdefault(p.get("category", "movie"), []).append(p)

        # How each was downloaded (a torrent file may still be seeding) -
        # network, so before the write.
        from src.services.deletion_facts import grab_protocols
        await grab_protocols(all_proposals)

        # One transaction on the writer thread: supersede + insert land
        # together, as they did in the one session before.
        def _write_proposals():
            with get_db_session() as db:
                added = 0
                # Proposals of an arr switched off since (e.g. Lidarr) can
                # never be carried out; the step below only supersedes pending
                # rows of re-proposed categories, so limbo ones stayed for good.
                from src.routers.recommendations import (
                    _refresh_pool_factors, _replace_scope, _retire_switched_off)
                _retire_switched_off(db, user_id)
                for cat in by_cat:
                    _refresh_pool_factors(db, user_id, cat)
                for cat, cat_proposals in by_cat.items():
                    # Pass 90b: SUPERSEDE stale pending rows instead of
                    # hard-DELETE. The earlier hard-delete freed ROWIDs that
                    # SQLite (without AUTOINCREMENT) reused for the new INSERTs
                    # below; stale frontend caches holding old proposal_ids
                    # then resolved to the WRONG title on follow-up requests
                    # (see Pass 90a's commentary in chat.py). Soft-delete
                    # preserves IDs, gives us a superseded-audit-trail, and is
                    # silently ignored by every status filter elsewhere.
                    mine = _replace_scope(cat, _CAT_TO_SVC.get(cat, ""),
                                          [p.get("arr_id") for p in cat_proposals])
                    if mine is not None:
                        db.query(DeletionProposal).filter(
                            DeletionProposal.user_id == user_id,
                            DeletionProposal.status == "pending",
                            mine,
                        ).update(
                            {"status": "superseded", "resolved_at": datetime.utcnow()},
                            synchronize_session=False,
                        )

                    from src.services.deletion_facts import proposal_place
                    for p in cat_proposals:
                        db.add(DeletionProposal(
                            user_id=user_id,
                            media_id=str(p.get("arr_id", "")),
                            title=p["title"],
                            service=p.get("service", ""),
                            arr_url=p.get("arr_url", ""),
                            reason=p["pitch"],
                            confidence=p["confidence"],
                            storage_mb=p.get("size_mb", 0),
                            status="pending",
                            category=cat,                    # ← was missing before
                            poster_url=p.get("poster_url"),
                            synopsis=p.get("synopsis"),
                            genres=p.get("genres"),
                            tvdb_id=p.get("tvdb_id"),
                            tmdb_id=p.get("tmdb_id"),
                            stagnant=p.get("stagnant", False),
                            score_factors=(json.dumps(p["score_factors"])
                                           if p.get("score_factors") else None),
                            judged_on=p.get("judged_on"),
                            **proposal_place(p),
                        ))
                        added += 1
                db.commit()
                return added

        added = await run_write(_write_proposals)

        await run_write(set_state, "last_arr_sync_at", datetime.utcnow().isoformat())
        await run_write(release_state_lock, "deletion_run")
        _dr_locked = False
        task_monitor.done(task, spec("task.arr.complete", n=added, count=num(added)))
        logger.info("[scheduler] ARR sync complete: %d proposals written", added)
    except Exception as e:
        if _dr_locked:
            try:
                from src.services.app_state import release_state_lock as _rsl
                await run_write(_rsl, "deletion_run")
            except Exception as _re:
                # A lock left held blocks the next deletion run - say so.
                logger.warning("[scheduler] could not release deletion_run: %s", _re)
        task_monitor.error(task, str(e))
        logger.error("[scheduler] ARR sync failed: %s", e)
        return False


async def job_proactive_messages():
    """Check for binge/marathon/completion patterns and generate messages."""
    logger.info("[scheduler] Checking proactive messages")
    from src.services.task_monitor import task_monitor
    task = task_monitor.create(name=spec("job.proactive_messages"), category="proactive")
    task_monitor.start(task)
    from src.database.runner import run_read
    if await run_read(_gaming):
        task_monitor.skip(task, spec("task.game_skip"))
        return False   # skipped, not done: None was stamped as a completed run
    try:
        from src.database.connection import get_db_session
        from src.database.models import User
        from src.services.proactive_messages import check_and_generate_messages
        from src.services.verification_session import start_verification_session

        def _active_users():
            with get_db_session() as db:
                return [{"id": u_id, "admin": bool(admin)} for u_id, admin in
                        db.query(User.id, User.is_admin).filter_by(is_active=True).all()]

        users = await run_read(_active_users)

        task_monitor.update(task, total=len(users))
        failed = 0
        for i, u in enumerate(users):
            try:
                await check_and_generate_messages(u["id"])
                if u["admin"]:
                    # "why did you drop it" is only worth asking soon
                    await start_verification_session(u["id"], only="dropped")
            except Exception as e:  # noqa: BLE001 - one member's failure must not skip the rest; counted below
                failed += 1
                logger.error("[scheduler] Proactive messages failed for user %s: %s",
                             u["id"], e, exc_info=True)
            task_monitor.update(task, processed=i + 1)

        if failed:
            task_monitor.error(task, spec("task.users_failed", failed=failed, n=len(users)))
            return False   # not stamped: the startup catch-up gets another go
        task_monitor.done(task, spec("task.users_checked", n=len(users)))
        logger.info("[scheduler] Proactive messages checked for %d users", len(users))
    except Exception as e:
        task_monitor.error(task, str(e))
        logger.error("[scheduler] Proactive messages failed: %s", e)
        return False   # not stamped: the startup catch-up gets another go


async def job_memory_decay():
    """Weekly: reduce importance of old memories."""
    logger.info("[scheduler] Running memory decay")
    from src.services.task_monitor import task_monitor
    task = task_monitor.create(name=spec("job.memory_decay"), category="memory_decay")
    task_monitor.start(task)
    try:
        from src.database.connection import get_db_session
        from src.database.models import EpisodicMemory
        from datetime import timedelta

        from src.database.runner import run_write

        cutoff = datetime.utcnow() - timedelta(days=90)

        # Read-modify-write: one helper on the writer thread.
        def _decay():
            decayed = 0
            with get_db_session() as db:
                old = db.query(EpisodicMemory).filter(
                    EpisodicMemory.created_at < cutoff,
                    EpisodicMemory.importance > 0.1,
                ).all()
                for m in old:
                    m.importance = max(0.1, m.importance * 0.85)
                    decayed += 1
                db.commit()
            return len(old), decayed

        total, decayed = await run_write(_decay)
        task_monitor.update(task, total=total)

        from src.services.episodic_memory import strip_superseded_vectors
        stripped = await run_write(strip_superseded_vectors)

        task_monitor.done(task, spec("task.decay.done", decayed=num(decayed),
                                     memories=num(stripped["memories"]),
                                     principles=num(stripped["principles"])))
        logger.info("[scheduler] Memory decay: %d memories decayed, superseded vectors "
                    "dropped: %s", decayed, stripped)
    except Exception as e:
        task_monitor.error(task, str(e))
        logger.error("[scheduler] Memory decay failed: %s", e)
        return False


async def job_orphan_check():
    """Weekly: detect orphaned Plex sections; Settings > Health shows them
    until a check finds none (services/notifications._orphan_section_items)."""
    logger.info("[scheduler] Running orphaned section check")
    from src.services.task_monitor import task_monitor
    task = task_monitor.create(name=spec("job.orphan_check"), category="orphan_check")
    task_monitor.start(task)
    try:
        from src.services.orphan_repair import refresh_orphan_state
        found = await refresh_orphan_state()
        if not found:
            task_monitor.done(task, spec("task.orphans.none"))
            logger.info("[scheduler] No orphaned sections found")
            return
        task_monitor.done(task, spec("task.orphans.found", n=len(found)))
        logger.info("[scheduler] Orphan check: %d orphaned sections found, shown in Settings > Health",
                    len(found))
    except Exception as e:
        task_monitor.error(task, str(e))
        logger.error("[scheduler] Orphan check failed: %s", e)
        return False


async def job_arr_pre_enrich():
    """
    Daily at 02:30: enrich a batch of unenriched ARR library items so the
    deletion-proposal engine always has rating + genre data when it runs.

    Runs BEFORE job_arr_sync (daily variable time)
    (03:30) so newly queued items are included in the same overnight window.

    Batch size: ARR_PRE_ENRICH_BATCH (default 80) — small enough to finish in
    ~20-30 min on typical hardware, leaving the night free for music pipeline.
    Items already fully LLM-enriched (ArrEnrichmentStatus.enriched=True) are
    skipped automatically by _run_enrichment's pre-filter logic.
    """
    logger.info("[scheduler] Starting ARR pre-enrichment batch")
    from src.services.task_monitor import task_monitor
    from src.services.app_state import acquire_state_lock, release_state_lock
    from src.database.runner import run_read, run_write

    # Don't start if full enrichment is already running. Atomic
    # compare-and-set so a /start POST coming in at the same moment can't
    # race past us. Checked BEFORE the Activity card exists: the custodian
    # retries a False return every tick, so an overnight enrichment pass
    # would otherwise leave one skipped card per 30 minutes.
    if not await run_write(acquire_state_lock, "enrichment_running"):
        logger.info("[scheduler] ARR pre-enrichment waits: an enrichment pass is running")
        return False   # stays due: retry once the running pass is done

    task = task_monitor.create(name=spec("job.arr_pre_enrich"), category="enrichment")
    task_monitor.start(task)

    # Audit #3: the old unconditional finally double-released the lock —
    # a /start acquiring between _run_enrichment's release and ours got
    # unlocked from under it. handed_off transfers ownership to the
    # callee (which releases from its very first line since audit #4).
    handed_off = False
    try:
        try:
            from src.database.connection import get_db_session
            from src.database.models import User

            # Must resolve to a real user ID — use admin. Read ``.id`` INSIDE the
            # session block: get_db_session() commits on exit, and the default
            # expire_on_commit=True then marks every attribute on ``admin`` stale —
            # touching ``admin.id`` afterwards tries to refresh it against a closed
            # session → DetachedInstanceError. Every other scheduler job resolves
            # the id inside the block; this one closed it a line too early.
            def _active_id():
                with get_db_session() as db:
                    admin = db.query(User).filter(User.is_active == True).first()
                    return admin.id if admin else None

            user_id = await run_read(_active_id)
            if user_id is None:
                task_monitor.skip(task, spec("task.no_users_skip"))
                return

            batch = int(getattr(settings, "ARR_PRE_ENRICH_BATCH", 80))
            task_monitor.update(task, message=spec("task.prefetch.running", count=num(batch)))

            from src.routers.enrichment import _run_enrichment
            # source="arr" — only look at ARR items, not watch history
            # limit=batch   — cap per run to keep runtime predictable
            # force=False   — skip already-LLM-enriched items
            handed_off = True
            await _run_enrichment(
                user_id=user_id,
                categories=["movie", "show", "anime", "music"],
                source="arr",
                limit=batch,
                force=False,
            )

            task_monitor.done(task, spec("task.prefetch.done", count=num(batch)))
            logger.info("[scheduler] ARR pre-enrichment done (batch=%d)", batch)
        finally:
            if not handed_off:
                await run_write(release_state_lock, "enrichment_running")

    except Exception as e:
        task_monitor.error(task, str(e))
        logger.error("[scheduler] ARR pre-enrichment failed: %s", e, exc_info=True)
        return False


UPGRADE_BATCH = 30


def upgrade_candidates(db, now: datetime) -> list:
    """The oldest provisional fast-tier rows the hourly upgrade pass takes
    (enriched_at ASC = longest waiting first). A row whose last try found
    nothing waits out its not-found backoff (next_retry_at) like it does in
    a normal run: the pass forces its keys past the run's pre-filter, and
    a few anime that were never found came back every hour, each time with a
    fresh taste vector."""
    from sqlalchemy import or_

    from src.database.models import EnrichmentStatus as ES
    rows = (db.query(ES.plex_rating_key)
            .filter(ES.fetch_tier == "fast", ES.provisional == True,  # noqa: E712
                    ES.enriched == True,  # noqa: E712
                    or_(ES.next_retry_at.is_(None), ES.next_retry_at <= now))
            .order_by(ES.enriched_at.asc())
            .limit(UPGRADE_BATCH)
            .all())
    return [r.plex_rating_key for r in rows]


async def job_source_upgrade():
    """
    Phase 2 #41: hourly source-upgrade pass. Picks the oldest N
    provisional + fast-tier rows from EnrichmentStatus and re-enriches
    them with ``fast_only=False``, promoting them to ``fetch_tier='full'``
    + ``provisional=False`` in the process.

    Batch size + cadence chosen for gentleness over speed: 30 items/hour
    means a max throughput of ~720 promotions/day, which matches the
    natural MusicBrainz 1-req/sec cap (the music lane is the slow
    source we're trying to upgrade). With a large number of fast-music items the
    full library would drain in weeks — sanity-checked against
    user expectations: you wanted "background upgrade", not "bang it
    all through in a night".

    Skip conditions:
      * No active user (no admin).
      * Game-mode active (we always defer the LLM workload to gaming).
      * Main enrichment already running (acquire_state_lock fails).
    Cleanly no-ops in any of these cases — the lock is held by the
    main run + we don't want to fight over the consumer slot.
    """
    logger.info("[scheduler] Starting source-upgrade pass (Phase 2 #41)")
    from src.services.task_monitor import task_monitor
    from src.services.process_monitor import is_game_running

    task = task_monitor.create(name=spec("job.source_upgrade"), category="enrichment")
    task_monitor.start(task)

    try:
        if is_game_running():
            task_monitor.skip(task, spec("task.game_defer"))
            return

        from src.database.connection import get_db_session
        from src.database.models import User
        from src.database.runner import run_read, run_write

        def _pick():
            with get_db_session() as db:
                admin = db.query(User).filter(User.is_active == True).first()
                if not admin:
                    return None
                return admin.id, upgrade_candidates(db, datetime.utcnow())

        picked = await run_read(_pick)
        if picked is None:
            task_monitor.skip(task, spec("task.no_users_skip"))
            return
        user_id, target_keys = picked

        if not target_keys:
            task_monitor.done(task, spec("task.upgrade.none"))
            logger.info("[scheduler] Source-upgrade pass: 0 candidates")
            return

        # Atomic compare-and-set so a /api/enrichment/start at the same
        # moment can't race past us. The main run holds the same lock
        # for the duration of its pipeline.
        from src.services.app_state import acquire_state_lock, release_state_lock
        if not await run_write(acquire_state_lock, "enrichment_running"):
            task_monitor.skip(task, spec("task.upgrade.busy"))
            return

        handed_off = False
        try:
            task_monitor.update(task, message=spec("task.upgrade.running", n=len(target_keys),
                                                   count=num(len(target_keys))))
            from src.routers.enrichment import _run_enrichment
            # force=True so the pre-filter doesn't skip these items
            # (they're enriched=True). specific_plex_rating_keys
            # short-circuits watch_history + ARR collect. fast_only=
            # False is the whole point — run the canonical full path.
            handed_off = True
            await _run_enrichment(
                user_id=user_id,
                categories=[],          # derived from the keys' own rows
                source="upgrade",       # ignored, just for the log
                limit=None,
                force=True,             # bypass the LLM-done pre-filter
                fast_only=False,
                specific_plex_rating_keys=target_keys,
            )
            task_monitor.done(task, spec("task.upgrade.done", n=len(target_keys),
                                         count=num(len(target_keys))))
            logger.info("[scheduler] Source-upgrade pass done: %d items processed",
                        len(target_keys))
        finally:
            if not handed_off:
                await run_write(release_state_lock, "enrichment_running")

    except Exception as e:
        task_monitor.error(task, str(e))
        logger.error("[scheduler] Source-upgrade pass failed: %s", e, exc_info=True)
        return False   # not stamped: the startup catch-up gets another go


async def _recompute_and_cache_recs(user_id: int = None, categories: list = None) -> bool:
    """Recompute taste vectors then pre-cache recommendations, both for
    ``categories`` (default all). False when it did not run or failed."""
    from src.database.runner import run_read
    if await run_read(_gaming):
        logger.info("[scheduler] Game running — skipping recompute + cache (VRAM)")
        return False
    try:
        from src.database.connection import get_db_session
        from src.database.models import User

        if not user_id:
            def _admin_id():
                with get_db_session() as db:
                    admin = db.query(User).filter_by(is_admin=True).first()
                    return admin.id if admin else None

            user_id = await run_read(_admin_id)
            if user_id is None:
                return False

        # Step 1: Recompute taste vectors
        logger.info("[scheduler] Recomputing taste vectors for user %d", user_id)
        from src.services.taste_engine import compute_all_taste_vectors
        await compute_all_taste_vectors(user_id, categories=categories)

        # Step 2: Pre-cache recommendations per category
        logger.info("[scheduler] Pre-caching recommendations for user %d", user_id)
        await _cache_recommendations(user_id, categories)

        # Step 3: Trigger verification questions
        try:
            from src.services.verification_session import start_verification_session
            await start_verification_session(user_id)
        except Exception as e:
            logger.warning("[scheduler] Verification session skipped: %s", e)

    except Exception as e:
        logger.error("[scheduler] Recompute+cache failed: %s", e)
        return False
    return True


async def _warm_top_track_metadata(user_id: int, limit: int = 100, days: int = 30) -> int:
    """Pass 69: pre-warm Last.fm track metadata for the most-played recent tracks.

    The discuss-context path (chat.py, ``track_obsession`` branch) fetches
    track metadata on demand via ``enrich_track``. This pre-warms that cache
    for the top ``limit`` tracks of the last ``days`` days so opening a track
    discussion is an instant cache hit instead of a live Last.fm call.

    Runs as a phase of the DAILY music pipeline — and the daily cadence is
    deliberate. ``enrich_track`` caches with a 30-day TTL; ``MetadataCache``
    has no expiry-purge (``set_cache`` overwrites in place, cf. pass 48), so
    nothing is ever "thrown out" — an expired entry is just re-fetched. A
    daily re-warm means a top track's metadata is refreshed within ~a day of
    expiring, never gapped. Cheap on repeat runs: ``enrich_track`` returns
    instantly on a cache hit, only expired/new tracks hit the API.

    Returns the number of tracks warmed (0 on any failure — best-effort, must
    not break the music pipeline's success reporting).
    """
    try:
        from sqlalchemy import func as _func
        from src.database.connection import get_db_session
        from src.database.models import WatchHistoryEntry
        from src.services.music_metadata import enrich_track
        from src.services.enrichment_state import log_topup_failure

        from src.database.runner import run_read

        cutoff = datetime.utcnow() - timedelta(days=days)

        def _top_tracks():
            with get_db_session() as db:
                rows = (
                    db.query(
                        WatchHistoryEntry.title,
                        WatchHistoryEntry.series_title,
                        _func.count(WatchHistoryEntry.id).label("plays"),
                    )
                    .filter(
                        WatchHistoryEntry.user_id == user_id,
                        WatchHistoryEntry.media_type == "music",
                        WatchHistoryEntry.title.isnot(None),
                        WatchHistoryEntry.viewed_at >= cutoff,
                    )
                    .group_by(WatchHistoryEntry.title, WatchHistoryEntry.series_title)
                    .order_by(_func.count(WatchHistoryEntry.id).desc())
                    .limit(limit)
                    .all()
                )
                # Extract to plain tuples INSIDE the session block — rows detach
                # once it closes (cf. pass 67 DetachedInstanceError).
                return [(r.title, r.series_title or "") for r in rows]

        tracks = await run_read(_top_tracks)

        if not tracks:
            logger.info("[scheduler] track-metadata warm: no recent music plays")
            return 0

        warmed = 0
        for track, artist in tracks:
            try:
                await enrich_track(track, artist)
                warmed += 1
            except Exception as e:
                log_topup_failure(logger, "[scheduler] warm track", track, e)
        logger.info("[scheduler] track-metadata warm: %d/%d tracks cached (last %dd, top %d)",
                    warmed, len(tracks), days, limit)
        return warmed
    except Exception as e:
        logger.error("[scheduler] track-metadata warm failed: %s", e)
        return 0


# Below this share of free pages a full VACUUM rewrites the file for little:
# skip it.
_VACUUM_MIN_FREE_RATIO = 0.2
# Long writers a VACUUM would stall for its whole rewrite.
_VACUUM_BUSY_FLAGS = ("enrichment_running", "music_pipeline_running",
                      "plex_sync_running", "deletion_run")


def _free_page_ratio(path: str) -> float:
    """freelist_count / page_count of one SQLite file (read-only)."""
    conn = sqlite_connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    try:
        pages = conn.execute("PRAGMA page_count").fetchone()[0] or 0
        free = conn.execute("PRAGMA freelist_count").fetchone()[0] or 0
        return free / pages if pages else 0.0
    finally:
        conn.close()


def _vacuum_sqlite_file(path: str) -> None:
    """Blocking VACUUM of one SQLite file — run it off the event loop.

    A dedicated connection, because VACUUM must NOT be in a transaction
    (isolation_level=None → autocommit mode). The 60 s wait (longer than
    the app's 15 s busy timeout, on purpose): a request may hold the write
    lock at the moment VACUUM starts, and the default 5 s would give up on
    the weekly pass."""
    import sqlite3
    conn = sqlite_connect(path, isolation_level=None, timeout=60)
    try:
        # incremental_vacuum reclaims pages from the freelist when
        # auto_vacuum is enabled. Harmless when not.
        try:
            conn.execute("PRAGMA incremental_vacuum;")
        except sqlite3.OperationalError:
            pass
        conn.execute("VACUUM;")
        # Refresh query optimiser stats after page reorg.
        try:
            conn.execute("PRAGMA optimize;")
        except sqlite3.OperationalError:
            pass
    finally:
        conn.close()


async def job_db_vacuum():
    """
    Pass 15b: weekly off-hours SQLite VACUUM.

    SQLite reclaims free pages only when VACUUM runs explicitly. Without
    this, the file grows even when row counts stay flat (taste-vector
    rebuilds, metadata cache churn, watch-history rotation all leave
    tombstoned pages behind). NEVER deletes data — only reclaims free
    space.

    Targets: data/curatarr.db (main app DB), the api_cache file
    (settings.ENRICHMENT_CACHE) and the lyrics / Plex-music index
    (lyrics.LYRICS_DB_PATH). Each file is vacuumed independently with
    its own connection so a failure on one doesn't block the other.

    Logs old vs new file size per DB so the impact is visible.

    The VACUUM itself runs in a worker thread: it rewrites the whole file
    (minutes on a large DB), and run inline it froze every request, the
    Activity stream and every other job for as long as it took. Returns
    False when a file failed, so the task stays due.
    """
    import os
    from src.services.task_monitor import task_monitor
    from src.config import settings as _s

    logger.info("[scheduler] Starting weekly DB vacuum")
    task = task_monitor.create(name=spec("job.db_vacuum"), category="maintenance")
    task_monitor.start(task)

    targets = []
    # Main app DB
    main_path = getattr(_s, "DATABASE_URL", "").replace("sqlite:///", "")
    if main_path and os.path.exists(main_path):
        targets.append(("curatarr.db", main_path))
    # Metadata cache DB
    cache_path = str(getattr(_s, "ENRICHMENT_CACHE", "")) or ""
    if cache_path and os.path.exists(cache_path):
        targets.append(("metadata.db", cache_path))
    # Lyrics / Plex-music index: its walker deletes and rewrites rows daily.
    # Next to the cache file, as lyrics.py places it — resolved now, not at
    # that module's import, so a relocated cache takes the index with it.
    from src.services.lyrics import LYRICS_DB_PATH
    lyrics_path = os.path.join(os.path.dirname(cache_path), LYRICS_DB_PATH.name) if cache_path else ""
    if lyrics_path and os.path.exists(lyrics_path):
        targets.append((LYRICS_DB_PATH.name, lyrics_path))

    if not targets:
        task_monitor.skip(task, spec("task.vacuum.none"))
        return

    # A VACUUM holds the write lock for the whole rewrite: every writer that
    # comes along waits up to the busy timeout and then fails. Not while a
    # long job is writing - the task stays due and the next tick tries again.
    from src.database.runner import run_read
    from src.services.app_state import get_state

    def _busy_flags():
        return [k for k in _VACUUM_BUSY_FLAGS if get_state(k) == "1"]

    busy = await run_read(_busy_flags)
    if busy:
        task_monitor.skip(task, spec("task.vacuum.postponed", jobs=", ".join(busy)))
        logger.info("[scheduler] vacuum postponed: %s running", ", ".join(busy))
        return False

    summary_lines = []
    failed = False
    for label, path in targets:
        try:
            ratio = await asyncio.to_thread(_free_page_ratio, path)
            if ratio < _VACUUM_MIN_FREE_RATIO:
                said = spec("task.vacuum.line_skip", file=label, ratio=f"{ratio:.0%}")
                summary_lines.append(said)
                logger.info("[scheduler] vacuum skipped %s", word(said, "en"))
                continue
            size_before = os.path.getsize(path)
            await asyncio.to_thread(_vacuum_sqlite_file, path)
            size_after = os.path.getsize(path)
            saved_mb = (size_before - size_after) / (1024 * 1024)
            said = spec("task.vacuum.line_done", file=label,
                        before=f"{size_before/1024/1024:.1f}", after=f"{size_after/1024/1024:.1f}",
                        saved=f"{saved_mb:+.1f}")
            summary_lines.append(said)
            logger.info("[scheduler] vacuum %s", word(said, "en"))
        except Exception as e:
            said = spec("task.vacuum.line_failed", file=label, error=f"{type(e).__name__}: {e}")
            summary_lines.append(said)
            logger.warning("[scheduler] %s", word(said, "en"))
            failed = True

    # One line per file, " | " between them (a list is sentences in a row).
    joined = [part for i, line in enumerate(summary_lines) for part in ((["|"] if i else []) + [line])]
    if failed:
        task_monitor.error(task, joined)
        return False
    task_monitor.done(task, joined)


def _snapshot_sqlite(db_path: str, dest: str) -> bool:
    """Blocking online backup of *db_path* into *dest*, then a quick_check of
    the copy. True when the snapshot is sound. Runs in a worker thread —
    ``backup()`` in one step copies every page before returning."""
    # Online backup: page-by-page snapshot of the live DB (handles WAL).
    src = sqlite_connect(db_path, timeout=60)
    dst = sqlite_connect(dest)
    try:
        with dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()

    # A backup that fails integrity_check is worse than none — verify it.
    chk = sqlite_connect(dest)
    try:
        return (chk.execute("PRAGMA quick_check(1)").fetchone() or ["?"])[0] == "ok"
    finally:
        chk.close()


# Secrets a backup must not carry. Users' Plex tokens are refreshed at every
# sign-in, so a restored database asks each member to sign in once; the
# server's own token lives in .env, never in the database. Plex keeps its
# token out of its database backups the same way.
_SECRET_COLUMNS = (("users", "plex_token"),)
# Whole tables of sign-in tokens. Their columns are NOT NULL, so blanking
# them raised IntegrityError and failed every nightly backup of a database
# that still held a row; a restored session is useless anyway (sign in again).
_SECRET_TABLES = ("sessions",)
# app_state rows that are credentials. The Jellyfin webhook secret: without
# it the route is off, and the admin's next look at the setup card makes a
# new one to paste into the plugin.
_SECRET_STATE_KEYS = ("jellyfin_hook_secret",)


def _strip_secrets(dest: str) -> bool:
    """Blank the token columns, empty the session tables and drop the secret app_state rows in a
    backup copy, overwriting the old bytes (secure_delete), and leave it one
    file (out of WAL mode). True when the copy still checks."""
    con = sqlite_connect(dest)
    try:
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("PRAGMA secure_delete=ON")
        tables = {t for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, col in _SECRET_COLUMNS:
            if table in tables and col in {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}:  # nosec B608 - literals above
                con.execute(f'UPDATE "{table}" SET "{col}" = NULL WHERE "{col}" IS NOT NULL')  # nosec B608 - literals above
        for table in _SECRET_TABLES:
            if table in tables:
                con.execute(f'DELETE FROM "{table}"')  # nosec B608 - literals above
        if "app_state" in tables:
            con.executemany("DELETE FROM app_state WHERE key = ?", [(k,) for k in _SECRET_STATE_KEYS])
        con.commit()
        return (con.execute("PRAGMA quick_check(1)").fetchone() or ["?"])[0] == "ok"
    finally:
        con.close()


def _free_bytes(path: str) -> int:
    import shutil
    return shutil.disk_usage(path).free


def _prune_snapshots(bdir: str, keep: int, prefix: str = "curatarr") -> int:
    """Keep the newest *keep* daily snapshots (names sort by their UTC
    stamp); returns how many were removed."""
    import glob
    import os
    snaps = sorted(glob.glob(os.path.join(bdir, f"{prefix}_*.db")))
    dropped = 0
    for old in snaps[:-keep] if keep > 0 else snaps:
        try:
            os.remove(old)
            dropped += 1
        except OSError:
            pass
    return dropped


async def job_db_backup():
    """
    Daily consistent SQLite backup of the main app DB.

    Uses SQLite's online backup API — safe on a live WAL-mode DB: it copies a
    transactionally-consistent snapshot while the app keeps running, with none
    of the half-synced-WAL corruption a raw file copy (or Syncthing) invites.
    The snapshot is integrity-checked before it is kept, and the last N backups
    are rotated. Backups live in data/backups/ (Syncthing-excluded with the
    rest of data/) — a real restore point against a corrupt live DB, the gap
    that turned a corrupt ``-wal`` into a scare with no fallback.

    The copy and the check run in a worker thread (both read the whole
    file; inline they froze the app for the duration). Returns False on
    failure so the custodian retries next tick instead of stamping a day
    without a backup as done.
    """
    import os
    import glob
    from datetime import datetime
    from src.services.task_monitor import task_monitor
    from src.config import settings as _s

    KEEP = 7

    logger.info("[scheduler] Starting daily DB backup")
    task = task_monitor.create(name=spec("job.db_backup"), category="maintenance")
    task_monitor.start(task)

    db_path = getattr(_s, "DATABASE_URL", "").replace("sqlite:///", "")
    if not db_path or not os.path.exists(db_path):
        task_monitor.skip(task, spec("task.backup.none"))
        return

    bdir = os.path.join(os.path.dirname(db_path), "backups")
    os.makedirs(bdir, exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    dest = os.path.join(bdir, f"curatarr_{stamp}.db")

    # The snapshot lands on the live database's volume. Written onto a
    # nearly full disk it takes the last free space the live DB needs for
    # its WAL and the vacuum's rewrite, so it needs room for itself plus as
    # much again. Short of that, the oldest snapshot makes way first (the
    # rotation below would drop it anyway); still short, no backup today.
    need = 2 * os.path.getsize(db_path)
    if _free_bytes(bdir) < need:
        _prune_snapshots(bdir, KEEP - 1)
    if _free_bytes(bdir) < need:
        said = spec("task.backup.no_room", free=num(_free_bytes(bdir) // (1024 * 1024)),
                    need=num(need // (1024 * 1024)))
        task_monitor.error(task, said)
        logger.error("[backup] %s", word(said, "en"))
        return False

    try:
        ok = await asyncio.to_thread(_snapshot_sqlite, db_path, dest)
        if ok:
            ok = await asyncio.to_thread(_strip_secrets, dest)
        if ok:
            from src.database.connection import backup_modes
            try:
                os.chmod(dest, backup_modes()[0])
            except OSError as e:
                logger.debug("[backup] could not set the mode of %s: %s", dest, e)
        if not ok:
            os.remove(dest)
            task_monitor.error(task, spec("task.backup.bad_snapshot"))
            logger.warning("[backup] snapshot failed integrity check — discarded")
            return False

        # Rotate: keep the newest KEEP snapshots, drop older ones.
        snaps = sorted(glob.glob(os.path.join(bdir, "curatarr_*.db")))
        dropped = _prune_snapshots(bdir, KEEP)
        try:
            from pathlib import Path
            from src.services.media_server.rebind import prune_restore_points
            await asyncio.to_thread(prune_restore_points, Path(bdir))
        except Exception as e:  # noqa: BLE001 - the night's backup stands; retried tomorrow
            logger.warning("[backup] switch restore points not pruned: %s", e)

        from src.services import score_log
        await asyncio.to_thread(score_log.backup, bdir, stamp, KEEP)

        size_mb = os.path.getsize(dest) / (1024 * 1024)
        said = [spec("task.backup.done", file=os.path.basename(dest), size=f"{size_mb:.1f}",
                     kept=min(len(snaps), KEEP), dropped=dropped)]
        # The caches and the vector store beside it, when the operator asked
        # for them (BACKUP_CACHES): one snapshot, the newest. Its failure never
        # fails this backup.
        from src.services.cache_snapshot import snapshot_caches
        cache_note = await snapshot_caches(bdir)
        if cache_note:
            said += ["·", cache_note]
        summary = word(said, "en")
        task_monitor.done(task, said)
        logger.info("[scheduler] DB backup OK: %s", summary)
    except Exception as e:
        try:
            if os.path.exists(dest):
                os.remove(dest)   # never leave a half-written snapshot behind
        except OSError:
            pass
        task_monitor.error(task, f"{type(e).__name__}: {e}")
        logger.error("[backup] DB backup failed: %s: %s", type(e).__name__, e)
        return False


def _attach_rec_ids(recs: list, arr_lib: list, category: str) -> None:
    """Match each LIBRARY-lane rec back to the arr candidate that produced it
    and attach tmdb/tvdb/year plus the REAL Plex ratingKey (via
    MediaTechProfile → MediaIdentity). The LLM occasionally reformats
    punctuation, so exact title match gets a normalized fallback. Items the
    resolver can't place keep NULL — the playlist push skips them and logs.

    NOTE: the arr items' own "plex_rating_key" field is the SYNTHETIC
    "radarr:{id}" ChromaDB doc key — never write it into the rec row; the
    real key lands under ``plex_rating_key_real``."""
    from src.services.library_memory import normalize_title
    from src.database.connection import get_db_session
    from src.database.models import MediaTechProfile, MediaIdentity

    by_title = {(i.get("title") or ""): i for i in arr_lib}
    by_norm = {normalize_title(i.get("title") or ""): i for i in arr_lib}
    matched = []
    for rec in recs:
        t = rec.get("title") or ""
        item = by_title.get(t) or by_norm.get(normalize_title(t))
        if not item:
            continue
        rec["tmdb_id"] = item.get("tmdb_id")
        rec["tvdb_id"] = item.get("tvdb_id")
        rec["year"] = item.get("year")
        matched.append(rec)

    if not matched:
        return
    # Resolve real Plex ratingKeys in ONE session: tmdb → tvdb → normalized
    # title against MediaTechProfile (whole-library sweep incl. unwatched),
    # then MediaIdentity as the watched-items fallback for retitled entries.
    try:
        with get_db_session() as db:
            mt_types = ["show", "anime"] if category in ("show", "anime") else [category]
            profs = db.query(
                MediaTechProfile.plex_rating_key, MediaTechProfile.tmdb_id,
                MediaTechProfile.tvdb_id, MediaTechProfile.title,
            ).filter(MediaTechProfile.media_type.in_(mt_types)).all()
            idents = db.query(
                MediaIdentity.plex_rating_key, MediaIdentity.tmdb_id,
                MediaIdentity.tvdb_id, MediaIdentity.title,
            ).filter(MediaIdentity.media_type.in_(mt_types)).all()
        by_tmdb, by_tvdb, by_ntitle = {}, {}, {}
        for rows in (idents, profs):   # profs written last → take precedence
            for key, tmdb, tvdb, title in rows:
                if tmdb:
                    by_tmdb[tmdb] = key
                if tvdb:
                    by_tvdb[tvdb] = key
                if title:
                    by_ntitle[normalize_title(title)] = key
        unresolved = []
        for rec in matched:
            key = (by_tmdb.get(rec.get("tmdb_id"))
                   or by_tvdb.get(rec.get("tvdb_id"))
                   or by_ntitle.get(normalize_title(rec.get("title") or "")))
            if key:
                rec["plex_rating_key_real"] = str(key)
            else:
                unresolved.append(rec.get("title"))
        if unresolved:
            logger.info("[scheduler] %d/%d library recs without a Plex ratingKey "
                        "(playlist push will skip): %s", len(unresolved),
                        len(matched), ", ".join(unresolved[:4]))
    except Exception as e:
        logger.warning("[scheduler] plex-key resolution failed: %s", e)


def _write_rec_lane(user_id: int, cat: str, lane: str, recs: list) -> None:
    """Replace one cached lane: a short, await-free transaction."""
    from src.database.connection import get_db_session
    from src.database.models import CachedRecommendation
    with get_db_session() as db:
        db.query(CachedRecommendation).filter(
            CachedRecommendation.user_id == user_id,
            CachedRecommendation.category == cat,
            CachedRecommendation.lane == lane,
        ).delete()
        for rec in recs:
            db.add(CachedRecommendation(
                user_id=user_id,
                category=cat,
                lane=lane,
                title=rec.get("title", ""),
                reason=rec.get("reason") or rec.get("pitch", ""),
                confidence=rec.get("confidence", 0.7),
                genres=rec.get("genres", ""),
                poster_url=rec.get("poster_url"),
                synopsis=rec.get("synopsis"),
                tmdb_id=rec.get("tmdb_id"),
                tvdb_id=rec.get("tvdb_id"),
                year=rec.get("year"),
                plex_rating_key=rec.get("plex_rating_key_real"),
                score_factors=(json.dumps(rec["score_factors"])
                               if rec.get("score_factors") else None),
                cached_at=datetime.utcnow(),
            ))
        db.commit()


REC_CATEGORIES = ("movie", "show", "anime", "music")


async def _cache_recommendations(user_id: int, only: list = None):
    """Pre-generate and store BOTH recommendation lanes for every category
    (or those in ``only``):
    'library' (owned but unwatched — watch from your shelf) and 'discovery'
    (not owned, taste-fit — worth acquiring). Each lane is cached independently,
    so refreshing or emptying one never wipes the other."""
    task = None
    try:
        from src.services.recommendations_engine import (
            generate_recommendations, score_arr_items,
        )
        from src.services.deletion_candidates import fetch_arr_unwatched
        from src.services.film_order import library_order
        from src.services.library_memory import OwnedUnread
        from src.services.rec_art import fetch_rec_art
        from src.database.connection import get_db_session
        from src.database.models import User
        from src.services.app_state import set_state
        from src.services.task_monitor import task_monitor
        from src.database.runner import run_read, run_write

        categories = [c for c in REC_CATEGORIES if not only or c in only]
        total = 0

        # Activity card — this is minutes of curator work (2 lanes × 4
        # categories, LLM + TMDB each) that used to run with NO trace in the
        # UI, most visibly right after app start when the cache is empty.
        # task_id per user: a rerun replaces the old card instead of stacking.
        def _uname():
            with get_db_session() as db:
                _u = db.query(User).filter(User.id == user_id).first()
                return _u.plex_username if _u else f"user {user_id}"

        uname = await run_read(_uname)
        task = task_monitor.create(
            name=spec("task.recs.name", user=uname), category="recs",
            total=len(categories) * 2, task_id=f"recs-cache-{user_id}")
        task_monitor.start(task)
        lanes_done = 0

        for cat in categories:
            # Cancel (the user's own, POST /api/tasks/{id}/cancel): stop at
            # the next lane; what is cached so far stays.
            if task.cancelled:
                break
            # DISCOVERY runs on taste alone (no pool). LIBRARY needs an
            # owned-but-unwatched, taste-scored candidate pool — build it once.
            lane_inputs = [("discovery", None)]
            task_monitor.update(task, message=spec("task.recs.pool", cat=cat_name(cat)))
            try:
                unwatched = await fetch_arr_unwatched(user_id, cat)
                if unwatched:
                    ranked = await score_arr_items(user_id, cat, unwatched, top_n=len(unwatched))
                    taste_pool = ranked[:50]
                    lane_inputs.append(("library", await library_order(cat, ranked, 50)))
            except Exception as e:
                logger.warning("[scheduler] %s library-pool build failed: %s", cat, e)
            if len(lane_inputs) == 1:
                # No library lane for this category — shrink the card total so
                # the progress bar still ends at 100%.
                task_monitor.update(task, total=max(task.total - 1, 1))

            for lane, arr_lib in lane_inputs:
                if task.cancelled:
                    break
                lanes_done += 1
                task_monitor.update(task, processed=lanes_done,
                                    message=spec("task.recs.generating", cat=cat_name(cat), lane=lane))
                try:
                    recs = await generate_recommendations(
                        user_id=user_id, category=cat, limit=10, arr_library=arr_lib,
                    )
                    if not recs:
                        continue

                    # Posters/synopses are network calls — do them BEFORE opening
                    # the write transaction. fetch_tmdb awaited while holding
                    # SQLite's single write lock starved every other writer past
                    # the 60s busy_timeout → the "database is locked" cascade.
                    for rec in recs:
                        try:
                            rec["poster_url"], rec["synopsis"] = await fetch_rec_art(
                                rec.get("title", ""), cat, rec.get("year"))
                        except Exception as e:
                            from src.services.enrichment_state import log_topup_failure
                            log_topup_failure(logger, "[recs] poster", rec.get("title", ""), e)
                            rec["poster_url"] = None
                            rec["synopsis"] = None

                    # LIBRARY lane: attach resolving ids (tmdb/tvdb/year from
                    # the arr candidate that produced the rec) + the REAL Plex
                    # ratingKey — the "Curatarr Recommended" playlist push and
                    # the watched-a-rec follow-up both key on them. Discovery
                    # recs own nothing → columns stay NULL.
                    if arr_lib:
                        await run_read(_attach_rec_ids, recs, arr_lib, cat)

                    # Lane-scoped write — short, await-free transaction.
                    await run_write(_write_rec_lane, user_id, cat, lane, recs)
                    from src.services import score_log
                    await asyncio.to_thread(score_log.log_recs, user_id, cat, lane, recs, arr_lib)
                    total += len(recs)
                    logger.info("[scheduler] Cached %d recs for %s/%s", len(recs), cat, lane)
                    task_monitor.update(task, message=spec("task.recs.cached", cat=cat_name(cat), lane=lane,
                                                           n=len(recs)))

                except OwnedUnread:
                    # The stored lane stays; sync_health counts the arr's failure.
                    logger.warning("[scheduler] %s/%s: owned titles unread — the stored picks stay", cat, lane)
                    task_monitor.update(task, message=spec("task.recs.owned_unread", cat=cat_name(cat)),
                                        level="warn")
                except Exception as e:
                    logger.warning("[scheduler] Rec cache failed for %s/%s: %s", cat, lane, e)
                    task_monitor.update(task, message=spec("task.recs.lane_failed", cat=cat_name(cat),
                                                           lane=lane, error=str(e)), level="warn")

            # "Because you watched A, B and C" (services/because_recs): from
            # the same unwatched pool, near three recent titles; "Rediscover"
            # (services/rediscover_recs): owned titles loved two years ago and
            # more. Both written even when empty, so a lane about last month's
            # viewing does not stay; without a listing from the arr, neither is.
            extra_lanes = []
            if task.cancelled:
                break
            if cat != "music":
                from src.services.deletion_candidates import fetch_arr_candidates, listing_unread
                from src.services.because_recs import because_recs
                from src.services.rediscover_recs import rediscover_recs
                try:
                    owned_all = await fetch_arr_candidates(cat) or []
                    if not owned_all and listing_unread(cat):
                        owned_all = None      # no answer is not an empty library
                except Exception as e:
                    logger.warning("[scheduler] %s owned items unreadable: %s", cat, e)
                    owned_all = None
                if owned_all is not None:
                    if lane_inputs[-1][0] == "library":
                        extra_lanes.append(("because", taste_pool,
                                            lambda: because_recs(user_id, cat, taste_pool, owned_all)))
                    extra_lanes.append(("rediscover", owned_all,
                                        lambda: rediscover_recs(user_id, cat, owned_all)))
            for lane_name, id_pool, build in extra_lanes:
                try:
                    task_monitor.update(task, message=spec("task.recs.lane", cat=cat_name(cat), lane=lane_name))
                    recs = await build()
                    unwatched_pool = id_pool
                    for rec in recs:
                        try:
                            rec["poster_url"], rec["synopsis"] = await fetch_rec_art(
                                rec.get("title", ""), cat, rec.get("year"))
                        except Exception as e:
                            from src.services.enrichment_state import log_topup_failure
                            log_topup_failure(logger, "[recs] poster", rec.get("title", ""), e)
                            rec["poster_url"] = rec["synopsis"] = None
                    if recs:
                        await run_read(_attach_rec_ids, recs, unwatched_pool, cat)
                    await run_write(_write_rec_lane, user_id, cat, lane_name, recs)
                    from src.services import score_log
                    await asyncio.to_thread(score_log.log_recs, user_id, cat, lane_name, recs, None)
                    total += len(recs)
                except Exception as e:
                    logger.warning("[scheduler] Rec cache failed for %s/%s: %s", cat, lane_name, e)

        await run_write(set_state, "recs_cached_at", datetime.utcnow().isoformat())
        logger.info("[scheduler] Recommendations cached: %d total", total)
        task_monitor.done(task, spec("task.recs.done", n=total, count=num(total)))

    except Exception as e:
        logger.error("[scheduler] Recommendation caching failed: %s", e)
        if task is not None:
            from src.services.task_monitor import task_monitor
            task_monitor.error(task, str(e))


# ── Pass 16o: keep Library Manager arr cache warm ────────────────────────────
async def job_model_update_check():
    """Daily: compare the running weights of every bake with the registry.
    Returns False on failure so _tracked retries at the next start."""
    try:
        from src.services.model_updates import check_updates
        rows = await check_updates()
        pending = [r["base"] for r in rows if r["status"] == "update"]
        if pending:
            logger.info("[model updates] new weights on the registry for: %s", ", ".join(pending))
        return True
    except Exception as e:
        logger.warning("[model updates] check failed: %s", e)
        return False


async def job_arr_cache_refresh():
    """
    Periodic background refresh for the Library Manager arr cache.

    Pre-warm at startup loads the L2 (DB) cache into L1 and triggers one
    initial refresh — but if Lidarr was down at boot, the L1 entry stays
    stale until a user opens the Lidarr tab. This job keeps trying every
    30 minutes so the cache catches a recovery window even when nobody's
    clicking.

    Per-arr error isolation — a hung Lidarr doesn't block Sonarr/Radarr
    refreshes. No task_monitor entry: this is a quiet background cycle,
    not user-facing work.
    """
    from src.config import settings as _s
    from src.routers.library import _fetch_arr_library

    pairs = (
        ("sonarr", _s.SONARR_URL, _s.SONARR_API_KEY),
        ("radarr", _s.RADARR_URL, _s.RADARR_API_KEY),
        ("lidarr", _s.LIDARR_URL, _s.LIDARR_API_KEY),
    )
    succeeded = 0
    failed    = 0
    for svc, url, key in pairs:
        if not url or not key:
            continue
        try:
            await _fetch_arr_library(svc, force_refresh=True)
            succeeded += 1
        except Exception as e:
            # _fetch_arr_library raises HTTPException only when there's
            # no cache to fall back on; with stale cache it returns
            # gracefully. Either way we just log and move on.
            failed += 1
            logger.info("[scheduler] arr cache refresh: %s skipped (%s)", svc, e)
    if succeeded or failed:
        logger.info(
            "[scheduler] arr cache refresh done — %d refreshed, %d skipped",
            succeeded, failed,
        )
