"""The small enrichment jobs: the OMDb backfill, the embedding migration, the
archive backfill per source and the re-summarise of stale summaries.

Pinned through the runners themselves and the routes that start and stop
them, on the real app database, with only the work they hand off stubbed
(the OMDb scan, the migration, the source walker, the stale-summary scan and
the enrichment run): the task card each one leaves, the run guard cleared
whatever happens, the backfill's run token (a stopped worker never
unregisters its successor), the requeue of stale status rows, and the
enrichment lock a failed requeue gives back.

    python tests/test_enrichment_jobs.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

from fastapi import BackgroundTasks, HTTPException

from src.database.connection import get_db_session
from src.database.models import ArrEnrichmentStatus, EnrichmentStatus
from src.services import app_state

app_db()

from src.routers import enrichment as en  # noqa: E402
from src.services import archive_backfill as ab  # noqa: E402
from src.services import embedding_migration as em  # noqa: E402
from src.services import enrichment_jobs as jobs  # noqa: E402
from src.services import media_enricher as me  # noqa: E402
from src.services.i18n import num, spec  # noqa: E402
from src.services.task_monitor import TaskStatus, task_monitor  # noqa: E402


def run(coro):
    return asyncio.run(coro)


def last_card():
    # Cards made within one clock tick share a created_at; insertion order breaks the tie.
    return max(enumerate(task_monitor._tasks.values()), key=lambda p: (p[1].created_at, p[0]))[1]


def refused(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except HTTPException as e:
        return e.status_code, getattr(e, "key", None)
    return None


async def arefused(coro):
    try:
        await coro
    except HTTPException as e:
        return e.status_code, getattr(e, "key", None)
    return None


# ── OMDb backfill ────────────────────────────────────────────────────────────

_orig_omdb = me.run_omdb_backfill
seen = {}


async def _omdb_ok(task=None):
    seen["task"] = task
    return {"enriched": 3, "candidates": 5}


async def _omdb_boom(task=None):
    raise RuntimeError("quota gone")

try:
    me.run_omdb_backfill = _omdb_ok
    jobs._omdb_backfill_running = True
    run(en._run_omdb_backfill_bg())
    t = last_card()
    check("OMDb backfill: its card, named and finished with the counts",
          t.category == "enrichment" and t.name_i18n == spec("task.omdb.name")
          and t.status == TaskStatus.DONE
          and t.summary_i18n == spec("task.omdb.done", done=num(3), total=num(5)),
          (t.name_i18n, t.status, t.summary_i18n))
    check("...the scan reports into that card", seen.get("task") is t)
    check("...and the run guard is down again", jobs._omdb_backfill_running is False)

    me.run_omdb_backfill = _omdb_boom
    jobs._omdb_backfill_running = True
    run(en._run_omdb_backfill_bg())
    t = last_card()
    check("a failed OMDb backfill says why on its card",
          t.summary_i18n == spec("task.omdb.failed", error="quota gone"), t.summary_i18n)
    check("...and still lowers the guard", jobs._omdb_backfill_running is False)
finally:
    me.run_omdb_backfill = _orig_omdb
    jobs._omdb_backfill_running = False

bt = BackgroundTasks()
check("starting the OMDb backfill raises the guard and queues the runner",
      en.start_omdb_backfill(bt, user=None) == {"status": "started"}
      and jobs._omdb_backfill_running is True
      and [x.func for x in bt.tasks] == [en._run_omdb_backfill_bg])
check("...a second start while it runs: 409",
      refused(en.start_omdb_backfill, BackgroundTasks(), user=None) == (409, "err.enrich.omdb_running"))
jobs._omdb_backfill_running = False


# ── embedding migration ─────────────────────────────────────────────────────

_orig_mig, _orig_target, _orig_rollback = (
    em.run_embedding_migration, em.target_profile, em.rollback_embedding_migration)
mig = {}


async def _migrate(task, model):
    mig["args"] = (task, model)
    r = mig["result"]
    if isinstance(r, Exception):
        raise r
    return r

_OK = {"ok": True, "docs": 10, "phrases": 40, "failed": 1, "eval_rate": 0.9,
       "db_vectors": 7, "users_rebuilt": 2, "model": "new-embed"}
try:
    em.run_embedding_migration = _migrate
    for label, result, want in [
        ("flipped", _OK, spec("task.emb_migration.done", docs=num(10), phrases=num(40), failed=num(1),
                              rate="90%", vectors=num(7), users=num(2), model="new-embed")),
        ("not flipped", {"ok": False, "reason": "eval_gate"},
         spec("task.emb_migration.not_flipped", result=str({"ok": False, "reason": "eval_gate"}))),
        ("failed", RuntimeError("disk full"), spec("task.emb_migration.failed", error="disk full")),
    ]:
        mig["result"] = result
        jobs._emb_migration_running = True
        run(en._run_embedding_migration_bg("new-embed"))
        t = last_card()
        check(f"embedding migration {label}: its card and summary",
              t.name_i18n == spec("task.emb_migration.name", model="new-embed")
              and t.category == "enrichment" and t.summary_i18n == want
              and mig["args"] == (t, "new-embed"), (t.name_i18n, t.summary_i18n))
        check(f"...{label}: the guard is down again", jobs._emb_migration_running is False)

    async def _rolled():
        return {"ok": True}
    em.rollback_embedding_migration = _rolled
    em.target_profile = lambda model: None
    check("migrating to a model without a profile: 400, the guard untouched",
          run(arefused(en.start_embedding_migration(en.EmbeddingMigrationRequest(model="x"), user=None)))
          == (400, "err.enrich.no_profile") and jobs._emb_migration_running is False)
    em.target_profile = lambda model: object()
    jobs._emb_migration_running = True
    check("...a second migration while one runs: 409",
          run(arefused(en.start_embedding_migration(en.EmbeddingMigrationRequest(model="x"), user=None)))
          == (409, "err.enrich.migration_running"))
    check("...and no rollback while it runs",
          run(arefused(en.rollback_embedding(user=None))) == (409, "err.enrich.migration_busy"))
    jobs._emb_migration_running = False
    check("idle: the rollback goes through", run(en.rollback_embedding(user=None)) == {"ok": True})
finally:
    em.run_embedding_migration, em.target_profile, em.rollback_embedding_migration = (
        _orig_mig, _orig_target, _orig_rollback)
    jobs._emb_migration_running = False


# ── archive backfill: the run token ─────────────────────────────────────────

_SRC = next(iter(ab.SOURCES))
_orig_run_source = ab.run_source
walk = {}


async def _walk(source, *, task=None, should_stop=None):
    walk["stop_before"] = should_stop()
    walk["task"] = task
    if walk.get("restart"):
        jobs._backfill_running[source] = walk["restart"]     # stop + quick restart mid-walk
    walk["stop_after"] = should_stop()
    if walk.get("boom"):
        raise RuntimeError("archive down")
    return {"added": 4, "visited": 9}

try:
    ab.run_source = _walk
    label = spec(f"kb.source.{_SRC}.label")
    bt = BackgroundTasks()
    check("starting a backfill registers its run token and queues the walker",
          en.start_backfill(_SRC, bt, user=None) == {"status": "started", "source": _SRC}
          and _SRC in jobs._backfill_running and bt.tasks[0].func is en._run_backfill_bg
          and bt.tasks[0].args == (_SRC, jobs._backfill_running[_SRC]))
    check("...a second start of that source: 409",
          refused(en.start_backfill, _SRC, BackgroundTasks(), user=None) == (409, "err.enrich.backfill_running"))
    check("...an unknown source: 404",
          refused(en.start_backfill, "nope", BackgroundTasks(), user=None) == (404, "err.enrich.unknown_source"))
    run(bt.tasks[0].func(*bt.tasks[0].args))
    t = last_card()
    check("the owner walks to the end: its card, its counts, the token released",
          walk["stop_before"] is False and walk["stop_after"] is False and walk["task"] is t
          and t.name_i18n == spec("task.backfill.name", source=label)
          and t.summary_i18n == spec("task.backfill.done", source=label, added=num(4), titles=num(9))
          and _SRC not in jobs._backfill_running, (t.name_i18n, t.summary_i18n))

    old, new = object(), object()
    jobs._backfill_running[_SRC] = old
    walk["restart"] = new
    run(en._run_backfill_bg(_SRC, old))
    check("a worker whose source was restarted under it is told to stop...", walk["stop_after"] is True)
    check("...and leaves its successor registered", jobs._backfill_running.get(_SRC) is new)
    jobs._backfill_running.clear()

    walk.update(restart=None, boom=True)
    jobs._backfill_running[_SRC] = old
    run(en._run_backfill_bg(_SRC, old))
    t = last_card()
    check("a failed walk: '<source> failed: <why>' on its card, the token released",
          t.summary == f"{label} failed: archive down" and _SRC not in jobs._backfill_running, t.summary)

    jobs._backfill_running[_SRC] = old
    check("stop asks the running walker to stop",
          en.stop_backfill(_SRC, user=None) == {"status": "stopping", "source": _SRC}
          and _SRC not in jobs._backfill_running)
    check("...and stopping a source that does not run is harmless",
          en.stop_backfill(_SRC, user=None) == {"status": "stopping", "source": _SRC})
finally:
    ab.run_source = _orig_run_source
    jobs._backfill_running.clear()


# ── re-summarise: the requeue and the run it hands over to ──────────────────

with get_db_session() as db:
    for prk in ("radarr:5", "plex-7", "sonarr:8"):
        db.add(EnrichmentStatus(plex_rating_key=prk, title=prk, media_category="movie", enriched=True))
    db.add(ArrEnrichmentStatus(service="radarr", arr_id=5, category="movie", title="R5", enriched=True))
    db.add(ArrEnrichmentStatus(service="sonarr", arr_id=8, category="show", title="S8", enriched=True))
    db.add(ArrEnrichmentStatus(service="lidarr", arr_id=9, category="music", title="L9", enriched=True))
    db.commit()

stale = [("k1", "radarr:5", "R5"), ("k2", "plex-7", "P7"), ("k3", None, "none"),
         ("k4", "lidarr:9", "no status row"), ("k5", "", "empty")]
n = en._requeue_stale_summaries(stale)
with get_db_session() as db:
    es = {r.plex_rating_key: (r.enriched, r.enriched_at, r.error) for r in db.query(EnrichmentStatus).all()}
    arr = {(r.service, r.arr_id): r.enriched for r in db.query(ArrEnrichmentStatus).all()}
check("the requeue counts only the status rows it flipped",
      n == 2, n)
check("...flips those back to not enriched, clearing time and error",
      es == {"radarr:5": (False, None, None), "plex-7": (False, None, None),
             "sonarr:8": (True, None, None)}, es)
check("...and the *arr mirror of an arr key too, even without a status row",
      arr == {("radarr", 5): False, ("sonarr", 8): True, ("lidarr", 9): False}, arr)

_orig_stale, _orig_run = ab.stale_summaries, jobs._run_enrichment
calls = []


async def _fake_run(*args):
    calls.append((args, set(jobs._resummarising)))

try:
    ab.stale_summaries = lambda cat: [(f"{cat}-k", None, cat)]
    jobs._run_enrichment = _fake_run
    run(en._run_resummarise("movie", 1))
    check("one category: requeued, then one enrichment run over it, both sources, no limit, no force",
          calls == [((1, ["movie"], "both", None, False), {"movie"})], calls)
    check("...and the category is no longer marked as being redone", jobs._resummarising == set())
    calls.clear()
    run(en._run_resummarise(["movie", "anime"], 2))
    check("a list of categories: one run over all of them",
          calls == [((2, ["movie", "anime"], "both", None, False), {"movie", "anime"})], calls)

    def _scan_fails(cat):
        raise RuntimeError("cache locked")
    ab.stale_summaries = _scan_fails
    calls.clear()
    app_state.set_state("enrichment_running", "1")
    run(en._run_resummarise("show", 3))
    check("a failed requeue gives the enrichment lock back and runs nothing",
          calls == [] and app_state.get_state("enrichment_running") == "0"
          and jobs._resummarising == set())

    async def _run_fails(*args):
        raise RuntimeError("summarizer gone")
    ab.stale_summaries = lambda cat: []
    jobs._run_enrichment = _run_fails
    try:
        run(en._run_resummarise("show", 3))
        raised = False
    except RuntimeError:
        raised = True
    check("a failing run still unmarks its categories", raised and jobs._resummarising == set())
finally:
    ab.stale_summaries, jobs._run_enrichment = _orig_stale, _orig_run
    jobs._resummarising.clear()
    app_state.set_state("enrichment_running", "0")

check.done()
