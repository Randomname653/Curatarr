"""The music lease is given back when a run fails before it starts.

    python tests/test_music_lease_errors.py

Two places took ``music_pipeline_running`` and then wrote a state flag
outside any try: the boot resume of an interrupted pipeline
(scheduler._resume_music_pipeline_if_needed) and the custodian's music job
(data_custodian._run_spotify). A failing write there kept the lease under
this LIVE process, so ``holder_alive`` said yes and the custodian and
/api/music/start were refused until a restart.
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

import src.database.runner as runner  # noqa: E402
import src.services.data_custodian as dc  # noqa: E402
import src.services.scheduler as sched  # noqa: E402
from src.services import state_lease  # noqa: E402
from src.services.app_state import get_state, set_state  # noqa: E402

KEY = "music_pipeline_running"


async def _failing_write(fn, *a, **kw):
    if fn is set_state and a and a[0] in ("music_pipeline_owner",
                                          "music_pipeline_stop_requested"):
        raise RuntimeError("disk I/O error")
    return await _real_write(fn, *a, **kw)


_real_write = runner.run_write


def lease_free() -> bool:
    return get_state(KEY) != "1"


# ── boot resume ─────────────────────────────────────────────────────────────
set_state("music_pipeline_interrupted", "1")
_real_sleep = asyncio.sleep


async def _no_sleep(*a, **kw):
    return None

asyncio.sleep = _no_sleep
runner.run_write = _failing_write
try:
    asyncio.run(sched._resume_music_pipeline_if_needed(1))   # logs, does not raise
finally:
    runner.run_write = _real_write
    asyncio.sleep = _real_sleep
check("boot resume: a failed write gives the lease back", lease_free(), get_state(KEY))
check("...so the next runner can take it", state_lease.acquire(KEY))
state_lease.release(KEY)

# ── custodian music job ─────────────────────────────────────────────────────
dc._admin_id = lambda: 1
dc.run_write = _failing_write
raised = False
try:
    asyncio.run(dc._run_spotify())
except RuntimeError:
    raised = True
finally:
    dc.run_write = _real_write
check("custodian: the failure still reaches its caller", raised)
check("custodian: a failed write gives the lease back", lease_free(), get_state(KEY))

# ── the helper: off the loop normally, in place while being cancelled ──────
import threading  # noqa: E402

threads: list = []
_real_release = state_lease.release


def _spy(key, db_path=None):
    threads.append(threading.get_ident())
    return _real_release(key, db_path)


state_lease.release = _spy
try:
    loop_thread: list = []

    async def _normal():
        loop_thread.append(threading.get_ident())
        state_lease.acquire(KEY)
        return await state_lease.release_from_loop(KEY)

    ok = asyncio.run(_normal())
    check("release_from_loop: a normal release runs on a worker thread",
          ok and threads and threads[-1] != loop_thread[-1] and lease_free())

    async def _cancelled():
        loop_thread.append(threading.get_ident())
        state_lease.acquire(KEY)
        try:
            await asyncio.Event().wait()
        finally:
            asyncio.current_task().cancel()       # the drain's second cancel
            await state_lease.release_from_loop(KEY)

    async def _drive():
        t = asyncio.create_task(_cancelled())
        await asyncio.sleep(0)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass

    threads.clear()
    asyncio.run(_drive())
    for t in threading.enumerate():
        if t.name == f"lease-release-{KEY}":
            t.join(5)
    check("...and a release while cancelled is not skipped, and still off the loop",
          len(threads) == 1 and threads[0] != loop_thread[-1] and lease_free(),
          (threads, get_state(KEY)))
finally:
    state_lease.release = _real_release

check.done()
