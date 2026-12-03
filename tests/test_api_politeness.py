"""Knocking politely (API audit, 2026-12-03): a User-Agent that names
Curatarr, the arr key in a header, a short retry when an arr's proxy
answers 502-504, conditional downloads for the weekly anime lists, and
GitHub's rate limit respected by the update check.

Fake services; every id and payload invented.

    python tests/test_api_politeness.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

conn = app_db()

import asyncio
import re
import tempfile
import time
from pathlib import Path

import httpx

from src.services import http_client

ROOT = Path(__file__).resolve().parents[1]

# ── User-Agent ──────────────────────────────────────────────────────────────
print("\n-- User-Agent --")
from src.config import settings as _s  # noqa: E402
check("the UA names Curatarr, the running version and where it lives",
      http_client.USER_AGENT.startswith(f"Curatarr/{_s.VERSION} ") and "github.com" in http_client.USER_AGENT)
from src.config import settings  # noqa: E402
from src.services import media_enricher as me  # noqa: E402
settings.TMDB_API_KEY = "tmdb-test-key"
seen_ua: list = []


def tmdb(request):
    seen_ua.append(request.headers.get("user-agent"))
    return httpx.Response(404, json={"status_code": 34})


async def tmdb_get():
    async with httpx.AsyncClient(transport=httpx.MockTransport(tmdb)) as c:
        return await me._tmdb_get(c, "/movie/1")

asyncio.run(tmdb_get())
check("TMDB is asked with Curatarr's UA, not python-httpx", seen_ua == [http_client.USER_AGENT])


def ua_of(call):
    """The User-Agent one fake answer saw."""
    got = []

    def handler(request):
        got.append(request.headers.get("user-agent"))
        return httpx.Response(404, json={})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            try:
                await call(c)
            except Exception:  # noqa: BLE001 - only the request matters here
                pass
    asyncio.run(go())
    return got[:1]


from src.services import lastfm_budget, mal_source, reception  # noqa: E402
settings.MAL_CLIENT_ID = "mal-test-id"
settings.LASTFM_MONTHLY_BUDGET = 0          # no counter: only the request is looked at
check("MyAnimeList is asked with it", ua_of(lambda c: mal_source.get(c, "/anime/1", {})) == [http_client.USER_AGENT])
check("Last.fm too", ua_of(lambda c: lastfm_budget.get(c, {"method": "artist.getinfo"})) == [http_client.USER_AGENT])
check("AniList (reception) too",
      ua_of(lambda c: reception._anilist_post(c, {"query": "{x}"})) == [http_client.USER_AGENT])

# ── the arr key in a header ─────────────────────────────────────────────────
print("\n-- arr key --")
leaks = []
for f in (ROOT / "src").rglob("*.py"):
    for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
        if re.search(r'"apikey":\s*(key|settings\.(SONARR|RADARR|LIDARR)_API_KEY)\b', line):
            leaks.append(f"{f.relative_to(ROOT)}:{n}")
check("no arr call puts the key in the query string", leaks == [], leaks)

# ── arr 502-504 ─────────────────────────────────────────────────────────────
print("\n-- arr gateway retry --")
from src.services import arr_client  # noqa: E402


class _Resp:
    def __init__(self, status):
        self.status = status
        self.headers = {"Content-Type": "application/json"}

    async def text(self):
        return "<html>bad gateway</html>"

    async def json(self):
        return {"version": "5.0"}


class _CM:
    def __init__(self, resp):
        self.resp = resp

    async def __aenter__(self):
        return self.resp

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.methods = []

    def request(self, method, url, **kw):
        self.methods.append(method)
        return _CM(_Resp(self.statuses.pop(0)))


slept = []


async def _no_sleep(s):
    slept.append(s)

_real_sleep = arr_client.asyncio.sleep
arr_client.asyncio.sleep = _no_sleep
try:
    def call(statuses, method="GET"):
        svc = arr_client.RadarrClient("http://radarr.test:7878", "radarr-test-key")
        svc.session = _Session(statuses)
        svc.rate_limiter = type("NoLimit", (), {"acquire": staticmethod(lambda: asyncio.sleep(0))})()
        try:
            return asyncio.run(svc.request(method, "/api/v3/system/status")), svc.session.methods
        except arr_client.ArrHTTPError as e:
            return e.status, svc.session.methods

    slept.clear()
    got, methods = call([502, 503, 200])
    check("a read answered 502 then 503 is asked again and answered", got == {"version": "5.0"}
          and len(methods) == 3 and [s for s in slept if s] == [2.0, 4.0])
    got, methods = call([504, 504, 504, 504])
    check("... three gateway errors in a row are an error", got == 504 and len(methods) == 3)
    got, methods = call([503], method="POST")
    check("a write is never repeated", got == 503 and methods == ["POST"])
    got, methods = call([500, 200])
    check("a 500 is not a gateway hiccup: no retry", got == 500 and len(methods) == 1)
finally:
    arr_client.asyncio.sleep = _real_sleep

# ── conditional downloads ───────────────────────────────────────────────────
print("\n-- conditional downloads --")
tmp = Path(tempfile.mkdtemp())
tag = tmp / "x.etag"
http_client.save_validators(tag, httpx.Response(200, headers={"ETag": '"abc"', "Last-Modified": "Wed, 02 Dec 2026 10:00:00 GMT"}))
check("validators are kept and sent back",
      http_client.conditional_headers(tag) == {"If-None-Match": '"abc"',
                                               "If-Modified-Since": "Wed, 02 Dec 2026 10:00:00 GMT"})
http_client.save_validators(tag, httpx.Response(200))
check("an answer without validators clears them", http_client.conditional_headers(tag) == {})

from src.services import anime_mapping as am  # noqa: E402
am.MAPPING_DB_PATH = tmp / "anime_mapping.db"
XML = ('<anime-list><anime anidbid="11" tvdbid="9001" defaulttvdbseason="1"><name>A</name></anime>'
       '<anime anidbid="12" tvdbid="9002" defaulttvdbseason="1"><name>B</name></anime></anime-list>')
lists = {"asked": []}


def anime_lists(request):
    lists["asked"].append(request.headers.get("if-none-match"))
    if request.headers.get("if-none-match") == '"v1"':
        return httpx.Response(304)
    return httpx.Response(200, text=XML, headers={"ETag": '"v1"'})


_Real = httpx.AsyncClient


class _Mocked(_Real):
    def __init__(self, *a, **k):
        k.pop("verify", None)
        super().__init__(*a, transport=httpx.MockTransport(anime_lists), **k)

httpx.AsyncClient = _Mocked
try:
    first = asyncio.run(am._load_or_download())
    import os
    old = time.time() - 9 * 86400
    os.utime(am.MAPPING_DB_PATH, (old, old))           # a week and more: due for a refresh
    second = asyncio.run(am._load_or_download())
finally:
    httpx.AsyncClient = _Real
check("the first download is whole and keeps its ETag", lists["asked"][0] is None and first.total_entries == 2)
check("the weekly refresh asks with If-None-Match", lists["asked"][1] == '"v1"')
check("... and a 304 keeps the cached mapping, current for another week",
      second.total_entries == 2 and time.time() - am.MAPPING_DB_PATH.stat().st_mtime < 60)

# ── GitHub's rate limit ─────────────────────────────────────────────────────
print("\n-- GitHub rate limit --")
from src.services import update_check as uc  # noqa: E402
gh = {"n": 0}
reset_at = int(time.time()) + 1800


def github(request):
    gh["n"] += 1
    return httpx.Response(403, json={"message": "API rate limit exceeded"},
                          headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset_at)})


async def ask():
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as c:
        try:
            await uc._get(c, "/repos/x/y/commits/main")
        except Exception as e:  # noqa: BLE001 - the error type is not the point here
            return type(e).__name__
uc._gh_rest_until = 0.0
asyncio.run(ask())
check("a spent rate limit rests the check until GitHub's reset", abs(uc._gh_rest_until - reset_at) < 2)
asyncio.run(ask())
check("... and the next check asks nobody", gh["n"] == 1)
uc._gh_rest_until = 0.0


def github_secondary(request):
    return httpx.Response(403, json={"message": "You have exceeded a secondary rate limit."})


async def ask_secondary():
    async with httpx.AsyncClient(transport=httpx.MockTransport(github_secondary)) as c:
        try:
            await uc._get(c, "/repos/x/y/commits/main")
        except Exception:  # noqa: BLE001 - only the rest it sets matters
            pass
asyncio.run(ask_secondary())
check("a secondary limit without headers rests at least a minute", 55 < uc._gh_rest_until - time.time() <= 61)
uc._gh_rest_until = 0.0

check.done()
