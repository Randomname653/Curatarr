"""The rest of the answer buckets (API audit): OMDb, Wikipedia,
Wikidata, MyAnimeList, fanart.tv, Deezer and OpenSubtitles each read an
error, a throttle or a refused key as what it is - never as "nothing there".

Fake services over httpx.MockTransport; every title and id invented.

    python tests/test_api_answers_rest.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import time

import httpx

conn = app_db()

from src.config import settings  # noqa: E402
from src.services import key_health  # noqa: E402
from src.services import media_enricher as me  # noqa: E402
from src.services import omdb_client  # noqa: E402
from src.services import wikidata as wd  # noqa: E402

_Real = httpx.AsyncClient
handler = {"fn": None}
calls: list = []


def route(request: httpx.Request) -> httpx.Response:
    calls.append((request.url.host, request.url.path, dict(request.url.params)))
    return handler["fn"](request)


class _Mocked(_Real):
    def __init__(self, *a, **k):
        k.pop("verify", None)
        k.pop("transport", None)
        super().__init__(*a, transport=httpx.MockTransport(route), **k)

httpx.AsyncClient = _Mocked


def run(coro):
    return asyncio.run(coro)


def notices():
    return [i["title"] for i in key_health.notice_items(lang="en")]


def reset():
    calls.clear()
    key_health._mem.clear()
    key_health._store({})

# ── OMDb ────────────────────────────────────────────────────────────────────
print("\n-- OMDb --")
settings.OMDB_API_KEY = "omdb-test-key"
settings.OMDB_DAILY_LIMIT = 1000
omdb = {"code": 200, "body": {}}
handler["fn"] = lambda req: httpx.Response(omdb["code"], json=omdb["body"])


def omdb_say(code, body):
    omdb.update(code=code, body=body)
    omdb_client._omdb_refused = ("", 0.0)
    return run(me.fetch_omdb_data("tt0000101"))

reset()
omdb.update(code=401, body={"Response": "False", "Error": "Invalid API key!"})
check("OMDb 401 'Invalid API key!' -> None (no verdict)", omdb_say(401, omdb["body"]) is None)
check("... and the bell says OMDb refuses the key", notices() == ["OMDb refuses Curatarr's key"])
calls.clear()
check("a refused key rests: the next title asks nobody", run(me.fetch_omdb_data("tt0000102")) is None and calls == [])
settings.OMDB_API_KEY = "omdb-new-key"
omdb.update(code=200, body={"Response": "False", "Error": "Movie not found!"})
check("a new key is tried at once; 'Movie not found!' is a miss ({})",
      run(me.fetch_omdb_data("tt0000103")) == {} and len(calls) == 1)
check("... and the answer clears the notice", notices() == [])
check("the day still has calls left", me.omdb_quota_left() > 0)
check("OMDb 401 'Request limit reached!' -> None",
      omdb_say(401, {"Response": "False", "Error": "Request limit reached!"}) is None)
check("... and the rest of the day waits (the limit branch is reached)", me.omdb_quota_left() <= 0)
from src.services.app_state import set_state  # noqa: E402
set_state(f"omdb_calls:{me._omdb_day()}", "0")
check("OMDb 503 without JSON -> None", omdb_say(503, None) is None)
omdb.update(code=200, body={"Response": "True", "Title": "Series BR", "Plot": "A keeper.",
                            "Ratings": [{"Source": "Metacritic", "Value": "71/100"}]})
got = run(me.fetch_omdb_data("tt0000104"))
check("an answer is read", isinstance(got, dict) and got != {})

# ── Wikipedia ───────────────────────────────────────────────────────────────
print("\n-- Wikipedia --")
wiki = {"seq": []}


def wiki_fake(req):
    code, body = wiki["seq"].pop(0) if wiki["seq"] else (200, {"query": {"search": []}})
    return httpx.Response(code, json=body, headers={"Retry-After": "0"})

handler["fn"] = wiki_fake
RL = {"error": {"code": "ratelimited", "info": "You've exceeded your rate limit."}}


async def wiki_get():
    async with httpx.AsyncClient() as c:
        return await me._wiki_get(c, {"action": "query", "list": "search", "srsearch": "x", "format": "json"})

wiki["seq"] = [(200, RL)] * 3
check("a 200 carrying an error, every try -> None (transient)", run(wiki_get()) is None)
wiki["seq"] = [(200, RL), (200, {"query": {"search": [{"title": "Series BR"}]}})]
r = run(wiki_get())
check("an error then an answer -> the answer", r is not None and r.json()["query"]["search"][0]["title"] == "Series BR")

from src.services import studio_notes  # noqa: E402
wiki["seq"] = [(200, {"query": {"search": [{"title": "Studio GO"}]}}),
               (503, {}), (503, {}), (503, {})]
check("a studio article whose text did not come -> None, not 'no article'",
      run(studio_notes._wiki_studio_lead("Studio GO")) is None)
wiki["seq"] = [(200, {"query": {"search": []}}), (200, {"query": {"search": []}})]
check("a search that answered with nothing -> '' (definitive)",
      run(studio_notes._wiki_studio_lead("Studio GO")) == "")

# ── Wikidata ────────────────────────────────────────────────────────────────
print("\n-- Wikidata --")
wdq = {"code": 200, "body": {}, "headers": {}}
handler["fn"] = lambda req: httpx.Response(wdq["code"], json=wdq["body"], headers=wdq["headers"])
wd._pause_until = 0.0
wdq.update(body={"error": {"code": "maxlag", "info": "Waiting for a database server"}},
           headers={"Retry-After": "5"})
check("maxlag in a 200 -> None (not '' = no article)", run(wd.resolve_enwiki_article("tt0000201")) is None)
check("... and Wikidata rests for its Retry-After", 3 < wd._pause_until - time.monotonic() <= 6)
calls.clear()
check("while it rests nobody asks", run(wd.resolve_enwiki_article("tt0000202")) is None and calls == [])
wd._pause_until = 0.0
wdq.update(code=429, body={}, headers={"Retry-After": "40"})
check("a SPARQL 429 -> None", run(wd.fetch_wikidata_facts("tt0000203")) is None)
check("... and the query service rests 40 s", 35 < wd._pause_until - time.monotonic() <= 41)
wd._pause_until = 0.0
wdq.update(code=200, body={"query": {"search": []}}, headers={})
check("a search that answered with nothing -> '' (definitive)", run(wd.resolve_enwiki_article("tt0000204")) == "")
check("the action API asks with maxlag", calls[-1][2].get("maxlag") == "5")

# ── MyAnimeList ─────────────────────────────────────────────────────────────
print("\n-- MyAnimeList --")
from src.services import mal_source  # noqa: E402
settings.MAL_CLIENT_ID = "mal-test-id"
reset()
mal = {"code": 401}
handler["fn"] = lambda req: httpx.Response(mal["code"], json={"error": "invalid_token"} if mal["code"] != 200 else {"id": 5})


async def mal_get():
    async with httpx.AsyncClient() as c:
        return await mal_source.get(c, "/anime/5", {})

check("MAL 401 -> UNAVAILABLE", run(mal_get()) is mal_source.UNAVAILABLE)
check("... and the bell says MyAnimeList refuses the key", notices() == ["MyAnimeList refuses Curatarr's key"])
mal["code"] = 403
key_health._mem.clear()
key_health._store({})
check("MAL 403 (its throttle) -> UNAVAILABLE, no key notice",
      run(mal_get()) is mal_source.UNAVAILABLE and notices() == [])
reset()
handler["fn"] = lambda req: httpx.Response(400, json={"message": "Invalid client id", "error": "bad_request"})
check("MAL 400 'Invalid client id' -> UNAVAILABLE, not 'no such anime'",
      run(mal_get()) is mal_source.UNAVAILABLE)
check("... and the bell says MyAnimeList refuses the key", notices() == ["MyAnimeList refuses Curatarr's key"])
handler["fn"] = lambda req: httpx.Response(400, json={"message": "invalid q", "error": "bad_request"})
check("MAL 400 for a bad query is still 'nothing there'", run(mal_get()) is None)
handler["fn"] = lambda req: httpx.Response(mal["code"], json={"error": "invalid_token"} if mal["code"] != 200 else {"id": 5})
mal["code"] = 200
check("MAL 200 -> the record", run(mal_get()) == {"id": 5})

# A 200 that is no MAL record (a proxy's block page) is an outage, and says
# nothing about the client id.
reset()
handler["fn"] = lambda req: httpx.Response(401, json={})
run(mal_get())
for what, answer in (("a block page", {"text": "<html>blocked</html>"}), ("a JSON list", {"json": []})):
    handler["fn"] = lambda req, a=answer: httpx.Response(200, **a)
    try:
        got = run(mal_get())
    except Exception as e:  # noqa: BLE001 - the check names it
        got = type(e).__name__
    check(f"MAL 200 with {what} -> UNAVAILABLE", got is mal_source.UNAVAILABLE, got)
    check("... and the notice about the refused key stays",
          notices() == ["MyAnimeList refuses Curatarr's key"], notices())

from src.services import media_enricher  # noqa: E402


async def anilist_record(anilist_id):
    return {"source": "anilist", "title": "Anime A", "anilist_id": anilist_id, "mal_id": 5,
            "media_type": "anime", "genres": ["Drama"], "year": 2020, "overview": "A synopsis."}

_full = media_enricher.fetch_anilist_full
media_enricher.fetch_anilist_full = anilist_record
handler["fn"] = lambda req: httpx.Response(200, text="<html>blocked</html>")
try:
    got = run(media_enricher.enrich_media_item("Anime A", media_type="anime", anilist_id=900005,
                                               skip_llm_summary=True))
except Exception as e:  # noqa: BLE001 - the check names it
    got = {"raised": type(e).__name__}
finally:
    media_enricher.fetch_anilist_full = _full
check("an anime AniList knows is still enriched when MAL's answer is unreadable",
      (got or {}).get("title") == "Anime A" and got.get("plot_summary") == "A synopsis.", got)
reset()

# ── fanart.tv ───────────────────────────────────────────────────────────────
print("\n-- fanart.tv --")
from src.services import fanart_tv  # noqa: E402
settings.FANART_API_KEY = "fanart-test-key"
reset()
fan = {"code": 401}
handler["fn"] = lambda req: httpx.Response(fan["code"], json={"status": "error"} if fan["code"] != 200 else {"moviebackground": []})
fanart_tv._cache.clear()
fanart_tv._param["name"] = None
fanart_tv._backoff["until"] = 0.0
check("fanart 401 as both kinds of key -> {}", run(fanart_tv.title("movies", 301)) == {})
check("... the bell says fanart.tv refuses the key", notices() == ["fanart.tv refuses Curatarr's key"])
check("... and the next slides wait instead of asking again", fanart_tv._backoff["until"] - time.monotonic() > 500)
check("... nothing kept for the title", "movies:301" not in fanart_tv._cache)
fanart_tv._backoff["until"] = 0.0
fan["code"] = 502
check("fanart 502 -> {}, not kept, a short pause",
      run(fanart_tv.title("movies", 302)) == {} and "movies:302" not in fanart_tv._cache
      and 30 < fanart_tv._backoff["until"] - time.monotonic() <= 60)
fanart_tv._backoff["until"] = 0.0
fan["code"] = 200
run(fanart_tv.title("movies", 303))
check("an answer clears the notice", notices() == [])

# ── Deezer ──────────────────────────────────────────────────────────────────
print("\n-- Deezer --")
from src.services import rec_art  # noqa: E402
dz = {"body": {}}
handler["fn"] = lambda req: httpx.Response(200, json=dz["body"])
rec_art._TMDB_CACHE.clear()
dz["body"] = {"error": {"type": "Exception", "message": "Quota limit exceeded", "code": 4}}
check("Deezer's quota error in a 200 -> no picture now", run(rec_art.fetch_tmdb("Artist CJ", "music")) == (None, None))
check("... and nothing kept, the next view asks again", not rec_art._TMDB_CACHE)
dz["body"] = {"data": []}
run(rec_art.fetch_tmdb("Artist CJ", "music"))
check("a search that answered with nothing is kept", len(rec_art._TMDB_CACHE) == 1)

# A raw TMDB call (posters, /find, match search) tells the bell too.
settings.TMDB_API_KEY = "tmdb-test-key"
reset()
rec_art._TMDB_CACHE.clear()
handler["fn"] = lambda req: httpx.Response(401, json={"status_code": 7, "status_message": "Invalid API key"})
check("a refused TMDB key on the poster path -> no picture",
      run(rec_art.fetch_tmdb("Artist CJ", "movie", tmdb_id=4242)) == (None, None))
check("... and the bell says TMDB refuses the key", notices() == ["TMDB refuses Curatarr's key"])
handler["fn"] = lambda req: httpx.Response(200, json={"id": 4242, "title": "Artist CJ", "poster_path": None})
run(rec_art.fetch_tmdb("Artist CJ", "movie", tmdb_id=4243))
check("... and the next answer clears it", notices() == [])
rec_art._TMDB_CACHE.clear()
handler["fn"] = lambda req: httpx.Response(429, json={"status_code": 25}, headers={"Retry-After": "3"})
check("a throttled poster lookup -> no picture now, nothing kept",
      run(rec_art.fetch_tmdb("Artist CJ", "movie")) == (None, None) and not rec_art._TMDB_CACHE)
reset()
handler["fn"] = lambda req: httpx.Response(200, json={"results": []})
run(rec_art.fetch_tmdb("Artist CJ", "movie"))
check("the poster search goes through the shared TMDB path (its language, the key once)",
      calls and calls[-1][2].get("language") == "en-US" and calls[-1][2].get("api_key") == "tmdb-test-key")
settings.TMDB_API_KEY = None
rec_art._TMDB_CACHE.clear()

# ── OpenSubtitles ───────────────────────────────────────────────────────────
print("\n-- OpenSubtitles --")
from src.services import subtitle_signals as ss  # noqa: E402
check("an AI or machine translation is not read",
      not ss._os_human({"attributes": {"ai_translated": True}})
      and not ss._os_human({"attributes": {"machine_translated": True}})
      and ss._os_human({"attributes": {"ai_translated": False, "machine_translated": False}}))
import src.config as _cfg  # noqa: E402
_cfg.OPENSUBTITLES_APP_KEY = "os-test-key"      # the app's key, whatever the checkout ships
settings.OPENSUBTITLES_API_KEY = "a-users-own-key"
check("a user's own OpenSubtitles key is never used: the app's key is",
      settings.opensubtitles_key == "os-test-key")
settings.OPENSUBTITLES_API_KEY = None
settings.OPENSUBTITLES_USERNAME = "someone"
settings.OPENSUBTITLES_PASSWORD = "not-a-real-password"
settings.OPENSUBTITLES_DAILY_BUDGET = 0


def os_session():
    ss._os_token.update(jwt=None, at=None, base=None, failed_at=0.0, refused=None)
    ss._os_pause["until"] = 0.0
    from src.services.app_state import set_state
    set_state(ss._os_blocked_key(), "")


def os_logged_in(then):
    def h(req):
        if req.url.path.endswith("/login"):
            return httpx.Response(200, json={"token": "jwt-test", "base_url": "api.opensubtitles.com"})
        return then(req)
    return h

# One key per application: without the user's own account nothing is asked.
settings.OPENSUBTITLES_USERNAME = ""
reset()
os_session()
check("no OpenSubtitles account -> None, and nobody is asked",
      run(ss.fetch_opensubtitles("tt0000400")) is None and calls == [])
settings.OPENSUBTITLES_USERNAME = "someone"

# The login: a refused password blocks the day and tells the bell.
reset()
os_session()
handler["fn"] = lambda req: httpx.Response(401, json={"message": "invalid credentials"})
check("a refused login -> None", run(ss.fetch_opensubtitles("tt0000410")) is None)
check("... the bell says so", notices() == ["OpenSubtitles refuses Curatarr's key"])
calls.clear()
run(ss.fetch_opensubtitles("tt0000411"))
check("... and the next title does not log in again", calls == [])
settings.OPENSUBTITLES_PASSWORD = "a-corrected-password"
handler["fn"] = os_logged_in(lambda req: httpx.Response(200, json={"data": []}))
check("a corrected password is tried at once, not after midnight",
      run(ss.fetch_opensubtitles("tt0000414")) == "" and calls[0][1].endswith("/login"))
check("... and its answer clears the notice", notices() == [])
settings.OPENSUBTITLES_PASSWORD = "not-a-real-password"

# A login that fails otherwise rests ten minutes instead of one try per title.
reset()
os_session()
handler["fn"] = lambda req: httpx.Response(503, text="down")
run(ss.fetch_opensubtitles("tt0000412"))
n_first = len(calls)
run(ss.fetch_opensubtitles("tt0000413"))
check("a login that failed for another reason is not asked again per title",
      n_first == 1 and len(calls) == 1 and not ss._os_blocked_today())

# base_url: the account's host is followed, a foreign one never.
reset()
os_session()
seen = []


def vip(req):
    seen.append((req.url.host, req.url.path, req.headers.get("user-agent"), list(req.url.params.keys())))
    if req.url.path.endswith("/login"):
        return httpx.Response(200, json={"token": "jwt-test", "base_url": "vip-api.opensubtitles.com"})
    return httpx.Response(200, json={"data": []})
handler["fn"] = vip
check("a title with nothing on file -> ''", run(ss.fetch_opensubtitles("tt0000420")) == "")
check("the search goes to the host the login named", seen[-1][0] == "vip-api.opensubtitles.com")
check("its parameters are sorted, as their best practices ask", seen[-1][3] == sorted(seen[-1][3]))
check("the User-Agent reads 'Curatarr vX.Y.Z'", (seen[-1][2] or "").startswith("Curatarr v"))
check("a base_url outside opensubtitles.com is not followed",
      (ss._os_token.update(base="api.example.test") or ss._os_api()) == ss._OS_BASE)

reset()
os_session()
osub = {"code": 429}
handler["fn"] = os_logged_in(lambda req: httpx.Response(osub["code"], json={"message": "Throttle limit reached"},
                                                        headers={"Retry-After": "120"}))
ss._os_pause["until"] = 0.0
check("OpenSubtitles 429 -> None", run(ss.fetch_opensubtitles("tt0000401")) is None)
check("... and the pass rests for Retry-After", 110 < ss._os_pause["until"] - time.monotonic() <= 121)
calls.clear()
check("while it rests nobody asks", run(ss.fetch_opensubtitles("tt0000402")) is None and calls == [])
ss._os_pause["until"] = 0.0
osub["code"] = 401
check("OpenSubtitles 401 -> None", run(ss.fetch_opensubtitles("tt0000403")) is None)
check("... the bell says OpenSubtitles refuses the key", notices() == ["OpenSubtitles refuses Curatarr's key"])
search = {"data": [
    {"attributes": {"language": "en", "ai_translated": True, "files": [{"file_id": 11}]}},
    {"attributes": {"language": "en", "machine_translated": True, "files": [{"file_id": 12}]}}]}
os_session()
handler["fn"] = os_logged_in(lambda req: httpx.Response(200, json=search))
check("only machine translations on file -> '' (nothing a person wrote)",
      run(ss.fetch_opensubtitles("tt0000404")) == "")
check("... and the answer cleared the notice", notices() == [])

# ── SoulSync ────────────────────────────────────────────────────────────────
print("\n-- SoulSync --")
from src.services import soulsync_client as ssc  # noqa: E402
from src.services.enrichment_state import TRANSIENT  # noqa: E402
settings.SOULSYNC_URL, settings.SOULSYNC_API_KEY = "http://soulsync.test:8008", "sk_test"
reset()
sync = {"code": 503}
handler["fn"] = lambda req: httpx.Response(sync["code"], json={"success": True, "data": {"artists": [
    {"id": 7, "name": "Artist BZ", "genres": ["folk"]}]}} if sync["code"] == 200 else {})
check("SoulSync away -> TRANSIENT, not 'no such artist'", run(ssc.artist_info("Artist BZ")) is TRANSIENT)
sync["code"] = 401
check("SoulSync 401 -> TRANSIENT", run(ssc.artist_info("Artist BZ")) is TRANSIENT)
check("... and the bell says SoulSync refuses the key", notices() == ["SoulSync refuses Curatarr's key"])
sync["code"] = 200
check("an answer is read", (run(ssc.artist_info("Artist BZ")) or {}).get("name") == "Artist BZ")
check("... and clears the notice", notices() == [])
check("an answer without the artist -> None (a real miss)", run(ssc.artist_info("Artist CE")) is None)
settings.SOULSYNC_URL = settings.SOULSYNC_API_KEY = None
check("SoulSync not set up -> None, never TRANSIENT", run(ssc.artist_info("Artist BZ")) is None)

httpx.AsyncClient = _Real

# ── Plex / Jellyfin ─────────────────────────────────────────────────────────
print("\n-- media servers --")
from src.services.media_server.jellyfin_adapter import JellyfinAdapter  # noqa: E402
from src.services.media_server.plex_adapter import PlexAdapter  # noqa: E402
reset()
srv = {"code": 401}
t = httpx.MockTransport(lambda req: httpx.Response(srv["code"], json={"MediaContainer": {"Directory": []}, "Items": []}))
settings.PLEX_TOKEN = None
settings.PLEX_AUTH_TOKEN = "plex-configured"


def libs(adapter):
    try:
        return run(adapter.libraries())
    except Exception as e:  # noqa: BLE001 - the adapter's own error is the point
        return type(e).__name__

libs(PlexAdapter("http://plex.test:32400", "plex-being-tried", transport=t))
check("a token being tried (setup) that Plex refuses says nothing", notices() == [])
libs(PlexAdapter("http://plex.test:32400", "plex-configured", transport=t))
check("Plex refusing the configured token reaches the bell", notices() == ["Plex refuses Curatarr's key"])
srv["code"] = 200
libs(PlexAdapter("http://plex.test:32400", "plex-configured", transport=t))
check("... and its next answer clears it", notices() == [])
settings.JELLYFIN_API_KEY = "jf-configured"
srv["code"] = 401
libs(JellyfinAdapter("http://jf.test:8096", "jf-configured", transport=t))
check("Jellyfin refusing the configured key reaches the bell", notices() == ["Jellyfin refuses Curatarr's key"])
settings.PLEX_AUTH_TOKEN = None
settings.JELLYFIN_API_KEY = None

reset()
check.done()
