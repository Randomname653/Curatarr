"""When an enrichment run stops asking for a category, and what it gives back.

Pinned through ``_run_enrichment`` on the real app database, with the fetch
answering from a script: enough misses among the last 50 titles, or five
titles in a row that no source answered, stop the category for the run, and
the not-found attempts it counted there are taken back. A miss that says
nothing about an outage (a credit line, a source that knew the title) and an
error beside a source that answered count for neither.

    python tests/test_enrichment_outage.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging

from src.database.connection import get_db_session
from src.database.models import AppState, EnrichmentStatus, User

app_db()
with get_db_session() as _db:
    _db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    _db.commit()

from src.services import enrichment_fetch, enrichment_outage as outage  # noqa: E402
from src.services import enrichment_pipeline as pipe  # noqa: E402
from src.services import llm_priority, media_enricher as me, music_metadata, process_monitor  # noqa: E402
from src.services import taste_engine, verification_session  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

FOUND, CACHED, MISS, KNOWN, DOWN, BESIDE = "found", "cached", "miss", "known", "down", "beside"


class _Lines(logging.Handler):
    """The guard's log lines of a run, wherever the code that writes them lives."""
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        msg = record.getMessage()
        if msg.startswith("[enrichment][") or msg.startswith("Producer error"):
            self.lines.append((record.levelname, msg))


log = _Lines()
logging.getLogger("src.services").addHandler(log)
logging.getLogger("src.services").setLevel(logging.INFO)


async def nothing(*a, **kw):
    return None


async def polish(raw):
    return {"source": "tmdb+llm", "title": raw["title"], "media_type": raw["media_type"],
            "genres": [], "themes": [], "mood": []}


async def answer(what, kw):
    """What the fetch does for one scripted title."""
    if callable(what):
        return await what(kw)
    title, cat = kw["title"], kw["media_type"]
    if what == FOUND:
        return {"title": title, "media_type": cat, "_sources_state": {}}
    if what == CACHED:
        return {"_already_enriched": True, "_cache_key": f"enriched:{cat}:{kw['plex_rating_key']}",
                "_cached_profile": {"source": "tmdb+llm", "title": title, "media_type": cat}}
    if what == MISS:
        return {"_not_found": True, "_reason": "no_match", "_sources_state": {"a": {"status": "miss"}}}
    if what == KNOWN:
        return {"_not_found": True, "_reason": "no_match", "_sources_state": {"a": {"status": "ok"}}}
    if what == DOWN:
        raise me.TMDBTransientError(503, retry_after_s=0.0, path="/x", body_snippet="b" * 100)
    if what == BESIDE:
        raise me.TransientFetchError({"a": {"status": "miss"}, "b": {"status": "transient"}},
                                     retry_after_s=0.0)
    raise AssertionError(what)


class Run:
    """One run over scripted titles: ``{category: [answer, ...]}``."""
    def __init__(self, script, titles=None):
        with get_db_session() as db:
            db.query(EnrichmentStatus).delete()
            # A key is refunded once: the runs here share their keys.
            db.query(AppState).filter(AppState.key == "enrichment_refunded_keys").delete()
            db.commit()
        log.lines.clear()
        self.fetched, plan, items = [], {}, []
        for cat, answers in script.items():
            for i, what in enumerate(answers):
                key = f"{cat}{i}"
                plan[key] = what
                items.append({"plex_rating_key": key, "media_type": cat,
                              "title": (titles or {}).get(key, f"Title {key}")})

        async def fetch(**kw):
            self.fetched.append(kw["plex_rating_key"])
            return await answer(plan[kw["plex_rating_key"]], kw)

        async def collect(*a):
            return items

        me.fetch_and_prepare_raw, pipe.collect_items = fetch, collect
        known = set(task_monitor._tasks)
        asyncio.run(pipe._run_enrichment(1, list(script), "both", None))
        cards = [t for k, t in task_monitor._tasks.items() if k not in known and t.total]
        self.card = cards[0]
        self.warned = [e.i18n for e in self.card.logs if e.level == "warn"]
        self.lines = list(log.lines)
        with get_db_session() as db:
            self.attempts = {r.plex_rating_key: r.attempt_count
                             for r in db.query(EnrichmentStatus).all()}

    def asked(self, cat):
        return sum(1 for k in self.fetched if k.startswith(cat))

    def said(self, part):
        return [m for _, m in self.lines if part in m]


real = (me.fetch_and_prepare_raw, me.process_and_save, llm_priority.wait_for_enrichment_slot,
        llm_priority.make_room_for_summarizer, process_monitor.is_game_running,
        taste_engine.compute_all_taste_vectors, verification_session.start_verification_session,
        pipe.collect_items, pipe._enrichment_order, music_metadata.mb_shed_recently,
        outage._rollback_attempts)
