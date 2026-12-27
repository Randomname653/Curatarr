"""The deletion candidates and "Just arrived" read Radarr, Sonarr and Lidarr
over plain HTTP: the library listings and the import history.

Pins what callers rely on, whatever client does the HTTP:

  * the candidate shape per service (null ``statistics`` / ``genres`` kept,
    anime classified, file-less movies skipped)
  * an arr that answers 4xx logs the status and gives no candidates from
    that service (no stale cache); a 5xx or no answer falls back to the
    stale cache; every failure and success goes to sync_health
  * every full listing reads with the ARR_LISTING_TIMEOUT_S budget
  * the history walks pages newest first, stops past the window, keeps the
    latest import per item; unreadable is None, unconfigured or empty {}

A local aiohttp server stands in for the arrs; every id and title is
invented.

    python tests/test_arr_listing_fetch.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging
import socket
from datetime import datetime, timedelta, timezone

from aiohttp import web

app_db()

from src.config import settings
import src.services.deletion_candidates as dc
import src.services.arr_client as ac

KEY = "test-arr-key"
MODE = {"status": 200}
SEEN: list = []
NOW = datetime.now(timezone.utc).replace(tzinfo=None)

MOVIES = [
    {"id": 1, "title": "Film One", "year": 2001, "hasFile": True, "tmdbId": 101,
     "imdbId": "tt0000101", "titleSlug": "film-one", "genres": ["Drama", "War", "History", "Crime", "Extra"],
     "sizeOnDisk": 2 * 1024 * 1024, "overview": "o1", "ratings": {"imdb": {"value": 7}},
     "monitored": False, "collection": {"title": "Film Collection", "tmdbId": 55},
     "digitalRelease": "2001-09-01T00:00:00Z", "inCinemas": "2001-05-04T00:00:00Z"},
    {"id": 2, "title": "Film Missing", "hasFile": False},
    {"id": 3, "title": "Film Bare", "hasFile": True, "collection": None},
]
SERIES = [
    {"id": 10, "title": "Show One", "year": 2010, "tvdbId": 210, "tmdbId": 310, "imdbId": "tt0000210",
     "titleSlug": "show-one", "genres": ["Comedy"], "statistics": {"sizeOnDisk": 3 * 1024 * 1024},
     "seriesType": "standard", "overview": "s1", "ratings": {}, "firstAired": "2010-03-02T00:00:00Z"},
    {"id": 11, "title": "Anime One", "tvdbId": 211, "genres": ["Anime", "Action"],
     "statistics": None, "seriesType": "anime"},
]
ARTISTS = [
    {"id": 20, "artistName": "Band One", "foreignArtistId": "mbid-20", "genres": ["Rock"],
     "statistics": {"sizeOnDisk": 1024 * 1024}, "monitored": True},
    {"id": 21, "artistName": "Band Null", "foreignArtistId": "mbid-21", "genres": None,
     "statistics": None},
]


def _history_page(page: int, id_field: str) -> list:
    day = {1: 0, 2: 30, 3: 61}[page]
    recs_ = [{"eventType": 3, id_field: page * 1000 + i,
              "date": (NOW - timedelta(days=day, minutes=i)).isoformat() + "Z"} for i in range(250)]
    if page == 1:
        # the same item twice: the later import wins; other event types are dropped
        recs_[0]["date"] = (NOW - timedelta(minutes=10)).isoformat() + "Z"
        recs_[1] = {"eventType": 3, id_field: 1000, "date": (NOW - timedelta(minutes=5)).isoformat() + "Z"}
        recs_[2] = {"eventType": 1, id_field: 999, "date": NOW.isoformat() + "Z"}
    return recs_


def _answer(request, body):
    SEEN.append((request.path, request.headers.get("X-Api-Key"), dict(request.query)))
    if MODE["status"] != 200:
        return web.Response(status=MODE["status"], text="nope")
    return web.json_response(body)


async def movie(request):
    return _answer(request, MOVIES)


async def series(request):
    return _answer(request, SERIES)


async def artist(request):
    return _answer(request, ARTISTS)


async def history(request):
    id_field = {"/api/v3/history/since": "seriesId" if request.app["svc"] == "sonarr" else "movieId",
                "/api/v1/history/since": "artistId"}[request.path]
    if MODE.get("empty"):
        return _answer(request, [])
    return _answer(request, [r for n in (1, 2, 3) for r in _history_page(n, id_field)])


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def warned(self, needle):
        return any(r.levelno >= logging.WARNING and needle in r.getMessage() for r in self.records)


def _point(base):
    settings.RADARR_URL = settings.SONARR_URL = settings.LIDARR_URL = base + "/"
    settings.RADARR_API_KEY = settings.SONARR_API_KEY = settings.LIDARR_API_KEY = KEY


async def _with_server(fn, svc="sonarr"):
    app = web.Application()
    app["svc"] = svc
    app.router.add_get("/api/v3/movie", movie)
    app.router.add_get("/api/v3/series", series)
    app.router.add_get("/api/v1/artist", artist)
    app.router.add_get("/api/v3/history/since", history)
    app.router.add_get("/api/v1/history/since", history)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    _point(f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}")
    try:
        return await fn()
    finally:
        await runner.cleanup()


def candidates(category=None):
    dc._ARR_CACHE.clear()
    return asyncio.run(_with_server(lambda: dc.fetch_arr_candidates(category)))


# ── listings → candidates ────────────────────────────────────────────────────
print("\n-- listings --")
MODE["status"] = 200
SEEN.clear()
got = candidates()
by_key = {c["plex_rating_key"]: c for c in got}
check("one request per service, each with its API key",
      sorted(p for p, _k, _q in SEEN) == ["/api/v1/artist", "/api/v3/movie", "/api/v3/series"]
      and all(k == KEY for _p, k, _q in SEEN), SEEN)
check("file-less movies are skipped, the others kept",
      set(by_key) == {"radarr:1", "radarr:3", "sonarr:10", "sonarr:11", "lidarr:20", "lidarr:21"}, sorted(by_key))
m = by_key["radarr:1"]
check("a movie carries its fields",
      m["title"] == "Film One" and m["year"] == 2001 and m["genres"] == "Drama, War, History, Crime"
      and m["size_mb"] == 2.0 and m["service"] == "radarr" and m["arr_id"] == 1
      and m["arr_url"].endswith("/movie/film-one") and m["category"] == "movie"
      and m["tmdb_id"] == 101 and m["imdb_id"] == "tt0000101" and m["overview"] == "o1"
      and m["ratings"] == {"imdb": {"value": 7}} and m["monitored"] is False
      and m["collection_id"] == 55 and m["collection"] == "Film Collection", m)
check("a movie's release is its earliest date, a series' its first episode",
      [by_key[k]["released"] for k in ("radarr:1", "radarr:3", "sonarr:10", "sonarr:11")]
      == ["2001-05-04", "", "2010-03-02", ""])
check("a movie without a collection", by_key["radarr:3"]["collection_id"] is None
      and by_key["radarr:3"]["collection"] == "" and by_key["radarr:3"]["monitored"] is True)
s = by_key["sonarr:10"]
check("a show carries its fields",
      s["category"] == "show" and s["size_mb"] == 3.0 and s["tvdb_id"] == 210 and s["tmdb_id"] == 310
      and s["imdb_id"] == "tt0000210" and s["sonarr_series_type"] == "standard"
      and s["arr_url"].endswith("/series/show-one"), s)
a = by_key["sonarr:11"]
check("null statistics keep the series at size 0; anime is classified",
      a["size_mb"] == 0 and a["category"] == "anime" and a["tmdb_id"] is None)
b = by_key["lidarr:21"]
check("an artist with null statistics and genres is kept",
      b["size_mb"] == 0 and b["genres"] == "" and b["musicbrainz_id"] == "mbid-21" and b["category"] == "music"
      and b["arr_url"].endswith("/artist/mbid-21") and b["year"] is None)
check("an artist carries its size", by_key["lidarr:20"]["size_mb"] == 1.0 and by_key["lidarr:20"]["genres"] == "Rock")
check("each service is cached", set(dc._ARR_CACHE) == {"radarr", "sonarr", "lidarr"})

SEEN.clear()
got = candidates("anime")
check("a category filter reads only its service and keeps only its items",
      [c["plex_rating_key"] for c in got] == ["sonarr:11"] and [p for p, _k, _q in SEEN] == ["/api/v3/series"])

# ── non-200 and unreachable ──────────────────────────────────────────────────
print("\n-- refused / unreachable --")
# "at" far in the past: monotonic time can be small on a fresh machine
STALE = {"items": [{"title": "Stale", "category": "movie", "plex_rating_key": "radarr:99"}], "at": -1e9}
from src.services import sync_health  # noqa: E402

for status in (401, 500):
    MODE["status"] = status
    log = _Capture()
    dc.logger.addHandler(log)
    sync_health.ok("radarr")
    try:
        dc._ARR_CACHE.clear()
        dc._ARR_CACHE["radarr"] = dict(STALE)
        got = asyncio.run(_with_server(lambda: dc.fetch_arr_candidates("movie")))
    finally:
        dc.logger.removeHandler(log)
    if status == 401:
        check("HTTP 401: no candidates, and no stale cache", got == [], got)
    else:
        check("HTTP 500: the stale cache stands in", [c["title"] for c in got] == ["Stale"], got)
    check(f"HTTP {status}: the status is logged",
          log.warned(f"Radarr: /api/v3/movie returned HTTP {status}"))
    check(f"HTTP {status}: counted for the bell",
          "HTTP %d" % status in (sync_health._read("radarr").get("error") or ""), sync_health._read("radarr"))
MODE["status"] = 500
log = _Capture()
dc.logger.addHandler(log)
try:
    dc._ARR_CACHE.clear()
    got = asyncio.run(_with_server(lambda: dc.fetch_arr_candidates()))
finally:
    dc.logger.removeHandler(log)
check("HTTP 500 on all three: each one logged",
      got == [] and log.warned("Sonarr: /api/v3/series returned HTTP 500")
      and log.warned("Lidarr: /api/v1/artist returned HTTP 500"))

MODE["status"] = 200
_point(f"http://127.0.0.1:{_closed_port()}")
log = _Capture()
dc.logger.addHandler(log)
try:
    dc._ARR_CACHE.clear()
    dc._ARR_CACHE["radarr"] = dict(STALE)
    dc._ARR_CACHE["lidarr"] = {"items": [{"title": "Stale Band", "category": "music"}], "at": -1e9}
    got = asyncio.run(dc.fetch_arr_candidates())
finally:
    dc.logger.removeHandler(log)
check("an unreachable arr falls back to its stale cache",
      sorted(c["title"] for c in got) == ["Stale", "Stale Band"], got)
check("... and says so", log.warned("Radarr fetch failed") and log.warned("Lidarr fetch failed")
      and log.warned("Sonarr fetch failed") and log.warned("falling back to stale cache"))
dc._ARR_CACHE.clear()

# ── listing read budget ──────────────────────────────────────────────────────
print("\n-- listing timeout --")

BUDGETS: dict = {}
_real_request = ac.MediaService.request


async def _spy_request(self, method, endpoint, *args, **kwargs):
    BUDGETS[endpoint] = (kwargs.get("timeout"), kwargs.get("max_timeout_retries"))
    return await _real_request(self, method, endpoint, *args, **kwargs)


MODE["status"] = 200
old_budget = settings.ARR_LISTING_TIMEOUT_S
settings.ARR_LISTING_TIMEOUT_S = 77
ac.MediaService.request = _spy_request
try:
    candidates()
finally:
    ac.MediaService.request = _real_request
    settings.ARR_LISTING_TIMEOUT_S = old_budget
check("every full listing gets ARR_LISTING_TIMEOUT_S, without timeout retries",
      BUDGETS == {"/api/v3/movie": (77.0, 0), "/api/v3/series": (77.0, 0), "/api/v1/artist": (77.0, 0)},
      BUDGETS)
dc._ARR_CACHE.clear()

# ── history ──────────────────────────────────────────────────────────────────
print("\n-- history --")
for svc, path in (("sonarr", "/api/v3/history/since"), ("radarr", "/api/v3/history/since"),
                  ("lidarr", "/api/v1/history/since")):
    MODE["status"] = 200
    SEEN.clear()
    got = asyncio.run(_with_server(lambda: dc.fetch_arr_recent_imports(svc, days=60), svc=svc))
    since = NOW - timedelta(days=60)
    check(f"{svc}: asked once, for the imports since the window began",
          len(SEEN) == 1 and SEEN[0][:2] == (path, KEY) and set(SEEN[0][2]) == {"date", "eventType"}
          and SEEN[0][2]["eventType"] == "3" and SEEN[0][2]["date"].endswith("Z")
          and abs(datetime.fromisoformat(SEEN[0][2]["date"][:-1]) - since) < timedelta(minutes=5), SEEN[:1])
    check(f"{svc}: imports inside the window, latest per item, other events dropped",
          isinstance(got, dict) and len(got) == 498 and 999 not in got and 3000 not in got
          and got[1000] == (NOW - timedelta(minutes=5)).isoformat() and 2000 in got, (len(got or {})))

for status in (500, 404):
    MODE["status"] = status
    log = _Capture()
    dc.logger.addHandler(log)
    try:
        got = asyncio.run(_with_server(lambda: dc.fetch_arr_recent_imports("sonarr")))
    finally:
        dc.logger.removeHandler(log)
    check(f"history HTTP {status} is unknown (None)", got is None)
    check("... logged with the status", log.warned(f"sonarr history → HTTP {status}"))
MODE["status"] = 200
_point(f"http://127.0.0.1:{_closed_port()}")
log = _Capture()
dc.logger.addHandler(log)
try:
    got = asyncio.run(dc.fetch_arr_recent_imports("radarr"))
finally:
    dc.logger.removeHandler(log)
check("an unreachable history is unknown (None), logged", got is None and log.warned("radarr history unreadable"))
MODE["empty"] = True
got = asyncio.run(_with_server(lambda: dc.fetch_arr_recent_imports("lidarr"), svc="lidarr"))
MODE.pop("empty")
check("an empty history is {}", got == {})
settings.SONARR_API_KEY = ""
check("an unconfigured arr is {}", asyncio.run(dc.fetch_arr_recent_imports("sonarr")) == {})
check("an unknown service is {}", asyncio.run(dc.fetch_arr_recent_imports("plex")) == {})

check.done()
