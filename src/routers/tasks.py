"""
Curatarr - Tasks Router

Live task monitoring via Server-Sent Events.
"""

import asyncio
import json
import logging
import re
import time

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from src.routers.auth import get_current_user, require_admin
from src.database.models import User
from src.services.i18n import UserError
from src.services.task_monitor import task_monitor
from src.services.stream_tickets import create_ticket, redeem_ticket

logger = logging.getLogger(__name__)
router = APIRouter()


# Tasks are server-wide, and their names say what the server is doing for
# whom ("Deletion analysis: anime", "Plex sync", a memory extraction for a
# thread). A member sees the tasks that are theirs — the ids carry the user
# id for those — and nothing else; an admin sees everything.
_OWNED_TASK_ID = re.compile(r"^(?:del-analysis|recs-cache)-(\d+)$|^(?:memx|wrapup)-(\d+)-")


def _owner_of(task_id: str):
    m = _OWNED_TASK_ID.match(task_id or "")
    if not m:
        return None
    return int(m.group(1) or m.group(2))


def _visible(tasks: list, user_id: int, is_admin: bool) -> list:
    if is_admin:
        return tasks
    return [t for t in tasks if _owner_of(t.get("id", "")) == user_id]


def _stream_access(user_id: int, token_version: int):
    """What the stream may show this account right now: None when it may
    show nothing (gone, deactivated, signed out since the ticket), else
    whether it is an admin. Bearer requests re-check this on every call
    (auth._user_from_bearer); an open stream has to re-check it itself."""
    from src.database.connection import get_db_session
    with get_db_session() as db:
        row = (db.query(User.is_active, User.is_admin, User.token_version)
               .filter(User.id == user_id).first())
    if not row or not row.is_active or int(row.token_version or 0) != token_version:
        return None
    return bool(row.is_admin)


# How often an open stream re-reads the account. Every frame would be a
# read per progress tick per open tab; once a second still ends a revoked
# or demoted session before its next frame in practice.
_RECHECK_S = 1.0
# How often an open stream looks at the GPU gate for the status line.
_GPU_S = 2.0
_clock = time.monotonic


@router.get("/")
def get_tasks(user: User = Depends(get_current_user)):
    return {"tasks": _visible(task_monitor.get_all(), user.id, bool(user.is_admin))}


@router.get("/running")
def get_running(user: User = Depends(get_current_user)):
    return {"tasks": _visible(task_monitor.get_running(), user.id, bool(user.is_admin))}


@router.get("/live")
def get_live(user: User = Depends(get_current_user)):
    """The Queue: running and queued tasks only (plus the ones that ended
    in the last few seconds, so a row can fade out). The SSE stream sends
    the same snapshot."""
    return {"tasks": _visible(task_monitor.get_live(), user.id, bool(user.is_admin))}


@router.get("/history")
def get_task_history(user: User = Depends(get_current_user), limit: int = 200):
    """The History: finished runs, newest first, persisted across restarts.
    A sub-step (one category's taste vector) is folded into its run's entry.

    ``last_runs`` (last completed run per category) is kept for older
    clients. Per category means one entry can be another user's run, so
    members get none; their own runs are in ``runs``."""
    runs = task_monitor.get_history(max(1, min(int(limit), 300)))
    return {
        "runs": _visible(runs, user.id, bool(user.is_admin)),
        "last_runs": task_monitor.last_runs if user.is_admin else {},
    }


@router.get("/scheduled")
def get_scheduled(_admin: User = Depends(require_admin)):
    """The Scheduled tab: every registered background job — cadence, last
    execution, last duration and result, next execution. Admin only: the
    jobs are server-wide."""
    from src.services.activity import scheduled_overview
    return scheduled_overview()


@router.post("/scheduled/{job_id}/run")
async def run_scheduled(job_id: str, _admin: User = Depends(require_admin)):
    """Run one job now, outside its schedule. A custodian task whose queue
    is busy runs right after what that queue is on (state "queued")."""
    from src.services.activity import RunNowError, run_now
    try:
        return await run_now(job_id)
    except RunNowError as e:
        # The job's refusal by code (activity.run_now): already_running,
        # not_runnable, job_not_found, job_paused.
        raise UserError(e.status, f"err.tasks.{e.detail}")


