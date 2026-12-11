"""Keep working: a sprint works through the backlog without the 30-minute
pauses and keeps the PC awake, then lets go.

Without a sprint the GPU can sit mostly idle. The custodian ticks every 30
minutes, the enrichment cycle stamps 24 hours of silence after a small share
of the items, and a power plan may put the PC to sleep after some minutes
without input. A sprint runs until a set time: two-minute ticks,
the deep budgets, a Windows power request. It ends at that time, on Stop,
or by itself once nothing is due and no enrichment runs.

    python tests/test_custodian_sprint.py
"""
import _harness  # noqa: F401,I001 - first: temp stores

import asyncio
import pathlib
import sys
import threading
import time
from datetime import datetime, timedelta

_ROOT = pathlib.Path(__file__).resolve().parents[1]

import src.services.app_state as app_state  # noqa: E402
import src.services.data_custodian as dc  # noqa: E402
import src.services.scheduler as sched  # noqa: E402

from _checks import real_state  # noqa: E402
state = real_state()          # the real app_state table, not a dict
app_state.force_set_state = lambda k, v, timeout_s=120: state.__setitem__(k, v) or True

real_keep_awake = dc._keep_awake
awake: list = []


def _fake_keep_awake(on):
    awake.append(on)
    dc._awake_stop = threading.Event() if on else None


dc._keep_awake = _fake_keep_awake
dc._STARTED = time.monotonic() - 10 * dc._SETTLE_SECONDS
real_tick = dc.custodian_tick
ticks: list = []


async def _fake_tick(**kw):
    ticks.append(kw)
    return {"started": []}


dc.custodian_tick = _fake_tick
launched: list = []
dc._launch_sprint_enrichment = lambda: launched.append(dict(state))


def _reset():
    state.clear()
    awake.clear()
    ticks.clear()
    launched.clear()
    dc._awake_stop = None
    for q in dc._QUEUES:
        dc._queue_busy[q] = False


def test_a_sprint_starts_and_stops():
    _reset()
    until = dc.set_sprint(10)
    left = until - datetime.utcnow()
    assert timedelta(hours=9, minutes=59) < left <= timedelta(hours=10), left
    assert dc.sprint_until() == until and state[dc._SPRINT_KEY] == until.isoformat()
    assert awake == [True] and dc.sprint_status() == {"until": until.isoformat(), "awake": True}
    assert dc.set_sprint(0) is None
    assert state[dc._SPRINT_KEY] == "" and dc.sprint_until() is None
    assert awake == [True, False] and dc.sprint_status() == {"until": None, "awake": False}


def test_hours_are_capped_and_a_past_end_is_no_sprint():
    _reset()
    until = dc.set_sprint(100)
    assert until - datetime.utcnow() <= timedelta(hours=dc.SPRINT_MAX_HOURS)
    state[dc._SPRINT_KEY] = (datetime.utcnow() - timedelta(minutes=1)).isoformat()
    assert dc.sprint_until() is None
    state[dc._SPRINT_KEY] = "not a time"
    assert dc.sprint_until() is None
    assert dc.set_sprint(-3) is None


def test_the_tick_works_while_something_is_due():
    _reset()
    sched._job_overdue = lambda job_id, cadence_h: job_id == "custodian_signif"
    dc._queue_busy[dc.QUEUE_BACKGROUND] = True   # a busy background queue changes nothing
    dc.set_sprint(4)
    asyncio.run(dc.custodian_sprint_tick())
    assert ticks == [{"deep": True, "wait": False, "quiet": True,
                      "queues": (dc.QUEUE_MODEL,)}], ticks


def test_the_background_queue_keeps_its_rhythm():
    """Only model work keeps a sprint going; a background walker that is
    due (editions, lyrics, Wikidata) waits for the 30-minute tick."""
    _reset()
    sched._job_overdue = lambda job_id, cadence_h: job_id == "editions_sync"
    dc.set_sprint(4)
    assert asyncio.run(dc.custodian_sprint_tick()) == {"sprint": None, "done": True}
    assert ticks == []


def test_a_tick_can_start_one_queue():
    _reset()
    ran = []

    def runner(name):
        async def run():
            ran.append(name)
            return True
        return run

    real_registry, real_record = dc._registry, sched._record_job_run
    dc._registry = lambda: [
        dc.Task("gpu", "GPU", 24.0, runner("gpu"), needs_llm=True, reports_own=True),
        dc.Task("bg", "Background", 24.0, runner("bg"), reports_own=True)]
    sched._job_overdue = lambda job_id, cadence_h: True
    sched._record_job_run = lambda job_id: None
    try:
        asyncio.run(real_tick(wait=True, quiet=True, queues=(dc.QUEUE_MODEL,)))
        assert ran == ["gpu"], ran
    finally:
        dc._registry, sched._record_job_run = real_registry, real_record


