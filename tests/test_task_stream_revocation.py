"""The live task stream obeys sign-out, deactivation and demotion.

Bearer requests re-check the account on every call (SECURITY.md,
"Sessions"), but the SSE stream authenticates once, with a 60 s ticket,
and then stays open for as long as the tab does. Here the stream is driven
for real (``stream_tasks`` + its body iterator, the app's migrated DB): a
ticket from a session that has since signed out or been deactivated must
not open it, and an open stream must stop — or narrow to what a member
sees — once the account changes.

    python tests/test_task_stream_revocation.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

from fastapi import HTTPException

conn = app_db()
from src.database.models import User  # noqa: E402
import src.routers.tasks as tasks  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="p1", plex_username="admin", is_admin=True),
                User(id=2, plex_user_id="p2", plex_username="member", is_admin=False)])
    db.commit()

server_task = task_monitor.create(name="Plex sync", category="sync", task_id="cust-plex_sync")
own_task = task_monitor.create(name="Recommendations", category="recs", task_id="recs-cache-2")
task_monitor.start(server_task)
task_monitor.start(own_task)

now = [1000.0]
tasks._clock = lambda: now[0]


def _account(uid, **cols):
    with conn.get_db_session() as db:
        u = db.query(User).filter(User.id == uid).first()
        for k, v in cols.items():
            setattr(u, k, v)
        db.commit()


def _ticket_for(uid):
    with conn.get_db_session() as db:
        u = db.query(User).filter(User.id == uid).first()
        return tasks.get_stream_ticket(user=u)["ticket"]


async def opens(ticket):
    try:
        it = (await tasks.stream_tasks(ticket=ticket)).body_iterator
    except HTTPException as e:
        return e.status_code != 401
    await next_frame(it)        # started, so closing it lets go of its queue
    await it.aclose()
    return True


async def next_frame(it):
    """The next data frame, or None when the stream ended (the GPU status
    line is a named event of its own and is skipped here)."""
    try:
        while True:
            frame = await asyncio.wait_for(it.__anext__(), 5)
            if not frame.startswith("event: gpu"):
                return frame
    except StopAsyncIteration:
        return None


# The test drives the stream on the loop, so its own DB work goes to a
# thread like the app's does (the loop guard flags it otherwise).
async def account(uid, **cols):
    await asyncio.to_thread(_account, uid, **cols)


async def ticket_for(uid):
    return await asyncio.to_thread(_ticket_for, uid)


async def reset():
    await account(1, is_admin=True, is_active=True, token_version=0)
    await account(2, is_admin=False, is_active=True, token_version=0)


async def main():
    # ── redeeming a ticket ───────────────────────────────────────────────────
    await reset()
    check("control: a fresh ticket opens the stream", await opens(await ticket_for(1)))

    t = await ticket_for(1)
    await account(1, token_version=1)  # Sign out, within the 60 s
    check("a ticket from a session that signed out since does not open it",
          not await opens(t))

    await reset()
    t = await ticket_for(1)
    await account(1, is_active=False)  # admin deactivates the account
    check("a ticket of a deactivated account does not open it", not await opens(t))
    check("a made-up ticket does not open it", not await opens("nope"))

    # ── an open stream ───────────────────────────────────────────────────────
    await reset()
    resp = await tasks.stream_tasks(ticket=await ticket_for(2))
    it = resp.body_iterator
    first = await next_frame(it)
    task_monitor.update(own_task, processed=1)
    later = await next_frame(it)
    check("a member's stream shows their own task, first frame and later",
          "recs-cache-2" in first and "recs-cache-2" in later)
    check("...and never the server's", "Plex sync" not in first + later)
    await it.aclose()

    await reset()
    resp = await tasks.stream_tasks(ticket=await ticket_for(1))
    it = resp.body_iterator
    check("control: an admin's stream shows the server task", "Plex sync" in await next_frame(it))
    await account(1, is_admin=False)  # demoted while the tab is open
    now[0] += getattr(tasks, "_RECHECK_S", 1.0)
    task_monitor.update(server_task, processed=1)
    frame = await next_frame(it)
    check("a demoted admin's open stream narrows to a member's view",
          frame is not None and "Plex sync" not in frame)
    await it.aclose()

    for what, cols in (("deactivated", {"is_active": False}),
                       ("signed out", {"token_version": 1})):
        await reset()
        resp = await tasks.stream_tasks(ticket=await ticket_for(1))
        it = resp.body_iterator
        await next_frame(it)
        await account(1, **cols)
        now[0] += getattr(tasks, "_RECHECK_S", 1.0)
        task_monitor.update(server_task, processed=2)
        frame = await next_frame(it)
        check(f"an open stream of an account {what} meanwhile ends before its next frame",
              frame is None)
        await it.aclose()
        check(f"...and lets go of its queue ({what})", not task_monitor._subscribers)


asyncio.run(main())
check.done()
