"""What comes of one title an enrichment run fetches.

Pinned through ``_run_enrichment`` on the real app database, with the fetch
answering from a script: a title with data goes to the summariser, one whose
live profile is found is only noted as done (and gets a vector it still
lacks), and one nobody has data for is written down as such and never
reaches the summariser. What each means for the outage guard is read off the
guard itself.

    python tests/test_enrichment_fetch.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import logging
import sqlite3

from sqlalchemy import event

from src.database.connection import get_db_session
from src.database.models import EnrichmentStatus, User

app_db()
with get_db_session() as _db:
    _db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    _db.commit()
    engine = _db.get_bind()

from src.cache import metadata_cache  # noqa: E402
from src.services import enrichment_pipeline as pipe, llm_priority  # noqa: E402
from src.services import media_enricher as me, process_monitor  # noqa: E402
from src.services import taste_engine, verification_session  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

MISS = {"_not_found": True, "_reason": "no_match", "_sources_state": {"a": {"status": "miss"}}}


class _Lines(logging.Handler):
    """Warnings of a run, wherever the code that writes them lives."""
    def __init__(self):
        super().__init__(logging.WARNING)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


log = _Lines()
logging.getLogger("src.services").addHandler(log)


def item(key, cat="anime", **more):
    return {"plex_rating_key": key, "media_type": cat, "title": f"Title {key}", **more}


def row(key):
    with get_db_session() as db:
        r = db.query(EnrichmentStatus).filter_by(plex_rating_key=key).one_or_none()
        return None if r is None else {c.name: getattr(r, c.name) for c in r.__table__.columns}


def cached(key, cat="anime", **profile):
    """The fetch's answer for a title whose profile is still live."""
    return {"_already_enriched": True, "_cache_key": f"enriched:{cat}:{key}",
            "_cached_profile": {"source": "tmdb+llm", "title": f"Profile {key}", **profile}}


events: list = []
unwritable: set = set()


def _writes(conn, cursor, statement, parameters, context, executemany):
    if statement.startswith(("INSERT INTO enrichment_status", "UPDATE enrichment_status")):
        if unwritable & {str(p) for p in parameters}:
            raise sqlite3.OperationalError("disk I/O error")
        if events[-1:] != [("write",)]:
            events.append(("write",))


event.listen(engine, "before_cursor_execute", _writes)


async def nothing(*a, **kw):
    return None


class Guard(pipe.OutageGuard):
    """The run's guard, which also notes what it is told."""
    def answered(self, cat):
        events.append(("answered", cat))
        super().answered(cat)

    def missed(self, cat, key, **kw):
        events.append(("missed", cat, key, kw))
        super().missed(cat, key, **kw)

    async def no_answer(self, cat, title, te):
        events.append(("no answer", cat, title, te))
        await super().no_answer(cat, title, te)


class Run:
    """One run over ``items``. ``answers`` has what the fetch says to a key
    (an exception is raised), ``vector`` whether a vector is stored, ``broken``
    the keys whose row cannot be written."""
    def __init__(self, *items, answers=None, vector=True, fast_only=False, broken=()):
        with get_db_session() as db:
            db.query(EnrichmentStatus).delete()
            db.commit()
        log.lines.clear()
        events.clear()
        unwritable.clear()
        unwritable.update(broken)
        self.fetched, self.polished, self.vectors, self.kept = [], [], [], []
        answers = answers or {}

        async def fetch(**kw):
            self.fetched.append(kw)
            answer = answers.get(kw["plex_rating_key"], {"title": kw["title"], "media_type": kw["media_type"]})
            if isinstance(answer, Exception):
                raise answer
            return answer

        async def polish(raw):
            self.polished.append(raw)
            return {"source": "tmdb+llm", "title": "x", "media_type": "anime",
                    "genres": [], "themes": [], "mood": []}

        async def store(profile, **kw):
            events.append(("vector",))
            self.vectors.append((dict(profile), kw))
            if isinstance(vector, Exception):
                raise vector
            return vector

        async def keep(key, response, **kw):
            events.append(("cache",))
            self.kept.append((key, dict(response), kw))

        async def collect(*a):
            return list(items)

        me.fetch_and_prepare_raw, me.process_and_save, pipe.collect_items = fetch, polish, collect
        me.store_profile_vector, metadata_cache.acache_set = store, keep
        known = set(task_monitor._tasks)
        asyncio.run(pipe._run_enrichment(
            1, sorted({i["media_type"] for i in items}), "both", None, fast_only=fast_only))
        self.events = list(events)
        self.card = [t for k, t in task_monitor._tasks.items() if k not in known and t.total][0]
        self.lines = list(log.lines)

    def told(self):
        """What the guard was told."""
        return [e for e in self.events if e[0] in ("answered", "missed", "no answer")]


