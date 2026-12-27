"""The custodian's Activity cards, run for real.

A queue run gives every runner that does not card itself one card with a
stable id (``cust-<job_id>``), closes it as complete or partial, and puts a
failure on it — the runner's own words when it raised TaskFailed, the short
error line otherwise. Runners that take the card pass it on to the work
they wrap, which reports its progress there.

    python tests/test_custodian_cards.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

conn = app_db()

import src.services.data_custodian as dc  # noqa: E402
import src.services.scheduler as sched  # noqa: E402
from src.services.i18n import spec  # noqa: E402
from src.services.task_monitor import TaskStatus, task_monitor  # noqa: E402

task_monitor.persist = False
sched._record_job_run = lambda job_id: None
sched._job_overdue = lambda job_id, cadence_h: True
dc._gaming = lambda: False

created = {}
_create = task_monitor.create


def _recording_create(name, category, *a, **kw):
    card = _create(name, category, *a, **kw)
    created.setdefault(card.id, []).append((name, category, card))
    return card


task_monitor.create = _recording_create


# ── 1. the queue run's wrapper card ─────────────────────────────────────────

handed = {}


async def _ok(task=None):
    handed["ok"] = task
    return True


async def _more(task=None):
    return False


async def _boom(task=None):
    raise RuntimeError("upstream said no\nsecond line stays in the log")


async def _failed(task=None):
    raise dc.TaskFailed(spec("task.cust.shelves_none"))


async def _own():
    task_monitor.create(name="Own card", category="sync", task_id="own-card")
    return True


reg = [dc.Task("card_ok", "Done job", 24.0, _ok, takes_task=True),
       dc.Task("card_more", "Partial job", 24.0, _more, takes_task=True),
       dc.Task("card_boom", "Crashing job", 24.0, _boom, takes_task=True),
       dc.Task("card_failed", "Failing job", 24.0, _failed, takes_task=True),
       dc.Task("card_own", "Self-carding job", 24.0, _own, reports_own=True)]
dc._registry = lambda: reg
asyncio.run(dc._run_queue(dc.QUEUE_BACKGROUND, reg, True, False))


def _card(job_id):
    runs = created.get(f"cust-{job_id}") or [(None, None, None)]
    return runs[-1]


name, category, ok = _card("card_ok")
check("a wrapper runner gets a card with the stable id cust-<job_id>",
      ok is not None and ok.id == "cust-card_ok")
check("...in the custodian category, named by the job's key",
      category == "custodian" and name == dc.label_spec(reg[0])
      and ok.name_i18n == spec("job.card_ok", server="Plex"))
check("...and the runner is handed that same card", handed.get("ok") is ok)
check("a finished run closes its card as complete",
      ok.status == TaskStatus.DONE and not ok.partial
      and ok.logs[-1].i18n == spec("task.complete"))

_, _, more = _card("card_more")
check("a run that leaves work closes its card as partial",
      more is not None and more.status == TaskStatus.DONE and more.partial
      and more.outcome == "partial" and more.logs[-1].i18n == spec("task.partial"))

_, _, boom = _card("card_boom")
check("a crash lands on the card as the short error line",
      boom is not None and boom.status == TaskStatus.ERROR
      and boom.error == "RuntimeError: upstream said no"
      and boom.logs[-1].level == "error")

_, _, failed = _card("card_failed")
check("a TaskFailed lands on the card in the runner's own words",
      failed is not None and failed.status == TaskStatus.ERROR
      and failed.logs[-1].i18n == spec("task.cust.shelves_none"))

check("a self-carding runner gets no wrapper card",
      "cust-card_own" not in created and "own-card" in created)

asyncio.run(dc._run_queue(dc.QUEUE_BACKGROUND, reg[:1], True, False))
check("the next run replaces the card under the same id",
      len(created["cust-card_ok"]) == 2
      and len([t for t in task_monitor.get_all() if t["id"] == "cust-card_ok"]) == 1)


# ── 2. runners pass the card on to the work they wrap ───────────────────────

card = task_monitor.create(name="Runner card", category="custodian", task_id="cust-runner")
task_monitor.start(card)


def _messages(c):
    return [log.i18n for log in c.logs if log.i18n is not None]


import src.services.facet_index as fi  # noqa: E402
_seen = {}


async def _facet(task=None):
    _seen["facet"] = task
    return False


fi.run_facet_backfill = _facet
check("the facet runner passes its card to the backfill and returns its verdict",
      asyncio.run(dc._run_facet_backfill(task=card)) is False and _seen["facet"] is card)

import src.services.media_enricher as me  # noqa: E402
_omdb = []


async def _omdb_backfill(task=None, limit=None):
    _omdb.append((task, limit))
    return {"candidates": 3, "enriched": 2, "remaining": 0}


me.run_omdb_backfill = _omdb_backfill
asyncio.run(dc._run_omdb(task=card))
asyncio.run(dc._run_omdb(deep=True, task=card))
check("the OMDb runner passes its card and its budget to the backfill",
      _omdb == [(card, 2000), (card, 5000)])

import src.routers.enrichment as en  # noqa: E402
_audit = []


async def _audit_enrichments(dry_run, task=None):
    _audit.append((dry_run, task))
    return {}


en._audit_enrichments = _audit_enrichments
check("the audit runner passes its card to a real (not dry) audit",
      asyncio.run(dc._run_audit(task=card)) is True and _audit == [(False, card)])

from src.database.models import User  # noqa: E402
with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="1", plex_username="anna", is_admin=True, is_active=True),
                User(id=2, plex_user_id="2", plex_username="ben", is_admin=False, is_active=True)])
    db.commit()

import src.services.plex_playlists as pp  # noqa: E402
_pushed = []


async def _push(user):
    _pushed.append(user.plex_username)
    return {}


pp.push_user_playlists = _push
card.logs.clear()
check("the playlist push runs for every active user", asyncio.run(dc._run_playlist_push(task=card)) is True
      and sorted(_pushed) == ["anna", "ben"])
check("...and names each user on the card as it goes",
      sorted(m["vars"]["user"] for m in _messages(card)
             if m.get("i18n") == "task.cust.push_playlists") == ["anna", "ben"]
      and card.processed == card.total == 2)

import src.services.collection_designer as cd  # noqa: E402
import src.services.plex_collections as pc  # noqa: E402


async def _design():
    return [{"title": "A shelf"}], set()


async def _push_shelves(designs, keep=()):
    return {"created": len(designs)}


dc._collections_ready = lambda: (True, 300, 200)
cd.design_collections = _design
pc.push_collections = _push_shelves
card.logs.clear()
check("the shelves runner says it is designing, then pushing",
      asyncio.run(dc._run_collections(task=card)) is True
      and [m["i18n"] for m in _messages(card)][:2]
      == ["task.cust.shelves_design", "task.cust.shelves_push"])

check.done()
