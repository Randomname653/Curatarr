"""What an enrichment run keeps of a title while a game holds the GPU.

Pinned through ``_run_enrichment`` on the real app database and a real
metadata cache, with the fetch answering from a script: the summariser is not
asked, the fetched data is cached for the next run and the status row says
the title waits for it. A locked database is tried again, any other error
leaves the title as it was.

    python tests/test_enrichment_game_pause.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging
import sqlite3
import threading
from datetime import datetime, timedelta

from sqlalchemy import event

from src.cache import metadata_cache
from src.database.connection import get_db_session
from src.database.models import EnrichmentStatus, User
from src.database.runner import run_write
from src.services.clock import utc_now

app_db()
with get_db_session() as _db:
    _db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    _db.commit()
    engine = _db.get_bind()

from src.services import enrichment_pipeline as pipe  # noqa: E402
from src.services import llm_lane, llm_priority, media_enricher as me, process_monitor  # noqa: E402
from src.services import taste_engine, verification_session  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

WAITS = "api_cached — LLM pending"
OLD = datetime(2026, 1, 2, 3, 4, 5)


class _Lines(logging.Handler):
    """Warnings of a run, wherever the code that writes them lives."""
    def __init__(self):
        super().__init__(logging.WARNING)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


log = _Lines()
logging.getLogger("src.services").addHandler(log)


class Store:
    """Fails the first ``fail`` writes of a status row with ``error`` and
    notes the thread each one came from."""
    def __init__(self):
        self.reset(0, "")

    def reset(self, fail, error):
        self.fail, self.error, self.threads = fail, error, []

    def __call__(self, conn, cursor, statement, parameters, context, executemany):
        if statement.startswith(("INSERT INTO enrichment_status", "UPDATE enrichment_status")):
            self.threads.append(threading.current_thread().name)
            if len(self.threads) <= self.fail:
                raise sqlite3.OperationalError(self.error)


store = Store()
event.listen(engine, "before_cursor_execute", store)


def item(key, cat="movie", **more):
    return {"plex_rating_key": key, "media_type": cat, "title": f"Title {key}", **more}


def row(key):
    with get_db_session() as db:
        r = db.query(EnrichmentStatus).filter_by(plex_rating_key=key).one_or_none()
        return None if r is None else {c.name: getattr(r, c.name) for c in r.__table__.columns}


def cached(key):
    with metadata_cache.MetadataCache() as mc:
        return mc.get_cache(key)


async def nothing(*a, **kw):
    return None


real_sleep = asyncio.sleep


class Run:
    """One run over ``items`` with a game running."""
    def __init__(self, *items, rows=(), lane=llm_lane.NONE, fail=0, error="", slow=None):
        with get_db_session() as db:
            db.query(EnrichmentStatus).delete()
            for r in rows:
                db.add(EnrichmentStatus(**r))
            db.commit()
        log.lines.clear()
        self.polished, self.unloads, self.waits = [], 0, []

        async def fetch(**kw):
            raw = {"title": kw["title"], "media_type": kw["media_type"], "overview": "Invented."}
            if slow:
                raw.update(_remaining_tasks=slow(), _live_raw_ref=raw, _finalize_id_key="x")
            return raw

        async def polish(raw):
            self.polished.append(raw["title"])
            return {"source": "tmdb+llm", "title": raw["title"], "media_type": raw["media_type"],
                    "genres": [], "themes": [], "mood": []}

        async def collect(*a):
            return list(items)

        async def unload(*a, **kw):
            self.unloads += 1
            return []

        async def sleep(s, *a):
            if s >= 1:
                self.waits.append(s)
                s = 0
            return await real_sleep(s, *a)

        me.fetch_and_prepare_raw, me.process_and_save, pipe.collect_items = fetch, polish, collect
        process_monitor.unload_llm_models = unload
        llm_lane.lane = lambda role=None, **kw: lane
        known = set(task_monitor._tasks)

        async def go():
            self.writer = await run_write(lambda: threading.current_thread().name)
            store.reset(fail, error)
            await pipe._run_enrichment(1, sorted({i["media_type"] for i in items}), "both", None)

        asyncio.sleep = sleep
        try:
            self.before = utc_now()
            asyncio.run(go())
            self.after = utc_now()
        finally:
            asyncio.sleep = real_sleep
        self.threads = list(store.threads)
        store.reset(0, "")
        self.card = [t for k, t in task_monitor._tasks.items() if k not in known and t.total][0]
        self.lines = list(log.lines)


real = (me.fetch_and_prepare_raw, me.process_and_save, pipe.collect_items, pipe._enrichment_order,
        process_monitor.unload_llm_models, process_monitor.is_game_running, llm_lane.lane,
        llm_priority.wait_for_enrichment_slot, llm_priority.make_room_for_summarizer,
        taste_engine.compute_all_taste_vectors, verification_session.start_verification_session,
        metadata_cache.acache_set)
process_monitor.is_game_running = lambda: True
llm_priority.wait_for_enrichment_slot = nothing
llm_priority.make_room_for_summarizer = nothing
taste_engine.compute_all_taste_vectors = nothing
verification_session.start_verification_session = nothing
pipe._enrichment_order = lambda items, ts: items

try:
    print("a new title")
    r = Run(item("m1"), item("m2"))
    s = row("m1")
    check("the summariser is not asked and its models are unloaded once",
          r.polished == [] and r.unloads == 1, (r.polished, r.unloads))
    check("the row says the title waits for it", s and (
        s["title"], s["media_category"], s["enriched"], s["error"]) == ("Title m1", "movie", True, WAITS), s)
    check("... stamped now, in UTC", r.before <= s["enriched_at"] <= r.after, s["enriched_at"])
    check("... and no attempt is counted", not s["attempt_count"] and s["next_retry_at"] is None, s)
    hit = cached("raw_prefetch:m1")
    check("the fetched data is cached under the title's own key", hit and hit["response"] == {
        "title": "Title m1", "media_type": "movie", "overview": "Invented."}, hit)
    left = datetime.fromisoformat(hit["expires_at"]) - utc_now()
    check("... for a week", timedelta(days=6, hours=23) < left <= timedelta(days=7), left)
    check("no finished profile is cached", cached("enriched:movie:m1") is None)
    check("every title gets its row", row("m2")["error"] == WAITS and len(r.threads) == 2, r.threads)
    check("the rows are written on the database's writer thread", set(r.threads) == {r.writer}, r.threads)
    check("nothing is logged as a fault", r.lines == [], r.lines)
    check("the card counts them as cached", "(2 API-cached, LLM paused for game)" in r.card.summary,
          r.card.summary)

    print("a series, and a title that has a row")
    r = Run(item("s1", "show", series_title="Series S"))
    check("the row carries the series, not the episode",
          (row("s1")["title"], row("s1")["media_category"]) == ("Series S", "show"), row("s1"))
    r = Run(item("m3"), rows=[
        dict(plex_rating_key="m3", title="Old Name", media_category="anime", enriched=False,
             enriched_at=OLD, error="Processing failed", attempt_count=3, next_retry_at=OLD,
             fetch_tier="fast"),
        dict(plex_rating_key="m9", title="Title m3", media_category="movie", enriched=False)])
    s = row("m3")
    check("it is found by its key and takes the new name and category",
          (s["title"], s["media_category"], s["enriched"], s["error"]) == ("Title m3", "movie", True, WAITS)
          and s["enriched_at"] >= r.before, s)
    check("its attempts and its tier stay",
          (s["attempt_count"], s["next_retry_at"], s["fetch_tier"]) == (3, OLD, "fast"), s)
    check("another row with the same name is left alone",
          row("m9")["enriched"] is False and row("m9")["error"] is None, row("m9"))

    print("slow sources still under way")
    tasks: dict = {}

    def slow():
        tasks["a"] = asyncio.get_running_loop().create_task(asyncio.Event().wait())
        return tasks

    Run(item("m4"), slow=slow)
    check("they are given up, and none of them is in the cached data",
          tasks["a"].cancelled() and set(cached("raw_prefetch:m4")["response"]) == {
              "title", "media_type", "overview"}, cached("raw_prefetch:m4"))

    print("the processor can take the summariser")
    r = Run(item("m5"), lane=llm_lane.CPU)
    check("the title is summarised as usual", r.polished == ["Title m5"] and r.unloads == 0
          and row("m5")["error"] is None and cached("raw_prefetch:m5") is None, row("m5"))

    print("the stores fail")
    r = Run(item("m6"), fail=4, error="database is locked")
    check("a locked database is tried five times, waiting longer each time",
          r.waits == [1.0, 2.0, 3.0, 4.0] and len(r.threads) == 5 and row("m6")["error"] == WAITS,
          (r.waits, r.threads))
    r = Run(item("m7"), item("m8"), fail=5, error="database is locked")
    check("after the fifth the title is skipped and the next one goes on",
          r.waits == [1.0, 2.0, 3.0, 4.0] and row("m7") is None and row("m8")["error"] == WAITS
          and [x.split(":")[0] for x in r.lines] == ["Consumer error [movie] 'Title m7'"], (r.waits, r.lines))
    check("... its data stays cached", cached("raw_prefetch:m7") is not None)
    r = Run(item("m10"), fail=1, error="disk I/O error")
    check("another error is not tried again", r.waits == [] and len(r.threads) == 1
          and row("m10") is None and len(r.lines) == 1, (r.waits, r.lines))

    async def no_cache(key, response, days=7):
        raise RuntimeError("no cache")

    metadata_cache.acache_set = no_cache
    r = Run(item("s2", "show", series_title="Series T"))
    metadata_cache.acache_set = real[-1]
    check("a cache that fails is logged with the title, and the row is written all the same",
          r.lines == ["[game-mode] raw cache write top-up crashed for 'Series T': RuntimeError('no cache')"]
          and row("s2")["error"] == WAITS, r.lines)
finally:
    event.remove(engine, "before_cursor_execute", store)
    (me.fetch_and_prepare_raw, me.process_and_save, pipe.collect_items, pipe._enrichment_order,
     process_monitor.unload_llm_models, process_monitor.is_game_running, llm_lane.lane,
     llm_priority.wait_for_enrichment_slot, llm_priority.make_room_for_summarizer,
     taste_engine.compute_all_taste_vectors, verification_session.start_verification_session,
     metadata_cache.acache_set) = real

check.done()
