"""What an enrichment run collects before its pre-filter and its order.

Pinned through ``_run_enrichment`` on the real app database: which sources a
run asks, how the *arr listing and the media server's library join the watched
titles, the one-item-per-work rule, the ids the identity table adds, and the
items a run over a fixed list of keys builds instead. Only the listings are
faked. What the ordering step is handed is what was collected; it hands
nothing on, so a run ends there.

    python tests/test_enrichment_collect.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging
import threading
from datetime import datetime, timezone

from sqlalchemy import event

from src.database.connection import engine, get_db_session
from src.database.models import EnrichmentStatus, MediaIdentity, User, WatchHistoryEntry
from src.services import app_state

app_db()
with get_db_session() as _db:
    _db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    _db.commit()

from src.services import enrichment_items as ei  # noqa: E402
from src.services import enrichment_pipeline as pipe  # noqa: E402
from src.services import taste_engine  # noqa: E402
from src.services.i18n import spec  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

MAIN = threading.get_ident()
ALL = ["movie", "show", "anime", "music"]


class _Lines(logging.Handler):
    """The collecting steps' own lines, whichever module logs them."""

    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        msg = record.getMessage()
        if msg.startswith(("After ARR", "Deduped", "[upgrade]")):
            self.lines.append((record.levelname, msg))


log = _Lines()
logging.getLogger("src.services").addHandler(log)
logging.getLogger("src.services").setLevel(logging.INFO)


def seed(plays=(), ids=(), rows=()):
    """Plays (key, title, category, series, tmdb id), identities (key, ids)
    and status rows (key, title, category), nothing else in the store."""
    with get_db_session() as db:
        for table in (WatchHistoryEntry, MediaIdentity, EnrichmentStatus):
            db.query(table).delete()
        for key, title, cat, series, tmdb in plays:
            db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id=key, title=title,
                                     series_title=series, media_type=cat, tmdb_id=tmdb,
                                     viewed_at=datetime.now(timezone.utc)))
        for key, known in ids:
            db.add(MediaIdentity(plex_rating_key=key, title="Name", media_type="movie", **known))
        for key, title, cat in rows:
            db.add(EnrichmentStatus(plex_rating_key=key, title=title, media_category=cat))
        db.commit()


def listed(key, title, cat, series=None, **more):
    """An item as a listing hands it over."""
    return {"plex_rating_key": key, "title": title, "series_title": series, "media_type": cat,
            "tmdb_id": None, "tvdb_id": None, "imdb_id": None, **more}


class Run:
    """One run: ``items`` collected (None: the run ended without any),
    ``asked`` listings, ``lines`` logged, ``tables`` read and on which thread,
    ``taste`` categories recomputed, ``card`` text while the *arr is read."""

    def __init__(self, categories, source, arr=(), lib=(), **kw):
        self.items, self.asked, self.tables, self.taste, self.card = None, [], [], [], None
        self.error, self.arr, self.lib = None, list(arr), list(lib)
        log.lines.clear()
        app_state.set_state("enrichment_running", "1")
        before = set(task_monitor._tasks)

        async def from_arr(cats):
            self.asked.append(("arr", list(cats)))
            self.card = next(t.logs[-1].i18n for i, t in task_monitor._tasks.items() if i not in before)
            if kw_fail:
                raise kw_fail
            return self.arr

        async def from_library(cats):
            self.asked.append(("library", list(cats)))
            return self.lib

        def order(items, enriched_at):
            self.items = items
            return []

        async def taste(user_id, categories=None, **k):
            self.taste.append(categories)

        def on_sql(conn, cursor, statement, params, context, many):
            for table in ("watch_history", "media_identities"):
                if statement.startswith("SELECT") and f"FROM {table}" in statement:
                    self.tables.append((table, threading.get_ident() == MAIN))

        kw_fail = kw.pop("fail", None)
        real = (ei._collect_arr_items, ei._collect_library_items, pipe._enrichment_order,
                taste_engine.compute_all_taste_vectors)
        ei._collect_arr_items, ei._collect_library_items = from_arr, from_library
        pipe._enrichment_order, taste_engine.compute_all_taste_vectors = order, taste
        event.listen(engine, "before_cursor_execute", on_sql)
        try:
            asyncio.run(pipe._run_enrichment(1, categories, source, None, **kw))
        except Exception as e:  # noqa: BLE001 - what a failing step lets out is asserted
            self.error = e
        finally:
            event.remove(engine, "before_cursor_execute", on_sql)
            (ei._collect_arr_items, ei._collect_library_items, pipe._enrichment_order,
             taste_engine.compute_all_taste_vectors) = real
        self.lines = list(log.lines)
        self.cards = [t for i, t in task_monitor._tasks.items() if i not in before]

    @property
    def keys(self):
        return [i["plex_rating_key"] for i in self.items or []]


