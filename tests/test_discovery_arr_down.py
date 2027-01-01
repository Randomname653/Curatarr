"""The Discovery lane while the arr behind it does not answer.

Discovery offers titles to acquire, so everything owned is filtered out. An
arr that gave no listing is not an empty library: without one the filter
knows nothing, so no picks are made and the stored lane stays until the next
refresh. A library that is empty, or an arr that is switched off, filters
nothing and the lane is written.

A local aiohttp server stands in for the arrs; every title is invented.

    python tests/test_discovery_arr_down.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from types import SimpleNamespace

from aiohttp import web

conn = app_db()

import src.routers.recommendations as recs_router  # noqa: E402
import src.services.arr_client as ac  # noqa: E402
import src.services.deletion_candidates as dc  # noqa: E402
import src.services.media_enricher as me  # noqa: E402
import src.services.rec_art as rec_art  # noqa: E402
import src.services.recommendations_engine as engine  # noqa: E402
import src.services.scheduler as sched  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.models import CachedRecommendation as Rec, TasteVectorEntry, User  # noqa: E402
from src.services.i18n import category as cat_name, spec  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

task_monitor.persist = False
CATS = ["movie", "show", "music"]
with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="alice", is_admin=True, is_active=True))
    db.flush()
    db.add(TasteVectorEntry(user_id=1, genre_affinity=json.dumps(
        {c: {"genre_affinity": {"Drama": 1.0}, "top_titles": []} for c in CATS})))
    db.commit()

LISTING = {
    "/api/v3/movie": [{"id": 1, "title": "Owned movie", "hasFile": True, "sizeOnDisk": 1 << 20}],
    "/api/v3/series": [{"id": 2, "title": "Owned show", "seriesType": "standard"}],
    "/api/v1/artist": [{"id": 3, "artistName": "Owned music"}],
}
MODE = {"status": 200, "empty": False}
asked, notes = [], []


async def _answer(request):
    if MODE["status"] != 200:
        return web.Response(status=MODE["status"], text="starting")
    return web.json_response([] if MODE["empty"] else LISTING[request.path])


async def _llm(prompt, max_tokens=800, **kw):
    """The curator names one owned title and one new one, whatever it is told."""
    asked.append(prompt)
    cat = next(c for c in CATS if f"{c} " in prompt.lower())
    return json.dumps([{"title": f"{kind} {cat}", "reason": "r", "confidence": 0.5} for kind in ("Owned", "New")])


async def _nothing(*a, **kw):
    return []


async def _no_profile(*a, **kw):
    return None


async def _art(title, cat, year=None):
    return None, None


async def _no_sleep(seconds, *a):
    await _sleep(0)


engine._call_llm, engine._get_trending, engine._get_music_neighbors = _llm, _nothing, _nothing
me.ensure_verified_data, rec_art.fetch_rec_art = _no_profile, _art
_sleep, ac.asyncio.sleep = ac.asyncio.sleep, _no_sleep      # the wait between the retries of a 503
_update = task_monitor.update


def _noted(task, *a, **kw):
    notes.append((kw.get("message"), kw.get("level")))
    return _update(task, *a, **kw)


task_monitor.update = _noted


def refresh(status=200, *, empty=False, cached=False, configured=True, server=True, keep=False) -> dict:
    """One refresh; the Discovery titles stored after it, by category.
    ``cached``: the last listing is still in memory, but no longer fresh.
    ``keep``: the stored lane is an earlier one, named "Stored <category>"."""
    MODE.update(status=status, empty=empty)
    asked.clear()
    notes.clear()
    if cached:
        for hit in dc._ARR_CACHE.values():
            hit["at"] -= dc._ARR_CACHE_TTL + 1
    else:
        dc._ARR_CACHE.clear()
    with conn.get_db_session() as db:
        db.query(Rec).delete()
        if keep:
            db.add_all(Rec(user_id=1, category=c, lane="discovery", title=f"Stored {c}") for c in CATS)
        db.commit()

    async def run():
        app = web.Application()
        app.router.add_get("/api/{version}/{what}", _answer)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}" if configured else ""
        for name in ("RADARR", "SONARR", "LIDARR"):
            setattr(settings, f"{name}_URL", url)
            setattr(settings, f"{name}_API_KEY", "test-key" if configured else "")
        if not server:
            await runner.cleanup()
        try:
            await sched._cache_recommendations(1, CATS)
        finally:
            await runner.cleanup()
    asyncio.run(run())
    out: dict = {c: set() for c in CATS}
    with conn.get_db_session() as db:
        for c, t in db.query(Rec.category, Rec.title).filter(Rec.lane == "discovery"):
            out[c].add(t)
    return out


def on_demand() -> list:
    """What the page gets from a GET with nothing stored, the arrs as the last refresh left them."""
    user = SimpleNamespace(id=1, is_admin=True)
    return asyncio.run(recs_router._get_recommendations_impl(
        None, 8, False, "cache", None, user))["recommendations"]


NEW = {c: {f"New {c}"} for c in CATS}
ALL = {c: {f"New {c}", f"Owned {c}"} for c in CATS}
STORED = {c: {f"Stored {c}"} for c in CATS}
WAITS = [(spec("task.recs.owned_unread", cat=cat_name(c)), "warn") for c in CATS]

got = refresh(keep=True)
check("the arrs answer: only what is not owned", got == NEW, got)
check("...and the card has nothing to warn about", not any(level == "warn" for _, level in notes), notes)
for name, mode in (("no answer right after a start", {"server": False}),
                   ("a 503 right after a start", {"status": 503}),
                   ("a 401", {"status": 401})):
    got = refresh(**mode)
    check(f"{name}: nothing owned is offered", not any("Owned" in t for c in CATS for t in got[c]), got)
    got = refresh(**mode, keep=True)
    check(f"{name}: the stored lanes stay", got == STORED, got)
    check(f"{name}: the curator is not asked", asked == [], len(asked))
    check(f"{name}: the card says so", [n for n in notes if n[1] == "warn"] == WAITS, notes)
refresh()
got = refresh(503, cached=True)
check("a 503 with an older listing in memory: filtered with that one", got == NEW, got)
got = refresh(empty=True)
check("a library that is empty: nothing to filter", got == ALL, got)
check("the page's own request with nothing stored: an empty answer, no error",
      refresh(401) == {c: set() for c in CATS} and on_demand() == [], asked)
got = refresh(configured=False)
check("arrs that are switched off: nothing to filter", got == ALL, got)

check.done()
