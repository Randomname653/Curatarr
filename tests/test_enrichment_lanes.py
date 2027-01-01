"""How an enrichment run fetches its categories side by side.

Pinned through ``_run_enrichment`` on the real app database, with the fetch
answering from a script: every category has its own workers, as many as its
source takes, so a slow one holds no other back. A category ends with its last
worker, and a cancelled run takes no further title.

    python tests/test_enrichment_lanes.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging

from src.database.connection import get_db_session
from src.database.models import EnrichmentStatus, User

app_db()
with get_db_session() as _db:
    _db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    _db.commit()

from src.services import enrichment_pipeline as pipe, enrichment_polish  # noqa: E402
from src.services import llm_priority, media_enricher as me, ollama_hosts, process_monitor  # noqa: E402
from src.services import taste_engine, verification_session  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

STARTED = ("[enrichment] Producer lanes started (%d categories, %d items total, per-cat output queue "
           "depth 500, round-robin consumer batch=10). Consumer is the ceiling at ~16/min.")
ABORTED = ("[enrichment] Producer lanes aborted (status=skipped). Consumer will drain the remaining "
           "queues and exit.")


class _Lines(logging.Handler):
    """The run's lines about its lanes, wherever the code that writes them
    lives, on one timeline with the fetches."""
    def __init__(self):
        super().__init__()
        self.events = []

    def emit(self, record):
        msg = record.getMessage()
        if msg.startswith("[enrichment] "):
            self.events.append((record.levelname, msg))


log = _Lines()
logging.getLogger("src.services").addHandler(log)
logging.getLogger("src.services").setLevel(logging.INFO)


async def nothing(*a, **kw):
    return None


async def saved(*a, **kw):
    return True


async def until(cond, what):
    for _ in range(4000):
        if cond():
            return
        await asyncio.sleep(0.005)
    raise AssertionError(f"never happened: {what}")


def cat_of(key):
    return key.rstrip("0123456789")


class Guard(pipe.OutageGuard):
    """Notes what had been answered when the attempts are taken back."""
    async def take_back(self):
        log.events.append("take back")
        await super().take_back()


class Run:
    """One run over ``{category: number of titles}``. ``fetch(run, key)``
    runs before a title's fetch answers."""
    def __init__(self, counts, fetch=None, *, cancel_when=None):
        with get_db_session() as db:
            db.query(EnrichmentStatus).delete()
            db.commit()
        log.events.clear()
        self.fetched, self.answered, self.polished = [], [], []
        self.now, self.most, self.broken_off = {}, {}, []
        self.left = None
        known = set(task_monitor._tasks)
        items = [{"plex_rating_key": f"{cat}{i}", "media_type": cat, "title": f"{cat}{i}"}
                 for cat, n in counts.items() for i in range(n)]

        async def _fetch(**kw):
            key, cat = kw["plex_rating_key"], kw["media_type"]
            self.fetched.append(key)
            log.events.append(key)
            self.now[cat] = self.now.get(cat, 0) + 1
            self.most[cat] = max(self.most.get(cat, 0), self.now[cat])
            try:
                if fetch:
                    await fetch(self, key)
            except asyncio.CancelledError:
                self.broken_off.append(key)
                raise
            finally:
                self.now[cat] -= 1
            self.answered.append(key)
            log.events.append(f"{key} answered")
            return {"title": key, "media_type": cat}

        async def _polish(raw):
            self.polished.append(raw["title"])
            return {"source": "tmdb+llm", "title": raw["title"], "media_type": raw["media_type"]}

        async def collect(*a):
            return items

        self.find_card = lambda: next(
            (t for k, t in task_monitor._tasks.items() if k not in known and t.total), None)

        async def go():
            # A run ends normally when it is cancelled, so a timeout around
            # it would pass for an end of its own.
            task = asyncio.create_task(pipe._run_enrichment(1, list(counts), "both", None))
            if cancel_when:
                await until(lambda: cancel_when(self), "the moment to cancel")
                task.cancel()
            _, late = await asyncio.wait({task}, timeout=20)
            if late:
                task.cancel()
                await task
                raise AssertionError("the run never ended")
            await task
            # Read inside the loop: closing it would cancel what is left.
            await asyncio.sleep(0)
            self.left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()
                         and "enrichment" in t.get_coro().cr_code.co_filename]

        me.fetch_and_prepare_raw, me.process_and_save, pipe.collect_items = _fetch, _polish, collect
        asyncio.run(go())
        self.card = self.find_card()
        self.events = list(log.events)

    def of(self, cat, keys=None):
        return [k for k in (self.fetched if keys is None else keys) if cat_of(k) == cat]


def keys(cat, n):
    return [f"{cat}{i}" for i in range(n)]


_patched = [(me, "fetch_and_prepare_raw"), (me, "process_and_save"), (pipe, "collect_items"),
            (pipe, "_enrichment_order"), (pipe, "OutageGuard"), (enrichment_polish, "_write_enrichment_db"),
            (ollama_hosts, "split"), (process_monitor, "is_game_running"),
            (llm_priority, "wait_for_enrichment_slot"), (llm_priority, "make_room_for_summarizer"),
            (taste_engine, "compute_all_taste_vectors"),
            (verification_session, "start_verification_session")]
