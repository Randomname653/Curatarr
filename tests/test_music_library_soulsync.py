"""The whole music library gets profiles, from SoulSync's catalogue first.

Since Lidarr went off, only artists someone had played were enriched:
5,018 of the owner's 6,037 library artists never had a profile (2026-12),
and those unplayed artists are what the music deletions judge. Now the
media server's music index joins the enrichment behind the played artists,
and SoulSync's catalogue is read in pages (30 calls instead of ~6,000
searches) for the lookups.

    python tests/test_music_library_soulsync.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

import src.services.soulsync_client as ss  # noqa: E402
import src.routers.enrichment as enr  # noqa: E402
import src.services.data_custodian as dc  # noqa: E402
from src.config import settings  # noqa: E402

run = asyncio.run
saved = (settings.SOULSYNC_URL, settings.SOULSYNC_API_KEY, settings.LIDARR_URL, settings.LIDARR_API_KEY)
settings.SOULSYNC_URL, settings.SOULSYNC_API_KEY = "http://soulsync:8008", "k"
settings.LIDARR_URL, settings.LIDARR_API_KEY = "", ""

PAGES = {
    1: {"artists": [{"id": 1, "name": "Harbour Lights", "genres": ['["Dream Pop"]'], "lastfm_bio": "A band.",
                     "musicbrainz_id": "11111111-1111-1111-1111-111111111111"},
                    {"id": 2, "name": "Copper Saints", "genres": ['["Hardstyle"]']}],
        "pagination": {"page": 1, "total": 3, "has_next": True}},
    2: {"artists": [{"id": 3, "name": "Mira Vale", "genres": ['["Folk"]']}],
        "pagination": {"page": 2, "total": 3, "has_next": False}},
}
pages_asked, searches = [], []


async def fake_page(page=1, limit=100):
    pages_asked.append((page, limit))
    return PAGES.get(page)


async def fake_get(path, params=None, **kw):
    searches.append((path, params))
    return {"artists": [{"id": 9, "name": "Late Signal", "genres": ['["Ambient"]']}]}


real = (ss.list_artists_page, ss._get)
ss.list_artists_page, ss._get = fake_page, fake_get
try:
    # ── before the catalogue: live searches, as before ─────────────────────
    print("before the catalogue")
    got = run(ss.artist_info("Late Signal"))
    check("without a catalogue read, a lookup searches SoulSync live", got and got["name"] == "Late Signal"
          and len(searches) == 1)

    # ── the catalogue read ─────────────────────────────────────────────────
    print("the catalogue")
    n = run(ss.load_catalog())
    check("the catalogue is read page by page, 100 a page, until the last", n == 3
          and pages_asked == [(1, 100), (2, 100)])
    searches.clear()
    hit = run(ss.artist_info("harbour  LIGHTS"))
    check("a library artist is answered from the catalogue, no search",
          hit and hit["genres"] == ["Dream Pop"] and hit["musicbrainz_id"].startswith("1111")
          and searches == [])
    check("...in artist_info's shape", hit.get("lastfm_bio") == "A band." and "external_ids" in hit)
    check("a name the fresh catalogue does not hold is not in SoulSync: no search either",
          run(ss.artist_info("Nobody Known")) is None and searches == [])

    # a failed page keeps the live lookups
    async def broken_page(page=1, limit=100):
        return None if page == 2 else PAGES[1]
    ss.list_artists_page = broken_page
    from src.cache.metadata_cache import MetadataCache
    with MetadataCache() as cache:
        cache.set_cache(ss._CATALOG_MARK, {}, days=0)        # the old mark gone
    check("a page that fails leaves no mark: the read is not trusted", run(ss.load_catalog()) is None)
finally:
    ss.list_artists_page, ss._get = real

# ── the music index joins the enrichment ───────────────────────────────────
print("the music index")
import src.services.lyrics as lyr  # noqa: E402
real_arts = lyr.plex_artists
lyr.plex_artists = lambda: [
    {"artist_key": 501, "name": "Harbour Lights", "mbid": "11111111-1111-1111-1111-111111111111", "tracks": 12},
    {"artist_key": 502, "name": "Mira Vale", "mbid": None, "tracks": 3},
    {"artist_key": None, "name": "Broken Row"},
]
try:
    items = enr._collect_music_index_items()
    check("without Lidarr every index artist is an enrichment item, keyed as the Knowledge Base keys it",
          [i["plex_rating_key"] for i in items] == ["lidarr:501", "lidarr:502"])
    check("...with the media server's MusicBrainz id where it has one",
          items[0]["mbid"].startswith("1111") and items[1]["mbid"] is None)
    check("...behind the played artists (a library item, not a play)",
          all(i["source"] == "library" and i["media_type"] == "music" for i in items))
    cats = run(enr._collect_library_items(["music"]))
    check("the library step brings the music index along", len(cats) == 2)
    settings.LIDARR_URL, settings.LIDARR_API_KEY = "http://lidarr:8686", "k"
    check("with Lidarr set up, Lidarr stays the music inventory", enr._collect_music_index_items() == [])
    settings.LIDARR_URL, settings.LIDARR_API_KEY = "", ""
finally:
    lyr.plex_artists = real_arts

# ── the daily task ─────────────────────────────────────────────────────────
print("the daily task")
task = next((t for t in dc._registry() if t.job_id == "soulsync_catalog"), None)
check("the catalogue is a daily background task that needs SoulSync, no model",
      task is not None and task.needs == ("soulsync",) and not task.needs_llm)

settings.SOULSYNC_URL, settings.SOULSYNC_API_KEY, settings.LIDARR_URL, settings.LIDARR_API_KEY = saved
check.done()