me.process_and_save = polish
llm_priority.wait_for_enrichment_slot = nothing
llm_priority.make_room_for_summarizer = nothing
process_monitor.is_game_running = lambda: False
taste_engine.compute_all_taste_vectors = nothing
verification_session.start_verification_session = nothing
pipe._enrichment_order = lambda items, ts: items
music_metadata.mb_shed_recently = lambda: False

try:
    print("misses among the last 50")
    r = Run({"anime": [MISS] * 49 + [FOUND] * 5})
    check("49 misses are no window yet: every title is asked, every attempt counts",
          r.asked("anime") == 54 and not r.lines and not r.warned
          and [r.attempts[f"anime{i}"] for i in range(49)] == [1] * 49, (r.lines, r.attempts))

    r = Run({"anime": [MISS] * 60})
    check("the 50th miss stops the category", r.asked("anime") == 50 and len(r.attempts) == 50, r.fetched)
    check("the log names the reason once, then what was taken back", r.lines == [
        ("WARNING", "[enrichment][anime] PRODUCER ABORT: 100% of the last 50 anime items got no data "
         "from any source — a source is likely down; anime stops for this run and is retried on the "
         "next. Remaining items stay at enriched=False; next run will retry them."),
        ("WARNING", "[enrichment][anime] rolled back 50 not-found attempts after the abort: 100% of "
         "the last 50 anime items got no data from any source — a source is likely down; anime stops "
         "for this run and is retried on the next")], r.lines)
    check("the card says so in the reader's language", r.warned == [
        {"i18n": "task.enrich.abort_no_source",
         "vars": {"cat": {"i18n": "bell.cat.anime"}, "pct": 100, "n": 50}}], r.warned)
    check("no attempt is left counted", set(r.attempts.values()) == {0}, r.attempts)
    check("the card counts the titles that were asked", (r.card.processed, r.card.total) == (50, 60))

    r = Run({"anime": [FOUND] * 25 + [MISS] * 30})
    check("half of the window is enough", r.asked("anime") == 50
          and len(r.said("ABORT: 50% of the last 50")) == 1, (r.asked("anime"), r.lines))
    r = Run({"anime": [FOUND] * 26 + [MISS] * 24 + [FOUND] * 5})
    check("less than half is not", r.asked("anime") == 55 and not r.lines, r.lines)
    r = Run({"anime": [CACHED] * 25 + [MISS] * 30})
    check("a title that is already enriched counts as an answer", r.asked("anime") == 50, r.asked("anime"))
    r = Run({"anime": [FOUND] * 40 + [MISS] * 30})
    check("only the last 50 titles count", r.asked("anime") == 65, r.asked("anime"))

    print("misses that are no outage")
    r = Run({"anime": [KNOWN] * 60})
    check("a source that knew the title: nothing stops, the attempts count",
          r.asked("anime") == 60 and not r.lines and set(r.attempts.values()) == {1}, r.lines)
    r = Run({"anime": [KNOWN] * 25 + [MISS] * 30})
    check("such a miss fills the window and keeps its attempt when the category stops",
          r.asked("anime") == 50 and len(r.said("rolled back 25 ")) == 1
          and [r.attempts[f"anime{i}"] for i in range(50)] == [1] * 25 + [0] * 25, (r.lines, r.attempts))
    credits = {f"{c}{i}": f"Artist A{i} & Artist B{i}" for c in ("music", "anime") for i in range(60)}
    r = Run({"music": [MISS] * 60}, titles=credits)
    check("a credit line in music neither stops the category nor is refunded",
          r.asked("music") == 60 and not r.lines and set(r.attempts.values()) == {1}, r.lines)
    r = Run({"anime": [MISS] * 60}, titles=credits)
    check("the same name elsewhere is a miss", r.asked("anime") == 50, r.asked("anime"))

    print("no source answers")
    r = Run({"anime": [DOWN] * 8})
    check("the fifth in a row stops the category", r.asked("anime") == 5 and r.attempts == {}, r.fetched)
    check("each one is logged with the streak, then the stop; nothing to take back", r.lines == [
        ("WARNING", f"[enrichment][anime] no source answered (HTTP 503) on 'Title anime{i}' — "
         f"sleeping 0.0s then skipping (streak={i + 1}). Body: {'b' * 80}") for i in range(5)] + [
        ("WARNING", "[enrichment][anime] PRODUCER ABORT: 5 titles in a row without an answer — "
         "backing off this category for the rest of the run")], r.lines)
    check("the card says so", r.warned == [
        {"i18n": "task.enrich.abort_streak", "vars": {"cat": {"i18n": "bell.cat.anime"}}}], r.warned)
    for name, between in (("a found title", FOUND), ("an enriched one", CACHED)):
        r = Run({"anime": [DOWN] * 4 + [between] + [DOWN] * 4})
        check(f"{name} in between starts the count again", r.asked("anime") == 9
              and not r.said("ABORT"), r.lines)
    r = Run({"anime": [DOWN] * 4 + [MISS, DOWN, DOWN]})
    check("a miss in between does not, and its attempt is taken back",
          r.asked("anime") == 6 and r.attempts == {"anime4": 0}
          and len(r.said("rolled back 1 not-found attempts after the abort: 5 titles")) == 1,
          (r.fetched, r.attempts, r.lines))
    r = Run({"anime": [DOWN] * 4 + [BESIDE] * 3 + [DOWN, DOWN]})
    check("an error beside a source that answered neither counts nor starts again",
          r.asked("anime") == 8 and len(r.said("(streak=")) == 5, (r.fetched, r.lines))
    check("... it is logged as staying due", r.lines[4] == (
        "INFO", "[enrichment][anime] 'Title anime4' skipped, stays due: upstream unavailable: b, "
        "another source answered with a miss"), r.lines[4])

    async def fifth(kw):
        await asyncio.sleep(0.05)       # the first four are through
        order.append("fifth down")
        raise me.TMDBTransientError(503, retry_after_s=0.3)

    async def meanwhile(kw):
        while not order:
            await asyncio.sleep(0.01)
        order.append("answered")
        return await answer(FOUND, kw)

    order: list = []
    r = Run({"movie": [DOWN] * 4 + [fifth, meanwhile]})
    check("an answer while the fifth waits keeps the category going",
          order == ["fifth down", "answered"] and len(r.said("(streak=5)")) == 1
          and not r.said("ABORT") and r.asked("movie") == 6, (order, r.lines))

    waited: list = []

    async def slow_down(kw):
        waited.append(asyncio.get_running_loop().time())
        raise me.TMDBTransientError(503, retry_after_s=0.2)

    r = Run({"anime": [slow_down, slow_down]})
    check("the wait a source asks for is kept", waited[1] - waited[0] >= 0.19, waited)

    print("several workers, several categories")

    async def late_miss(kw):
        await asyncio.sleep(0.01)
        return await answer(MISS, kw)

    r = Run({"movie": [late_miss] * 70})
    check("four workers: one stop, and the misses still under way are taken back too",
          50 <= r.asked("movie") < 60 and len(r.said("ABORT")) == 1 and len(r.warned) == 1
          and len(r.attempts) == r.asked("movie") and set(r.attempts.values()) == {0},
          (r.asked("movie"), r.lines))
    r = Run({"movie": [slow_down] * 12})
    check("... and one stop after a streak", r.asked("movie") <= 8 and len(r.said("ABORT")) == 1
          and len(r.warned) == 1, (r.fetched, r.lines))
    r = Run({"music": [DOWN] * 4 + [MISS] + [DOWN] * 5, "anime": [DOWN] * 4 + [MISS] + [FOUND] * 5})
    check("each category counts for itself: one stops, the other goes on and keeps its attempt",
          r.asked("music") == 6 and r.asked("anime") == 10
          and (r.attempts["music4"], r.attempts["anime4"]) == (0, 1), (r.fetched, r.attempts))
    music_metadata.mb_shed_recently = lambda: True
    r = Run({"music": [MISS] * 51})
    music_metadata.mb_shed_recently = lambda: False
    check("a busy MusicBrainz is named on the card",
          [w["i18n"] for w in r.warned] == ["task.enrich.abort_mb_busy"], r.warned)

    print("taking the attempts back")
    keep_write = enrichment_fetch._write_enrichment_db

    async def uncounted(item, profile, cat, **kw):
        got = await keep_write(item, profile, cat, **kw)
        return got and item["plex_rating_key"] != "anime3"

    enrichment_fetch._write_enrichment_db = uncounted
    r = Run({"anime": [MISS] * 50})
    enrichment_fetch._write_enrichment_db = keep_write
    check("only an attempt this run counted is taken back",
          {k for k, n in r.attempts.items() if n} == {"anime3"}, r.attempts)

    def broken(keys):
        if any(k.startswith("music") for k in keys):
            raise RuntimeError("no store")
        return real[-1](keys)

    outage._rollback_attempts = broken
    r = Run({"music": [MISS] * 50, "anime": [MISS] * 50})
    outage._rollback_attempts = real[-1]
    check("a failure there is logged and neither ends the run nor the other category's turn",
          r.said("attempt rollback failed") == ["[enrichment][music] attempt rollback failed: no store"]
          and len(r.said("[anime] rolled back")) == 1 and r.card.status.value == "done", r.lines)
finally:
    (me.fetch_and_prepare_raw, me.process_and_save, llm_priority.wait_for_enrichment_slot,
     llm_priority.make_room_for_summarizer, process_monitor.is_game_running,
     taste_engine.compute_all_taste_vectors, verification_session.start_verification_session,
     pipe.collect_items, pipe._enrichment_order, music_metadata.mb_shed_recently,
     outage._rollback_attempts) = real

check.done()
