"""The library browser shows posters (2026-10-22): each item carries the
arr's REMOTE poster url (the image proxy serves TVDB / fanart.tv / TMDB),
never the arr-local /MediaCover path the browser can't reach. And the phone
tab bar: the curator in the middle, Library in the drawer.

    python tests/test_library_posters.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]

from src.routers import library as lib  # noqa: E402


series = {"id": 1, "title": "Dark", "images": [
    {"coverType": "banner", "remoteUrl": "https://artworks.thetvdb.com/banners/b.jpg"},
    {"coverType": "poster", "url": "/MediaCover/1/poster.jpg",
     "remoteUrl": "https://artworks.thetvdb.com/banners/p.jpg"}]}
check("a series carries its remote poster, not the banner",
      lib._flatten_arr_item("sonarr", series, None)["poster"] == "https://artworks.thetvdb.com/banners/p.jpg")

local_only = {"id": 2, "title": "Local", "images": [{"coverType": "poster", "url": "/MediaCover/2/poster.jpg"}]}
check("an arr-local cover path is never handed to the browser",
      lib._flatten_arr_item("radarr", local_only, None)["poster"] == "")

artist = {"id": 3, "artistName": "Band", "images": [
    {"coverType": "cover", "remoteUrl": "https://assets.fanart.tv/fanart/music/x.jpg"}]}
check("an artist without a poster falls back to its cover",
      lib._flatten_arr_item("lidarr", artist, None)["poster"] == "https://assets.fanart.tv/fanart/music/x.jpg")
check("no images and no profile, no poster (the Plex music index)",
      lib._flatten_arr_item("lidarr", {"id": "9", "artistName": "Plex"}, None)["poster"] == "")
check("a Plex-index artist whose profile knows its Deezer id gets Deezer's picture",
      lib._flatten_arr_item("lidarr", {"id": "9", "artistName": "Plex"}, {"bio": "b", "deezer_id": "1424821"})["poster"]
      == "https://api.deezer.com/artist/1424821/image?size=big")
check("a junk Deezer id is no picture",
      lib._flatten_arr_item("lidarr", {"id": "9", "artistName": "Plex"}, {"deezer_id": "abc"})["poster"] == "")
check("an arr's own artwork still wins over Deezer",
      lib._flatten_arr_item("lidarr", artist, {"deezer_id": 5})["poster"] == "https://assets.fanart.tv/fanart/music/x.jpg")

# The profile hardly ever carries the Deezer id; the SoulSync catalogue does.
from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.services import soulsync_client as ss  # noqa: E402

ss._store_catalog([{"name": "Glass Harbour", "external_ids": {"deezer_id": "777"}},
                   {"name": "No Picture Band", "external_ids": {}},
                   {"name": "Junk Id", "external_ids": {"deezer_id": "x1"}}])
with MetadataCache() as mc:
    got = ss.cached_deezer_ids(["Glass Harbour", "glass  harbour", "No Picture Band", "Junk Id", "Unknown", None], mc)
check("the catalogue gives the Deezer id by name, spelling-tolerant", got == {"Glass Harbour": 777, "glass  harbour": 777})
check("a profile without the id takes the catalogue's",
      lib._flatten_arr_item("lidarr", {"id": "9", "artistName": "Glass Harbour"}, {"bio": "b"}, 777)["poster"]
      == "https://api.deezer.com/artist/777/image?size=big")
check("the catalogue's id does not count as enrichment",
      lib._flatten_arr_item("lidarr", {"id": "9", "artistName": "Glass Harbour"}, None, 777)["has_enrichment"] is False)
check("the profile's own id still wins",
      lib._flatten_arr_item("lidarr", {"id": "9", "artistName": "X"}, {"deezer_id": 5}, 777)["poster"]
      == "https://api.deezer.com/artist/5/image?size=big")

html = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
bar = re.search(r'<nav id="mobile-tabbar".*?</nav>', html, re.S).group(0)
views = re.findall(r'data-views="([^"]*)"', bar)
check("the phone tab bar: For you, Swipe, Chat in the middle, Deletions / History, More",
      views == ["recs", "swipe", "chat", "deletions", "history", ""]
      and 'class="mt-item mt-center" href="#chat"' in bar)
check("Library lives in the drawer, not the tab bar", "arr-sonarr" not in bar and "openLibrarySheet" not in bar)

check.done()
