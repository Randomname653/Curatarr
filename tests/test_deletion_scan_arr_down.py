"""The deletion scan while the arrs behind it do not answer.

An arr that gives no listing leaves the scan without titles. That is not an
empty library and not an install without arrs: the daily run stays due and its
card names the arr, and Analyze says the same instead of "not set up". With
one arr away the others are still scanned, and the card says what is missing.
An Analyze that was queued for the node stays queued until it could run.

A local aiohttp server stands in for the arrs; every title is invented.

    python tests/test_deletion_scan_arr_down.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import time
from types import SimpleNamespace

from aiohttp import web

conn = app_db()

import src.routers.recommendations as recs_router  # noqa: E402
import src.services.arr_client as ac  # noqa: E402
import src.services.data_custodian as cust  # noqa: E402
import src.services.deletion_candidates as dc  # noqa: E402
import src.services.ollama_hosts as hosts  # noqa: E402
import src.services.recommendations_engine as engine  # noqa: E402
import src.services.scheduler as sched  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.models import User  # noqa: E402
from src.services import deletion_queue as dq  # noqa: E402
from src.services.app_state import acquire_state_lock, get_state, release_state_lock, set_state  # noqa: E402
from src.services.i18n import word  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

task_monitor.persist = False
with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="alice", is_admin=True, is_active=True))
    db.commit()

LISTING = {
    "/api/v3/movie": ("radarr", [{"id": 1, "title": "Film A", "hasFile": True, "sizeOnDisk": 1 << 20}]),
    "/api/v3/series": ("sonarr", [{"id": 2, "title": "Show B", "seriesType": "standard"}]),
    "/api/v1/artist": ("lidarr", [{"id": 3, "artistName": "Artist C"}]),
}
ARRS = ("radarr", "sonarr", "lidarr")
MODE: dict = {}
scanned: list = []
JOB = next(t for t in cust._registry() if t.job_id == "arr_sync")


async def _answer(request):
    service, body = LISTING[request.path]
    if service in MODE["away"]:
        return web.Response(status=MODE["status"], text="starting")
    return web.json_response([] if MODE["empty"] else body)


async def _judge(user_id, items, cat, **kw):
    scanned.append(cat)
    return []


async def _no_sleep(seconds, *a):
    await _sleep(0)


engine.generate_deletion_proposals = _judge
hosts.judge_ready = lambda: True
sched._gaming = lambda: False
cust._gaming = lambda: False
_sleep, ac.asyncio.sleep = ac.asyncio.sleep, _no_sleep      # the wait between the retries of a 503


def with_arrs(do, *, away=(), status=503, empty=False, configured=ARRS, server=True, cached=False):
    """``do()`` while the arrs answer as told. ``cached``: the last listing is
    still in memory, but no longer fresh."""
    MODE.update(away=away, status=status, empty=empty)
    scanned.clear()
    if cached:
        for hit in dc._ARR_CACHE.values():
            hit["at"] -= dc._ARR_CACHE_TTL + 1
    else:
        dc._ARR_CACHE.clear()

    async def run():
        app = web.Application()
        app.router.add_get("/api/{version}/{what}", _answer)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        for name in ARRS:
            on = name in configured
            setattr(settings, f"{name.upper()}_URL", url if on else "")
            setattr(settings, f"{name.upper()}_API_KEY", "test-key" if on else "")
        if not server:
            await runner.cleanup()
        try:
            return await do()
        finally:
            await runner.cleanup()
    return asyncio.run(run())


def scan(**mode) -> SimpleNamespace:
    """The custodian's daily run: is it still due, and what its card says."""
    set_state("job_last_run:arr_sync", "")
    cards: list = []
    create = task_monitor.create

    def _create(*a, **kw):
        cards.append(create(*a, **kw))
        return cards[-1]

    task_monitor.create = _create
    try:
        with_arrs(lambda: cust._run_one(cust.queue_of(JOB), JOB, False, False, []), **mode)
    finally:
        task_monitor.create = create
    card = cards[0]
    return SimpleNamespace(due=sched._job_overdue("arr_sync", 24.0), status=card.status.value,
                           said=card.summary or "", warned=[x.message for x in card.logs if x.level == "warn"],
                           cats=sorted(scanned))


def analyze(category=None, **mode) -> str:
    """What the Deletions view shows after Analyze found nothing to scan."""
    out = with_arrs(lambda: recs_router.get_deletion_proposals(
        category=category, refresh=True, recent_only=False, recent_days=7,
        user=SimpleNamespace(id=1, is_admin=True)), **mode)
    return out.get("message") or ""


NOT_SET_UP = "No Arr"

got = scan()
check("the arrs answer: every library is scanned, the day is done",
      got.cats == ["movie", "music", "show"] and not got.due and not got.warned, got)

