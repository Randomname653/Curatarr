"""The enrichment item collectors: what a run is handed, and in which order.

Every *arr listing becomes one item row of a fixed shape, the media server's
library stands in where no *arr lists a category, the music index stands in
for Lidarr, and the run takes the rows watched-first with the categories
taking turns. Pinned through the collectors themselves, with the *arr
listings served by a mock transport and the media server by a fake adapter.

    python tests/test_enrichment_items.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging
from datetime import datetime
from types import SimpleNamespace

import httpx

from src.config import settings
from src.database.connection import get_db_session
from src.database.models import LibraryConfig

app_db()

from src.routers import enrichment as en  # noqa: E402
from src.services import enrichment_items as ei  # noqa: E402

_ARR_KEYS = ("RADARR_URL", "RADARR_API_KEY", "SONARR_URL", "SONARR_API_KEY",
             "LIDARR_URL", "LIDARR_API_KEY")
_saved = {k: getattr(settings, k) for k in _ARR_KEYS}


def _arrs(radarr=True, sonarr=True, lidarr=True):
    settings.RADARR_URL, settings.RADARR_API_KEY = ("http://radarr.test/", "rk") if radarr else ("", "")
    settings.SONARR_URL, settings.SONARR_API_KEY = ("http://sonarr.test", "sk") if sonarr else ("", "")
    settings.LIDARR_URL, settings.LIDARR_API_KEY = ("http://lidarr.test", "lk") if lidarr else ("", "")


class _Logs(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append((record.levelname, record.getMessage()))


_logs = _Logs()
ei.logger.addHandler(_logs)
_level = ei.logger.level
ei.logger.setLevel(logging.DEBUG)


def run(coro):
    return asyncio.run(coro)


# ── the *arr listings ──────────────────────────────────────────────────────
MOVIES = [{"id": 1, "title": "Film A", "hasFile": True, "tmdbId": 900003, "imdbId": "tt0000002",
           "year": 2001, "sizeOnDisk": 3 * 1048576},
          {"id": 2, "hasFile": True},
          {"id": 3, "title": "Film I", "hasFile": False}]
SERIES = [{"id": 10, "title": "Duskwood", "tvdbId": 800001, "tmdbId": 800002, "year": 2019,
           "seriesType": "standard", "statistics": {"episodeFileCount": 26, "sizeOnDisk": 5 * 1048576}},
          {"id": 11, "title": "Anime AW", "tvdbId": 800004, "year": 2008, "seriesType": "anime",
           "genres": ["Anime"], "statistics": {"episodeFileCount": 3}},
          {"id": 12, "title": "Planned", "statistics": None},
          {"id": 13, "title": "Empty", "statistics": {"episodeFileCount": 0}},
          {"id": 14, "title": "No type", "statistics": {"episodeFileCount": 1}}]
ARTISTS = [{"id": 100, "artistName": "Artist E", "foreignArtistId": "mb-e",
            "statistics": {"sizeOnDisk": "junk"}},
           {"id": 101}]

requests: list = []
clients: list = []
_status = {"movie": 200, "series": 200, "artist": 200}
_boom: set = set()


def _handler(req: httpx.Request) -> httpx.Response:
    requests.append((str(req.url), req.headers.get("X-Api-Key")))
    for name, body in (("movie", MOVIES), ("series", SERIES), ("artist", ARTISTS)):
        if req.url.path.endswith("/" + name):
            if name in _boom:
                raise httpx.ConnectError("refused")
            return httpx.Response(_status[name], json=body)
    return httpx.Response(404)


_RealClient = httpx.AsyncClient


class _MockClient(_RealClient):
    def __init__(self, *a, **kw):
        clients.append({"timeout": kw.get("timeout"), "verify": "verify" in kw})
        kw.pop("verify", None)
        kw["transport"] = httpx.MockTransport(_handler)
        super().__init__(*a, **kw)


httpx.AsyncClient = _MockClient
try:
    print("the *arr listings")
    _arrs()
    items = run(ei._collect_arr_items(["movie", "show", "anime", "music"]))
    check("one GET per *arr, its listing path, its own key, trailing slash trimmed",
          requests == [("http://radarr.test/api/v3/movie", "rk"),
                       ("http://sonarr.test/api/v3/series", "sk"),
                       ("http://lidarr.test/api/v1/artist", "lk")], requests)
    from src.services.arr_client import listing_timeout
    t = clients[0]["timeout"]
    check("each client has the shared listing read budget, a 10 s connect and the TLS context",
          len(clients) == 3 and t.read == listing_timeout() and t.connect == 10.0
          and all(c["verify"] for c in clients))
    check.table("the item rows, in listing order", [
        ("a film with a file", items[0], {
            "plex_rating_key": "radarr:1", "title": "Film A", "series_title": None,
            "media_type": "movie", "tmdb_id": 900003, "tvdb_id": None, "imdb_id": "tt0000002",
            "year": 2001, "arr_id": 1, "service": "radarr", "size_mb": 3.0}),
        ("a film without fields", items[1], {
            "plex_rating_key": "radarr:2", "title": "", "series_title": None,
            "media_type": "movie", "tmdb_id": None, "tvdb_id": None, "imdb_id": None,
            "year": None, "arr_id": 2, "service": "radarr", "size_mb": 0.0}),
        ("a series, its size from the statistics", items[2], {
            "plex_rating_key": "sonarr:10", "title": "Duskwood", "series_title": "Duskwood",
            "media_type": "show", "tmdb_id": 800002, "tvdb_id": 800001, "imdb_id": None,
            "year": 2019, "arr_id": 10, "service": "sonarr", "sonarr_series_type": "standard",
            "size_mb": 5.0}),
        ("an anime series", items[3], {
            "plex_rating_key": "sonarr:11", "title": "Anime AW", "series_title": "Anime AW",
            "media_type": "anime", "tmdb_id": None, "tvdb_id": 800004, "imdb_id": None,
            "year": 2008, "arr_id": 11, "service": "sonarr", "sonarr_series_type": "anime",
            "size_mb": 0.0}),
        ("a series without a seriesType", items[4]["sonarr_series_type"], "standard"),
        ("an artist with its MusicBrainz id; a size that is no number counts as 0", items[5], {
            "plex_rating_key": "lidarr:100", "title": "Artist E", "series_title": "Artist E",
            "media_type": "music", "tmdb_id": None, "tvdb_id": None, "imdb_id": None,
            "mbid": "mb-e", "arr_id": 100, "service": "lidarr", "size_mb": 0.0}),
        ("an artist without fields", items[6], {
            "plex_rating_key": "lidarr:101", "title": "", "series_title": "",
            "media_type": "music", "tmdb_id": None, "tvdb_id": None, "imdb_id": None,
            "mbid": None, "arr_id": 101, "service": "lidarr", "size_mb": 0.0}),
    ], lambda got: got)
    check("films without a file and series without episodes (null statistics too) are left out",
          [i["plex_rating_key"] for i in items]
          == ["radarr:1", "radarr:2", "sonarr:10", "sonarr:11", "sonarr:14", "lidarr:100", "lidarr:101"])

    requests.clear()
    got = run(ei._collect_arr_items(["anime"]))
    check("anime alone: only Sonarr is asked, and only its anime series come back",
          [r[0] for r in requests] == ["http://sonarr.test/api/v3/series"]
          and [i["plex_rating_key"] for i in got] == ["sonarr:11"])
    requests.clear()
    got = run(ei._collect_arr_items(["show"]))
    check("shows alone: the anime series stays out",
          [i["plex_rating_key"] for i in got] == ["sonarr:10", "sonarr:14"])
    requests.clear()
    check("no categories: nothing is asked", run(ei._collect_arr_items([])) == [] and requests == [])

    _arrs(radarr=False, lidarr=False)
    requests.clear()
    got = run(ei._collect_arr_items(["movie", "show", "music"]))
    check("an *arr that is not set up is not asked",
          [r[0] for r in requests] == ["http://sonarr.test/api/v3/series"] and len(got) == 2)
    settings.SONARR_API_KEY = ""
    requests.clear()
    check("a URL without a key counts as not set up",
          run(ei._collect_arr_items(["show"])) == [] and requests == [])

    _arrs()
    _status["movie"] = 500
    requests.clear()
    got = run(ei._collect_arr_items(["movie", "music"]))
    check("a non-200 listing gives no rows and keeps the other *arrs",
          [i["service"] for i in got] == ["lidarr", "lidarr"] and len(requests) == 2)
    _status["movie"] = 200

    _boom.add("series")
    _logs.records.clear()
    got = run(ei._collect_arr_items(["movie", "show"]))
    _boom.clear()
    warn = [m for lvl, m in _logs.records if lvl == "WARNING"]
    check("an unreachable *arr is one warning naming it and the error; the others still count",
          [i["service"] for i in got] == ["radarr", "radarr"]
          and warn == ["ARR collect (sonarr) failed: sonarr unreachable: refused"], warn)
finally:
    httpx.AsyncClient = _RealClient


# ── the library where no *arr lists it ──────────────────────────────────────
print("the library as a source")
_arrs(radarr=False, sonarr=False, lidarr=False)
check.table("the categories the media server's library covers", [
    ("no *arr", ["music", "movie", "show", "anime"], ["movie", "show", "anime"]),
    ("no *arr, music only", ["music"], []),
    ("no *arr, anime only", ["anime"], ["anime"]),
], ei._library_categories_without_arr)
settings.SONARR_URL, settings.SONARR_API_KEY = "http://sonarr.test", "sk"
check("Sonarr set up: only films", ei._library_categories_without_arr(["movie", "show", "anime"]) == ["movie"])
settings.RADARR_URL = "http://radarr.test"
check("Radarr URL without key: films still from the library",
      ei._library_categories_without_arr(["movie", "show"]) == ["movie"])

with get_db_session() as db:
    for i, (key, cat) in enumerate((("10", "movie"), ("11", "show"), ("12", "music"), ("13", "anime"))):
        db.add(LibraryConfig(plex_section_key=key, plex_section_title=f"Lib {i}",
                             plex_section_type="movie", media_category=cat))
    db.commit()
check("the mapped sections of the asked categories, as (key, category)",
      sorted(ei._library_sections(["movie", "anime"])) == [("10", "movie"), ("13", "anime")])
check("no mapped section: an empty list", ei._library_sections(["nothing"]) == [])

import src.services.lyrics as lyr  # noqa: E402
_real_artists = lyr.plex_artists
lyr.plex_artists = lambda: [
    {"artist_key": 501, "name": "Artist AQ", "mbid": "mb-aq"},
    {"artist_key": 502, "name": "Artist CZ", "mbid": ""},
    {"artist_key": None, "name": "Artist CP"},
    {"artist_key": 503, "name": ""},
]
try:
    _arrs(lidarr=False)
    check("the music index without Lidarr, in Lidarr's key shape",
          ei._collect_music_index_items() == [
              {"plex_rating_key": "lidarr:501", "title": "Artist AQ", "series_title": "Artist AQ",
               "media_type": "music", "tmdb_id": None, "tvdb_id": None, "imdb_id": None,
               "mbid": "mb-aq", "source": "library"},
              {"plex_rating_key": "lidarr:502", "title": "Artist CZ", "series_title": "Artist CZ",
               "media_type": "music", "tmdb_id": None, "tvdb_id": None, "imdb_id": None,
               "mbid": None, "source": "library"}])
    _arrs()
    check("with Lidarr the index is not read", ei._collect_music_index_items() == [])

    def _broken():
        raise RuntimeError("index down")
    lyr.plex_artists = _broken
    _arrs(lidarr=False)
    _logs.records.clear()
    check("an unreadable index is no item and one warning",
          ei._collect_music_index_items() == []
          and _logs.records == [("WARNING", "Music index collect failed: index down")])
    lyr.plex_artists = lambda: None
    check("an empty index answer is no item", ei._collect_music_index_items() == [])
finally:
    lyr.plex_artists = _real_artists


class _Adapter:
    def __init__(self, fail=False):
        self.asked, self.fail = [], fail

    async def items(self, lib, *, kinds=()):
        self.asked.append((lib.key, lib.kind, kinds))
        if self.fail:
            raise RuntimeError("server gone")
        ids = SimpleNamespace(tmdb_id=800011, tvdb_id=800012, imdb_id="tt0000009")
        yield SimpleNamespace(key=f"/library/metadata/{lib.key}", title=f"T{lib.key}", year=2005,
                              external_ids=ids)


import src.services.media_server as ms  # noqa: E402
_real_adapter = ms.get_adapter
_real_index = ei._collect_music_index_items
adapter = _Adapter()
ms.get_adapter = lambda *a, **k: adapter
from src.database.models import LibraryItem  # noqa: E402
with get_db_session() as db:
    db.add(LibraryItem(plex_rating_key="/library/metadata/10", media_type="movie", size_mb=4200.0))
    db.commit()
check("library sizes by key, in chunks; unknown keys are left out",
      ei._library_sizes(["/library/metadata/10", "nope"] + [f"k{i}" for i in range(600)])
      == {"/library/metadata/10": 4200.0})
try:
    _arrs(radarr=False, sonarr=False, lidarr=True)
    _logs.records.clear()
    got = run(ei._collect_library_items(["movie", "show", "anime"]))
    check("each mapped section is walked once, films as films, series and anime as series",
          sorted(adapter.asked) == [("10", "movie", ("movie",)), ("11", "show", ("series",)),
                                    ("13", "show", ("series",))], adapter.asked)
    film = next(i for i in got if i["media_type"] == "movie")
    anime = next(i for i in got if i["media_type"] == "anime")
    check("a library film is one item with its ids and the size the library walk saw",
          film == {"plex_rating_key": "/library/metadata/10", "title": "T10", "series_title": None,
                   "media_type": "movie", "tmdb_id": 800011, "tvdb_id": 800012,
                   "imdb_id": "tt0000009", "year": 2005, "source": "library", "size_mb": 4200.0})
    check("a key the library walk never saw: size 0", anime["size_mb"] == 0.0)
    check("a library anime keeps its category and its series title",
          anime["series_title"] == "T13" and anime["plex_rating_key"] == "/library/metadata/13")
    check("one info line with the categories and the counts",
          ("INFO", "Library collect (movie, show, anime): 3 items, 0 music index artists")
          in _logs.records, _logs.records)

    _arrs(lidarr=True)
    adapter.asked.clear()
    check("every category on an *arr: no walk, no music", run(ei._collect_library_items(
        ["movie", "show", "anime", "music"])) == [] and adapter.asked == [])

    ei._collect_music_index_items = lambda: [{"plex_rating_key": "lidarr:1", "media_type": "music"}]
    check("music asked with every video category on an *arr: the index alone",
          run(ei._collect_library_items(["movie", "music"])) == [
              {"plex_rating_key": "lidarr:1", "media_type": "music"}])
    with get_db_session() as db:
        db.query(LibraryConfig).filter(LibraryConfig.media_category == "show").delete()
        db.commit()
    _arrs(radarr=True, sonarr=False)
    check("no mapped section for the library categories: the index alone",
          run(ei._collect_library_items(["show", "music"])) == [
              {"plex_rating_key": "lidarr:1", "media_type": "music"}] and adapter.asked == [])

    ms.get_adapter = lambda *a, **k: _Adapter(fail=True)
    _logs.records.clear()
    got = run(ei._collect_library_items(["anime", "music"]))
    check("a failing media server is one warning; the music index still comes",
          got == [{"plex_rating_key": "lidarr:1", "media_type": "music"}]
          and ("WARNING", "Library collect failed: server gone") in _logs.records
          and ("INFO", "Library collect (anime): 0 items, 1 music index artists") in _logs.records,
          _logs.records)
    check("music not asked: the index is not read",
          run(ei._collect_library_items(["movie"])) == [])
finally:
    ms.get_adapter = _real_adapter
    ei._collect_music_index_items = _real_index


# ── the order a run takes ───────────────────────────────────────────────────
print("the order")


def _it(title, cat, source="watch_history", series=None):
    return {"title": title, "series_title": series, "media_type": cat, "source": source}


items = [_it("m1", "music"), _it("m2", "music"), _it("m3", "music"), _it("f1", "movie"),
         _it("lib f", "movie", "library"), _it("ep", "show", series="Duskwood"),
         _it("old", "movie"), _it("older", "music"), _it("lib m", "music", "library")]
ts = {("old", "movie"): datetime(2026, 5, 1), ("older", "music"): datetime(2026, 1, 1),
      ("Duskwood", "show"): None}
check("new watched (categories in turn), new library, then refreshes oldest first; series by series title",
      [i["title"] for i in ei._enrichment_order(items, ts)]
      == ["m1", "f1", "ep", "m2", "m3", "lib f", "lib m", "older", "old"])
check("no items: no order", ei._enrichment_order([], {}) == [])


def _sz(title, cat, mb, source="library"):
    return dict(_it(title, cat, source), size_mb=mb)


items = [_sz("small f", "movie", 700), _sz("w1", "movie", 9000, "watch_history"),
         _sz("big f", "movie", 60000), _sz("no size f", "movie", None),
         _sz("mid f", "movie", 4000), _sz("w2", "movie", 10, "watch_history"),
         _sz("big s", "show", 90000), _sz("small s", "show", 300)]
check("watched first in their own order (size does not count), then the unwatched biggest "
      "first, the categories still in turn",
      [i["title"] for i in ei._enrichment_order(items, {})]
      == ["w1", "w2", "big s", "big f", "mid f", "small s", "small f", "no size f"])
ts = {("big f", "movie"): datetime(2026, 1, 1), ("small f", "movie"): datetime(2025, 1, 1)}
check("refreshes stay oldest first whatever their size",
      [i["title"] for i in ei._enrichment_order(items, ts)][-2:] == ["small f", "big f"])

check("the rotation slice is ten items", ei._BATCH_SIZE == 10)
by_cat = {"music": [f"m{i}" for i in range(23)], "movie": ["f0", "f1"], "show": [],
          "anime": [f"a{i}" for i in range(12)]}
got = ei._interleave_by_cat(by_cat)
check("categories take turns in slices of ten until all are used up; empty ones are skipped",
      got == [f"m{i}" for i in range(10)] + ["f0", "f1"] + [f"a{i}" for i in range(10)]
      + [f"m{i}" for i in range(10, 20)] + ["a10", "a11"] + ["m20", "m21", "m22"])
check("a slice size can be given", ei._interleave_by_cat({"a": [1, 2, 3], "b": [4]}, 2) == [1, 2, 4, 3])
check("nothing to interleave", ei._interleave_by_cat({}) == [] and ei._interleave_by_cat({"a": []}) == [])

# ── the router keeps the names its callers and tests use ────────────────────
print("re-exports")
check("the router re-exports every collector it and its callers use",
      all(getattr(en, n) is getattr(ei, n) for n in (
          "_collect_arr_items", "_collect_library_items", "_collect_music_index_items",
          "_library_sections", "_library_categories_without_arr", "_enrichment_order",
          "_interleave_by_cat", "_BATCH_SIZE")))

for k, v in _saved.items():
    setattr(settings, k, v)
ei.logger.removeHandler(_logs)
ei.logger.setLevel(_level)
check.done()
