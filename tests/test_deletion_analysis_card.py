"""The manual deletion analysis on its Activity card, run for real.

Analyze opens one card per user (``del-analysis-<user_id>``, a rerun
replaces it) in the curation category, named after the category it
analyses or "all categories". The card is passed to every
``generate_deletion_proposals`` pass so the judge's phase and per-pitch
progress land on it, and it closes with the number of proposals saved, the
no-candidates note, or the error. A run refused by the one-run-at-a-time
lock opens no card.

    python tests/test_deletion_analysis_card.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

conn = app_db()

import src.routers.recommendations as recs  # noqa: E402
import src.services.deletion_candidates as dc  # noqa: E402
import src.services.app_state as app_state  # noqa: E402
import src.services.deletion_facts as deletion_facts  # noqa: E402
import src.services.recommendations_engine as engine  # noqa: E402
from src.database.models import DeletionProposal, User  # noqa: E402
from src.services.i18n import category as cat_name, spec  # noqa: E402
from src.services.task_monitor import TaskStatus, task_monitor  # noqa: E402

task_monitor.persist = False

with conn.get_db_session() as db:
    for uid in (1, 2):
        db.add(User(id=uid, plex_user_id=f"p{uid}", plex_username=f"admin{uid}",
                    is_admin=True, is_active=True))
    db.commit()

created = []
_create = task_monitor.create


def _rec_create(name, category, *a, **kw):
    card = _create(name, category, *a, **kw)
    created.append((name, category, card))
    return card


task_monitor.create = _rec_create

POOL = [
    {"title": "Old Film", "service": "radarr", "arr_id": 11, "category": "movie"},
    {"title": "Old Show", "service": "sonarr", "arr_id": 21, "category": "show"},
]
calls = []
GEN = {"mode": "propose"}


async def _candidates(category=None):
    return [dict(i) for i in POOL if not category or i["category"] == category]


async def _no_imports(svc):
    return {}


async def _gen(user_id, items, category, monitor_task=None):
    calls.append((user_id, category, monitor_task,
                  monitor_task.status if monitor_task is not None else None))
    if GEN["mode"] == "boom":
        raise RuntimeError("judge crashed")
    if GEN["mode"] == "none":
        return []
    return [{"title": i["title"], "pitch": "p", "confidence": 0.9, "arr_id": i["arr_id"],
             "service": i["service"], "category": category} for i in items]


async def _enrich(p, item_map, category):
    return dict(p)


async def _no_grabs(proposals, concurrency=4):
    return None


dc._fetch_arr_candidates = _candidates
recs._fetch_arr_recent_imports = _no_imports
dc._enrich_proposal = _enrich
engine.generate_deletion_proposals = _gen
deletion_facts.grab_protocols = _no_grabs


class _U:
    def __init__(self, uid):
        self.id = uid


def _run(category, uid=1):
    created.clear(), calls.clear()
    try:
        asyncio.run(recs.get_deletion_proposals(
            category=category, refresh=True, recent_only=False, recent_days=7,
            user=_U(uid)))
        err = None
    except RuntimeError as e:
        err = e
    return (created[-1][2] if created else None), err


# ── 1. one category ─────────────────────────────────────────────────────────

card, err = _run("movie")
name, category, _ = created[0]
check("Analyze opens one card under the per-user id del-analysis-<user_id>",
      err is None and len(created) == 1 and card.id == "del-analysis-1")
check("...in the curation category, named after the analysed category",
      category == "curation" and name == spec("task.del.name", cat=cat_name("movie"))
      and card.name_i18n == spec("task.del.name", cat=cat_name("movie")))
check("the judge gets the card, already running",
      [(u, c, t) for (u, c, t, s) in calls] == [(1, "movie", card)]
      and calls[0][3] == TaskStatus.RUNNING)
check("the card closes with the number of proposals saved",
      card.status == TaskStatus.DONE and card.logs[-1].message == "1 proposal saved")
with conn.get_db_session() as db:
    saved = db.query(DeletionProposal).filter(DeletionProposal.user_id == 1,
                                              DeletionProposal.status == "pending").count()
check("...which is what landed as pending proposals", saved == 1)


# ── 2. all categories ───────────────────────────────────────────────────────

card, err = _run(None)
check("an all-categories run is named 'all categories'",
      err is None and created[0][0] == spec("task.del.name", cat=spec("task.all_categories")))
check("...and every per-category pass gets the same card",
      len(created) == 1 and sorted(c for (_u, c, _t, _s) in calls) == ["movie", "show"]
      and all(t is card for (_u, _c, t, _s) in calls))
check("...which closes with the total saved",
      card.status == TaskStatus.DONE and card.logs[-1].message == "2 proposals saved")
check("a rerun replaces the card under the same id",
      len([t for t in task_monitor.get_all() if t["id"] == "del-analysis-1"]) == 1)

card2, err = _run("show", uid=2)
check("another admin's run is its own card",
      err is None and card2.id == "del-analysis-2" and card2 is not card)


# ── 3. nothing proposed, a crash, a busy lock ───────────────────────────────

GEN["mode"] = "none"
card, err = _run("movie")
check("a run that proposes nothing closes with the no-candidates note",
      err is None and card.status == TaskStatus.DONE
      and card.logs[-1].i18n == spec("task.del.no_candidates"))

GEN["mode"] = "boom"
card, err = _run("movie")
check("a crash lands on the card as an error and still propagates",
      isinstance(err, RuntimeError) and card.status == TaskStatus.ERROR
      and card.error == "judge crashed")
check("...and the run lock is free again", app_state.get_state("deletion_run") in (None, "", "0"))

GEN["mode"] = "propose"
_acquire = app_state.acquire_state_lock
app_state.acquire_state_lock = lambda name: False
try:
    card, err = _run("movie")
finally:
    app_state.acquire_state_lock = _acquire
check("a run refused by the lock opens no card and judges nothing",
      err is None and card is None and calls == [])

check.done()
