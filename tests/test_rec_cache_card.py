"""The recommendation cache refresh on its Activity card, run for real.

A refresh carries one card per user (``recs-cache-<user_id>``, a rerun
replaces it), named after the user. It counts one step per lane it
generates, drops the library step of a category without an owned-unwatched
pool so the bar still ends full, reports which lane it is generating, and
closes with the number of cached recommendations. A crash outside a lane
lands on the card as an error.

    python tests/test_rec_cache_card.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

conn = app_db()

import src.services.deletion_candidates as dc  # noqa: E402
import src.services.app_state as app_state  # noqa: E402
import src.services.because_recs as because  # noqa: E402
import src.services.rec_art as rec_art  # noqa: E402
import src.services.recommendations_engine as engine  # noqa: E402
import src.services.rediscover_recs as rediscover  # noqa: E402
import src.services.scheduler as sched  # noqa: E402
from src.database.models import CachedRecommendation, User  # noqa: E402
from src.services.i18n import category as cat_name, num, spec  # noqa: E402
from src.services.task_monitor import TaskStatus, task_monitor  # noqa: E402

task_monitor.persist = False

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="alice", is_admin=True, is_active=True))
    db.commit()

created, updates, closed = [], [], []
_create, _update, _done = task_monitor.create, task_monitor.update, task_monitor.done


def _rec_create(name, category, *a, **kw):
    card = _create(name, category, *a, **kw)
    created.append((name, category, kw.get("total", a[0] if a else 0), card))
    return card


def _rec_update(task, *a, **kw):
    updates.append((task.id, kw.get("processed"), kw.get("total"), kw.get("message")))
    return _update(task, *a, **kw)


def _rec_done(task, message=None, **kw):
    closed.append((task.id, message))
    return _done(task, message, **kw)


task_monitor.create, task_monitor.update, task_monitor.done = _rec_create, _rec_update, _rec_done

POOL = {"movie": [{"title": "Owned Film", "year": 2001}]}
RECS = {("movie", "discovery"): 2, ("movie", "library"): 1, ("show", "discovery"): 3,
        ("anime", "discovery"): 0, ("music", "discovery"): 1}
generated = []


async def _unwatched(user_id, cat):
    return POOL.get(cat, [])


async def _score(user_id, cat, items, top_n=50):
    return list(items)


async def _generate(user_id, category, limit, arr_library=None):
    lane = "library" if arr_library is not None else "discovery"
    generated.append((category, lane))
    return [{"title": f"{category}-{lane}-{i}", "year": 2000 + i}
            for i in range(RECS.get((category, lane), 0))]


async def _art(title, cat, year=None):
    return None, None


async def _no_owned(cat):
    raise RuntimeError("arr offline")


dc._fetch_arr_unwatched = _unwatched
dc._fetch_arr_candidates = _no_owned
engine.score_arr_items = _score
engine.generate_recommendations = _generate
rec_art.fetch_rec_art = _art


async def _never(*a, **kw):
    raise AssertionError("no extra lane without owned items")


because.because_recs = rediscover.rediscover_recs = _never


def _run(user_id):
    created.clear(), updates.clear(), closed.clear(), generated.clear()
    asyncio.run(sched._cache_recommendations(user_id))
    return created[-1][3] if created else None


# ── 1. a refresh with one library pool ──────────────────────────────────────

card = _run(1)
name, category, total0, _ = created[0]
check("the refresh opens one card under the per-user id recs-cache-<user_id>",
      len(created) == 1 and card.id == "recs-cache-1")
check("...in the recs category, named after the user",
      category == "recs" and name == spec("task.recs.name", user="alice")
      and card.name_i18n == spec("task.recs.name", user="alice"))
check("...sized two lanes per category to start with", total0 == 8)

steps = [(p, m) for (tid, p, t, m) in updates if p is not None]
want = [("movie", "discovery"), ("movie", "library"), ("show", "discovery"),
        ("anime", "discovery"), ("music", "discovery")]
check("every generated lane is one step, reported before it is generated",
      generated == want
      and steps == [(i + 1, spec("task.recs.generating", cat=cat_name(c), lane=lane))
                    for i, (c, lane) in enumerate(want)])
check("a category without a library pool shrinks the total by one",
      [t for (tid, p, t, m) in updates if t is not None] == [7, 6, 5])
check("...so the bar ends full", card.total == 5 and card.processed == 5)

cached = sum(RECS.values())
check("the card closes with the number of cached recommendations",
      closed == [("recs-cache-1", spec("task.recs.done", n=cached, count=num(cached)))]
      and card.status == TaskStatus.DONE
      and card.logs[-1].i18n == spec("task.recs.done", n=cached, count=num(cached)))
with conn.get_db_session() as db:
    rows = db.query(CachedRecommendation).filter(CachedRecommendation.user_id == 1).count()
check("...which is what landed in the cache", rows == cached)

again = _run(1)
check("a rerun replaces the card under the same id",
      again.id == "recs-cache-1"
      and len([t for t in task_monitor.get_all() if t["id"] == "recs-cache-1"]) == 1)


# ── 2. a user the database does not know ────────────────────────────────────

POOL.clear()
RECS.clear()
ghost = _run(7)
check("an unknown user's card is named by id",
      ghost.id == "recs-cache-7" and created[0][0] == spec("task.recs.name", user="user 7"))
check("...and four discovery steps fill its bar",
      ghost.total == 4 and ghost.processed == 4 and ghost.status == TaskStatus.DONE)


# ── 3. a failing lane and a crash ───────────────────────────────────────────

async def _lane_fails(user_id, category, limit, arr_library=None):
    raise RuntimeError("curator busy")


engine.generate_recommendations = _lane_fails
lanes = _run(1)
check("a failing lane is a warning on the card, the run still closes",
      lanes.status == TaskStatus.DONE
      and closed == [("recs-cache-1", spec("task.recs.done", n=0, count=num(0)))]
      and any(m == spec("task.recs.lane_failed", cat=cat_name("movie"), lane="discovery",
                        error="curator busy") for (tid, p, t, m) in updates))


def _state_down(key, value):
    raise RuntimeError("state store down")


_set_state = app_state.set_state
app_state.set_state = _state_down
try:
    crashed = _run(1)
finally:
    app_state.set_state = _set_state
check("a crash outside a lane lands on the card as an error",
      crashed.status == TaskStatus.ERROR and closed == []
      and "state store down" in (crashed.error or ""))

check.done()
