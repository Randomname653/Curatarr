"""What a forced enrichment run throws away before it collects its items.

Pinned through ``_run_enrichment`` on the real app database and metadata
cache: which cached profiles, embeddings and status rows go per source and
category, what stays, and what a failure on either side leaves. The runs find
no items (empty watch history, no *arr), so what is left in the stores is
what the clear left there.

    python tests/test_enrichment_force_clear.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging
import threading
from datetime import datetime

from sqlalchemy import event

from src.cache import metadata_cache as cache_mod
from src.cache.metadata_cache import MetadataCache
from src.database.connection import engine, get_db_session
from src.database.models import ArrEnrichmentStatus, EnrichmentStatus
from src.services import app_state

app_db()

from src.services import enrichment_items as ei  # noqa: E402
from src.services import enrichment_pipeline as pipe  # noqa: E402
from src.services import taste_engine  # noqa: E402

WHEN = datetime(2026, 1, 2, 3, 4)
CATS = ("movie", "show")

# Two categories, each with a watched title, an *arr title and embeddings.
PROFILES = ("enriched:movie:m1", "enriched:movie:radarr:1", "enriched:movie:sonarr:1",
            "enriched:movie:lidarr:1", "enriched:show:s1", "enriched:show:sonarr:2")
VECTORS = ("emb:model-x:m1", "emb_ts:model-x:m1", "emb:model-x:radarr:1",
           "emb:model-x:s1", "emb_ts:model-x:s1")
OTHERS = ("raw:movie:m1", "director_note:m1")
EVERY = set(PROFILES + VECTORS + OTHERS)


class _Lines(logging.Handler):
    """The clear's own lines, whichever module logs them."""

    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        msg = record.getMessage()
        if msg.startswith(("Force", "Cleared")):
            self.lines.append((record.levelname, msg))


log = _Lines()
logging.getLogger("src.services").addHandler(log)
logging.getLogger("src.services").setLevel(logging.INFO)


async def nothing(*a, **kw):
    return []


def seed():
    with MetadataCache() as mc:
        mc.conn.execute("DELETE FROM api_cache")
        mc.conn.commit()
        for key in EVERY:
            mc.set_cache(key, {"v": 1}, days=30)
    with get_db_session() as db:
        db.query(EnrichmentStatus).delete()
        db.query(ArrEnrichmentStatus).delete()
        for key, cat in (("m1", "movie"), ("radarr:1", "movie"), ("s1", "show")):
            db.add(EnrichmentStatus(plex_rating_key=key, title=f"Title {key}", media_category=cat,
                                    enriched=True, error="rule_based", enriched_at=WHEN,
                                    attempt_count=3, next_retry_at=WHEN))
        for svc, cat in (("radarr", "movie"), ("sonarr", "show")):
            db.add(ArrEnrichmentStatus(service=svc, arr_id=1, category=cat, title="Title A",
                                       enriched=True, enriched_at=WHEN, error="old"))
        db.commit()


def cached() -> set:
    with MetadataCache() as mc:
        return {k for k in EVERY if mc.get_cache(k) is not None}


def reset_rows() -> tuple[set, set]:
    """The status rows and the *arr rows a run set back to not enriched."""
    with get_db_session() as db:
        own = {r.plex_rating_key: (r.enriched, r.error, r.enriched_at)
               for r in db.query(EnrichmentStatus)}
        arr = {r.service: (r.enriched, r.enriched_at) for r in db.query(ArrEnrichmentStatus)}
    kept_own, kept_arr = (True, "rule_based", WHEN), (True, WHEN)
    gone_own, gone_arr = (False, None, None), (False, None)
    assert all(v in (kept_own, gone_own) for v in own.values()), own
    assert all(v in (kept_arr, gone_arr) for v in arr.values()), arr
    return {k for k, v in own.items() if v == gone_own}, {k for k, v in arr.items() if v == gone_arr}


def forced(categories, source, force=True, **kw):
    """One run on fresh stores: (cache keys gone, status rows reset,
    *arr rows reset, log lines)."""
    seed()
    log.lines.clear()
    app_state.set_state("enrichment_running", "1")
    asyncio.run(pipe._run_enrichment(1, list(categories), source, None, force=force, **kw))
    own, arr = reset_rows()
    return EVERY - cached(), own, arr, list(log.lines)


