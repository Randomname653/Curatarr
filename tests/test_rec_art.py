"""Recommendation art: posters, synopses and artist pictures for a card
(services/rec_art).

Pins what a lookup asks for and what it keeps: the cache key per kind of id,
the 14-day cache, TMDB by id / by tvdb (/find) / by title search with the
year, the year check on an id hit, Deezer by MBID and by name, Deezer's
blank pictures, and which failures are kept and which are asked again.
Fake services over httpx.MockTransport; every title and id is invented.

    python tests/test_rec_art.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import time

import httpx

app_db()

from src.config import settings  # noqa: E402
from src.services import media_enricher, music_metadata  # noqa: E402
from src.services import rec_art as M  # noqa: E402

_Real = httpx.AsyncClient
calls = []
answers = {}


def route(request: httpx.Request) -> httpx.Response:
    params = dict(request.url.params)
    params.pop("api_key", None)
    params.pop("language", None)
    calls.append((request.url.host, request.url.path, params))
    fn = answers.get(request.url.path)
    if fn is None:
        return httpx.Response(404, json={})
    return fn(request)


class _Mocked(_Real):
    def __init__(self, *a, **k):
        k.pop("verify", None)
        super().__init__(*a, transport=httpx.MockTransport(route), **k)


httpx.AsyncClient = _Mocked


def run(coro):
    return asyncio.run(coro)


def reset():
    calls.clear()
    answers.clear()
    M._TMDB_CACHE.clear()


def ok(body):
    return lambda req: httpx.Response(200, json=body)


PIC = "https://cdn-images.dzcdn.net/images/artist/0123456789abcdef0123456789abcdef/250x250.jpg"
BLANK = "https://cdn-images.dzcdn.net/images/artist/d41d8cd98f00b204e9800998ecf8427e/250x250.jpg"

# ── poster_query / fetch_rec_art / _fetch_poster ────────────────────────────
print("-- poster_query --")
check.table("poster_query", [
    ("year suffix", "Film B (2026)", "movie", ("Film B", 2026)),
    ("no year", "Film J", "movie", ("Film J", None)),
    ("padded", "  Film K  (1999) ", "show", ("Film K", 1999)),
    ("music artist", "Artist E - Track G", "music", ("Artist E", None)),
    ("music with year", "Artist F - Track H (2001)", "music", ("Artist F", 2001)),
    ("dash outside music", "Film ZE - Part ZF", "movie", ("Film ZE - Part ZF", None)),
    ("empty", "", "movie", ("", None)),
    ("none", None, "movie", ("", None)),
], M.poster_query)

check.table("_deezer_pic", [
    ("a real picture", PIC, PIC),
    ("md5 of nothing", BLANK, None),
    ("empty artist path", "https://e-cdns-images.dzcdn.net/images/artist//250x250.jpg", None),
    ("silhouette", "https://cdn-images.dzcdn.net/images/default_artist.jpg", None),
    ("none", None, None),
    ("empty", "", None),
], M._deezer_pic)


class _R:
    def __init__(self, code, body):
        self.status_code, self._b = code, body

    def json(self):
        return self._b


def _body(code, body):
    try:
        return M._deezer_body(_R(code, body))
    except M._DeezerAway as e:
        return f"away:{e}"


check.table("_deezer_body", [
    ("200 dict", 200, {"data": [1]}, {"data": [1]}),
    ("non-200", 503, {}, "away:HTTP 503"),
    ("not a dict", 200, [1], "away:unexpected answer"),
    ("code 800 is not found", 200, {"error": {"code": 800}}, {}),
    ("quota error", 200, {"error": {"code": 4, "message": "Quota"}}, "away:{'code': 4, 'message': 'Quota'}"),
], _body)

# ── Deezer (music) ──────────────────────────────────────────────────────────
print("-- Deezer --")
reset()
answers["/search/artist"] = ok({"data": [{"picture_medium": PIC}]})
check("music: name search -> picture_medium, no synopsis",
      run(M._fetch_tmdb("Artist CK", "music")) == (PIC, None))
check("... asked Deezer's search with the name, limit 1",
      calls == [("api.deezer.com", "/search/artist", {"q": "Artist CK", "limit": "1"})])
check("... kept under title:category", list(M._TMDB_CACHE) == ["Artist CK:music"]
      and M._TMDB_CACHE["Artist CK:music"][:2] == (PIC, None))
calls.clear()
check("... the second view is a cache hit", run(M._fetch_tmdb("Artist CK", "music")) == (PIC, None)
      and calls == [])

reset()
answers["/search/artist"] = ok({"data": [{"picture_medium": None, "picture": PIC}]})
check("music: falls back to picture", run(M._fetch_tmdb("Artist CL", "music")) == (PIC, None))

reset()
answers["/search/artist"] = ok({"data": [{"picture_medium": BLANK}]})
check("music: a blank picture is no picture, and kept",
      run(M._fetch_tmdb("Artist CM", "music")) == (None, None) and "Artist CM:music" in M._TMDB_CACHE)

reset()
answers["/search/artist"] = ok({"data": []})
check("music: no hit -> None, kept", run(M._fetch_tmdb("Artist CN", "music")) == (None, None)
      and "Artist CN:music" in M._TMDB_CACHE)

reset()
answers["/search/artist"] = ok({"error": {"code": 800}})
check("music: Deezer's not-found -> None, kept", run(M._fetch_tmdb("Artist CO", "music")) == (None, None)
      and "Artist CO:music" in M._TMDB_CACHE)

reset()
answers["/search/artist"] = lambda req: httpx.Response(503, json={})
check("music: Deezer away -> None, not kept", run(M._fetch_tmdb("Artist CP", "music")) == (None, None)
      and not M._TMDB_CACHE)

reset()
answers["/search/artist"] = lambda req: httpx.Response(200, text="not json")
check("music: an unreadable answer is away too", run(M._fetch_tmdb("Artist CQ", "music")) == (None, None)
      and not M._TMDB_CACHE)

mbids = []


async def _deezer_id(mbid):
    mbids.append(mbid)
    return {"mbid-1": "7001", "mbid-2": None, "mbid-3": "7003"}.get(mbid)

_real_dz = music_metadata.fetch_deezer_id_via_mbid
music_metadata.fetch_deezer_id_via_mbid = _deezer_id
try:
    reset()
    answers["/artist/7001"] = ok({"picture_medium": PIC})
    check("music by MBID: the exact Deezer artist",
          run(M._fetch_tmdb("Artist CR", "music", mbid="mbid-1")) == (PIC, None)
          and calls == [("api.deezer.com", "/artist/7001", {})] and mbids == ["mbid-1"])
    check("... kept under mbid:", list(M._TMDB_CACHE) == ["mbid:mbid-1:music"])

    reset()
    answers["/search/artist"] = ok({"data": [{"picture_medium": PIC}]})
    check("music by MBID without a Deezer link -> name search",
          run(M._fetch_tmdb("Artist CS", "music", mbid="mbid-2")) == (PIC, None)
          and [c[1] for c in calls] == ["/search/artist"])

    reset()
    answers["/artist/7003"] = ok({"picture_medium": BLANK})
    answers["/search/artist"] = ok({"data": [{"picture_medium": PIC}]})
    check("music by MBID with a blank picture -> name search",
          run(M._fetch_tmdb("Artist CT", "music", mbid="mbid-3")) == (PIC, None)
          and [c[1] for c in calls] == ["/artist/7003", "/search/artist"])

    reset()
    answers["/artist/7001"] = lambda req: httpx.Response(500, json={})
    answers["/search/artist"] = ok({"data": [{"picture_medium": PIC}]})
    check("music by MBID, Deezer away on the id -> name search still asked",
          run(M._fetch_tmdb("Artist CU", "music", mbid="mbid-1")) == (PIC, None))

    reset()
    answers["/search/artist"] = ok({"data": []})
    check("music: _fetch_deezer_artist alone, no hit -> None",
          run(M._fetch_deezer_artist("Artist CV")) is None)
    reset()
    answers["/search/artist"] = lambda req: httpx.Response(502, json={})
    try:
        run(M._fetch_deezer_artist("Artist CW"))
        away = False
    except M._DeezerAway:
        away = True
    check("... and Deezer away is raised, not answered", away)
finally:
    music_metadata.fetch_deezer_id_via_mbid = _real_dz

# ── TMDB ────────────────────────────────────────────────────────────────────
print("-- TMDB --")
_key = settings.TMDB_API_KEY
settings.TMDB_API_KEY = None
reset()
check("no title -> nothing asked", run(M._fetch_tmdb("", "movie", tmdb_id=1)) == (None, None) and calls == [])
check("no TMDB key -> nothing asked", run(M._fetch_tmdb("Film CA", "movie")) == (None, None) and calls == [])

settings.TMDB_API_KEY = "tmdb-test-key"
auth = []


async def _authority(tvdb_id, tmdb_id=None, **kw):
    auth.append((tvdb_id, tmdb_id))
    return {501: 9001, 502: None}.get(tvdb_id, tmdb_id)

_real_auth = media_enricher.authoritative_tv_tmdb_id
media_enricher.authoritative_tv_tmdb_id = _authority
try:
    reset()
    answers["/3/movie/4242"] = ok({"poster_path": "/p.jpg", "overview": "  Plot CA.  ",
                                   "release_date": "2001-05-01"})
    check("movie by id -> w500 poster and the stripped overview",
          run(M._fetch_tmdb("Film CA", "movie", tmdb_id=4242, year=2003))
          == ("https://image.tmdb.org/t/p/w500/p.jpg", "Plot CA."))
    check("... one call, to /movie/{id}", calls == [("api.themoviedb.org", "/3/movie/4242", {})])
    check("... kept under id:", list(M._TMDB_CACHE) == ["id:4242:movie"])

    reset()
    answers["/3/movie/4243"] = ok({"title": "Film CZ", "poster_path": "/q.jpg", "release_date": "1980-01-01"})
    check("movie by id, the year is off by more than 5 -> refused, not kept",
          run(M._fetch_tmdb("Film CB", "movie", tmdb_id=4243, year=2010)) == (None, None)
          and not M._TMDB_CACHE)

    reset()
    answers["/3/movie/4244"] = ok({"poster_path": None, "overview": "", "release_date": ""})
    check("movie by id, no poster and no date -> (None, None) kept",
          run(M._fetch_tmdb("Film CC", "movie", tmdb_id=4244, year=2010)) == (None, None)
          and "id:4244:movie" in M._TMDB_CACHE)

    reset()
    check("movie by id, TMDB says 404 -> nothing, not kept",
          run(M._fetch_tmdb("Film CD", "movie", tmdb_id=4245)) == (None, None) and not M._TMDB_CACHE)

    reset()
    answers["/3/tv/9001"] = ok({"poster_path": "/t.jpg", "overview": "Plot CE", "first_air_date": "2015-01-01"})
    check("show: the tvdb authority picks the tmdb id",
          run(M._fetch_tmdb("Show CE", "show", tmdb_id=8000, tvdb_id=501, year=2016))
          == ("https://image.tmdb.org/t/p/w500/t.jpg", "Plot CE")
          and auth == [(501, 8000)] and [c[1] for c in calls] == ["/3/tv/9001"])
    check("... kept under the arr's tmdb id", list(M._TMDB_CACHE) == ["id:8000:show"])

    reset()
    auth.clear()
    answers["/3/find/502"] = ok({"tv_results": [{"poster_path": "/f.jpg", "overview": "Plot CF"}]})
    check("anime with only a tvdb id -> /find",
          run(M._fetch_tmdb("Anime CF", "anime", tvdb_id=502))
          == ("https://image.tmdb.org/t/p/w500/f.jpg", "Plot CF")
          and calls == [("api.themoviedb.org", "/3/find/502", {"external_source": "tvdb_id"})])
    check("... kept under tvdb:", list(M._TMDB_CACHE) == ["tvdb:502:anime"])

    reset()
    answers["/3/find/502"] = ok({"tv_results": []})
    answers["/3/search/tv"] = ok({"results": [{"poster_path": "/s.jpg", "overview": "Plot CG"}]})
    check("/find empty -> title search with first_air_date_year",
          run(M._fetch_tmdb("Show CG", "show", tvdb_id=502, year=2012))
          == ("https://image.tmdb.org/t/p/w500/s.jpg", "Plot CG")
          and calls[-1] == ("api.themoviedb.org", "/3/search/tv",
                            {"query": "Show CG", "page": "1", "first_air_date_year": "2012"}))

    reset()
    answers["/3/search/movie"] = ok({"results": [{"poster_path": "/m.jpg", "overview": "Plot CH"},
                                                 {"poster_path": "/x.jpg"}]})
    check("movie title search with year -> the first result",
          run(M._fetch_tmdb("Film CH", "movie", year=1999))
          == ("https://image.tmdb.org/t/p/w500/m.jpg", "Plot CH")
          and calls == [("api.themoviedb.org", "/3/search/movie",
                         {"query": "Film CH", "page": "1", "year": "1999"})])
    check("... kept under title:category", list(M._TMDB_CACHE) == ["Film CH:movie"])

    reset()
    answers["/3/search/tv"] = ok({"results": []})
    check("no search hit -> nothing, not kept",
          run(M._fetch_tmdb("Show CI", "show")) == (None, None) and not M._TMDB_CACHE
          and calls == [("api.themoviedb.org", "/3/search/tv", {"query": "Show CI", "page": "1"})])

    reset()
    answers["/3/search/movie"] = lambda req: httpx.Response(429, json={}, headers={"Retry-After": "1"})
    check("throttled -> nothing, not kept", run(M._fetch_tmdb("Film CJ", "movie")) == (None, None)
          and not M._TMDB_CACHE)

    reset()
    answers["/3/search/movie"] = lambda req: httpx.Response(200, text="not json")
    check("an unreadable answer -> nothing, not kept", run(M._fetch_tmdb("Film CK", "movie")) == (None, None)
          and not M._TMDB_CACHE)

    reset()
    M._TMDB_CACHE["Film CL:movie"] = ("old", "stale", time.monotonic() - M._TMDB_CACHE_TTL - 1)
    answers["/3/search/movie"] = ok({"results": [{"poster_path": "/n.jpg", "overview": "Plot CL"}]})
    check("an entry older than the TTL is asked again",
          run(M._fetch_tmdb("Film CL", "movie")) == ("https://image.tmdb.org/t/p/w500/n.jpg", "Plot CL"))
    M._TMDB_CACHE["Film CL:movie"] = ("fresh", "kept", time.monotonic())
    calls.clear()
    check("... a fresh one is not", run(M._fetch_tmdb("Film CL", "movie")) == ("fresh", "kept") and calls == [])
    check("the cache lives 14 days", M._TMDB_CACHE_TTL == 14 * 86_400)

    reset()
    answers["/3/search/movie"] = ok({"results": [{"poster_path": "/r.jpg", "overview": "Plot CM"}]})
    check("fetch_rec_art: the year leaves the title for the search",
          run(M.fetch_rec_art("Film CM (2004)", "movie"))
          == ("https://image.tmdb.org/t/p/w500/r.jpg", "Plot CM")
          and calls[-1][2] == {"query": "Film CM", "page": "1", "year": "2004"})
    reset()
    answers["/3/search/movie"] = ok({"results": [{"poster_path": "/r.jpg", "overview": "Plot CM"}]})
    run(M.fetch_rec_art("Film CM (2004)", "movie", 2005))
    check("... an explicit year wins", calls[-1][2]["year"] == "2005")
    reset()
    answers["/3/search/movie"] = ok({"results": [{"poster_path": "/r.jpg", "overview": "Plot CM"}]})
    check("_fetch_poster: the poster only",
          run(M._fetch_poster("Film CN", "movie")) == "https://image.tmdb.org/t/p/w500/r.jpg")
finally:
    media_enricher.authoritative_tv_tmdb_id = _real_auth
    settings.TMDB_API_KEY = _key
    httpx.AsyncClient = _Real
    M._TMDB_CACHE.clear()

check.done()
