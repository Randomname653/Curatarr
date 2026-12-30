"""The enrichment pipeline runner: one run from the items it is handed to the
task cards and run flags it leaves behind.

Pinned through ``_run_enrichment`` on the real app database and metadata
cache, with only the upstreams stubbed (the fetch, the summarizer and its
gates, the taste recompute and the verification session): a polished title,
a miss written as a not-found sentinel, an outage that leaves its title due,
a live-enriched title filtered out before the run, the nothing-to-do run, a
forced run's cache clear, a cancelled run and a failed one. Plus the small
helpers beside it (abort counting, the setup card's hand-over line, the taste recompute).

    python tests/test_enrichment_pipeline.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from datetime import datetime, timezone

from sqlalchemy.exc import OperationalError

from src.cache.metadata_cache import MetadataCache
from src.database.connection import get_db_session
from src.database.models import EnrichmentStatus, User, WatchHistoryEntry
from src.services import app_state

app_db()
with get_db_session() as _db:
    _db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    _db.commit()

from src.services import enrichment_outage, enrichment_pipeline as pipe  # noqa: E402
from src.services import llm_priority, media_enricher as me, ollama_hosts, process_monitor  # noqa: E402
from src.services import taste_engine, verification_session  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402


def run(coro):
    return asyncio.run(coro)


def play(key, title, cat="movie", series=None):
    with get_db_session() as db:
        db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id=key, title=title,
                                 series_title=series, media_type=cat,
                                 viewed_at=datetime.now(timezone.utc)))
        db.commit()


def status(key):
    with get_db_session() as db:
        r = db.query(EnrichmentStatus).filter_by(plex_rating_key=key).one_or_none()
        return None if r is None else {c: getattr(r, c) for c in (
            "title", "media_category", "enriched", "error", "attempt_count")}


def cards():
    """The enrichment task cards created since the last call, oldest first."""
    got = [t for t in task_monitor._tasks.values()
           if t.category == "enrichment" and t.id not in _seen_cards]
    _seen_cards.update(t.id for t in got)
    return [(t.status.value, t.summary, t.processed, t.total) for t in
            sorted(got, key=lambda t: t.created_at)]


_seen_cards: set = set()

# ── stubs: every upstream the run reaches ──────────────────────────────────
fetched: list = []
polished: list = []
taste: list = []
verified: list = []


async def fake_fetch(**kw):
    fetched.append({k: kw[k] for k in ("title", "media_type", "tmdb_id", "plex_rating_key",
                                       "year", "fast_only")})
    t = kw["title"]
    if t in ("Film BA", "Film BD"):
        return {"title": t, "media_type": "movie", "overview": "x", "_sources_state": {}}
    if t == "Film BB":
        return {"_not_found": True, "_reason": "no_match", "title": t,
                "_sources_state": {"tmdb": {"status": "not_found"}}}
    if t == "Film BC":
        raise me.TMDBTransientError(503, retry_after_s=0.0, path="/search/movie")
    raise AssertionError(f"unexpected fetch {t}")


async def fake_polish(raw):
    polished.append(raw["title"])
    return {"source": "tmdb+llm", "title": raw["title"], "rating": 7.5, "media_type": "movie",
            "genres": ["Drama"], "themes": [], "mood": []}


async def fake_taste(uid, categories=None, **kw):
    taste.append((uid, categories))


async def fake_verify(uid):
    verified.append(uid)


async def no_wait(*a, **kw):
    return None


real = (me.fetch_and_prepare_raw, me.process_and_save, llm_priority.wait_for_enrichment_slot,
        llm_priority.make_room_for_summarizer, process_monitor.is_game_running,
        taste_engine.compute_all_taste_vectors, verification_session.start_verification_session)
me.fetch_and_prepare_raw = fake_fetch
me.process_and_save = fake_polish
llm_priority.wait_for_enrichment_slot = no_wait
llm_priority.make_room_for_summarizer = no_wait
process_monitor.is_game_running = lambda: False
taste_engine.compute_all_taste_vectors = fake_taste
verification_session.start_verification_session = fake_verify

try:
    # ── 1. one run: polished, not found, outage, live-enriched skipped ─────
    print("a full run over the watch history")
    play("m1", "Film BA")
    play("m1", "Film BA")                    # a second play: one item per title
    play("m2", "Film BB")
    play("m3", "Film BC")
    play("m4", "Film BD")
    with get_db_session() as db:
        db.add(EnrichmentStatus(plex_rating_key="m4", title="Film BD", media_category="movie",
                                enriched=True, error=None))
        db.commit()
    with MetadataCache() as mc:
        mc.set_cache("enriched:movie:m4", {"source": "tmdb+llm", "title": "Film BD"}, days=30)
    app_state.set_state("enrichment_running", "1")       # the route hands over its lock

    out = run(pipe._run_enrichment(1, ["movie"], "watch_history", None))
    check("the run returns nothing", out is None)
    check("each due title is fetched once, the live-enriched one never",
          sorted(f["title"] for f in fetched) == ["Film BA", "Film BB", "Film BC"], fetched)
    check("the fetch gets the item's key, category and the run's fast flag",
          {(f["plex_rating_key"], f["media_type"], f["fast_only"]) for f in fetched}
          == {("m1", "movie", False), ("m2", "movie", False), ("m3", "movie", False)}, fetched)
    check("only the found title reaches the summarizer", polished == ["Film BA"], polished)
    st = status("m1")
    check("the polished title is enriched without an error",
          st["enriched"] is True and not st["error"], st)
    with MetadataCache() as mc:
        prof = mc.get_cache("enriched:movie:m1")
    check("its profile is cached", ((prof or {}).get("response") or {}).get("source") == "tmdb+llm", prof)
    st = status("m2")
    check("the miss is written down as a not-found sentinel with one attempt",
          st == {"title": "Film BB", "media_category": "movie", "enriched": True,
                 "error": "Not found: no_source_data", "attempt_count": 1}, st)
    check("the outage leaves its title without a row", status("m3") is None, status("m3"))
    check("the live-enriched title is untouched", status("m4")["enriched"] is True)
    got = cards()
    check("two cards: the setup card hands over, the run card counts the work", got == [
        ("done", "Starting pipeline: 3 items across movie (10-item category rotation)", 0, 0),
        ("done", "2 of 3 items processed (1 not_found by producer)", 2, 3),
    ], got)
    check("taste vectors are recomputed for the run's categories", taste == [(1, ["movie"])], taste)
    check("the verification session starts once", verified == [1], verified)
    check("the run flags end clear: lock released, not interrupted, nothing left",
          app_state.get_state("enrichment_running") == "0"
          and app_state.get_state("enrichment_interrupted") == "0"
          and app_state.get_state("enrichment_left") == "0"
          and bool(app_state.get_state("last_enrichment_at")))
    check("the run settings are persisted for a resume",
          json.loads(app_state.get_state("enrichment_last_settings") or "{}") == {
              "categories": ["movie"], "source": "watch_history", "limit": None,
              "fast_only": False, "specific": False},
          app_state.get_state("enrichment_last_settings"))

    # ── 2. nothing to do ────────────────────────────────────────────────────
    print("a run with nothing to do")
    fetched.clear(), taste.clear(), verified.clear()
    app_state.set_state("enrichment_running", "1")
    run(pipe._run_enrichment(1, ["anime"], "watch_history", None))
    check("nothing is fetched", fetched == [], fetched)
    got = cards()
    check("one card, ended as nothing to do", [c[0] for c in got] == ["done"]
          and task_monitor._tasks and got[0][1] != "", got)
    check("taste still runs, verification does not", taste == [(1, ["anime"])] and verified == [],
          (taste, verified))
    check("the lock is released and the run is not interrupted",
          app_state.get_state("enrichment_running") == "0"
          and app_state.get_state("enrichment_interrupted") == "0")

    # ── 3. limit: the rest is left for the next run ───────────────────────
    print("a run with a limit")
    fetched.clear()
    with get_db_session() as db:
        db.query(EnrichmentStatus).filter(EnrichmentStatus.plex_rating_key.in_(["m1", "m2"])).delete(
            synchronize_session=False)
        db.commit()
    with MetadataCache() as mc:
        mc.conn.execute("DELETE FROM api_cache WHERE cache_key LIKE '%enriched:movie:m1%'")
        mc.conn.commit()
    run(pipe._run_enrichment(1, ["movie"], "watch_history", 1))
    check("one title is fetched", len(fetched) == 1, fetched)
    check("the rest is counted as left", app_state.get_state("enrichment_left") == "2",
          app_state.get_state("enrichment_left"))
    cards()

    # ── 4. force: the category's polished cache is cleared first ───────────
    print("a forced run")
    fetched.clear()
    with MetadataCache() as mc:
        mc.set_cache("enriched:movie:m4", {"source": "tmdb+llm", "title": "Film BD"}, days=30)
        mc.set_cache("enriched:show:s9", {"source": "tmdb+llm", "title": "Show BX"}, days=30)
    run(pipe._run_enrichment(1, ["movie"], "watch_history", None, force=True))
    with MetadataCache() as mc:
        gone, kept = mc.get_cache("enriched:movie:m4"), mc.get_cache("enriched:show:s9")
    check("the forced category's profile is rebuilt, other categories' kept",
          ((gone or {}).get("response") or {}).get("rating") == 7.5
          and ((kept or {}).get("response") or {}).get("title") == "Show BX", (gone, kept))
    check("every title of the category is fetched again, the live one included",
          sorted(f["title"] for f in fetched) == ["Film BA", "Film BB", "Film BC", "Film BD"], fetched)
    check("the live one is polished again", polished[-2:] == ["Film BA", "Film BD"]
          and status("m4")["enriched"] is True, (polished, status("m4")))
    cards()

    # ── 5. cancelled: the live card ends as cancelled, the lock is freed ───
    print("a cancelled run")

    async def _cancel_run():
        me.fetch_and_prepare_raw = _hang
        t = asyncio.create_task(pipe._run_enrichment(1, ["movie"], "watch_history", None,
                                                     force=True))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if hanging:
                break
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass

    hanging: list = []

    async def _hang(**kw):
        hanging.append(kw["title"])
        await asyncio.sleep(60)

    app_state.set_state("enrichment_running", "1")
    try:
        run(_cancel_run())
    finally:
        me.fetch_and_prepare_raw = fake_fetch
    got = cards()
    check("the fetch was under way", bool(hanging), hanging)
    check("the run card ends as cancelled",
          any(c[0] == "skipped" and c[1] == "Cancelled by user" for c in got), got)
    check("the lock is released and the run is not interrupted",
          app_state.get_state("enrichment_running") == "0"
          and app_state.get_state("enrichment_interrupted") == "0")

    # ── 6. failed: the live card ends as failed, the error reaches the caller
    print("a failed run")

    def failing_run(owner, name, exc, category="movie"):
        """A forced run in which ``owner.name`` raises: (what left the run, its cards)."""
        def boom(*a, **kw):
            raise exc
        kept_attr = getattr(owner, name)
        setattr(owner, name, boom)
        app_state.set_state("enrichment_running", "1")
        try:
            run(pipe._run_enrichment(1, [category], "watch_history", None, force=True))
            left = None
        except Exception as e:  # noqa: BLE001 - what leaves the run is the check
            left = e
        finally:
            setattr(owner, name, kept_attr)
        return left, cards()

    locked = OperationalError("UPDATE app_state SET value=?", ("1",), Exception("database is locked"))
    left, got = failing_run(pipe, "_enrichment_order", locked)
    check("a failure while the items are prepared ends the setup card as failed",
          got == [("error", "OperationalError: (builtins.Exception) database is locked", 0, 0)], got)
    check("the failure still reaches the caller, the lock is released",
          left is locked and app_state.get_state("enrichment_running") == "0", left)
    check("the run stays marked as interrupted, so the next start resumes it",
          app_state.get_state("enrichment_interrupted") == "1")
    check("no enrichment card is left running",
          [t["name"] for t in task_monitor.get_running()] == [], task_monitor.get_running())

    left, got = failing_run(ollama_hosts, "split", TimeoutError())
    check("a failure in the pipeline ends the run card, the setup card stays done",
          [c[0] for c in got] == ["done", "error"] and got[-1][1] == "TimeoutError", got)
    check("that failure reaches the caller too", isinstance(left, TimeoutError), left)

    left, got = failing_run(pipe, "clear_for_force", locked)
    check("a failure before there is a card passes through unchanged",
          left is locked and got == [], (left, got))

    run(pipe._run_enrichment(1, ["movie"], "watch_history", None, force=True))
    got = cards()
    check("the next run gets cards of its own", [c[0] for c in got] == ["done", "done"], got)
finally:
    (me.fetch_and_prepare_raw, me.process_and_save, llm_priority.wait_for_enrichment_slot,
     llm_priority.make_room_for_summarizer, process_monitor.is_game_running,
     taste_engine.compute_all_taste_vectors, verification_session.start_verification_session) = real

# ── 7. the helpers beside the runner ──────────────────────────────────────
print("helpers")
TE = me.TMDBTransientError
check.table("an outage counts toward the abort, a miss beside it does not", [
    ("plain transient", TE(503, path="/movie/1"), True),
    ("every source transient or skipped",
     me.TransientFetchError({"anilist": {"status": "transient"}, "jikan": {"status": "skipped"}}), True),
    ("one source answered with a miss",
     me.TransientFetchError({"anilist": {"status": "miss"}, "jikan": {"status": "transient"}}), False),
], enrichment_outage._counts_toward_abort)
check.table("the setup card's hand-over line", [
    ("four categories", 32, ["music", "movie", "show", "anime"],
     "Starting pipeline: 32 items across music, movie, show, anime (10-item category rotation)"),
    ("thousands", 1234, ["movie"], "Starting pipeline: 1,234 items across movie (10-item category rotation)"),
], pipe._pipeline_start_line)

taste_calls: list = []


async def _taste(uid, categories=None, **kw):
    taste_calls.append((uid, categories))

real_compute = taste_engine.compute_all_taste_vectors
taste_engine.compute_all_taste_vectors = _taste
try:
    run(pipe._run_taste_computation(1, []))
    run(pipe._run_taste_computation(1, None))
    run(pipe._run_taste_computation(1, ["music"]))
finally:
    taste_engine.compute_all_taste_vectors = real_compute
check("[] recomputes nothing, None everything, a list only its own",
      taste_calls == [(1, None), (1, ["music"])], taste_calls)
check("the producer and prefetch sizes", (pipe._PREFETCH_DEPTH, pipe._PRODUCER_WORKERS) == (500, 8))

check.done()