real = [(mod, name, getattr(mod, name)) for mod, name in _patched]
pipe._enrichment_order = lambda items, ts: items
pipe.OutageGuard = Guard
enrichment_polish._write_enrichment_db = saved
ollama_hosts.split = lambda: False
process_monitor.is_game_running = lambda: False
llm_priority.wait_for_enrichment_slot = nothing
llm_priority.make_room_for_summarizer = nothing
taste_engine.compute_all_taste_vectors = nothing
verification_session.start_verification_session = nothing

try:
    print("workers")
    ALL = {"movie": 12, "show": 12, "anime": 12, "music": 12, "other": 12}
    WORKERS = {"movie": 4, "show": 2, "anime": 1, "music": 1, "other": 4}

    async def a_moment(run, key):
        await asyncio.sleep(0.003)

    r = Run(ALL, a_moment)
    check("each category fetches as many titles at once as its source takes", r.most == WORKERS, r.most)
    check("every title is fetched once, each category in its own order",
          all(r.of(c) == keys(c, 12) for c in ALL), r.fetched)
    check("the log names every lane, then the whole, before the first fetch", r.events[:6] == [
        ("INFO", f"[enrichment] lane '{c}': 12 items, {n} workers") for c, n in WORKERS.items()
    ] + [("INFO", STARTED % (5, 60))], r.events[:6])
    check("the lanes begin in the order of the categories",
          r.events[6:18] == keys("movie", 4) + keys("show", 2) + ["anime0", "music0"] + keys("other", 4),
          r.events[6:18])
    check("the attempts are looked at once, after the last answer",
          r.events[-1] == "take back" and r.events.count("take back") == 1, r.events[-3:])
    check("a run that ends by itself warns about nothing",
          not any(e[0] == "WARNING" for e in r.events if isinstance(e, tuple)), r.events)

    r = Run({"movie": 2, "show": 0, "music": 1})
    check("a category without titles has no lane", r.events[:3] == [
        ("INFO", "[enrichment] lane 'movie': 2 items, 4 workers"),
        ("INFO", "[enrichment] lane 'music': 1 items, 1 workers"),
        ("INFO", STARTED % (2, 3))], r.events[:3])

    print("a slow source")

    async def music_last(run, key):
        if key == "music0":
            await until(lambda: len(run.of("movie", run.answered)) == 30
                        and len(run.of("anime", run.answered)) == 9, "the others fetched")

    r = Run({"music": 3, "movie": 30, "anime": 9}, music_last)
    check("the others are through before its first answer",
          r.answered.index("music0") == 39 and r.answered[40:] == ["music1", "music2"], r.answered[-4:])

    async def one_late(run, key):
        if key == "movie1":
            await until(lambda: len(run.polished) == 5, "all others summarised")

    r = Run({"movie": 6}, one_late)
    check("a category ends with its last worker: the late title is summarised too",
          r.polished[-1] == "movie1" and sorted(r.polished) == keys("movie", 6)
          and r.card.processed == 6, r.polished)

    print("a fetch that is broken off")

    async def broken(run, key):
        if key == "music1":
            raise asyncio.CancelledError
        await asyncio.sleep(0.002)

    r = Run({"music": 4, "movie": 9}, broken)
    check("its worker ends, and with it a category that has only one",
          r.of("music") == ["music0", "music1"], r.of("music"))
    check("... the other category and the run go on to their end",
          sorted(r.polished) == sorted(keys("movie", 9) + ["music0"])
          and r.card.status.value == "done", (r.polished, r.card.status))

    async def one_of_four(run, key):
        if key == "movie0":
            raise asyncio.CancelledError
        await asyncio.sleep(0.002)

    r = Run({"movie": 9}, one_of_four)
    check("a category with more workers loses that title only",
          r.polished and sorted(r.polished) == keys("movie", 9)[1:] and r.events[-1] == "take back", r.polished)

    print("cancelled on its card")

    async def cancel(run, key):
        if key == "music1":
            await until(lambda: len(run.now) == 2 and run.now["movie"] == 4, "all workers busy")
            task_monitor.cancel(run.find_card().id)
        elif cat_of(key) == "movie":
            await until(lambda: run.find_card().status.value == "skipped", "the cancel")

    r = Run({"music": 9, "movie": 9}, cancel)
    check("what is being fetched is finished, no other title is begun",
          sorted(r.fetched) == sorted(keys("music", 2) + keys("movie", 4)) and not r.broken_off, r.fetched)
    check("the attempts are still looked at, then the log says so",
          r.events[-2:] == ["take back", ("WARNING", ABORTED)], r.events[-3:])

    print("stopped from outside")

    async def hang(run, key):
        await asyncio.sleep(60)

    r = Run({"music": 5, "movie": 9}, hang, cancel_when=lambda run: len(run.fetched) == 5)
    check("the fetches under way are broken off and no other is begun",
          sorted(r.broken_off) == sorted(["music0"] + keys("movie", 4)) and len(r.fetched) == 5,
          (r.broken_off, r.fetched))
    check("no worker is left behind, nothing is taken back", r.left == [] and "take back" not in r.events,
          (r.left, r.events))
    check("the card says cancelled", r.card.status.value == "skipped", r.card.status)
finally:
    for mod, name, was in real:
        setattr(mod, name, was)

check.done()