print("which sources a run asks")
FILM = ("k1", "Film A", "movie", None, None)
ARR = [listed("radarr:1", "Film B", "movie")]
LIB = [listed("k9", "Film C", "movie", source="library")]
seed(plays=[FILM])
r = Run(["movie"], "watch_history", ARR, LIB)
check("watch history: the played titles only, no listing asked", (r.keys, r.asked) == (["k1"], []), (r.keys, r.asked))
check("the played title as an item", r.items == [listed("k1", "Film A", "movie", source="watch_history")], r.items)
r = Run(["movie"], "arr", ARR, LIB)
check("arr: both listings, the watch history is not read",
      (r.keys, r.tables) == (["radarr:1", "k9"], [("media_identities", False)]), (r.keys, r.tables))
check("the listings are asked for the run's categories, the *arr first",
      r.asked == [("arr", ["movie"]), ("library", ["movie"])], r.asked)
check("the setup card says so meanwhile", r.card == spec("task.enrich.fetching_arr"), r.card)
r = Run(["movie"], "both", ARR, LIB)
check("both: watched, then *arr, then library", r.keys == ["k1", "radarr:1", "k9"], r.keys)
check("the lines count the merge and the unique items", r.lines == [
    ("INFO", "After ARR merge: 2 total items"),
    ("INFO", "Deduped 3 -> 3 unique items across ['movie']")], r.lines)
check("the older name 'all' is 'both'", Run(["movie"], "all", ARR, LIB).keys == ["k1", "radarr:1", "k9"])
r = Run(["movie"], "upgrade", ARR, LIB)
check("a source that names no store, without keys, collects nothing",
      (r.items, r.asked, r.lines) == (None, [], [("INFO", "Deduped 0 -> 0 unique items across ['movie']")]),
      (r.items, r.asked, r.lines))
r = Run(["show"], "both", [], [])
check("a category nobody played: nothing", r.items is None and r.taste == [["show"]], (r.items, r.taste))

print("the listings behind the watched titles")
seed(plays=[("a1", "Track 1", "music", "Artist A", None), ("k1", "Film A", "movie", None, None),
            ("s1", "Episode 1", "show", "Show A", None)])
r = Run(ALL, "both", [
    listed("lidarr:1", "ARTIST A ", "music", "ARTIST A "),
    listed("lidarr:2", "Artist B", "music", "Artist B"),
    listed("lidarr:3", "artist b", "music", " artist b"),
    listed("lidarr:4", "", "music", ""),
    listed("lidarr:5", "Artist C", "music"),
    listed("lidarr:6", "Artist D ", "music", "Artist D "),
    listed("lidarr:7", "Artist D", "music", "Artist D"),
    listed("radarr:1", "Film A", "movie"),
    listed("sonarr:1", "Show A", "show", "Show A")])
check("*arr: a played artist, a second one of the same name and one without a name stay out; "
      "films and series run", r.keys == ["k1", "s1", "a1", "lidarr:2", "lidarr:6", "radarr:1", "sonarr:1"], r.keys)
check("an artist without a series title passes the merge and falls to the one-per-work step",
      r.lines == [("INFO", "After ARR merge: 8 total items"),
                  ("INFO", f"Deduped 8 -> 7 unique items across {ALL}")], r.lines)