@router.get("/ticket")
def get_stream_ticket(user: User = Depends(get_current_user)):
    """Issue a short-lived one-time ticket for the SSE stream (avoids JWT in URL)."""
    ticket = create_ticket(user.id, user.token_version or 0)
    return {"ticket": ticket}


@router.post("/{task_id}/cancel")
def cancel_task(task_id: str, user: User = Depends(get_current_user)):
    """Request cancellation of a running task.

    Server-wide tasks (sync, enrichment, music pipeline, etc.) affect every
    user: only an admin cancels those. A member cancels their own runs (the
    ids that carry their user id: recommendations, a Wrap-Up, a deletion
    analysis) — Cancel must always work for what the user started.
    """
    # Someone else's run answers like a missing one (never confirm an id).
    ok = (user.is_admin or _owner_of(task_id) == user.id) and task_monitor.cancel(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="task_not_found_or_already_finished")
    return {"ok": True, "task_id": task_id}


@router.get("/stream")
async def stream_tasks(ticket: str = Query(None)):
    """
    SSE stream. Authenticates via a one-time ticket only — fetch one with
    ``GET /api/tasks/ticket`` first.

    The legacy ``?token=<JWT>`` fallback is gone: the frontend has used
    tickets exclusively for some time, and accepting a raw JWT in a query
    string was an unnecessary attack surface (proxies/access logs persist
    URLs).
    """
    redeemed = redeem_ticket(ticket) if ticket else None

    from src.database.runner import run_read
    is_admin = await run_read(_stream_access, *redeemed) if redeemed else None
    if is_admin is None:
        # 401 is the right answer; an SSE client treats it as a normal HTTP
        # error and surfaces it on `EventSource.onerror`. Returning a 200
        # SSE frame containing {"error": "auth_failed"} (the previous
        # behavior) made the failure look like a successful stream.
        raise HTTPException(status_code=401, detail="missing_or_invalid_ticket")

    user_id, token_version = redeemed
    queue = task_monitor.subscribe()

    async def generate():
        from src.services.task_monitor import shutdown_event
        nonlocal is_admin
        checked = _clock()
        from src.services import gpu_activity
        gpu = None
        said = _clock()
        try:
            snapshot = _visible(task_monitor.get_live(), user_id, is_admin)
            yield f"data: {json.dumps(snapshot)}\n\n"

            while not shutdown_event.is_set():
                # Wait on the queue AND the shutdown event: an endless
                # while-True keepalive loop held uvicorn's graceful shutdown
                # open ("Waiting for connections to close") until the user
                # closed every browser tab by hand.
                get_t = asyncio.create_task(queue.get())
                shut_t = asyncio.create_task(shutdown_event.wait())
                # The GPU line: a named event (the task list stays the plain
                # data frame), sent when it changes. The gate has no event of
                # its own, so the loop looks every _GPU_S.
                now_gpu = await run_read(gpu_activity.snapshot)
                if now_gpu != gpu:
                    gpu = now_gpu
                    said = _clock()
                    yield f"event: gpu\ndata: {json.dumps(gpu)}\n\n"
                try:
                    done, pending = await asyncio.wait(
                        {get_t, shut_t}, timeout=_GPU_S,
                        return_when=asyncio.FIRST_COMPLETED)
                except asyncio.CancelledError:
                    get_t.cancel(); shut_t.cancel()
                    break
                for p in pending:
                    p.cancel()
                if shut_t in done:
                    break
                if _clock() - checked >= _RECHECK_S:
                    # Deactivated, signed out or demoted while the stream
                    # was open: stop, or show only what the role still may.
                    is_admin = await run_read(_stream_access, user_id, token_version)
                    checked = _clock()
                    if is_admin is None:
                        break
                if get_t in done:
                    said = _clock()
                    yield f"data: {json.dumps(_visible(get_t.result(), user_id, is_admin))}\n\n"
                elif _clock() - said >= 15.0:
                    said = _clock()
                    yield ": keepalive\n\n"
        finally:
            task_monitor.unsubscribe(queue)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
