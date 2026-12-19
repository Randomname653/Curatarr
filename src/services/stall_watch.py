"""Catch a stalled worker pool while it is still stalled.

The live log showed status reads and the chat's retrieval waiting more than a minute
at the same moment while the event loop itself kept running (polls and
chat lines went on). Plain SQL that normally takes milliseconds, so
something in the worker threads held them, and the log could not say
what: by the time a request finished, the cause was gone.

Every few seconds this puts one trivial database read on the default
worker pool, the pool ``asyncio.to_thread`` and plain-``def`` memoized
endpoints use. When that read has not come back after ``STALL_S`` it logs,
once, the stack of every thread that is running Curatarr code right now,
and later how long the stall lasted. At most one dump per ``DUMP_GAP_S``:
a long stall must not flood the log.

A request that waits 20 s for its answer (middleware) dumps the same way
(``dump_waiting_request``): a held write lock leaves the read probe fast.

Diagnosis only: it never cancels or changes anything.
"""
import asyncio
import logging
import os
import sys
import threading
import time
import traceback

logger = logging.getLogger(__name__)

PROBE_EVERY_S = 5.0
STALL_S = 15.0
DUMP_GAP_S = 600.0
FRAMES = 10            # the innermost frames of each thread

# -inf, not 0: time.monotonic() counts from boot, so 0.0 would hold back the
# first dump on a host that has been up for less than DUMP_GAP_S.
_state = {"last_dump": float("-inf")}
_OURS = (os.sep + "src" + os.sep, "/src/")


def _probe() -> None:
    from sqlalchemy import text
    from src.database.connection import get_db_session
    with get_db_session() as db:
        db.execute(text("SELECT 1"))


def thread_stacks(frames=None, names=None) -> str:
    """The stacks of the threads that run Curatarr code now, innermost
    ``FRAMES`` frames each. Idle pool workers and library threads are only
    counted: a dump of forty idle workers hides the one that matters.
    ``frames``/``names`` are injectable for tests."""
    frames = sys._current_frames() if frames is None else frames
    names = {t.ident: t.name for t in threading.enumerate()} if names is None else names
    me = threading.get_ident()
    out, idle = [], 0
    for ident, frame in frames.items():
        if ident == me:
            continue
        stack = traceback.extract_stack(frame)
        if not any(any(m in (f.filename or "") for m in _OURS) for f in stack):
            idle += 1
            continue
        lines = "".join(traceback.format_list(stack[-FRAMES:])).rstrip()
        out.append(f"--- thread {names.get(ident, ident)}\n{lines}")
    out.append(f"--- {idle} other thread(s) idle or outside Curatarr code")
    return "\n".join(out)


def dump_waiting_request(method: str, path: str, waited_s: float) -> bool:
    """A request still waiting for its answer after ``waited_s``: log what
    the threads are doing while the cause is still there. Shares the dump
    gap with the pool probe, so a burst of slow requests logs one dump."""
    from src.database.runner import pool_stats
    now = time.monotonic()
    if now - _state["last_dump"] < DUMP_GAP_S:
        return False
    _state["last_dump"] = now
    logger.warning("[stall] %s %s has waited %.0f s for its answer (%s). "
                   "Threads running Curatarr code:\n%s",
                   method, path, waited_s, pool_stats(), thread_stacks())
    return True


async def watch_once(probe=None, stall_s: float = STALL_S) -> "float | None":
    """One probe. Returns the seconds it took when it stalled, else None."""
    from src.database.runner import pool_stats
    t0 = time.monotonic()
    task = asyncio.ensure_future(asyncio.to_thread(probe or _probe))
    try:
        await asyncio.wait_for(asyncio.shield(task), stall_s)
        return None
    except asyncio.TimeoutError:
        pass
    now = time.monotonic()
    if now - _state["last_dump"] >= DUMP_GAP_S:
        _state["last_dump"] = now
        logger.warning("[stall] a trivial database read on the worker pool has not come back "
                       "after %.0f s (%s). Threads running Curatarr code:\n%s",
                       stall_s, pool_stats(), thread_stacks())
    try:
        await task
    except Exception as e:  # noqa: BLE001 - the probe's own failure is part of what we report
        logger.warning("[stall] the probe read failed: %r", e)
    took = time.monotonic() - t0
    logger.warning("[stall] the worker pool answered again after %.0f s", took)
    return took


async def watch_forever() -> None:
    while True:
        await asyncio.sleep(PROBE_EVERY_S)
        try:
            await watch_once()
        except Exception as e:  # noqa: BLE001 - the watcher must outlive its own bugs
            logger.debug("[stall] watcher round failed: %r", e)
