"""How Curatarr reaches an *arr that is set up: its address and key, the
client for it, the defaults saved for an add, a lookup result as the card of
Add New, and what an unreachable one is called in the log.

The library pages, the match search and the nightly catalogue sync share
these. The last part runs the two services with nothing but the arr's own
answers replaced.

    python tests/test_arr_setup.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

from src.config import settings  # noqa: E402
from src.routers import library as lib  # noqa: E402
from src.services import arr_client as ac  # noqa: E402
from src.services import enrichment_items as ei  # noqa: E402
from src.services import match_override as mo  # noqa: E402
from src.services import music_catalog_sync as mcs  # noqa: E402
from src.services import soulsync_client as sc  # noqa: E402
from src.services.app_state import set_state  # noqa: E402

for name in ("radarr", "sonarr", "lidarr"):
    setattr(settings, f"{name.upper()}_URL", f"http://{name}.test/")
    setattr(settings, f"{name.upper()}_API_KEY", f"{name}-key")

# ── address, key and client ─────────────────────────────────────────────────
check.table("address and key come from the settings as they are", [
    ("Sonarr", "sonarr", ("http://sonarr.test/", "sonarr-key")),
    ("Radarr", "radarr", ("http://radarr.test/", "radarr-key")),
    ("Lidarr", "lidarr", ("http://lidarr.test/", "lidarr-key")),
    ("another service", "plex", (None, None)),
], lib._get_arr_url_key)
made = {svc: lib._make_client(svc, "http://host.test/", "k") for svc in ("sonarr", "radarr", "lidarr")}
check("each service has its own client class",
      [type(made[s]) for s in ("sonarr", "radarr", "lidarr")]
      == [ac.SonarrClient, ac.RadarrClient, ac.LidarrClient])
check("the client has the address and key it was given",
      {(c.base_url, c.api_key) for c in made.values()} == {("http://host.test", "k")})
try:
    lib._make_client("plex", "http://host.test", "k")
    refused = None
except ValueError as e:
    refused = str(e)
check("there is no client for another service", refused == "unknown service: plex", refused)

# ── saved defaults ──────────────────────────────────────────────────────────
check("nothing saved, nothing returned", lib._read_defaults("sonarr") == {})
for key, value in {"root_folder_path": "/tv", "quality_profile_id": "4", "language_profile_id": "",
                   "metadata_profile_id": "x", "monitor_option": "all", "series_type": "7",
                   "anime_root_folder_path": "", "anime_quality_profile_id": "0",
                   "something_else": "1"}.items():
    set_state(f"lib_default:sonarr:{key}", value)
got = lib._read_defaults("sonarr")
check("ids are numbers, an unreadable one is None, text stays text, other keys stay out",
      got == {"root_folder_path": "/tv", "quality_profile_id": 4, "language_profile_id": None,
              "metadata_profile_id": None, "monitor_option": "all", "series_type": "7",
              "anime_root_folder_path": "", "anime_quality_profile_id": 0}, got)
check("one service's defaults are not another's", lib._read_defaults("radarr") == {})

# ── a lookup result as a card ───────────────────────────────────────────────
IMAGES = [{"coverType": "fanart", "remoteUrl": "http://img.test/f"},
          {"coverType": "poster", "remoteUrl": "http://img.test/p", "url": "/p"},
          {"coverType": "poster", "remoteUrl": "http://img.test/second"}]
LOCAL = [{"coverType": "fanart", "url": "/fanart"}, {"coverType": "poster", "url": "/local"}]
EMPTY = {"title": "", "year": None, "overview": "", "poster": "", "status": None, "already_added": False}
check.table("the card of a lookup result", [
    ("a series", "sonarr", {
        "title": "Series A", "year": 2001, "overview": "o" * 500, "tvdbId": 1, "tmdbId": 2,
        "imdbId": "tt3", "images": IMAGES, "status": "ended", "network": "Net", "runtime": 25,
        "id": 9, "studio": "left out"},
     {"title": "Series A", "year": 2001, "overview": "o" * 400, "tvdb_id": 1, "tmdb_id": 2,
      "imdb_id": "tt3", "poster": "http://img.test/p", "status": "ended", "network": "Net",
      "runtime": 25, "already_added": True}),
    ("a film", "radarr", {
        "title": "Film B", "year": 2002, "overview": "o" * 500, "tmdbId": 2, "imdbId": "tt3",
        "images": LOCAL, "status": "released", "studio": "Studio", "runtime": 90, "id": 0,
        "tvdbId": "left out"},
     {"title": "Film B", "year": 2002, "overview": "o" * 400, "tmdb_id": 2, "imdb_id": "tt3",
      "poster": "/local", "status": "released", "studio": "Studio", "runtime": 90,
      "already_added": False}),
    ("an artist", "lidarr", {
        "artistName": "Artist A", "overview": "o" * 500, "foreignArtistId": "mb-1", "images": IMAGES,
        "status": "continuing", "disambiguation": "the other one", "artistType": "Group", "id": 5,
        "year": 1990},
     {"title": "Artist A", "year": None, "overview": "o" * 400, "mbid": "mb-1",
      "poster": "http://img.test/p", "status": "continuing", "disambiguation": "the other one",
      "type": "Group", "already_added": True}),
    ("a series with nothing", "sonarr", {"images": None, "overview": None},
     {**EMPTY, "tvdb_id": None, "tmdb_id": None, "imdb_id": None, "network": None, "runtime": None}),
    ("a film with nothing", "radarr", {},
     {**EMPTY, "tmdb_id": None, "imdb_id": None, "studio": None, "runtime": None}),
    ("an artist with nothing", "lidarr", {},
     {**EMPTY, "mbid": None, "disambiguation": None, "type": None}),
], lib._normalise_lookup_result)
check.table("the poster is the first one, its public address before the arr's own", [
    (f"{svc}, {what}", svc, images, want) for svc in ("sonarr", "radarr", "lidarr")
    for what, images, want in (("both", IMAGES, "http://img.test/p"), ("its own only", LOCAL, "/local"))
], lambda svc, images: lib._normalise_lookup_result(svc, {"images": images})["poster"])


# ── the name of a failure ───────────────────────────────────────────────────
class Silent(Exception):
    def __repr__(self):
        return ""


check.table("an unreachable arr always says why", [
    ("the text", "sonarr", OSError("refused"), "sonarr unreachable: refused"),
    ("without a text its repr", "radarr", OSError(), "radarr unreachable: OSError()"),
    ("without either its class", "lidarr", Silent(), "lidarr unreachable: Silent"),
], lib._format_arr_error)
refusal = lib._arr_unreachable("lidarr", Silent())
check("the refusal for the browser carries the same reason",
      refusal.status_code == 502 and "Silent" in str(refusal.detail), refusal.detail)

# ── the services, with only the arr's answers replaced ──────────────────────
asked = []


async def answer(self, *args, **kwargs):
    asked.append((type(self).__name__, self.base_url, self.api_key, args, kwargs))
    return [{"title": "Series A", "tvdbId": 1, "id": 3}]


async def no_artists(self):
    return []


async def one_page(page=1, limit=200):
    return {"artists": [{"name": "Artist A", "musicbrainz_id": "mb-1", "album_count": 1}],
            "pagination": {"has_next": False}}


ac.SonarrClient.lookup_series = answer
ac.LidarrClient.get_artists = no_artists
ac.LidarrClient.add_artist = ac.LidarrClient.refresh_artist = answer
sc._configured = lambda: True
sc.list_artists_page = one_page
settings.TMDB_API_KEY = ""

found = asyncio.run(mo.match_candidates("Series A", "show", None, "sonarr", None))["candidates"]
check("the match search asks the arr that is set up",
      asked == [("SonarrClient", "http://sonarr.test", "sonarr-key", ("Series A",), {})], asked)
check("...and lists its cards", [(c["kind"], c["tvdb_id"], c["already_added"]) for c in found]
      == [("sonarr", 1, True)], found)

asked.clear()
result = asyncio.run(mcs.sync_soulsync_to_lidarr())
check("the catalogue sync adds nothing without saved defaults",
      result["ok"] and asked == [], (result, asked))
for key, value in {"root_folder_path": "/music", "quality_profile_id": "2",
                   "metadata_profile_id": "3"}.items():
    set_state(f"lib_default:lidarr:{key}", value)
asyncio.run(mcs.sync_soulsync_to_lidarr())
first = asked[0] if asked else None
check("...and with them adds to the Lidarr that is set up",
      bool(first) and first[:3] == ("LidarrClient", "http://lidarr.test", "lidarr-key")
      and [first[4].get(k) for k in ("root_folder_path", "quality_profile_id", "metadata_profile_id")]
      == ["/music", 2, 3], first)
asked.clear()
settings.LIDARR_API_KEY = ""
check("...and without a key has no Lidarr",
      asyncio.run(mcs.sync_soulsync_to_lidarr()) == {"ok": True, "skipped": "no_lidarr"} and not asked)

warned = []
ei.logger.warning = lambda text, *args: warned.append(text % args)
settings.LIDARR_API_KEY = "lidarr-key"


class Down:
    def __init__(self, *a, **kw):
        raise OSError()


import httpx  # noqa: E402
real, httpx.AsyncClient = httpx.AsyncClient, Down
try:
    items = asyncio.run(ei._collect_arr_items(["movie", "show", "music"]))
finally:
    httpx.AsyncClient = real
check("the enrichment's listing names the reason of an arr that is away",
      items == [] and warned == [f"ARR collect ({svc}) failed: {svc} unreachable: OSError()"
                                   for svc in ("radarr", "sonarr", "lidarr")], warned)

check.done()
