"""The Rediscover lane while Radarr or Sonarr does not answer.

A refresh replaces the lane even when nothing qualifies, so that an old one
does not stay. An arr that gave no answer is not an empty library: with no
earlier listing to fall back on, the stored lane stays until the next
refresh. A library that is empty, or an arr that is switched off, does
clear it.

A local aiohttp server stands in for the arrs; every title is invented.

    python tests/test_rediscover_arr_down.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta

from aiohttp import web

conn = app_db()

import src.services.arr_client as ac  # noqa: E402
import src.services.deletion_candidates as dc  # noqa: E402
import src.services.rec_art as rec_art  # noqa: E402
import src.services.recommendations_engine as engine  # noqa: E402
import src.services.scheduler as sched  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.models import CachedRecommendation as Rec, User, WatchHistoryEntry as W  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

task_monitor.persist = False
LONG_AGO = datetime.utcnow() - timedelta(days=3 * 365)
with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="alice", is_admin=True, is_active=True))
    db.commit()
    db.add(W(user_id=1, plex_user_id="p1", plex_item_id="f1", title="Film A", media_type="movie",
             viewed_at=LONG_AGO, completed=True))
    for e in range(1, 8):
        db.add(W(user_id=1, plex_user_id="p1", plex_item_id=f"e{e}", title=f"Part {e}", series_title="Series B",
                 media_type="show", viewed_at=LONG_AGO, completed=True, season=1, episode=e))
    db.commit()

LISTING = {
    "/api/v3/movie": [{"id": 1, "title": "Film A", "year": 2001, "hasFile": True, "sizeOnDisk": 1 << 20}],
    "/api/v3/series": [{"id": 2, "title": "Series B", "year": 2002, "seriesType": "standard",
                        "statistics": {"sizeOnDisk": 1 << 20}}],
}
MODE = {"status": 200, "empty": False}


async def _answer(request):
    if MODE["status"] != 200:
        return web.Response(status=MODE["status"], text="starting")
    return web.json_response([] if MODE["empty"] else LISTING[request.path])


async def _no_recs(**kw):
    return []


async def _score(user_id, cat, items, top_n=50):
    return list(items)[:top_n]


async def _art(title, cat, year=None):
    return None, None


async def _no_sleep(seconds, *a):
    await _sleep(0)


engine.generate_recommendations, engine.score_arr_items, rec_art.fetch_rec_art = _no_recs, _score, _art
_sleep, ac.asyncio.sleep = ac.asyncio.sleep, _no_sleep      # the wait between the retries of a 503


def refresh(status=200, *, empty=False, cached=False, configured=True, server=True) -> dict:
    """One refresh of films and series; the Rediscover titles stored after it.
    ``cached``: the last listing is still in memory, but no longer fresh."""
    MODE.update(status=status, empty=empty)
    if cached:
        for hit in dc._ARR_CACHE.values():
            hit["at"] -= dc._ARR_CACHE_TTL + 1
    else:
        dc._ARR_CACHE.clear()

    async def run():
        app = web.Application()
        app.router.add_get("/api/v3/{what}", _answer)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}" if configured else ""
        for name in ("RADARR", "SONARR"):
            setattr(settings, f"{name}_URL", url)
            setattr(settings, f"{name}_API_KEY", "test-key" if configured else "")
        if not server:
            await runner.cleanup()
        try:
            await sched._cache_recommendations(1, ["movie", "show"])
        finally:
            await runner.cleanup()
    asyncio.run(run())
    with conn.get_db_session() as db:
        return {c: t for c, t in db.query(Rec.category, Rec.title).filter(Rec.lane == "rediscover")}


BOTH = {"movie": "Film A", "show": "Series B"}
check("both arrs answer: a film and a series to rediscover", refresh() == BOTH)
check("no answer right after a start: the lanes stay", refresh(server=False) == BOTH)
refresh()
check("a 503 right after a start: the lanes stay", refresh(503) == BOTH)
refresh()
check("a 401: the lanes stay", refresh(401) == BOTH)
refresh()
check("a 401 with an older listing in memory: the lanes stay", refresh(401, cached=True) == BOTH)
refresh()
check("a 503 with an older listing in memory: the lanes are built from it", refresh(503, cached=True) == BOTH)
check("a library that is empty clears them", refresh(empty=True) == {})
refresh()
check("an arr that is switched off clears them", refresh(configured=False) == {})

check.done()
