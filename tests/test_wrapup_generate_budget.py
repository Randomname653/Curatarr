"""POST /api/wrapup/generate carries a per-member budget, like every other
member-reachable job that turns one request into curator time (chat,
recommendation refreshes, searches). Each accepted call starts a background
generation: a full facts build on the shared read pool, then curator calls
in the background queue. One generation per (scope, period) at a time is
not a bound - a member has thousands of distinct weeks, months, seasons and
years times five scopes.

    python tests/test_wrapup_generate_budget.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

conn = app_db()

from fastapi import HTTPException  # noqa: E402
from src.database.models import User  # noqa: E402
from src.routers import wrapup as wr  # noqa: E402
from src.services import bg_tasks, wrapup_story  # noqa: E402

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="gb-1", plex_username="Owner", is_admin=True))
    db.add(User(id=2, plex_user_id="gb-2", plex_username="Member", is_admin=False))
    db.add(User(id=3, plex_user_id="gb-3", plex_username="Other", is_admin=False))
    db.commit()
    member, other = db.get(User, 2), db.get(User, 3)
    db.expunge_all()

started = []


async def _fake_generate(user_id, scope, period, is_admin, task, ahead=False):
    # Stays "running" in the task monitor: nothing marks it done.
    started.append((user_id, scope, period))


def _fake_track(coro, name=None):
    return asyncio.get_running_loop().create_task(coro)


wrapup_story.generate_wrapup = _fake_generate
bg_tasks.track_task = _fake_track

PERIODS = [f"month:{y}-{m:02d}" for y in (2023, 2024, 2025) for m in range(1, 13)]


async def _post(user, period, scope="all"):
    try:
        r = await wr.start_wrapup({"scope": scope, "period": period}, user)
        await asyncio.sleep(0)
        return r["task_id"], None
    except HTTPException as e:
        return None, e


async def main():
    out = [await _post(member, p) for p in PERIODS]
    accepted = [tid for tid, _ in out if tid]
    refused = [e for _, e in out if e is not None]
    check("a member cannot start a generation for every period at once",
          0 < len(accepted) <= 10 and len(started) == len(accepted),
          f"{len(accepted)} of {len(PERIODS)} accepted, {len(started)} started")
    check("the rest are refused with 429 and a Retry-After",
          refused and all(e.status_code == 429 and int(e.headers["Retry-After"]) > 0 for e in refused),
          [getattr(e, "status_code", e) for e in refused[:3]])

    again, err = await _post(member, PERIODS[0])
    check("re-asking for a period already being written returns its task, budget or not",
          err is None and again == accepted[0], (again, err))

    tid, err = await _post(other, PERIODS[0])
    check("another member's budget is their own",
          err is None and tid and tid != accepted[0], (tid, err))

    _, err = await _post(member, "month:1999-01")
    check("an unknown period is still a 400", getattr(err, "status_code", None) == 400,
          err)


asyncio.run(main())
check.done()