def test_the_tick_leaves_busy_queues_and_the_settle_window_alone():
    _reset()
    sched._job_overdue = lambda job_id, cadence_h: True
    dc.set_sprint(4)
    dc._queue_busy[dc.QUEUE_MODEL] = True
    asyncio.run(dc.custodian_sprint_tick())
    assert ticks == [], "the model queue is busy: nothing to start"
    for q in dc._QUEUES:
        dc._queue_busy[q] = False
    started = dc._STARTED
    dc._STARTED = time.monotonic()
    try:
        asyncio.run(dc.custodian_sprint_tick())
        assert ticks == [], "the first tick's settle window comes first"
    finally:
        dc._STARTED = started


def test_the_sprint_ends_by_itself_once_nothing_is_left():
    _reset()
    sched._job_overdue = lambda job_id, cadence_h: False
    dc.set_sprint(8)
    state["enrichment_running"] = "1"
    asyncio.run(dc.custodian_sprint_tick())
    assert dc.sprint_until() is not None and len(ticks) == 1, "a running enrichment is work"
    state["enrichment_running"] = "0"
    r = asyncio.run(dc.custodian_sprint_tick())
    assert r == {"sprint": None, "done": True}
    assert dc.sprint_until() is None and awake[-1] is False and len(ticks) == 1


def test_the_sprint_enriches_beside_the_model_queue():
    """The model queue can sit on reception, the card nearly idle, while
    thousands of items wait. A sprint runs the pipeline beside the queue."""
    _reset()
    sched._job_overdue = lambda job_id, cadence_h: False
    dc.set_sprint(6)
    dc._queue_busy[dc.QUEUE_MODEL] = True
    state.update({"enrichment_left": "20000", "enrichment_running": "0"})
    r = asyncio.run(dc.custodian_sprint_tick())
    assert len(launched) == 1 and r["enrichment"] is True and ticks == []
    state["enrichment_running"] = "1"                 # the chunk holds the lock
    asyncio.run(dc.custodian_sprint_tick())
    assert len(launched) == 1, "one chunk at a time"
    state.update({"enrichment_running": "0", "enrichment_left": "0"})
    asyncio.run(dc.custodian_sprint_tick())
    assert len(launched) == 1, "nothing left behind, no chunk"


def test_a_started_chunk_keeps_the_sprint_going():
    """The chunk takes its lock on its first step, after the tick looked: the
    tick must not read "no enrichment running" and end the sprint."""
    _reset()
    sched._job_overdue = lambda job_id, cadence_h: False
    dc.set_sprint(6)
    state.update({"enrichment_left": "120", "enrichment_running": "0"})
    asyncio.run(dc.custodian_sprint_tick())
    assert len(launched) == 1 and dc.sprint_until() is not None


def test_in_a_sprint_the_queue_leaves_enrichment_to_the_chunks():
    _reset()
    import src.routers.enrichment as enr
    calls = []

    async def fake_run(uid, cats, source, limit):
        calls.append(limit)

    real = (enr._run_enrichment, app_state.acquire_state_lock, dc._admin_id)
    enr._run_enrichment = fake_run
    app_state.acquire_state_lock = lambda key: True
    dc._admin_id = lambda: 1
    try:
        dc.set_sprint(4)
        for left in ("9000", "0", None):              # whatever is left: the chunks have it
            state.pop("enrichment_left", None)
            if left is not None:
                state["enrichment_left"] = left
            assert asyncio.run(dc._run_enrichment_cycle(deep=True)) is False, left
        assert calls == []
        dc.set_sprint(0)
        state["enrichment_left"] = "9000"             # no sprint: the cycle works as before
        assert asyncio.run(dc._run_enrichment_cycle(deep=False)) is False and calls == [400]
    finally:
        enr._run_enrichment, app_state.acquire_state_lock, dc._admin_id = real


def test_the_chunk_takes_the_lock_and_stamps_a_covered_backlog():
    """Every category, music included (beside the queue its pace holds
    nothing up); a chunk that leaves nothing behind stamps the cycle."""
    _reset()
    import src.routers.enrichment as enr
    calls, stamped = [], []
    left_after = ["14000", "0"]

    async def fake_run(uid, cats, source, limit):
        calls.append((cats, source, limit))
        state["enrichment_left"] = left_after.pop(0)

    locks = iter([True, True, False])
    real = (enr._run_enrichment, app_state.acquire_state_lock, dc._admin_id, sched._record_job_run)
    enr._run_enrichment = fake_run
    app_state.acquire_state_lock = lambda key: next(locks)
    dc._admin_id = lambda: 1
    sched._record_job_run = lambda job_id: stamped.append(job_id)
    try:
        asyncio.run(dc._sprint_enrichment())          # 14,000 left: not covered
        assert stamped == []
        asyncio.run(dc._sprint_enrichment())          # nothing left: done for the day
        assert stamped == ["custodian_enrich"]
        asyncio.run(dc._sprint_enrichment())          # lock taken: nothing
        assert calls == [(list(enr.CATEGORIES), "both", dc._SPRINT_CHUNK)] * 2, calls
    finally:
        enr._run_enrichment, app_state.acquire_state_lock, dc._admin_id, sched._record_job_run = real


