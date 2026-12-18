"""Deletion-candidate collection: the parts test_arr_listing_fetch does not
drive over a real server.

  * the reachability probe before a delete: Radarr / Sonarr / Lidarr hit
    ``/api/<ver>/system/status`` with the API key and count only a 200;
    unconfigured, unknown, refused or non-200 is "down"; an unconfigured
    Jellyfin is "down" without a request
  * a fresh per-service cache answers without any HTTP, and the category
    filter runs on cached items (one Sonarr listing serves show and anime)
  * the library lane drops what the user already watched in that category
  * the proposal item map keys by arr id first, title second

Every URL, key and title is invented.

    python tests/test_deletion_candidates.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import time
from datetime import datetime

import httpx

from src.config import settings
from src.database.connection import get_db_session
from src.database.models import User, WatchHistoryEntry
import src.services.deletion_candidates as dc

app_db()

_RealClient = httpx.AsyncClient
SEEN: list = []
STATUS = {"code": 200}


def _route(req):
    SEEN.append((req.method, str(req.url), req.headers.get("X-Api-Key")))
    if STATUS["code"] == "refused":
        raise httpx.ConnectError("refused", request=req)
    return httpx.Response(STATUS["code"], json={"version": "1"})


class _Mocked(_RealClient):
    def __init__(self, *a, **kw):
        kw.pop("transport", None)
        super().__init__(*a, transport=httpx.MockTransport(_route), **kw)


_saved = {k: getattr(settings, k) for k in (
    "RADARR_URL", "RADARR_API_KEY", "SONARR_URL", "SONARR_API_KEY",
    "LIDARR_URL", "LIDARR_API_KEY")}
settings.RADARR_URL, settings.RADARR_API_KEY = "http://radarr.test:7878/", "rk"
settings.SONARR_URL, settings.SONARR_API_KEY = "http://sonarr.test:8989", "sk"
settings.LIDARR_URL, settings.LIDARR_API_KEY = "http://lidarr.test:8686", "lk"


def probe(service):
    SEEN.clear()
    httpx.AsyncClient = _Mocked
    try:
        return asyncio.run(dc._probe_arr(service))
    finally:
        httpx.AsyncClient = _RealClient


print("-- probe --")
check("radarr 200 -> True", probe("radarr") is True)
check("radarr: system/status on v3 with the key, trailing slash trimmed",
      SEEN == [("GET", "http://radarr.test:7878/api/v3/system/status", "rk")])
check("sonarr 200 -> True on v3", probe("sonarr") is True
      and SEEN == [("GET", "http://sonarr.test:8989/api/v3/system/status", "sk")])
check("lidarr 200 -> True on v1", probe("lidarr") is True
      and SEEN == [("GET", "http://lidarr.test:8686/api/v1/system/status", "lk")])
STATUS["code"] = 401
check("non-200 -> False", probe("radarr") is False and len(SEEN) == 1)
STATUS["code"] = "refused"
check("unreachable -> False", probe("sonarr") is False)
STATUS["code"] = 200
check("unknown service -> False, no request", probe("readarr") is False and SEEN == [])
settings.LIDARR_API_KEY = ""
check("unconfigured lidarr -> False, no request", probe("lidarr") is False and SEEN == [])
settings.LIDARR_API_KEY = "lk"
_jf = (settings.JELLYFIN_URL, settings.JELLYFIN_API_KEY)
settings.JELLYFIN_URL, settings.JELLYFIN_API_KEY = None, None
check("unconfigured jellyfin -> False, no request", probe("jellyfin") is False and SEEN == [])
settings.JELLYFIN_URL, settings.JELLYFIN_API_KEY = _jf

print("-- cache --")
MOVIE = {"title": "Cached Film", "category": "movie", "service": "radarr", "arr_id": 1}
SHOW = {"title": "Cached Show", "category": "show", "service": "sonarr", "arr_id": 10}
ANIME = {"title": "Cached Anime", "category": "anime", "service": "sonarr", "arr_id": 11}
BAND = {"title": "Cached Band", "category": "music", "service": "lidarr", "arr_id": 20}


def seed_cache():
    now = time.monotonic()
    dc._ARR_CACHE.clear()
    dc._ARR_CACHE.update({
        "radarr": {"items": [MOVIE], "at": now},
        "sonarr": {"items": [SHOW, ANIME], "at": now},
        "lidarr": {"items": [BAND], "at": now},
    })


def no_http(*a, **kw):
    raise AssertionError("a fresh cache must not reach the network")


seed_cache()
_real_get = dc._arr_get
dc._arr_get = no_http
try:
    all_items = asyncio.run(dc._fetch_arr_candidates())
    anime = asyncio.run(dc._fetch_arr_candidates("anime"))
    shows = asyncio.run(dc._fetch_arr_candidates("show"))
    music = asyncio.run(dc._fetch_arr_candidates("music"))
finally:
    dc._arr_get = _real_get
check("fresh cache serves every service in order",
      [i["title"] for i in all_items] == ["Cached Film", "Cached Show", "Cached Anime", "Cached Band"])
check("anime filter on the shared Sonarr cache", anime == [ANIME])
check("show filter on the shared Sonarr cache", shows == [SHOW])
check("music from the Lidarr cache when Lidarr is configured", music == [BAND])

print("-- null fields from the arr --")
# An explicit JSON null (sparse metadata, no files) is not a missing key:
# .get(k, default) hands the None through and the whole service's fetch is lost.
NULLS = {
    "/api/v3/movie": [
        {"id": 1, "title": "Sparse Film", "hasFile": True, "genres": None,
         "sizeOnDisk": None, "titleSlug": "sparse-film"},
        {"id": 2, "title": "Full Film", "hasFile": True, "genres": ["Drama"],
         "sizeOnDisk": 2 * 1024 * 1024, "titleSlug": "full-film"},
    ],
    "/api/v3/series": [
        {"id": 3, "title": "Sparse Show", "genres": None, "statistics": None,
         "titleSlug": "sparse-show"},
        {"id": 4, "title": "Full Show", "genres": ["Drama"],
         "statistics": {"sizeOnDisk": 1024 * 1024}, "titleSlug": "full-show"},
    ],
}


async def null_get(client, endpoint, timeout):
    return 200, NULLS.get(endpoint, [])


dc._ARR_CACHE.clear()
dc._arr_get = null_get
try:
    got = asyncio.run(dc._fetch_arr_candidates())
finally:
    dc._arr_get = _real_get
    dc._ARR_CACHE.clear()
by_title = {i["title"]: i for i in got}
check("radarr: a null genres/sizeOnDisk keeps the whole movie fetch",
      {"Sparse Film", "Full Film"} <= set(by_title))
check("radarr: null size scores as 0, null genres as empty",
      by_title.get("Sparse Film", {}).get("size_mb") == 0
      and by_title.get("Sparse Film", {}).get("genres") == ""
      and by_title.get("Full Film", {}).get("genres") == "Drama")
check("sonarr: a null genres keeps the whole series fetch",
      {"Sparse Show", "Full Show"} <= set(by_title)
      and by_title.get("Sparse Show", {}).get("genres") == "")

print("-- library lane --")
with get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="viewer", is_admin=True))
    db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id="p1", title="Cached Show",
                             media_type="show", viewed_at=datetime(2026, 1, 2)))
    db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id="p2", title="Cached Film",
                             media_type="music", viewed_at=datetime(2026, 1, 3)))
    db.commit()

seed_cache()
dc._arr_get = no_http
try:
    show_lane = asyncio.run(dc._fetch_arr_unwatched(1, "show"))
    movie_lane = asyncio.run(dc._fetch_arr_unwatched(1, "movie"))
    dc._ARR_CACHE.clear()
    settings.RADARR_URL = settings.SONARR_URL = settings.LIDARR_URL = ""
    empty = asyncio.run(dc._fetch_arr_unwatched(1, "movie"))
finally:
    dc._arr_get = _real_get
check("a watched show leaves the show lane", show_lane == [])
check("a same-titled play in another category keeps the film", movie_lane == [MOVIE])
check("no arr and no cache -> empty lane", empty == [])

print("-- item map --")
a = {"title": "Twin", "category": "movie", "service": "radarr", "arr_id": 5}
b = {"title": "Twin", "category": "movie", "service": "radarr", "arr_id": 6}
c = {"title": "Loose", "category": "music", "service": "plex"}
imap = dc.build_proposal_item_map([a, b, c])
check("arr-id keys stay apart for same-title items",
      imap[("id", "radarr", "5")] is a and imap[("id", "radarr", "6")] is b)
check("title key: last writer wins", imap[("Twin", "movie")] is b)
check("no arr_id -> title key only", imap[("Loose", "music")] is c and len(imap) == 4)

for k, v in _saved.items():
    setattr(settings, k, v)
dc._ARR_CACHE.clear()
check.done()
