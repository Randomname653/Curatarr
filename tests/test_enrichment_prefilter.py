"""The enrichment run's pre-filter: which collected titles are still due.

Pinned through ``_run_enrichment`` on the real app database and metadata
cache; the fetch only records what reaches it. A title is skipped when its
row says enriched without an error, a live profile exists under any key shape
and the source metadata is unchanged; not-found rows inside their wait and
ignored rows are held back; a forced run asks none of this.

    python tests/test_enrichment_prefilter.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from src.cache.metadata_cache import MetadataCache
from src.database.connection import get_db_session
from src.database.models import EnrichmentStatus, User, WatchHistoryEntry
from src.services import app_state

app_db()
with get_db_session() as _db:
    _db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    _db.commit()

from src.services import enrichment_pipeline as pipe  # noqa: E402
from src.services import media_enricher as me, taste_engine, verification_session  # noqa: E402
from src.services.enrichment_write import _raw_source_hash  # noqa: E402

FAR = datetime(2099, 1, 2, 3, 4)
LATER = FAR + timedelta(days=1)
PAST = datetime(2020, 1, 1)
LIVE = {"source": "tmdb+llm"}


class _Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines, self.traces = [], []

    def emit(self, record):
        msg = record.getMessage()
        if msg.startswith("Pre-filter"):
            self.lines.append((record.levelname, msg))
            self.traces.append(bool(record.exc_info))


log = _Lines()
pipe.logger.addHandler(log)
pipe.logger.setLevel(logging.INFO)

fetched: list = []


async def fake_fetch(**kw):
    fetched.append(kw["title"])
    return {"_not_found": True, "_reason": "no_match", "title": kw["title"]}


async def nothing(*a, **kw):
    return None


def seed(plays=(), rows=(), profiles=(), raws=()):
    """A clean store with these plays (key, title, category, series, tmdb id),
    status rows (key, title, category, enriched, error, next retry), profiles
    and raw payloads (cache key, response)."""
    with get_db_session() as db:
        db.query(EnrichmentStatus).delete()
        db.query(WatchHistoryEntry).delete()
        for key, title, cat, series, tmdb in plays:
            db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id=key, title=title,
                                     series_title=series, media_type=cat, tmdb_id=tmdb,
                                     viewed_at=datetime.now(timezone.utc)))
        for key, title, cat, enriched, error, retry in rows:
            db.add(EnrichmentStatus(plex_rating_key=key, title=title, media_category=cat,
                                    enriched=enriched, error=error, next_retry_at=retry))
        db.commit()
    with MetadataCache() as mc:
        mc.conn.execute("DELETE FROM api_cache")
        mc.conn.commit()
        for key, resp in (*raws, *profiles):
            mc.set_cache(key, resp, days=30)


def due(categories, **kw):
    """(titles that reach the fetch, the pre-filter's log lines) of one run."""
    fetched.clear(), log.lines.clear(), log.traces.clear()
    asyncio.run(pipe._run_enrichment(1, categories, "watch_history", None, **kw))
    return sorted(fetched), list(log.lines)


def summary(before, after, skipped, dead, changed):
    return ("INFO", f"Pre-filter: {before} -> {after} items (skipped {skipped} live-enriched; revived "
                    f"{dead} dead-cache + {changed} metadata-changed; kept rule-based/failed)")


def film(n, tmdb=None):
    return (f"k{n}", f"Film {n}", "movie", None, tmdb)


def done(n):
    return (f"k{n}", f"Film {n}", "movie", True, None, None)


real = (me.fetch_and_prepare_raw, taste_engine.compute_all_taste_vectors,
        verification_session.start_verification_session)
me.fetch_and_prepare_raw = fake_fetch
taste_engine.compute_all_taste_vectors = nothing
verification_session.start_verification_session = nothing
try:
    print("the enriched flag needs a live profile behind it")
    seed(plays=[film(1), film(2), film(3), film(4), film(5)],
         rows=[done(1), done(2),
               ("k3", "Film 3", "movie", True, "Rule-based fallback", None),
               ("k4", "Film 4", "movie", False, None, None)],
         profiles=[(f"enriched:movie:k{n}", LIVE) for n in (1, 3, 4, 5)])
    got, lines = due(["movie"])
    check("skipped: enriched and live. Kept: dead profile, rule-based, unfinished, no row",
          got == ["Film 2", "Film 3", "Film 4", "Film 5"], got)
    check("one summary line, no held-back line", lines == [summary(5, 4, 1, 1, 0)], lines)

    print("a live profile is found under every key shape")
    long = "Show " + "x" * 50
    shapes = [
        ("the item's key", ("a1", "Film A", "movie", None, None), "enriched:movie:a1"),
        ("the TMDB id", ("a1", "Film A", "movie", None, 77), "enriched:movie:77"),
        ("the title", ("a1", "Film A", "movie", None, None), "enriched:movie:Film A"),
        ("the series title, first 40 characters", ("a1", "Episode 1", "show", long, None),
         f"enriched:show:{long[:40]}"),
        ("the episode title", ("a1", "Episode 1", "show", "Show A", None), "enriched:show:Episode 1"),
        ("a show filed as anime", ("a1", "Episode 1", "show", "Show A", None), "enriched:anime:a1"),
        ("an anime filed as show", ("a1", "Episode 1", "anime", "Show A", None), "enriched:show:a1"),
    ]
    for name, play, key in shapes:
        title = play[3] or play[1]
        seed(plays=[play], rows=[("a1", title, play[2], True, None, None)], profiles=[(key, LIVE)])
        got, lines = due([play[2]])
        check(f"live under {name}", got == [] and lines == [summary(1, 0, 1, 0, 0)], (got, lines))
    for name, play, key in [
        ("a film's key under show", ("a1", "Film A", "movie", None, None), "enriched:show:a1"),
        ("another item's key", ("a1", "Film A", "movie", None, None), "enriched:movie:a2"),
    ]:
        seed(plays=[play], rows=[("a1", play[1], play[2], True, None, None)], profiles=[(key, LIVE)])
        got, lines = due([play[2]])
        check(f"not live under {name}", got == [play[1]] and lines == [summary(1, 1, 0, 1, 0)],
              (got, lines))
    seed(plays=[("a1", "Name A", "movie", None, None)], rows=[("a9", "Name A", "show", True, None, None)],
         profiles=[("enriched:movie:a1", LIVE)])
    got, lines = due(["movie"])
    check("the flag of the same title in another category does not count",
          got == ["Name A"] and lines == [summary(1, 1, 0, 0, 0)], (got, lines))

    ids = [("the TVDB id", "tvdb_id", 55), ("the AniList id", "anilist_id", 66)]
    from src.database.models import MediaIdentity
    for name, col, val in ids:
        seed(plays=[("a1", "Episode 1", "anime", "Show A", None)],
             rows=[("a1", "Show A", "anime", True, None, None)],
             profiles=[(f"enriched:anime:{val}", LIVE)])
        with get_db_session() as db:
            db.query(MediaIdentity).delete()
            db.add(MediaIdentity(plex_rating_key="a1", title="Show A", media_type="anime", **{col: val}))
            db.commit()
        got, lines = due(["anime"])
        check(f"live under {name}", got == [] and lines == [summary(1, 0, 1, 0, 0)], (got, lines))
    with get_db_session() as db:
        db.query(MediaIdentity).delete()
        db.commit()

    print("changed source metadata")
    raws = [(f"raw:movie:k{n}", {"overview": f"text {n}"}) for n in (1, 2)]
    seed(raws=raws)
    with MetadataCache() as mc:
        same = _raw_source_hash(mc, "movie", ["k1"])
    seed(plays=[film(1), film(2), film(3)], rows=[done(1), done(2), done(3)], raws=raws,
         profiles=[("enriched:movie:k1", {**LIVE, "_source_hash": same}),
                   ("enriched:movie:k2", {**LIVE, "_source_hash": "old"}),
                   ("enriched:movie:k3", {**LIVE, "_source_hash": "old"})])
    got, lines = due(["movie"])
    check("only a different hash revives; an equal one and a missing raw entry skip",
          bool(same) and got == ["Film 2"] and lines == [summary(3, 1, 2, 0, 1)], (got, lines))

    print("an unreadable profile stays in the run")
    real_get = MetadataCache.get_cache

    def broken(self, key, *a, **kw):
        if key.startswith("enriched:"):
            raise OSError("unreadable")
        return real_get(self, key, *a, **kw)

    for n_films, extra in ((1, []), (3, [("WARNING", "Pre-filter: freshness check failed for 3 items "
                                                     "(kept in the run)")])):
        films = list(range(1, n_films + 1))
        seed(plays=[film(n) for n in films], rows=[done(n) for n in films],
             profiles=[(f"enriched:movie:k{n}", LIVE) for n in films])
        MetadataCache.get_cache = broken
        try:
            got, lines = due(["movie"])
        finally:
            MetadataCache.get_cache = real_get
        check(f"{n_films} unreadable: all kept, the first named, the rest counted",
              got == [f"Film {n}" for n in films] and lines == [
                  ("WARNING", "Pre-filter: freshness check failed for 'Film 1' — keeping it in the "
                              "run: OSError('unreadable')"),
                  *extra, summary(n_films, n_films, 0, 0, 0)] and log.traces[0], (got, lines))

    print("held back: ignored rows and not-found rows inside their wait")
    held = [("k1", "Film 1", "movie", False, "Ignored by owner", None),
            ("k2", "Film 2", "movie", True, "Not found: no_source_data", FAR),
            ("k3", "Film 3", "movie", True, "NOT FOUND: x", LATER),
            ("k4", "Film 4", "movie", True, "Not found: x", PAST),
            ("k5", "Film 5", "movie", True, "Not found: x", None),
            ("k6", "Film 6", "movie", False, "Processing failed", FAR)]
    plays = [film(n) for n in range(1, 7)]
    seed(plays=plays, rows=held)
    got, lines = due(["movie"])
    check("a wait that is over, one never set and another error are due",
          got == ["Film 4", "Film 5", "Film 6"], got)
    check("the line names both groups and the earliest due time", lines == [
        summary(6, 6, 0, 0, 0),
        ("INFO", "Pre-filter: held back 3 items (1 ignored, 2 waiting on the not-found backoff; "
                 "earliest due 2099-01-02 03:04)")], lines)
    seed(plays=[film(1), film(7)], rows=held[:1])
    got, lines = due(["movie"])
    check("no due time when nothing waits", got == ["Film 7"] and lines[1:] == [
        ("INFO", "Pre-filter: held back 1 items (1 ignored, 0 waiting on the not-found backoff)")],
          (got, lines))
    seed(plays=[film(7)], rows=held[:2])
    got, lines = due(["movie"])
    check("the groups count every held row, also of titles outside this run",
          got == ["Film 7"] and lines[1:] == [
              ("INFO", "Pre-filter: held back 0 items (1 ignored, 1 waiting on the not-found backoff; "
                       "earliest due 2099-01-02 03:04)")], (got, lines))

    print("runs that skip the pre-filter")
    seed(plays=plays, rows=held)
    got, lines = due(["movie"], force=True)
    check("a forced run fetches held titles too",
          got == [f"Film {n}" for n in range(1, 7)] and lines == [], (got, lines))
    seed(rows=[done(1), held[1]], profiles=[("enriched:movie:k1", LIVE)])
    got, lines = due([], specific_plex_rating_keys=["k1", "k2"])
    check("a run over fixed keys fetches them as given", got == ["Film 1", "Film 2"] and lines == [],
          (got, lines))

    print("the cache handle")
    closes: list = []
    real_close, real_live = MetadataCache.close, MetadataCache.live_key_set

    def counted_close(self):
        closes.append(id(self))
        return real_close(self)

    def live_fails(self, prefix):
        closes.append("read")
        raise OSError("no cache")

    seed(plays=[film(1)], rows=[done(1)])
    app_state.set_state("enrichment_running", "1")
    MetadataCache.close, MetadataCache.live_key_set = counted_close, live_fails
    err = None
    try:
        due(["movie"])
    except OSError as e:
        err = str(e)
    finally:
        MetadataCache.close, MetadataCache.live_key_set = real_close, real_live
    check("a cache that cannot be read ends the run: nothing fetched, handle closed, lock freed",
          err == "no cache" and fetched == [] and closes[0] == "read" and len(closes) == 2
          and app_state.get_state("enrichment_running") == "0", (err, fetched, closes))
finally:
    (me.fetch_and_prepare_raw, taste_engine.compute_all_taste_vectors,
     verification_session.start_verification_session) = real
    pipe.logger.removeHandler(log)

check.done()