for name, mode in (("no answer", {"server": False}), ("a 503", {"away": ARRS}),
                   ("a 401", {"away": ARRS, "status": 401})):
    got = scan(**mode)
    check(f"{name}: the scan stays due", got.due, got)
    check(f"{name}: its card is a failure that names the arrs",
          got.status == "error" and all(a.capitalize() in got.said for a in ARRS), got)
    said = analyze(**mode)
    check(f"{name}: Analyze names the arrs, not a missing setup",
          all(a.capitalize() in said for a in ARRS) and NOT_SET_UP not in said, said)

said = analyze("anime", away=("sonarr",))
check("one category: only the arr behind it is named",
      "Sonarr" in said and "Radarr" not in said and "Lidarr" not in said, said)

got = scan(away=("radarr",))
check("one arr away: the others are scanned and the day is done",
      got.cats == ["music", "show"] and not got.due, got)
check("...and the card says whose titles are missing",
      len(got.warned) == 1 and "Radarr" in got.warned[0] and "Sonarr" not in got.warned[0], got)

scan()
got = scan(away=ARRS, cached=True)
check("a 503 with an older listing in memory: scanned with that one",
      got.cats == ["movie", "music", "show"] and not got.due and not got.warned, got)

got = scan(empty=True)
check("libraries that are empty: nothing to do, the day is done",
      got.status == "skipped" and not got.due and NOT_SET_UP in got.said, got)
check("...and Analyze says so", NOT_SET_UP in analyze(empty=True))
got = scan(configured=())
check("no arr set up: nothing to do, the day is done",
      got.status == "skipped" and not got.due and NOT_SET_UP in got.said, got)
check("...and Analyze says so", NOT_SET_UP in analyze(configured=()))

# ── an Analyze that was queued for the node ─────────────────────────────────

def start_queued(*, later=0.0, **mode) -> SimpleNamespace:
    """One poll that finds the node free, ``later`` seconds on: did a run
    start, what was judged, and what the queue holds and says after it."""
    async def poll():
        clock = dq.time.monotonic
        dq.time = SimpleNamespace(time=dq.time.time, monotonic=lambda: clock() + later)
        try:
            started = await dq.kick()
            if started:
                await dq._mem["task"]
            req = await dq.pending()
            return SimpleNamespace(started=started, cats=sorted(scanned), req=req,
                                   said=word(dq.note(req), "en") or "")
        finally:
            dq.time = time
    got = with_arrs(poll, **mode)
    got.stored = dq._parse(get_state(dq.STATE_KEY))
    return got


def ask(category=None, recent_only=False):
    asyncio.run(dq.queue(1, category, recent_only, 7))


for name, mode in (("no answer", {"server": False}), ("a 503", {"away": ARRS})):
    ask()
    asked_at = dq._mem["req"]["at"]
    got = start_queued(**mode)
    check(f"queued, {name}: nothing was judged, so the request is kept, also over a restart",
          got.started and not got.cats and got.req and got.stored == got.req
          and got.req["at"] == asked_at, got)
    check("...and the banner names the arrs", all(a.capitalize() in got.said for a in ARRS), got)
got = start_queued()
check("the next poll seconds later does not ask the arrs again", not got.started and got.req, got)
got = start_queued(later=dq.RETRY_S + 1)
check("some minutes later, the arrs back: it runs by itself and is done",
      got.started and got.cats == ["movie", "music", "show"] and not got.req and not got.stored, got)

ask("movie")
acquire_state_lock("deletion_run")
got = start_queued()
release_state_lock("deletion_run")
check("queued while another analysis runs: kept, and the banner says so",
      got.started and not got.cats and got.req and "already running" in got.said, got)
got = start_queued(later=dq.RETRY_S + 1)
check("...it runs after that one", got.cats == ["movie"] and not got.req, got)

ask("movie", recent_only=True)
got = start_queued()                    # the stand-in has no import history: 404
check("just-arrived titles while the import history can't be read: kept, and the arr is named",
      got.started and not got.cats and got.req and "radarr" in got.said.lower(), got)

ask("movie")
start_queued(away=ARRS)
hosts.judge_ready = lambda: False
check("the node away again: the banner names the node", "is free" in (word(dq.note(dq._mem["req"]), "en") or ""))
hosts.judge_ready = lambda: True
ask("show")
got = start_queued()
check("a new click while one waits replaces it and starts at once", got.cats == ["show"] and not got.req, got)

ask()
got = start_queued(empty=True)
check("libraries that are empty: the request is done", got.started and not got.req, got)
ask()
got = start_queued(configured=())
check("no arr set up: the request is done", got.started and not got.req, got)

check.done()
