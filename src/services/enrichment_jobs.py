"""
Curatarr - Enrichment background jobs

The small jobs the enrichment page starts besides a run: the OMDb bulk
backfill, the embedding migration, the archive backfill per source and the
re-summarise of stale-version summaries. Their run guards live here, once;
the routes that start and stop them stay in routers/enrichment.
"""

import asyncio
import logging

from src.database.connection import get_db_session
from src.database.models import EnrichmentStatus
from src.database.runner import run_write
from src.services.app_state import set_state
from src.services.enrichment_pipeline import _run_enrichment
from src.services.i18n import num, spec

logger = logging.getLogger(__name__)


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
        task_monitor.done(task, spec("task.backfill.failed", source=label, error=str(e)))
    finally:
        # Only the owner clears the flag — a stopped worker finishing after a
        # restart must not unregister its successor.
        if _backfill_running.get(source) is token:
            del _backfill_running[source]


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
