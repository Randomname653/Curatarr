"""Posters and synopses survive a restart (services/rec_art).

The memory cache emptied on every restart, and the first card views after
it (the chat's recent-history tiles, recommendation and deletion cards)
queued behind the enrichment's TMDB calls for minutes. Each new answer is
now also kept in the enrichment cache, and load_persisted() brings the
live ones back at startup with their real age. A throttled call is still
not kept, and an answer older than 14 days does not come back.

    python tests/test_poster_cache_persist.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import time
from datetime import datetime, timedelta

app_db()

from src.cache.metadata_cache import MetadataCache, _CACHE_VERSION  # noqa: E402
from src.config import settings  # noqa: E402
from src.services import media_enricher  # noqa: E402
from src.services import rec_art as M  # noqa: E402

settings.TMDB_API_KEY = "tmdb-test-key"
calls: list = []
mode = {"transient": False}


async def fake_get(client, path, params=None):
    calls.append(path)
    if mode["transient"]:
        raise media_enricher.TMDBTransientError("throttled")
    return {"poster_path": f"/p{path.rsplit('/', 1)[-1]}.jpg", "overview": "A plot."}


media_enricher._tmdb_get = fake_get


def fetch(tmdb_id):
    return asyncio.run(M._fetch_tmdb("Film A", "movie", tmdb_id=tmdb_id))


first = fetch(11)
check("a fetched poster comes back", first[0].endswith("/p11.jpg") and first[1] == "A plot.", first)
M._TMDB_CACHE.clear()                      # a restart
n = M.load_persisted()
calls.clear()
again = fetch(11)
check("after a restart it is loaded back", n == 1, n)
check("...and served without asking TMDB", again == first and calls == [], (again, calls))

mode["transient"] = True
miss = fetch(12)
mode["transient"] = False
M._TMDB_CACHE.clear()
M.load_persisted()
calls.clear()
fetch(12)
check("a throttled call is not kept on disk either", miss == (None, None) and calls == ["/movie/12"], (miss, calls))

# an entry written 15 days ago (the row's own clock), still unexpired on disk
mc = MetadataCache()
mc.set_cache(M._ART_PREFIX + "id:13:movie", {"poster": "https://image.tmdb.org/t/p/w500/old.jpg",
                                             "synopsis": None}, days=30)
mc.conn.execute("UPDATE api_cache SET created_at = ? WHERE cache_key = ?",
                ((datetime.now() - timedelta(days=15)).isoformat(), f"{_CACHE_VERSION}:{M._ART_PREFIX}id:13:movie"))
mc.conn.commit()
mc.close()
M._TMDB_CACHE.clear()
M.load_persisted()
check("an answer older than 14 days does not come back", "id:13:movie" not in M._TMDB_CACHE)
check("...and the young ones keep their age", 0 <= time.monotonic() - M._TMDB_CACHE["id:11:movie"][2] < 3600,
      M._TMDB_CACHE.get("id:11:movie"))

M._TMDB_CACHE["id:11:movie"] = ("newer", None, time.monotonic())
M.load_persisted()
check("a load never overwrites what memory already holds", M._TMDB_CACHE["id:11:movie"][0] == "newer")

# music: Deezer's terms bar any local copy
async def deezer(title, mbid=None):
    return "https://cdn-images.dzcdn.net/images/artist/0123456789abcdef0123456789abcdef/250x250.jpg"


M._fetch_deezer_artist = deezer
pic = asyncio.run(M._fetch_tmdb("Artist A", "music"))
mc = MetadataCache()
on_disk = [k for k in mc.live_key_set(M._ART_PREFIX) if k.endswith(":music")]
mc.set_cache(M._ART_PREFIX + "Artist B:music", {"poster": "x", "synopsis": None}, days=14)
mc.close()
check("a Deezer picture is served", bool(pic[0]), pic)
check("...but never written to disk", on_disk == [], on_disk)
M._TMDB_CACHE.clear()
M.load_persisted()
check("a stray music row on disk is not served", "Artist B:music" not in M._TMDB_CACHE)

check.done()