r = Run(ALL, "both", [listed("lidarr:2", "Artist B", "music", "Artist B"),
                      listed("radarr:3", "Film D", "movie")], [
    listed("k2", "FILM A ", "movie"),
    listed("k3", "Show A", "movie"),
    listed("k4", "", "movie"),
    listed("k5", "Film D", "movie"),
    listed("k6", "Film E", "movie", tmdb_id=5),
    listed("k7", "film e", "movie", tmdb_id=6),
    listed("s2", "Other name", "show", "show a"),
    listed("s3", "Show B", "show", "Show B"),
    listed("lidarr:x", "Artist B", "music", "Artist B")])
check("library: any name already watched or listed before it stays out, whatever its category; "
      "a film of the *arr's name runs", r.keys == ["k1", "s1", "a1", "lidarr:2", "radarr:3", "k5", "k6", "s3"], r.keys)
check("they stay out of the merge, not only of the one-per-work step",
      r.lines[1:] == [("INFO", f"Deduped 8 -> 8 unique items across {ALL}")], r.lines)

print("one item per work")
arr = [listed("radarr:1", "Film X", "movie", tmdb_id=7), listed("radarr:2", "Film X", "movie", tmdb_id=7),
       listed("radarr:1", "Film X again", "movie", tmdb_id=8)]
seed(plays=[("k1", "Film X", "movie", None, 7), ("k2", "Film Y", "movie", None, 7),
            ("k3", "Film Z", "movie", None, None), ("k4", "Film Z ", "movie", None, None),
            ("k5", "Film Z", "movie", None, 9), ("s1", "Episode 1", "show", "Show A", None),
            ("s2", "Episode 2", "show", "show a", None), ("s3", "Episode 3", "show", None, None),
            ("s4", "Episode 1", "anime", "Show A", None)])
r = Run(ALL, "both", arr)
check("the first of a TMDB id, of a name, of a series per category and of an *arr key",
      r.keys == ["k1", "k3", "s1", "s4", "radarr:1", "radarr:2"], r.keys)
check("and it is the first one that stays",
      [i["title"] for i in r.items if i["plex_rating_key"] == "radarr:1"] == ["Film X"], r.items)
check("the listing's own rows are not written to", all(i is not a for i in r.items for a in arr))

print("the ids the identity table knows")
seed(plays=[("k1", "Film A", "movie", None, 1), ("k2", "Film B", "movie", None, 2), ("k3", "Film C", "movie", None, 3)],
     ids=[("k1", {"tmdb_id": 2500001, "tvdb_id": 12, "imdb_id": "tt13", "anilist_id": 14, "anidb_id": 15}),
          ("k2", {"tvdb_id": 22}), ("k9", {"tmdb_id": 91, "imdb_id": "tt93"}), ("k8", {"anilist_id": 84}),
          ("radarr:1", {"tmdb_id": 99, "tvdb_id": 98, "imdb_id": "tt97", "anilist_id": 96})])
r = Run(["movie"], "both", [listed("radarr:1", "Film D", "movie", tmdb_id=41, imdb_id="tt43")],
        [listed("k9", "Film E", "movie", tmdb_id=90, tvdb_id=92, imdb_id="tt90"),
         listed("k8", "Film F", "movie", tmdb_id=81, tvdb_id=82, imdb_id="tt83")])
by = {i["plex_rating_key"]: i for i in r.items}
check("its ids win, of any size; AniDB's is not taken", by["k1"] == listed(
    "k1", "Film A", "movie", tmdb_id=2500001, tvdb_id=12, imdb_id="tt13", anilist_id=14,
    source="watch_history"), by["k1"])
check("an id it does not know leaves the item's own", by["k2"] == listed(
    "k2", "Film B", "movie", tmdb_id=2, tvdb_id=22, source="watch_history"), by["k2"])
check("an item it does not know stays as it is", by["k3"] == listed(
    "k3", "Film C", "movie", tmdb_id=3, source="watch_history"), by["k3"])
check("library items are looked up as well", (by["k9"]["tmdb_id"], by["k9"]["tvdb_id"], by["k9"]["imdb_id"])
      == (91, 92, "tt93"), by["k9"])
check("and keep each id the table does not have", by["k8"] == listed(
    "k8", "Film F", "movie", tmdb_id=81, tvdb_id=82, imdb_id="tt83", anilist_id=84), by["k8"])
