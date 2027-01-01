"""What happens to one fetched title at the summariser of an enrichment run.

Pinned through ``_run_enrichment`` on the real app database, with the fetch
and the summariser answering from a script: the title waits for its turn on
the GPU, is summarised and saved, and only then the sources still under way
are merged in, so the title shows as provisional until they are. While a game
holds the GPU its data is only kept.

    python tests/test_enrichment_polish.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging

from sqlalchemy import event

from src.database.connection import get_db_session
from src.database.models import EnrichmentStatus, User

app_db()
with get_db_session() as _db:
    _db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    _db.commit()
    engine = _db.get_bind()

from src.services import bg_tasks, enrichment_pipeline as pipe, llm_lane, llm_priority  # noqa: E402
from src.services import media_enricher as me, process_monitor  # noqa: E402
from src.services import taste_engine, verification_session  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

WAITS = "api_cached — LLM pending"


class _Lines(logging.Handler):
    """Warnings of a run, wherever the code that writes them lives."""
    def __init__(self):
        super().__init__(logging.WARNING)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


log = _Lines()
logging.getLogger("src.services").addHandler(log)


def item(key, cat="movie", **more):
    return {"plex_rating_key": key, "media_type": cat, "title": f"Title {key}", **more}


def row(key):
    with get_db_session() as db:
        r = db.query(EnrichmentStatus).filter_by(plex_rating_key=key).one_or_none()
        return None if r is None else {c.name: getattr(r, c.name) for c in r.__table__.columns}


class Source:
    """A source still under way, as far as giving it up goes."""
    def __init__(self, breaks=False):
        self.breaks, self.given_up = breaks, 0

    def cancel(self):
        self.given_up += 1
        if self.breaks:
            raise RuntimeError("no cancel")


events: list = []


def _writes(conn, cursor, statement, parameters, context, executemany):
    if statement.startswith(("INSERT INTO enrichment_status", "UPDATE enrichment_status")):
        events.append("write")


event.listen(engine, "before_cursor_execute", _writes)


async def nothing(*a, **kw):
    return None


class Run:
    """One run over ``items``, one title after the other.

    ``raws`` holds what a title's fetch carries besides its data, ``answers``
    what the summariser says to it (an exception is raised), ``game`` is asked
    for every title."""
    def __init__(self, *items, raws=None, answers=None, game=lambda key: False, lane=llm_lane.NONE,
                 unload_error=None):
        with get_db_session() as db:
            db.query(EnrichmentStatus).delete()
            db.commit()
        log.lines.clear()
        events.clear()
        self.asked, self.merged, self.tracked, self.unloads = [], [], [], 0
        raws, answers = raws or {}, answers or {}
        order = [i["plex_rating_key"] for i in items]
        looked = iter(order)

        async def fetch(**kw):
            return {"title": kw["title"], "media_type": kw["media_type"], "overview": "Invented.",
                    **raws.get(kw["plex_rating_key"], {})}

        async def slot(*a, **kw):
            events.append("slot")

        async def room(*a, **kw):
            events.append("room")

        async def polish(raw):
            events.append("polish")
            key = raw["title"].split()[-1]
            self.asked.append((key, dict(raw)))
            answer = answers.get(key, {})
            if isinstance(answer, Exception):
                raise answer
            return answer if answer is None else {
                "source": "tmdb+llm", "title": raw["title"], "media_type": raw["media_type"],
                "genres": [], "themes": [], "mood": [], **answer}

        async def merge(*args):
            events.append("merge")
            self.merged.append(args)
            self.seen = await asyncio.to_thread(row, args[0])

        def track(coro, *a, **kw):
            self.tracked.append(real_track(coro, *a, **kw))
            return self.tracked[-1]

        async def collect(*a):
            return list(items)

        async def unload(*a, **kw):
            events.append("unload")
            self.unloads += 1
            if unload_error:
                raise unload_error
            return []

        me.fetch_and_prepare_raw, me.process_and_save, pipe.collect_items = fetch, polish, collect
        me._finalize_streaming_merge, bg_tasks.track_task = merge, track
        llm_priority.wait_for_enrichment_slot, llm_priority.make_room_for_summarizer = slot, room
        process_monitor.unload_llm_models = unload
        process_monitor.is_game_running = lambda: game(next(looked))
        llm_lane.lane = lambda role=None, **kw: lane if role == "summarizer" else llm_lane.GPU
        known = set(task_monitor._tasks)

        async def go():
            await pipe._run_enrichment(1, sorted({i["media_type"] for i in items}), "both", None)
            await asyncio.gather(*self.tracked)     # the merges left in the background

        asyncio.run(go())
        self.events = list(events)
        self.card = [t for k, t in task_monitor._tasks.items() if k not in known and t.total][0]
        self.lines = list(log.lines)

    def polished(self):
        return [key for key, _ in self.asked]


_patched = [(me, "fetch_and_prepare_raw"), (me, "process_and_save"), (me, "_finalize_streaming_merge"),
            (pipe, "collect_items"), (pipe, "_enrichment_order"), (bg_tasks, "track_task"),
            (llm_priority, "wait_for_enrichment_slot"), (llm_priority, "make_room_for_summarizer"),
            (process_monitor, "unload_llm_models"), (process_monitor, "is_game_running"),
            (llm_lane, "lane"), (taste_engine, "compute_all_taste_vectors"),
            (verification_session, "start_verification_session")]
real = [(mod, name, getattr(mod, name)) for mod, name in _patched]
real_track = bg_tasks.track_task
taste_engine.compute_all_taste_vectors = nothing
verification_session.start_verification_session = nothing
pipe._enrichment_order = lambda items, ts: items

try:
    print("a title with sources still under way")
    src, live = {"late": Source()}, {"title": "live"}
    r = Run(item("a1", "show"), raws={"a1": {
        "_remaining_tasks": src, "_live_raw_ref": live, "_live_sources_state": {"late": {}},
        "_finalize_media_type": "anime", "_finalize_id_key": "id-1", "_finalize_is_anime": True,
        "_cache_key": "kept"}}, answers={"a1": {"provisional": True}})
    check("it waits for its turn, then for room, is summarised, saved, and then the rest is merged",
          [e for i, e in enumerate(r.events) if e != r.events[i - 1] or not i]
          == ["slot", "room", "polish", "write", "merge"], r.events)
    check("what only the merge needs is not shown to the summariser", r.asked == [("a1", {
        "title": "Title a1", "media_type": "show", "overview": "Invented.", "_cache_key": "kept"})], r.asked)
    check("the merge gets the row's key, the sources and the kind of the fetch",
          r.merged == [("a1", live, src, "anime", "id-1", True)]
          and r.merged[0][1] is live and r.merged[0][2] is src, r.merged)
    check("... and finds the title saved as provisional", r.seen and r.seen["enriched"] is True
          and r.seen["provisional"] is True, r.seen)
    check("... and is kept from the garbage collector", len(r.tracked) == 1, r.tracked)
    check("the sources are not given up", src["late"].given_up == 0)

    r = Run(item("a2", "show"), raws={"a2": {"_remaining_tasks": src, "_live_raw_ref": live}})
    check("a fetch that names no kind is merged as the title's category",
          r.merged == [("a2", live, src, "show", None, False)], r.merged)

    print("nothing left to merge")
    r = Run(item("b1"), item("b2"), item("b3"), raws={
        "b1": {"_remaining_tasks": {}, "_live_raw_ref": live}, "b2": {"_remaining_tasks": src}})
    check("no merge starts without open sources or without the fetch's own data",
          r.merged == [] and r.tracked == [] and r.polished() == ["b1", "b2", "b3"], r.merged)
    check("every title is saved", all(row(k)["enriched"] for k in ("b1", "b2", "b3")))

    print("the summariser fails")
    more = {"_remaining_tasks": src, "_live_raw_ref": live}
    r = Run(item("c1"), raws={"c1": more}, answers={"c1": None})
    check("no answer leaves the title due, no attempt counted", row("c1")["enriched"] is False
          and row("c1")["error"] == "Processing failed" and not row("c1")["attempt_count"], row("c1"))
    check("... and the sources are merged all the same", len(r.merged) == 1, r.merged)
    r = Run(item("c2", "show", series_title="Series C"), item("c3", "show"), raws={"Series C": more, "c2": more},
            answers={"C": RuntimeError("no model")})
    check("an error is logged with category and title, and nothing is saved or merged",
          len(r.lines) == 1 and r.lines[0].startswith("Consumer error [show] 'Series C': no model\n")
          and row("c2") is None and r.merged == [], r.lines)
    check("... the next title goes on and both count", row("c3")["enriched"] is True
          and r.card.processed == 2 and r.card.summary == "2 of 2 items processed", r.card.summary)
    r = Run(item("c4"), answers={"c4": {"source": "not_found"}})
    check("a title nobody knows after all counts as an attempt", row("c4")["attempt_count"] == 1, row("c4"))

    print("a game comes and goes")
    r = Run(item("d1"), item("d2"), item("d3"), item("d4"), item("d5"),
            game=lambda key: key in ("d2", "d3", "d5"))
    check("it is asked for every title: only those without a game are summarised",
          r.polished() == ["d1", "d4"] and [row(f"d{n}")["error"] for n in range(1, 6)]
          == [None, WAITS, WAITS, None, WAITS], r.polished())
    check("the models are unloaded once, after the first title is kept",
          r.unloads == 1 and r.events[r.events.index("unload") - 1] == "write"
          and r.events.count("slot") == 2, r.events)
    check("the card tells the kept ones apart",
          r.card.summary == "5 of 5 items processed (3 API-cached, LLM paused for game)", r.card.summary)

    print("where the summariser may run during a game")
    got = {(game, lane): Run(item("e1"), game=lambda key, g=game: g, lane=lane).polished() == ["e1"]
           for game in (True, False) for lane in (llm_lane.GPU, llm_lane.CPU, llm_lane.NONE)}
    check("only on the processor; without a game always", got == {
        (True, llm_lane.GPU): False, (True, llm_lane.CPU): True, (True, llm_lane.NONE): False,
        (False, llm_lane.GPU): True, (False, llm_lane.CPU): True, (False, llm_lane.NONE): True}, got)

    print("sources under way when the game is there")
    one, two, three = Source(breaks=True), Source(), Source()
    r = Run(item("f1"), item("f2"), raws={
        "f1": {"_remaining_tasks": {"x": one, "y": two}, "_live_raw_ref": live},
        "f2": {"_remaining_tasks": [three], "_live_raw_ref": live}}, game=lambda key: True)
    check("all are given up, also after one that cannot be, in a dict or a list",
          (one.given_up, two.given_up, three.given_up) == (1, 1, 1) and r.merged == [] and r.lines == [],
          (one.given_up, two.given_up, three.given_up, r.lines))
    r = Run(item("g1"), item("g2"), game=lambda key: True, unload_error=RuntimeError("no host"))
    check("models that cannot be unloaded are one logged error, the titles stay kept",
          r.unloads == 1 and len(r.lines) == 1 and r.lines[0].startswith("Consumer error [movie] 'Title g1': no host")
          and row("g1")["error"] == row("g2")["error"] == WAITS
          and "(2 API-cached" in r.card.summary, (r.unloads, r.lines, r.card.summary))
finally:
    event.remove(engine, "before_cursor_execute", _writes)
    for mod, name, value in real:
        setattr(mod, name, value)

check.done()
