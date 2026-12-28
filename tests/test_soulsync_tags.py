"""Tests for SoulSync tag/genre normalisation + the dossier's SoulSync line.

Regression: the
per-album ``lastfm_tags`` field arrives as one BARE JSON-encoded string
('["rock", ...]'). _norm_genres iterated it character-wise, and the dossier
rendered  tags: [, ", r, o, c, k …

    python tests/test_soulsync_tags.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _harness import check  # noqa: E402  (first: temp stores and .env, never the live data/)
import src.cache.metadata_cache as mc
import src.services.album_dossier as ad
import src.services.discogs_offline as do
import src.services.soulsync_client as sc


# ── _norm_genres: every shape SoulSync has been seen to emit ─────────────────

check("bare JSON-encoded string parses to a list (the original bug)",
      sc._norm_genres('["rock", "punk rock"]') == ["rock", "punk rock"])
check("list of JSON-encoded strings still flattens (artist genres shape)",
      sc._norm_genres(['["Electronic"]']) == ["Electronic"])
check("plain list passes through",
      sc._norm_genres(["Pop/Rock", "Punk"]) == ["Pop/Rock", "Punk"])
check("bare plain string becomes a one-element list, never characters",
      sc._norm_genres("rock") == ["rock"])
check("broken JSON string degrades to one clean element, never characters",
      sc._norm_genres('["rock') == ["rock"])
check("a JSON array cut at its commas comes back clean (a real API shape)",
      sc._norm_genres(['"Comedy/Spoken', 'Pop', 'Comedy Rock"]', 'Polka', 'Rock"',
                       'Comedy', '["Comedy', 'Comedy Rock'])
      == ["Comedy/Spoken", "Pop", "Comedy Rock", "Polka", "Rock", "Comedy"])
check("names keep their own quotes, lose a bracket and its quote",
      sc._norm_genres(['"Person ND" Artist NE', '["Band H', 'Artist 6\'2"', 'Band J"]'], names=True)
      == ['"Person ND" Artist NE', "Band H", 'Artist 6\'2"', "Band J"])
check("several genres in one string are several genres",
      sc._norm_genres(["Pop, Rock, Art Rock", "Rock, Electronic"]) == ["Pop", "Rock", "Art Rock", "Electronic"])
check("...and the one genre with commas in its name leaves no '& Country'",
      sc._norm_genres(["Folk, World, & Country"]) == ["Folk", "World", "Country"])
check("similar artists that come as records keep their names, commas and all",
      sc._norm_genres([{"match": "", "name": "Artist A"}, {"match": "0.8", "name": "Artist B, The"}, {"match": ""}],
                      names=True) == ["Artist A", "Artist B, The"])
check("None/empty -> []",
      sc._norm_genres(None) == [] and sc._norm_genres([]) == [])
check("case-insensitive dedup survives",
      sc._norm_genres('["Rock", "rock", "Punk"]') == ["Rock", "Punk"])

# ── album_info end-to-end: raw API shapes -> normalised lists ────────────────

RAW_ALBUM = {
    "id": "al1", "title": "Album F",
    "genres": ['["Pop/Rock"]',],
    "lastfm_tags": '["rock", "hard rock"]',      # the bare-string shape
    "style": "Punk", "mood": None, "label": "Label K",
    "record_type": "album", "year": 2011, "track_count": 11,
}


async def fake_get(path, params=None, **kw):
    if path == "/library/artists":
        return {"artists": [{"id": "ar1", "name": "Artist E",
                             "genres": ['["Pop/Rock"]'], "lastfm_tags": None}]}
    if path == "/library/artists/ar1/albums":
        return {"albums": [RAW_ALBUM]}
    return None


_orig_get = sc._get
sc._get = fake_get
try:
    info = asyncio.run(sc.album_info("Artist E", "Album F"))
finally:
    sc._get = _orig_get

check("album_info returns lastfm_tags as a parsed list",
      info is not None and info["lastfm_tags"] == ["rock", "hard rock"])
check("album_info genres stay a parsed list",
      info is not None and info["genres"] == ["Pop/Rock"])

# ── dossier SoulSync line: joins lists, drops raw strings defensively ────────

FAKE_ARTIST = {"id": 1, "artistName": "Artist E"}      # no foreignArtistId
FAKE_ALBUMS = [{"id": 5, "title": "Album F",
                "releaseDate": "2011-06-01", "albumType": "Album",
                "secondaryTypes": [], "monitored": True,
                "statistics": {"trackFileCount": 11, "trackCount": 11,
                               "sizeOnDisk": 4.2e8}}]


class FakeCache:
    def get_cache(self, *a, **k): return None
    def set_cache(self, *a, **k): return None
    def close(self): return None


class _NoNet:
    """httpx stand-in: any client construction raises, so every guarded
    network section (tracklist, Last.fm) skips itself."""
    def AsyncClient(self, *a, **k):
        raise RuntimeError("no network in tests")


def build_with_soulsync(ss_result):
    async def fake_lidarr(name):
        return FAKE_ARTIST, FAKE_ALBUMS

    async def fake_album_info(artist, album):
        return ss_result

    orig = (ad._lidarr_artist_albums, ad.httpx, sc.album_info,
            mc.MetadataCache, do.STYLES_DB_PATH)
    ad._lidarr_artist_albums = fake_lidarr
    ad.httpx = _NoNet()
    sc.album_info = fake_album_info
    mc.MetadataCache = FakeCache
    do.STYLES_DB_PATH = Path("__no_such_dir__/discogs_styles.db")
    try:
        return asyncio.run(
            ad.build_album_dossier(1, "Artist E", "Album F"))
    finally:
        (ad._lidarr_artist_albums, ad.httpx, sc.album_info,
         mc.MetadataCache, do.STYLES_DB_PATH) = orig


d = build_with_soulsync({"genres": ["Pop/Rock"], "style": "Punk",
                         "lastfm_tags": ["rock", "hard rock"],
                         "label": "Label K",
                         "record_type": "album"})
check("dossier renders parsed tags as comma list",
      d is not None and "tags: rock, hard rock" in d
      and "genres: Pop/Rock" in d and "style: Punk" in d)

# simulate a client regression: raw JSON strings reach the dossier
d2 = build_with_soulsync({"genres": '["Pop/Rock"]', "style": "Punk",
                          "lastfm_tags": '["rock", "hard rock"]'})
check("raw-string tags/genres are DROPPED, never joined character-wise",
      d2 is not None and "tags:" not in d2 and "genres:" not in d2
      and "style: Punk" in d2 and '[, "' not in d2)

check.done()