def test_a_due_cycle_starts_a_chunk_without_a_count():
    """After a restart nothing may be recorded yet; a due cycle is reason
    enough for a chunk, which then writes the count."""
    _reset()
    sched._job_overdue = lambda job_id, cadence_h: job_id == "custodian_enrich"
    dc.set_sprint(4)
    dc._queue_busy[dc.QUEUE_MODEL] = True
    state["enrichment_running"] = "0"
    asyncio.run(dc.custodian_sprint_tick())
    assert len(launched) == 1


def test_after_the_sprint_the_power_request_goes():
    _reset()
    dc._awake_stop = threading.Event()      # left from a sprint whose end has passed
    state[dc._SPRINT_KEY] = (datetime.utcnow() - timedelta(seconds=5)).isoformat()
    assert asyncio.run(dc.custodian_sprint_tick()) == {"sprint": None}
    assert awake == [False] and dc._awake_stop is None and ticks == []


def test_the_enrichment_cycle_stays_due_while_items_remain():
    _reset()
    import src.routers.enrichment as enr
    calls = []

    async def fake_run(uid, cats, source, limit):
        calls.append(limit)

    real = (enr._run_enrichment, app_state.acquire_state_lock, dc._admin_id)
    enr._run_enrichment = fake_run
    app_state.acquire_state_lock = lambda key: True
    dc._admin_id = lambda: 1
    try:
        for left, deep, done in (("1900", False, False), ("0", False, True),
                                 ("20000", True, False), (None, True, True),
                                 ("not a number", False, True)):
            state.pop("enrichment_left", None)
            if left is not None:
                state["enrichment_left"] = left
            got = asyncio.run(dc._run_enrichment_cycle(deep=deep))
            assert got is done, (left, deep, got)
        assert calls == [400, 400, 2000, 2000, 400]
    finally:
        enr._run_enrichment, app_state.acquire_state_lock, dc._admin_id = real


def test_keep_awake_holds_one_request_and_lets_go():
    dc._awake_stop = None
    real_keep_awake(True)
    if sys.platform != "win32":
        assert dc._awake_stop is None, "a no-op off Windows"
        return
    held = [t for t in threading.enumerate() if t.name == "custodian-keep-awake"]
    assert dc._awake_stop is not None and len(held) == 1 and held[0].daemon
    real_keep_awake(True)
    assert len([t for t in threading.enumerate() if t.name == "custodian-keep-awake"]) == 1
    real_keep_awake(False)
    held[0].join(timeout=5)
    assert dc._awake_stop is None and not held[0].is_alive()


def test_the_console_switch():
    _reset()
    assert dc._cli(["--sprint", "3"]) == 0
    until = datetime.fromisoformat(state[dc._SPRINT_KEY])
    assert timedelta(hours=2, minutes=59) < until - datetime.utcnow() <= timedelta(hours=3)
    assert dc._cli(["--sprint", "0"]) == 0 and state[dc._SPRINT_KEY] == ""


def test_the_wiring():
    src = (_ROOT / "src" / "services" / "scheduler.py").read_text(encoding="utf-8")
    assert "_watched(\"custodian_sprint\")(custodian_sprint_tick),\n        IntervalTrigger(minutes=SPRINT_TICK_MINUTES)" in src
    router = (_ROOT / "src" / "routers" / "enrichment.py").read_text(encoding="utf-8")
    assert '@router.post("/custodian/sprint")' in router
    pipe = (_ROOT / "src" / "services" / "enrichment_pipeline.py").read_text(encoding="utf-8")
    cut = pipe.index('set_state, "enrichment_left", str(max(0, len(items) - limit) if limit else 0))')
    assert cut < pipe.index("items = items[:limit]", cut)
    kb = (_ROOT / "frontend" / "js" / "kb.js").read_text(encoding="utf-8")
    assert "act('startSprint', EL)" in kb and "act('stopSprint', EL)" in kb
    assert "/api/enrichment/custodian/sprint?hours=" in kb
    app = (_ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    assert "\n  startSprint,\n" in app and "\n  stopSprint,\n" in app
    assert '"sprint": sprint_status()' in (_ROOT / "src" / "services" / "data_custodian.py").read_text(encoding="utf-8")


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"  FAIL  {name}: {type(e).__name__}: {e}")
    sys.exit(1 if fails else 0)