real = (ei._collect_arr_items, ei._collect_library_items, taste_engine.compute_all_taste_vectors)
ei._collect_arr_items = ei._collect_library_items = nothing
taste_engine.compute_all_taste_vectors = nothing
try:
    print("per source")
    MOVIE = {k for k in PROFILES if k.startswith("enriched:movie:")}
    MOVIE_ARR = MOVIE - {"enriched:movie:m1"}
    MOVIE_VEC = {"emb:model-x:m1", "emb_ts:model-x:m1", "emb:model-x:radarr:1"}

    got = forced(["movie"], "watch_history")
    check("watch history: the category's profiles, vectors and status rows",
          got == (MOVIE | MOVIE_VEC, {"m1", "radarr:1"}, set(), [
              ("INFO", "Force re-enrichment requested -- clearing cache for ['movie'] (source=watch_history)"),
              ("INFO", "Cleared 4 cache entries for movie"),
              ("INFO", "Cleared 2 emb + 1 emb_ts cache rows for ['movie']")]), got)

    got = forced(["movie"], "arr")
    check("arr: only profiles under an *arr key and the *arr rows, no vectors",
          got == (MOVIE_ARR, set(), {"radarr"}, [
              ("INFO", "Force re-enrichment requested -- clearing cache for ['movie'] (source=arr)"),
              ("INFO", "Cleared 3 ARR cache entries for movie")]), got)

    got = forced(["movie"], "both")
    check("both: everything of the category",
          got[:3] == (MOVIE | MOVIE_VEC, {"m1", "radarr:1"}, {"radarr"}), got)
    check("both: the cache is counted once, not again per *arr",
          [m for _, m in got[3][1:]] == ["Cleared 4 cache entries for movie",
                                         "Cleared 2 emb + 1 emb_ts cache rows for ['movie']"], got[3])

    both = got[:3]
    got = forced(["movie"], "all")
    check("the older name 'all' is 'both'",
          got[:3] == both and got[3][0][1].endswith("(source=both)"), got)

    print("per category")
    got = forced(CATS, "both")
    check("two categories: both go, raw payloads and notes stay",
          got[:3] == (set(PROFILES + VECTORS), {"m1", "radarr:1", "s1"}, {"radarr", "sonarr"}), got)
    check("one line per category, one for the vectors",
          [m for _, m in got[3][1:]] == ["Cleared 4 cache entries for movie",
                                         "Cleared 2 cache entries for show",
                                         "Cleared 3 emb + 2 emb_ts cache rows for ['movie', 'show']"], got[3])

    got = forced([], "upgrade", specific_plex_rating_keys=["gone"])
    check("a targeted run without categories clears nothing", got[:3] == (set(), set(), set()), got)
    got = forced(["movie"], "upgrade", specific_plex_rating_keys=["gone"])
    check("a source that names no store clears nothing", got[:3] == (set(), set(), set()), got)
    got = forced(["movie"], "both", force=False)
    check("a run that is not forced clears nothing and says nothing",
          got == (set(), set(), set(), []), got)

    print("a retry's bookkeeping")
    forced(["movie"], "both")
    with get_db_session() as db:
        r = db.query(EnrichmentStatus).filter_by(plex_rating_key="m1").one()
        a = db.query(ArrEnrichmentStatus).filter_by(service="radarr").one()
        check("attempts and backoff of a reset row stay, so does the *arr row's error",
              (r.attempt_count, r.next_retry_at, a.error) == (3, WHEN, "old"),
              (r.attempt_count, r.next_retry_at, a.error))

    print("threads, order, handles")
    seen: list = []
    main_thread = threading.get_ident()

    class Watched(MetadataCache):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            seen.append(("cache open", threading.get_ident() == main_thread))

        def close(self):
            if not self._closed:
                seen.append(("cache closed", threading.get_ident() == main_thread))
            super().close()

    def on_sql(conn, cursor, statement, params, context, many):
        for table in ("arr_enrichment_status", "enrichment_status"):
            if statement.startswith(f"UPDATE {table}"):
                seen.append((table, threading.get_ident() == main_thread))
                if failing:
                    raise RuntimeError("database says no")

    failing = False
    event.listen(engine, "before_cursor_execute", on_sql)
    cache_mod.MetadataCache = Watched
    try:
        seed()
        seen.clear()
        asyncio.run(pipe._run_enrichment(1, ["movie"], "both", None, force=True))
        check("the cache first, then the rows, none of it on the event loop's thread", seen == [
            ("cache open", False), ("cache closed", False),
            ("enrichment_status", False), ("arr_enrichment_status", False)], seen)

        print("failures")
        failing = True
        got = forced(["movie"], "both")
        check("rows that cannot be reset: the cache is cleared, the rows stay",
              got[:3] == (MOVIE | MOVIE_VEC, set(), set()), got)
        check("it is one warning", [ln for ln in got[3] if ln[0] != "INFO"]
              == [("WARNING", "Force-clear failed: database says no")], got[3])
        check("and the run goes on to its end", app_state.get_state("enrichment_running") == "0"
              and app_state.get_state("enrichment_interrupted") == "0")
        failing = False

        class Broken(Watched):
            @property
            def conn(self):
                raise RuntimeError("cache says no")

        cache_mod.MetadataCache = Broken
        seen.clear()
        got = forced(["movie"], "both")
        check("a cache that cannot be cleared: nothing is reset either",
              got[:3] == (set(), set(), set()), got)
        check("one warning, the handle is closed", got[3][1:]
              == [("WARNING", "Force-clear failed: cache says no")]
              and [s for s, _ in seen] == ["cache open", "cache closed"], (got[3], seen))
        check("and the run goes on to its end, too", app_state.get_state("enrichment_running") == "0"
              and app_state.get_state("enrichment_interrupted") == "0")
    finally:
        cache_mod.MetadataCache = MetadataCache
        event.remove(engine, "before_cursor_execute", on_sql)
finally:
    (ei._collect_arr_items, ei._collect_library_items, taste_engine.compute_all_taste_vectors) = real

check.done()
