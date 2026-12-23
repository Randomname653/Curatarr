"""The TMDB client: one call, its errors, the profile it builds, the lookups.

- ``_tmdb_get``: no key is an empty answer; 200 is the body; 401/403 raise
  (a refused key says nothing about the title); 429/5xx and network errors
  raise with a clamped Retry-After; so does a 200 that is not TMDB's JSON
  (a proxy's page); any other 4xx is a real miss. At most 16 calls run at
  once.
- ``fetch_tmdb_full``: the normalised profile, field by field, for a film
  and a show.
- ``_tmdb_search_and_fetch`` / ``_tmdb_fetch_by_external_id``: which id a
  search or an IMDb id resolves to, and when they give up.
- ``authoritative_tv_tmdb_id``: TMDB's own tvdb mapping wins, a failed
  lookup never re-points or caches.

Fake services over httpx.MockTransport; every title and id invented.

    python tests/test_tmdb_client.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

import httpx

conn = app_db()

from src.config import settings  # noqa: E402
from src.services import http_client  # noqa: E402
from src.services import key_health  # noqa: E402
from src.services import media_enricher as me  # noqa: E402
from src.services import tmdb_client as tc  # noqa: E402

settings.TMDB_API_KEY = "tmdb-test-key-not-real"


def run(coro):
    return asyncio.run(coro)


# ── _tmdb_get ─────────────────────────────────────────────────────────────
print("\n-- _tmdb_get --")
seen: list = []
answer = {"status": 200, "headers": {}, "json": {"id": 1}}


def fake(request):
    seen.append(request)
    return httpx.Response(answer["status"], headers=answer["headers"], json=answer["json"])


async def get(path, params=None, handler=fake):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        return await tc._tmdb_get(c, path, params)


def raised(path="/movie/1"):
    try:
        run(get(path))
    except tc.TMDBTransientError as e:
        return e
    return None


key_health._mem.clear()
key_health._store({})
check("200 is the body", run(get("/movie/1", {"append_to_response": "credits"})) == {"id": 1})
req = seen[-1]
check("...asked at api.themoviedb.org/3 + path",
      str(req.url).split("?")[0] == "https://api.themoviedb.org/3/movie/1")
check("...with key, en-US and the caller's params",
      dict(req.url.params) == {"api_key": "tmdb-test-key-not-real", "language": "en-US",
                               "append_to_response": "credits"})
check("...as Curatarr", req.headers.get("user-agent") == http_client.USER_AGENT)
check("caller params can override the language",
      run(get("/movie/1", {"language": "de-DE"})) == {"id": 1}
      and seen[-1].url.params["language"] == "de-DE")

answer.update(status=404, json={"status_code": 34})
check("404 is a real miss", run(get("/movie/2")) == {})
answer.update(status=400)
check("another 4xx is a miss too", run(get("/movie/2")) == {})

answer.update(status=401, json={"status_code": 7})
e = raised()
check("401 raises", e is not None and e.status_code == 401 and e.retry_after_s == 60.0)
check("...naming the path and the refusal",
      e.path == "/movie/1" and e.body_snippet.startswith("key refused: "))
check("...and the bell says TMDB refuses the key",
      [i["title"] for i in key_health.notice_items(lang="en")] == ["TMDB refuses Curatarr's key"])
answer.update(status=403)
check("403 raises the same way", (raised() or tc.TMDBTransientError(0)).status_code == 403)
answer.update(status=200, json={"id": 1})
run(get("/movie/1"))
check("the next accepted answer clears the notice", key_health.notice_items(lang="en") == [])

check.table("429 / 5xx raise with a clamped Retry-After", [
    ("429 with seconds", 429, {"retry-after": "7"}, (429, 7.0)),
    ("429 without header", 429, {}, (429, 5.0)),
    ("429 with an HTTP date", 429, {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}, (429, 5.0)),
    ("429 asking for an hour", 429, {"retry-after": "3600"}, (429, 120.0)),
    ("429 asking for nothing", 429, {"retry-after": "0"}, (429, 1.0)),
    ("500", 500, {}, (500, 5.0)),
    ("503 with seconds", 503, {"retry-after": "30"}, (503, 30.0)),
], lambda status, headers: (lambda e: (e.status_code, e.retry_after_s) if e else None)(
    (answer.update(status=status, headers=headers, json={}), raised())[1]))
answer.update(status=200, headers={}, json={"id": 1})


def boom(request):
    raise httpx.ConnectError("refused")


try:
    run(get("/movie/3", handler=boom))
    net = None
except tc.TMDBTransientError as err:
    net = err
check("a network error raises as transient with status 0",
      net is not None and net.status_code == 0 and net.retry_after_s == 5.0
      and net.body_snippet == "network: ConnectError: refused")

# A filter proxy or a captive portal answers 200 with its own page. That is
# no answer from TMDB: neither about the title nor about the key.
run(key_health.refused("tmdb", "HTTP 401: synthetic"))


def page(body):
    def handler(request):
        return httpx.Response(200, content=body)
    return handler


def unreadable(body):
    try:
        return run(get("/movie/1", handler=page(body)))
    except Exception as err:  # noqa: BLE001 - the type is what the table compares
        return type(err).__name__, getattr(err, "retry_after_s", None)


check.table("a 200 without a JSON object raises as transient", [
    ("a proxy's page", b"<html>Blocked</html>", ("TMDBTransientError", 5.0)),
    ("an empty body", b"", ("TMDBTransientError", 5.0)),
    ("not text", b"\xff\xfe\xfa", ("TMDBTransientError", 5.0)),
    ("null", b"null", ("TMDBTransientError", 5.0)),
    ("a list", b"[]", ("TMDBTransientError", 5.0)),
    ("no results is an answer", b'{"results": []}', {"results": []}),
], unreadable)
run(key_health.refused("tmdb", "HTTP 401: synthetic"))
unreadable(b"<html>Blocked</html>")
check("...and does not clear the refused-key notice",
      [i["title"] for i in key_health.notice_items(lang="en")] == ["TMDB refuses Curatarr's key"])
run(get("/movie/1"))


def trending(first):
    """The film titles of the trending block when /trending answers ``first``
    and /movie/upcoming answers normally."""
    from src.services import app_state, recommendations_engine as rec

    def handler(request):
        if "/trending/" in request.url.path:
            return first
        return httpx.Response(200, json={"results": [
            {"title": "Film A", "release_date": "2026-01-02"}]})

    app_state.set_state("tmdb_trending:movie", "")
    real = httpx.AsyncClient
    httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(handler))
    try:
        return run(rec._get_trending("movie"))
    finally:
        httpx.AsyncClient = real


check("trending down: the upcoming films stay", trending(httpx.Response(503)) == ["Film A (2026)"])
check("trending answered by a proxy's page: they stay too",
      trending(httpx.Response(200, content=b"<html>Blocked</html>")) == ["Film A (2026)"])

settings.TMDB_API_KEY = ""
n = len(seen)
check("no key: empty answer, no call", run(get("/movie/1")) == {} and len(seen) == n)
settings.TMDB_API_KEY = "tmdb-test-key-not-real"


async def concurrency():
    live = {"now": 0, "peak": 0}

    class _Slow:
        async def get(self, *a, **k):
            live["now"] += 1
            live["peak"] = max(live["peak"], live["now"])
            await asyncio.sleep(0.02)
            live["now"] -= 1
            return httpx.Response(200, json={})

    await asyncio.gather(*(tc._tmdb_get(_Slow(), f"/movie/{i}") for i in range(40)))
    return live["peak"]

check("at most 16 TMDB calls run at once", run(concurrency()) == 16)

err = tc.TMDBTransientError(503, retry_after_s=2.0, path="/x", body_snippet="b")
check("TMDBTransientError carries its fields and message",
      (err.status_code, err.retry_after_s, err.path, err.body_snippet, str(err))
      == (503, 2.0, "/x", "b", "TMDB /x → HTTP 503 (retry in 2.0s)"))
check("TransientFetchError is still a TMDBTransientError",
      issubclass(me.TransientFetchError, tc.TMDBTransientError))

# ── fetch_tmdb_full ───────────────────────────────────────────────────────
print("\n-- fetch_tmdb_full --")
FILM = {
    "title": "Film G", "original_title": "Film G Original", "release_date": "1994-03-02",
    "overview": "A plot.", "genres": [{"name": "Drama"}, {"name": "Crime"}],
    "vote_average": 7.9, "vote_count": 1200, "runtime": 128,
    "original_language": "en", "tagline": "A tagline.",
    "production_countries": [{"name": "Country A"}, {"name": ""}],
    "production_companies": [{"id": 1, "name": "Studio B"}, {"id": 2}],
    "belongs_to_collection": {"id": 77, "name": "Saga B"},
    "credits": {
        "cast": [{"id": 100 + i, "name": f"Person C{i}", "character": f"Role {i}"}
                 for i in range(17)],
        "crew": [{"id": 1, "name": "Person D", "job": "Story"},
                 {"id": 2, "name": "Person E", "job": "Director"},
                 {"id": 3, "name": "Person F", "job": "Novel"},
                 {"id": 4, "name": "Person G", "job": "Director"},
                 {"id": 5, "name": "Person H", "job": "Teleplay"},
                 {"id": 6, "name": "Person I", "job": "Gaffer"},
                 {"id": 7, "name": "Person J", "job": "Music"}]},
    "keywords": {"keywords": [{"name": f"kw{i}"} for i in range(25)]},
    "external_ids": {"imdb_id": "tt0000777"},
}
SHOW = {
    "name": "Show G", "original_name": "Show G Original", "first_air_date": "2011-04-17",
    "genres": [], "episode_run_time": [55, 60], "number_of_seasons": 8,
    "number_of_episodes": 73, "origin_country": ["XA", ""],
    "created_by": [{"id": 9, "name": "Person K"}, {"id": 10, "name": "Person L"}],
    "networks": [{"id": 49, "name": "Network A"}],
    "credits": {"cast": [], "crew": []},
    "keywords": {"results": [{"name": "kwt"}]},
}
calls: list = []


async def fake_get(client, path, params=None):
    calls.append((path, params))
    return {"/movie/701": FILM, "/tv/702": SHOW}.get(path, {})

real_get = tc._tmdb_get
tc._tmdb_get = fake_get
try:
    film = run(tc.fetch_tmdb_full(701, "radarr"))
    show = run(tc.fetch_tmdb_full(702, "tv"))
    missing = run(tc.fetch_tmdb_full(703, "movie"))
finally:
    tc._tmdb_get = real_get

check("one call per title with credits, keywords and ids appended",
      calls[0] == ("/movie/701", {"append_to_response": "credits,keywords,external_ids"})
      and calls[1][0] == "/tv/702")
check("an empty answer is an empty profile", missing == {})
check("the film's flat fields", {k: film[k] for k in (
    "tmdb_id", "media_type", "title", "original_title", "year", "overview", "genres",
    "director", "rating", "vote_count", "runtime_min", "seasons", "episodes_total",
    "imdb_id", "original_language", "tagline", "country", "source")} == {
    "tmdb_id": 701, "media_type": "radarr", "title": "Film G",
    "original_title": "Film G Original", "year": 1994, "overview": "A plot.",
    "genres": ["Drama", "Crime"], "director": "Person E", "rating": 7.9,
    "vote_count": 1200, "runtime_min": 128, "seasons": None, "episodes_total": None,
    "imdb_id": "tt0000777", "original_language": "en", "tagline": "A tagline.",
    "country": "Country A", "source": "tmdb"})
# A date TMDB leaves unreadable costs the title its year, not its profile.
ODD = dict(FILM, release_date="TBA", title="Film H")
ODD2 = dict(FILM, release_date="2x20-01-01", title="Film I")


async def odd_get(client, path, params=None):
    return {"/movie/801": dict(ODD), "/movie/802": dict(ODD2)}.get(path, {})

tc._tmdb_get = odd_get
try:
    odd, odd2 = run(tc.fetch_tmdb_full(801, "movie")), run(tc.fetch_tmdb_full(802, "movie"))
except ValueError:
    odd = odd2 = None
finally:
    tc._tmdb_get = real_get
check("an unreadable release date leaves the year empty and keeps the profile",
      bool(odd and odd2) and odd["year"] is None and odd2["year"] is None
      and odd["title"] == "Film H")
check("the top eight billed cast", film["cast"] == [f"Person C{i}" for i in range(8)])
check("the source author by job priority, not crew order",
      (film["source_author"], film["source_kind"]) == ("Person F", "Novel"))
check("twenty keywords", film["keywords"] == [f"kw{i}" for i in range(20)])
check("credits keep the known jobs with ids, and fifteen billed cast",
      [c for c in film["credits"] if c["role"] != "cast"] == [
          {"role": "writer", "id": 1, "name": "Person D"},
          {"role": "director", "id": 2, "name": "Person E"},
          {"role": "author", "id": 3, "name": "Person F"},
          {"role": "director", "id": 4, "name": "Person G"},
          {"role": "writer", "id": 5, "name": "Person H"},
          {"role": "composer", "id": 7, "name": "Person J"}]
      and [c["ord"] for c in film["credits"] if c["role"] == "cast"] == list(range(15))
      and film["credits"][-1] == {"role": "cast", "id": 114, "name": "Person C14",
                                  "ord": 14, "character": "Role 14"})
check("companies skip nameless entries; the collection keeps id and name",
      film["companies"] == [{"kind": "production", "id": 1, "name": "Studio B"}]
      and film["collection"] == {"id": 77, "name": "Saga B"})
check("a show: creator as director, seasons, first runtime, origin country",
      (show["title"], show["year"], show["director"], show["runtime_min"], show["seasons"],
       show["episodes_total"], show["country"], show["keywords"], show["imdb_id"],
       show["source_author"], show["collection"])
      == ("Show G", 2011, "Person K", 55, 8, 73, "XA", ["kwt"], None, None, None))
check("...creators and networks filed for the credits index",
      [c for c in show["credits"] if c["role"] == "creator"] == [
          {"role": "creator", "id": 9, "name": "Person K"},
          {"role": "creator", "id": 10, "name": "Person L"}]
      and show["companies"] == [{"kind": "network", "id": 49, "name": "Network A"}])

# ── _tmdb_search_and_fetch / _tmdb_fetch_by_external_id ───────────────────
print("\n-- search and external id --")
SEARCH: dict = {}
fetched: list = []


async def search_get(client, path, params=None):
    calls.append((path, dict(params or {})))
    key = (path, tuple(sorted((params or {}).items())))
    if isinstance(SEARCH.get(key), Exception):
        raise SEARCH[key]
    return SEARCH.get(key, {})


async def full(tmdb_id, media_type="movie"):
    fetched.append((tmdb_id, media_type))
    return {"tmdb_id": tmdb_id, "media_type": media_type}


def q(path, **params):
    return (path, tuple(sorted(params.items())))


real = (tc._tmdb_get, tc.fetch_tmdb_full)
tc._tmdb_get, tc.fetch_tmdb_full = search_get, full
try:
    SEARCH[q("/search/movie", query="Film H", year=2020)] = {"results": [
        {"id": 1, "title": "Film H", "release_date": "2019-01-01"},
        {"id": 2, "title": "Film H", "release_date": "2020-05-05"}]}
    check("a year-matching result wins over an earlier one",
          run(tc._tmdb_search_and_fetch("Film H", "movie", year=2020)) == {"tmdb_id": 2, "media_type": "movie"})
    check("...unless the owner rejected it",
          run(tc._tmdb_search_and_fetch("Film H", "movie", year=2020, rejected={2}))
          == {"tmdb_id": 1, "media_type": "movie"})

    calls.clear()
    SEARCH[q("/search/tv", query="Show H")] = {"results": [
        {"id": 11, "name": "Unrelated Thing", "first_air_date": "2001-01-01"},
        {"id": 12, "original_name": "Show H", "first_air_date": "2003-01-01"}]}
    check("no year hit: retried without the year, title match on original name",
          run(tc._tmdb_search_and_fetch("Show H", "tv", year=2005)) == {"tmdb_id": 12, "media_type": "tv"})
    check("...the show asks with first_air_date_year, then without",
          [c[1] for c in calls] == [{"query": "Show H", "first_air_date_year": 2005},
                                    {"query": "Show H"}])
    check("no close match in the top five → None",
          run(tc._tmdb_search_and_fetch("Film Z", "movie")) is None)
    SEARCH[q("/search/movie", query="Film Q")] = {"results": [{"id": 5, "title": "Film Q"}]}
    check("everything rejected → None",
          run(tc._tmdb_search_and_fetch("Film Q", "movie", rejected=[5])) is None)
    check("no year: first close match", run(tc._tmdb_search_and_fetch("Film Q", "movie"))
          == {"tmdb_id": 5, "media_type": "movie"})

    SEARCH[q("/find/tt1", external_source="imdb_id")] = {"movie_results": [{"id": 21}]}
    SEARCH[q("/find/tt2", external_source="imdb_id")] = {"movie_results": [{"id": 22}], "tv_results": []}
    SEARCH[q("/find/tt4", external_source="imdb_id")] = tc.TMDBTransientError(503)
    check.table("IMDb id lookups", [
        ("a movie id", "tt1", "movie", {"tmdb_id": 21, "media_type": "movie"}),
        ("a show listed as a movie falls back to the other type", "tt2", "tv",
         {"tmdb_id": 22, "media_type": "tv"}),
        ("an unknown id", "tt9", "movie", None),
        ("an outage reads as None", "tt4", "movie", None),
        ("no id, no call", "", "movie", None),
    ], lambda imdb, mt: run(tc._tmdb_fetch_by_external_id(imdb, mt)))

    settings.TMDB_API_KEY = ""
    n = len(calls)
    check("no key: no search, no find",
          run(tc._tmdb_search_and_fetch("Film H", "movie")) is None
          and run(tc._tmdb_fetch_by_external_id("tt1", "movie")) is None and len(calls) == n)
    settings.TMDB_API_KEY = "tmdb-test-key-not-real"

    # ── authoritative_tv_tmdb_id ──────────────────────────────────────────
    print("\n-- authoritative_tv_tmdb_id --")

    class _Cache:
        def __init__(self):
            self.rows, self.writes = {}, []

        def get_cache(self, k):
            return {"response": self.rows[k]} if k in self.rows else None

        def set_cache(self, k, v, days=None):
            self.rows[k] = v
            self.writes.append((k, v, days))

    c = _Cache()
    SEARCH[q("/find/301", external_source="tvdb_id")] = {"tv_results": [{"id": 4001, "name": "Show J"}]}
    check("TMDB's own mapping wins over the arr's id",
          run(tc.authoritative_tv_tmdb_id(301, 400, cache=c)) == 4001)
    check("...and is cached for thirty days",
          c.writes == [("tvdb2tmdb:301", {"tmdb_id": 4001}, 30)])
    n = len(calls)
    check("a cached mapping answers without a call",
          run(tc.authoritative_tv_tmdb_id("301", None, cache=c)) == 4001 and len(calls) == n)
    SEARCH[q("/find/302", external_source="tvdb_id")] = {"tv_results": []}
    check("no mapping keeps the arr's id, and remembers the miss",
          run(tc.authoritative_tv_tmdb_id(302, 500, cache=c)) == 500
          and c.rows["tvdb2tmdb:302"] == {"tmdb_id": None})
    check("a remembered miss keeps the id without a call",
          (lambda n: run(tc.authoritative_tv_tmdb_id(302, 501, cache=c)) == 501
           and len(calls) == n)(len(calls)))
    SEARCH[q("/find/303", external_source="tvdb_id")] = tc.TMDBTransientError(429)
    check("an outage keeps the arr's id and caches nothing",
          run(tc.authoritative_tv_tmdb_id(303, 600, cache=c)) == 600 and "tvdb2tmdb:303" not in c.rows)
    check.table("no tvdb id: the arr's id as given", [
        ("None", None, 7, 7), ("zero", 0, 7, 7), ("junk", "abc", 7, 7)],
        lambda tvdb, tmdb: run(tc.authoritative_tv_tmdb_id(tvdb, tmdb, cache=c)))
    settings.TMDB_API_KEY = ""
    check("no key: the arr's id as given", run(tc.authoritative_tv_tmdb_id(301, 9, cache=c)) == 9)
    settings.TMDB_API_KEY = "tmdb-test-key-not-real"
finally:
    tc._tmdb_get, tc.fetch_tmdb_full = real

# ── media_enricher keeps the names its callers import ─────────────────────
print("\n-- re-exports --")
check("media_enricher re-exports the TMDB client",
      all(getattr(me, n) is getattr(tc, n) for n in (
          "TMDBTransientError", "_tmdb_get", "authoritative_tv_tmdb_id", "fetch_tmdb_full",
          "_tmdb_search_and_fetch", "_tmdb_fetch_by_external_id", "_SOURCE_JOBS")))

check.done()