_patched = [(me, "fetch_and_prepare_raw"), (me, "process_and_save"), (me, "store_profile_vector"),
            (metadata_cache, "acache_set"), (pipe, "collect_items"), (pipe, "_enrichment_order"),
            (pipe, "OutageGuard"), (llm_priority, "wait_for_enrichment_slot"),
            (llm_priority, "make_room_for_summarizer"), (process_monitor, "is_game_running"),
            (taste_engine, "compute_all_taste_vectors"),
            (verification_session, "start_verification_session")]
real = [(mod, name, getattr(mod, name)) for mod, name in _patched]
taste_engine.compute_all_taste_vectors = nothing
verification_session.start_verification_session = nothing
llm_priority.wait_for_enrichment_slot = llm_priority.make_room_for_summarizer = nothing
process_monitor.is_game_running = lambda: False
pipe._enrichment_order = lambda items, ts: items
pipe.OutageGuard = Guard

try:
    print("what the fetch is asked")
    ids = {"tmdb_id": 1, "anilist_id": 2, "anidb_id": 3, "tvdb_id": 4, "imdb_id": "tt5",
           "sonarr_series_type": "anime", "year": 2006, "mbid": "m-7"}
    r = Run(item("a1", series_title="Series A", **ids), item("a2"), fast_only=True)
    check("the series' name, every id the item has, and the run's tier", r.fetched[0] == {
        "title": "Series A", "media_type": "anime", "plex_rating_key": "a1", "fast_only": True, **ids}, r.fetched[0])
    check("an item without them asks by its title", r.fetched[1] == {
        "title": "Title a2", "media_type": "anime", "plex_rating_key": "a2", "fast_only": True,
        **dict.fromkeys(ids)}, r.fetched[1])
    check("a full run asks every source", Run(item("a3")).fetched[0]["fast_only"] is False)

    print("a title with data")
    data = {"title": "Title b1", "media_type": "anime", "_live_raw_ref": {"x": 1}}
    r = Run(item("b1"), item("b2"), answers={"b1": data, "b2": {}})
    check("it goes to the summariser as it came, also when it is empty",
          len(r.polished) == 2 and r.polished[0] is data and r.polished[1] == {}, r.polished)
    check("the guard hears an answer for each", r.told() == [("answered", "anime")] * 2, r.told())
    check("each counts once", r.card.processed == 2 and r.card.summary == "2 of 2 items processed", r.card.summary)

    print("a title whose profile is still live")
    r = Run(item("c1", series_title="Series C"), answers={"c1": cached("c1")})
    check("its row says enriched, without the summariser", row("c1")["enriched"] is True
          and row("c1")["error"] is None and row("c1")["title"] == "Series C" and r.polished == [], row("c1"))
    check("the guard hears an answer once it is written", r.events == [("write",), ("answered", "anime")], r.events)
    check("it has its vector: none is made, nothing is cached again", r.vectors == r.kept == [], r.vectors)
    check("it counts", r.card.processed == 1 and r.card.summary == "1 of 1 items processed", r.card.summary)
    r = Run(item("c2"), answers={"c2": cached("c2", source="not_found", not_found_reason="no_match")})
    check("a live profile that says nobody knows it costs no attempt",
          row("c2")["error"].startswith("Not found") and not row("c2")["attempt_count"]
          and r.told() == [("answered", "anime")], row("c2"))

    print("... and whose vector is missing")
    r = Run(item("d1", series_title="Series D"), answers={"d1": cached("d1", vector_pending=True, media_type="show")})
    check("the vector is made from the profile, as the kind it names", r.vectors == [(
        {"source": "tmdb+llm", "title": "Profile d1", "vector_pending": True, "media_type": "show"},
        {"media_type": "show", "fallback_title": "Title d1"})], r.vectors)
    check("the profile is cached again for 30 days, no longer waiting", r.kept == [(
        "enriched:anime:d1", {"source": "tmdb+llm", "title": "Profile d1", "media_type": "show"},
        {"days": 30})], r.kept)
    check("then the row is written", r.events == [("vector",), ("cache",), ("write",), ("answered", "anime")]
          and row("d1")["enriched"] is True and r.polished == [], r.events)
    r = Run(item("d2", title=None, series_title="Series D"), answers={"d2": cached("d2", vector_pending=True)})
    check("a profile without a kind is stored as the title's category, one without a title under none",
          [kw for _, kw in r.vectors] == [{"media_type": "anime", "fallback_title": ""}], r.vectors)
    pending = cached("d3", vector_pending=True)
    r = Run(item("d3"), answers={"d3": pending}, vector=False)
    check("a vector that did not land stays due; the title is done all the same",
          r.kept == [] and pending["_cached_profile"]["vector_pending"] is True
          and row("d3")["enriched"] is True and r.card.processed == 1, r.kept)

    print("a title nobody has data for")
    state = {"_not_found": True, "_reason": "year_mismatch", "_context": {"arr_year": 2007},
             "_sources_state": {"a": {"status": "miss"}}}
    r = Run(item("e1", series_title="Series E"), item("e2"), item("e3"), answers={"e1": state, "e2": None})
    check("it is written down with what the sources said, and costs an attempt",
          row("e1")["title"] == "Series E" and row("e1")["attempt_count"] == 1
          and row("e1")["error"].startswith("Not found")
          and json.loads(row("e1")["sources_state"]) == {"a": {"status": "miss"}, "_context": {"arr_year": 2007}},
          row("e1"))
    check("so is a fetch that came back with nothing at all", row("e2")["attempt_count"] == 1
          and row("e2")["error"].startswith("Not found") and row("e2")["sources_state"] is None, row("e2"))
    check("neither reaches the summariser", [p["title"] for p in r.polished] == ["Title e3"], r.polished)
    check("the guard hears two misses", r.told() == [
        ("missed", "anime", "e1", {"counted": True, "expected": False}),
        ("missed", "anime", "e2", {"counted": True, "expected": False}), ("answered", "anime")], r.told())
    check("the card tells them apart", r.card.processed == 3
          and r.card.summary == "3 of 3 items processed (2 not_found by producer)", r.card.summary)

    print("a miss that says nothing about an outage")
    knows = {**MISS, "_sources_state": {"a": {"status": "ok"}, "b": {"status": "miss"}}}
    r = Run(item("f1", "music", title="Artist A & Artist B"), item("f2", "music", title="Artist C"),
            item("f3", "music", title="Artist D"), item("f4", "music", title="Artist E", series_title="Artist E x Artist F"),
            answers={"f1": MISS, "f2": MISS, "f3": knows, "f4": MISS})
    check("a credit line in music, and a title a source knew", [e[3]["expected"] for e in r.told()]
          == [True, False, True, True], r.told())
    r = Run(item("f5", title="Film A & Film B"), answers={"f5": MISS})
    check("elsewhere the same name is a miss", r.told()[0][3]["expected"] is False, r.told())

    print("when something fails")
    down = me.TMDBTransientError(503, retry_after_s=0.0, path="/x", body_snippet="busy")
    r = Run(item("g1", series_title="Series G"), item("g2"), item("g3"),
            answers={"g1": down, "g2": ValueError("odd answer")})
    check("no answer goes to the guard with the series' name",
          r.told() == [("no answer", "anime", "Series G", down), ("answered", "anime")], r.told())
    check("any other error is one logged line", [x for x in r.lines if x.startswith("Producer error")]
          == ["Producer error [anime] 'Title g2': odd answer"], r.lines)
    check("both stay due and uncounted, the next title goes on", row("g1") is None and row("g2") is None
          and row("g3")["enriched"] is True and r.card.processed == 1, r.card.processed)
    r = Run(item("h1"), item("h2"), answers={"h1": cached("h1", vector_pending=True)}, vector=RuntimeError("no model"))
    check("so is a vector that raises", r.lines == ["Producer error [anime] 'Title h1': no model"]
          and row("h1") is None and r.card.processed == 1, r.lines)
    r = Run(item("i1"), item("i2"), answers={"i1": MISS}, broken=("i1",))
    check("a miss that cannot be saved is that line too: no attempt, no word to the guard",
          len(r.lines) == 1 and r.lines[0].startswith("Producer error [anime] 'Title i1': ")
          and "disk I/O error" in r.lines[0] and r.told() == [("answered", "anime")]
          and r.card.summary == "1 of 2 items processed", (r.lines, r.told(), r.card.summary))
finally:
    event.remove(engine, "before_cursor_execute", _writes)
    for mod, name, value in real:
        setattr(mod, name, value)

check.done()
