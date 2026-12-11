"""A refused key is no "not found", and AniList sets our pace (API audit).

- key_health: the bell says which service refuses Curatarr's key; the
  first accepted answer clears it; secrets never reach the notice.
- TMDB: 401/403 raises (no verdict) and notes the refusal, 404 stays a miss,
  fetch_tmdb_full is one call with append_to_response.
- AniList: X-RateLimit-Limit sets the spacing, Remaining 0 waits for Reset;
  reception goes through the shared pacer and reads a dead id as a miss.
- GraphQL answers that are only ``errors`` raise instead of "no opening".

Fake services over httpx.MockTransport; every title and id invented.

    python tests/test_api_keys_anilist.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import time

import httpx

conn = app_db()

from src.config import settings  # noqa: E402
from src.services import anilist_client as ac  # noqa: E402
from src.services import key_health  # noqa: E402
from src.services import media_enricher as me  # noqa: E402
from src.services import reception  # noqa: E402
from src.services import wrapup_openings as wo  # noqa: E402
from src.services.app_state import get_state  # noqa: E402

settings.TMDB_API_KEY = "test-key-not-real"
check("tmdb key is set for the test", bool(settings.tmdb_key))


def run(coro):
    return asyncio.run(coro)


def reset_keys():
    key_health._mem.clear()
    key_health._store({})


# ── key_health ──────────────────────────────────────────────────────────────
print("\n-- key_health --")
reset_keys()
settings.OMDB_API_KEY = "omdb-test-key-1"
key_health.refused_sync("omdb", "Invalid API key! apikey=abcdef123456")
items = key_health.notice_items(lang="en")
check("a refused key gives one bell item", len(items) == 1 and items[0]["kind"] == "key_refused")
check("the item names the service", items[0]["title"] == "OMDb refuses Curatarr's key")
check("the key value is scrubbed from the notice", "abcdef123456" not in items[0]["text"])
since = items[0]["id"]
key_health._mem.clear()                   # a restart: state comes from app_state
key_health.refused_sync("omdb", "again")
check("a second refusal keeps the first 'since'", key_health.notice_items(lang="en")[0]["id"] == since)
key_health.accepted_sync("omdb")
check("the first accepted answer clears it", key_health.notice_items(lang="en") == [] and not get_state(key_health.STATE_KEY))
key_health.refused_sync("nosuchservice", "x")
check("an unknown service shows nothing", key_health.notice_items(lang="en") == [])
reset_keys()

# The notice leaves with the key it was about.
key_health.refused_sync("omdb", "Invalid API key!")
check("the stored record keeps a fingerprint, not the key",
      "omdb-test-key-1" not in (get_state(key_health.STATE_KEY) or "")
      and len(key_health._load()["omdb"]["fp"]) == 12)
settings.OMDB_API_KEY = "omdb-test-key-2"
check("a replaced key hides the old notice", key_health.notice_items(lang="en") == [])
key_health.refused_sync("omdb", "Invalid API key!")
check("... and a refusal of the new key shows again", len(key_health.notice_items(lang="en")) == 1)
settings.OMDB_API_KEY = None
check("a removed key hides it", key_health.notice_items(lang="en") == [])
settings.OMDB_API_KEY = "omdb-test-key-2"
_off = settings.DISABLED_SERVICES
settings.DISABLED_SERVICES = "omdb"
check("a switched-off service hides it", key_health.notice_items(lang="en") == [])
settings.DISABLED_SERVICES = _off
settings.OMDB_API_KEY = None
reset_keys()

# The music matcher's Last.fm path reads through lastfm_budget too.
from src.services import music_matcher  # noqa: E402
settings.LASTFM_API_KEY = "lastfm-test-key"
try:
    music_matcher._lastfm_json(httpx.Response(403, json={"error": 10, "message": "Invalid API key"}))
    said = "answer"
except music_matcher._LastfmTransient:
    said = "transient"
check("matcher: a refused Last.fm key is no answer about the track", said == "transient")
check("... and reaches the bell", [i["title"] for i in key_health.notice_items(lang="en")] == ["Last.fm refuses Curatarr's key"])
check("matcher: error 6 is an answer with nothing in it",
      music_matcher._lastfm_json(httpx.Response(200, json={"error": 6, "message": "Track not found"})) == {})
settings.LASTFM_API_KEY = None
reset_keys()

from src.services.notifications import PROVIDERS  # noqa: E402
check("the bell has the key_refused provider", any(p.__name__ == "_key_refused_items" for p, _ in PROVIDERS))

# ── TMDB ────────────────────────────────────────────────────────────────────
print("\n-- TMDB --")
tmdb = {"status": 200, "seen": []}

DETAILS = {"id": 901, "title": "Series AZ", "runtime": 101, "genres": [{"name": "Drama"}],
           "credits": {"cast": [{"name": "Person BU"}], "crew": [{"job": "Director", "name": "Person BV"}]},
           "keywords": {"keywords": [{"name": "lighthouse"}]},
           "external_ids": {"imdb_id": "tt0000901"}}


def tmdb_fake(request: httpx.Request) -> httpx.Response:
    tmdb["seen"].append((request.url.path, dict(request.url.params)))
    code = tmdb["status"]
    if code == 200:
        if request.url.path.endswith("/reviews"):
            return httpx.Response(200, json={"results": [{"content": "fine"}]})
        return httpx.Response(200, json=DETAILS)
    if code == 401:
        return httpx.Response(401, json={"status_code": 7, "status_message": "Invalid API key: You must be granted a valid key."})
    if code == 404:
        return httpx.Response(404, json={"status_code": 34, "status_message": "The resource you requested could not be found."})
    return httpx.Response(code)


def tmdb_client():
    return httpx.AsyncClient(transport=httpx.MockTransport(tmdb_fake))


async def get(path):
    async with tmdb_client() as c:
        return await me._tmdb_get(c, path)

tmdb["status"] = 401
try:
    run(get("/movie/901"))
    raised = False
except me.TMDBTransientError:
    raised = True
check("TMDB 401 raises (no verdict on the title)", raised)
check("TMDB 401 puts the refusal in the bell",
      [i["title"] for i in key_health.notice_items(lang="en")] == ["TMDB refuses Curatarr's key"])
tmdb["status"] = 404
check("TMDB 404 is still a miss", run(get("/movie/902")) == {})
tmdb["status"] = 200
check("TMDB 200 answers", run(get("/movie/901")).get("id") == 901)
check("the accepted answer clears the TMDB notice", key_health.notice_items(lang="en") == [])

_Real = httpx.AsyncClient


class _Mocked(_Real):
    def __init__(self, *a, **k):
        super().__init__(transport=httpx.MockTransport(tmdb_fake))

tmdb["seen"].clear()
httpx.AsyncClient = _Mocked
try:
    full = run(me.fetch_tmdb_full(901, "movie"))
finally:
    httpx.AsyncClient = _Real
check("fetch_tmdb_full makes one call", len(tmdb["seen"]) == 1)
check("... asking for credits, keywords and ids in it",
      tmdb["seen"][0][1].get("append_to_response") == "credits,keywords,external_ids")
check("... and the profile carries them", full and full.get("director") == "Person BV"
      and "Person BU" in (full.get("cast") or []) and full.get("imdb_id") == "tt0000901")

print("\n-- reception: TMDB reviews --")


async def reviews(tid):
    async with tmdb_client() as c:
        return await reception._tmdb_reviews(c, tid, "movie")

tmdb["status"] = 404
check("reviews of a dead id: [] (kept, not retried)", run(reviews(902)) == [])
tmdb["status"] = 503
check("reviews during an outage: None (retried)", run(reviews(901)) is None)
tmdb["status"] = 200
check("reviews answer", run(reviews(901)) == [{"content": "fine"}])
reset_keys()

# ── AniList pacing ──────────────────────────────────────────────────────────
print("\n-- AniList pacing --")
ac._ANILIST_MIN_INTERVAL = 0.75
ac._anilist_backoff_until = 0.0
ac._anilist_note(httpx.Headers({"X-RateLimit-Limit": "30", "X-RateLimit-Remaining": "20"}))
check("limit 30/min -> about two seconds apart", abs(ac._ANILIST_MIN_INTERVAL - 2.05) < 1e-9)
check("plenty remaining -> no backoff", ac._anilist_backoff_until == 0.0)
ac._anilist_note(httpx.Headers({"X-RateLimit-Limit": "90"}))
check("limit 90/min -> never faster than 0.75 s", ac._ANILIST_MIN_INTERVAL == 0.75)
before = time.monotonic()
ac._anilist_note(httpx.Headers({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(time.time()) + 20)}))
check("none remaining -> wait for the reset", 18 < ac._anilist_backoff_until - before < 23)
ac._anilist_backoff_until = 0.0
ac._anilist_note(httpx.Headers({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(time.time()) + 86400)}))
check("a reset a day away is not trusted", ac._anilist_backoff_until == 0.0)
ac._anilist_note(httpx.Headers({}))
check("no headers -> nothing changes", ac._ANILIST_MIN_INTERVAL == 0.75 and ac._anilist_backoff_until == 0.0)

print("\n-- reception: AniList --")
anilist = {"status": 200, "calls": 0}


def anilist_fake(request: httpx.Request) -> httpx.Response:
    anilist["calls"] += 1
    h = {"X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "50"}
    code = anilist["status"]
    if code == 200:
        return httpx.Response(200, json={"data": {"Media": {"id": 77, "averageScore": 70}}}, headers=h)
    if code == 404:
        return httpx.Response(404, json={"errors": [{"message": "Not Found.", "status": 404}], "data": {"Media": None}}, headers=h)
    if code == 429:
        return httpx.Response(429, headers={**h, "Retry-After": "30"})
    return httpx.Response(code, headers=h)


async def media(aid):
    async with httpx.AsyncClient(transport=httpx.MockTransport(anilist_fake)) as c:
        return await reception._anilist_media(c, anilist_id=aid)

anilist["status"] = 404
check("a dead AniList id is a miss ({})", run(media(77)) == {})
check("reception noted AniList's limit", abs(ac._ANILIST_MIN_INTERVAL - 1.05) < 1e-9)
ac._ANILIST_MIN_INTERVAL = 0.75
anilist["status"] = 500
check("an AniList outage is no verdict (None)", run(media(77)) is None)
anilist["status"] = 429
check("a throttle is no verdict (None)", run(media(77)) is None)
check("... and reception sets the shared backoff", ac._anilist_backoff_until - time.monotonic() > 25)
ac._anilist_backoff_until = 0.0
ac._ANILIST_MIN_INTERVAL = 0.75
anilist["status"] = 200
check("an answer is read", (run(media(77)) or {}).get("id") == 77)

anilist["status"] = 403                   # AniList switched its API off
check("'API disabled' (403) is no verdict (None)", run(media(77)) is None)
check("... and AniList rests", ac._anilist_resting())
n = anilist["calls"]
check("... while it rests nobody asks", run(media(77)) is None and anilist["calls"] == n)
ac._anilist_off_until = 0.0

# The enricher's own calls: only a 404 by id is "not on AniList".
_RealClient = httpx.AsyncClient


class _AniMocked(_RealClient):
    def __init__(self, *a, **k):
        k.pop("verify", None)
        super().__init__(*a, transport=httpx.MockTransport(anilist_fake), **k)

httpx.AsyncClient = _AniMocked
try:
    got = {}
    for code in (404, 403, 400, 500):
        anilist["status"] = code
        ac._anilist_off_until = 0.0
        ac._anilist_backoff_until = 0.0
        got[code] = (run(me.fetch_anilist_full(77)), run(me.search_anilist_by_title("Artist AM")))
finally:
    httpx.AsyncClient = _RealClient
    ac._anilist_off_until = 0.0
check("enricher: a dead id is {} ", got[404][0] == {})
check("enricher: 403 / 400 / 500 by id are TRANSIENT, never a miss",
      all(got[c][0] is me.TRANSIENT for c in (403, 400, 500)))
check("enricher: a search answered 403 / 400 / 500 is TRANSIENT",
      all(got[c][1] is me.TRANSIENT for c in (403, 400, 500)))

# ── GraphQL errors in a 200 ─────────────────────────────────────────────────
print("\n-- wrapup_openings._post --")
gql = {"body": None, "status": 200}


def gql_fake(request: httpx.Request) -> httpx.Response:
    return httpx.Response(gql["status"], json=gql["body"])


async def post():
    async with httpx.AsyncClient(transport=httpx.MockTransport(gql_fake)) as c:
        return await wo._post(c, "https://graphql.example/", {"query": "{x}"})

gql["body"] = {"errors": [{"message": "Internal Server Error"}], "data": None}
try:
    run(post())
    raised = False
except httpx.HTTPError:
    raised = True
check("a 200 that is only errors raises (not 'no opening')", raised)
gql["body"] = {"errors": [{"message": "Internal Server Error"}], "data": {"filterAnimeByExternalSite": None}}
try:
    run(post())
    raised = False
except httpx.HTTPError:
    raised = True
check("errors beside a data block of nulls raise too", raised)
gql["body"] = {"errors": [{"message": "one field failed"}], "data": {"x": [1], "y": None}}
check("errors beside real data: the data is read", run(post())["data"]["x"] == [1])
gql["body"] = {"data": {"x": []}}
check("a 200 with data is read", run(post()) == {"data": {"x": []}})
gql.update(status=404, body={"errors": [{"message": "Not Found."}]})
check("a 404 is nothing ({})", run(post()) == {})

reset_keys()
check.done()
