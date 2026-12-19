"""The arr picture index is built once per library cache, not per request.

The Tonight card (server_art.pictures) and the Wrap-Up ask for the index of
every series' and film's fanart on each call; it covers the whole arr
library, so building it per home page load cost real time on a small CPU.
It is kept until a library cache entry is replaced or removed.

    python tests/test_arr_art_index_memo.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import src.routers.library as lib  # noqa: E402
import src.services.wrapup_sound as ws  # noqa: E402

FAN = "https://image.tmdb.org/t/p/original/a.jpg"


def entry(title, at):
    return {"items_raw": [{"title": title, "tvdbId": 7,
                           "images": [{"coverType": "fanart", "remoteUrl": FAN}]}],
            "tags": [], "at": at}


builds = {"n": 0}
real_build = ws._build_arr_index


def counting(cache):
    builds["n"] += 1
    return real_build(cache)


ws._build_arr_index = counting
lib._LIB_CACHE.clear()
lib._LIB_CACHE["sonarr"] = entry("Series A", 1.0)

first = ws._arr_index()
second = ws._arr_index()
check("the index is right", first.get(("sonarr", "series a"), {}).get("tvdb") == 7, first)
check("a second ask with the same cache does not rebuild", builds["n"] == 1 and second is first, builds)

lib._LIB_CACHE["sonarr"] = entry("Series B", 2.0)
third = ws._arr_index()
check("a refreshed cache entry rebuilds it", builds["n"] == 2 and ("sonarr", "series b") in third
      and ("sonarr", "series a") not in third, (builds, list(third)))

lib._LIB_CACHE["radarr"] = entry("Film A", 3.0)
fourth = ws._arr_index()
check("a newly cached service rebuilds it", builds["n"] == 3 and ("radarr", "film a") in fourth, builds)

lib._LIB_CACHE.pop("radarr")
fifth = ws._arr_index()
check("a removed service rebuilds it", builds["n"] == 4 and ("radarr", "film a") not in fifth, builds)

lib._LIB_CACHE.clear()
check("no library cache: an empty index", ws._arr_index() == {})

check.done()