check("*arr items keep the ids their *arr gave", by["radarr:1"] == listed(
    "radarr:1", "Film D", "movie", tmdb_id=41, imdb_id="tt43"), by["radarr:1"])
check("history and ids are read once each, off the event loop's thread",
      r.tables == [("watch_history", False), ("media_identities", False)], r.tables)
r = Run(["movie", "show", "music"], "arr", [
    listed("radarr:1", "Film D", "movie"), listed("sonarr:1", "Show D", "show", "Show D"),
    listed("lidarr:1", "Artist D", "music", "Artist D")])
check("nothing but *arr items: the table is not read", len(r.keys) == 3 and r.tables == [], (r.keys, r.tables))

print("a fixed list of keys")
seed(plays=[("k7", "Film P", "movie", None, None)],
     rows=[("k1", "Film A", "movie"), ("s1", "Show A", "show"), ("n1", "Anime A", "anime"),
           ("a1", "Artist A", "music"), ("k8", "Film H", "movie")],
     ids=[("k1", {"tmdb_id": 1, "tvdb_id": 2, "imdb_id": "tt3", "anilist_id": 4, "anidb_id": 5})])
want = ["k1", "s1", "n1", "a1"]
r = Run([], "upgrade", ARR, LIB, specific_plex_rating_keys=want)


def hydrated(key, title, cat, **ids):
    return {**listed(key, title, cat, None if cat == "movie" else title, source="upgrade",
                     anilist_id=None, anidb_id=None), **ids}


check("title and category from the status row, ids from the identity",
      sorted(r.items, key=lambda i: want.index(i["plex_rating_key"])) == [
          hydrated("k1", "Film A", "movie", tmdb_id=1, tvdb_id=2, imdb_id="tt3", anilist_id=4, anidb_id=5),
          hydrated("s1", "Show A", "show"), hydrated("n1", "Anime A", "anime"),
          hydrated("a1", "Artist A", "music")], r.items)
check("nothing is collected beside them", r.asked == [] and r.tables == [("media_identities", False)],
      (r.asked, r.tables))
check("the run's categories are theirs", r.taste == [["anime", "movie", "music", "show"]], r.taste)
check("one line", r.lines == [
    ("INFO", "[upgrade] Targeted re-enrichment: hydrated 4 items from 4 keys")], r.lines)
r = Run(["movie", "music"], "both", ARR, LIB, specific_plex_rating_keys=["s1"])
check("given categories and a source do not count", (r.keys, r.asked, r.taste) == (["s1"], [], [["show"]]),
      (r.keys, r.asked, r.taste))
r = Run([], "upgrade", specific_plex_rating_keys=["g1", "k1", "g2", "g3", "g4", "g5", "g6"])
check("keys without a row are left out, the first five are named", r.keys == ["k1"] and r.lines == [
    ("WARNING", "[upgrade] 6 of 7 specific keys have no EnrichmentStatus row (will skip): "
                "['g1', 'g2', 'g3', 'g4', 'g5']"),
    ("INFO", "[upgrade] Targeted re-enrichment: hydrated 1 items from 7 keys")], (r.keys, r.lines))
r = Run(["movie"], "both", ARR, LIB, specific_plex_rating_keys=[])
check("an empty list of keys is a normal run", r.keys == ["k7", "radarr:1", "k9"], r.keys)

print("a step that fails")
seed(plays=[FILM])
r = Run(["movie"], "both", ARR, LIB, fail=asyncio.CancelledError())
check("a cancel while the *arr is read ends the setup card",
      r.error is None and [t.status.value for t in r.cards] == ["skipped"]
      and app_state.get_state("enrichment_interrupted") == "0",
      (r.error, [t.status.value for t in r.cards]))
r = Run(["movie"], "both", ARR, LIB, fail=RuntimeError("listing says no"))
check("the error ends the run, nothing more is asked, the lock is free",
      str(r.error) == "listing says no" and r.items is None and r.asked == [("arr", ["movie"])]
      and app_state.get_state("enrichment_running") == "0", (r.error, r.items, r.asked))

check.done()
