"""Every outside service can be switched off, and then gets nothing.

2026-12-02 (the owner's review of the services' terms): a tick per service
in Settings -> Integrations writes DISABLED_SERVICES. A service that is off

* has its key read as unset (settings.tmdb_key and the like), so every
  "no key, skip" path covers it;
* is not expected by the enrichment planner, so no title waits on it;
* gets no request at all: install_guard stops whatever slips through.

Last.fm is off until switched on: its API terms need a Last.fm Pro account,
a temporary cache of 50 MB at most and no images.

    python tests/test_service_switches.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import httpx

from src.config import Settings, settings
from src.services import external_services as es

# ── the shipped default ──────────────────────────────────────────────────────
check("Last.fm is off by default; every other service on",
      Settings.model_fields["DISABLED_SERVICES"].default == "lastfm")

# ── keys read as unset while a service is off ───────────────────────────────
saved = (settings.DISABLED_SERVICES, settings.TMDB_API_KEY, settings.LASTFM_API_KEY)
settings.TMDB_API_KEY, settings.LASTFM_API_KEY = "tmdb-test-key", "lastfm-test-key"
settings.DISABLED_SERVICES = "tmdb, LASTFM"
check("a switched-off service's key reads as unset (case and spaces ignored)",
      settings.tmdb_key == "" and settings.lastfm_key == "" and not settings.service_on("tmdb"))
settings.DISABLED_SERVICES = ""
check("...and as the key itself while it is on", settings.tmdb_key == "tmdb-test-key"
      and settings.lastfm_key == "lastfm-test-key")

# ── the planner expects no switched-off source ──────────────────────────────
from src.services import media_enricher as me  # noqa: E402
settings.DISABLED_SERVICES = "tmdb,anilist"
check("a movie with TMDB off waits on OMDb only; an anime with AniList off on MyAnimeList only",
      me._expected_sources_for("movie", False, {"imdb_id": "tt1"}) == ["omdb"]
      and me._expected_sources_for("show", True, {}) == ["jikan"])
settings.DISABLED_SERVICES = "musicbrainz,lastfm"
check("music with MusicBrainz and Last.fm off expects nothing",
      me._expected_sources_for("music", False, {}) == [])
settings.DISABLED_SERVICES = ""

# ── the guard: no request leaves for a service that is off ─────────────────
reached: list = []


class _Seen(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request):
        reached.append(str(request.url))
        return httpx.Response(200, json={})


es.install_guard()


async def ask(url):
    async with httpx.AsyncClient(transport=_Seen()) as c:
        try:
            await c.get(url)
            return "sent"
        except httpx.ConnectError as e:
            return str(e)

settings.DISABLED_SERVICES = "deezer,anime-lists"
out = [asyncio.run(ask(u)) for u in (
    "https://api.deezer.com/search/artist?q=x",
    "https://e-cdns-images.dzcdn.net/images/artist/x.jpg",
    "https://raw.githubusercontent.com/Anime-Lists/anime-lists/master/anime-list-master.xml",
    "https://github.com/cedya77/anime-offline-database/releases/latest/download/x.json",
    "https://github.com/Radarr.png",
    "https://image.tmdb.org/t/p/w92/a.jpg")]
check("a switched-off service gets no request (its API and its CDN)",
      "deezer is switched off" in out[0] and "deezer is switched off" in out[1])
check("...a download by path is stopped (the anime lists), another file on the same host is not",
      "anime-lists is switched off" in out[2] and "anime-lists is switched off" in out[3]
      and out[4] == "sent")
check("...a service that is on is asked as before", out[5] == "sent"
      and reached == ["https://github.com/Radarr.png", "https://image.tmdb.org/t/p/w92/a.jpg"])


def ask_sync(url):
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as c:
        try:
            c.get(url)
            return "sent"
        except httpx.ConnectError:
            return "stopped"


check("the guard covers synchronous clients too", ask_sync("https://api.deezer.com/x") == "stopped")
settings.DISABLED_SERVICES = ""

# ── the registry: every switch has what it blocks ───────────────────────────
for s in es.SERVICES:
    if s.get("switch") == "DISABLED_SERVICES":
        hosts = s.get("hosts") or []
        ok = bool(s.get("guard")) and all(g.partition("/")[0] in hosts or any(
            h.endswith(g.partition("/")[0]) for h in hosts) for g in s["guard"])
        check(f"{s['id']}: its switch names what it blocks, within its own hosts", ok)
check("the household's own accounts and the system have no switch",
      not set(es.switchable()) & {"plex", "ollama", "logos"})
check("the update check has its switch (GitHub), and it stops only the check's repository",
      "github" in es.switchable() and es.by_id("github")["guard"] == ["api.github.com/repos/Randomname653/Curatarr"])
check("Jikan and the Spotify API are gone from the list", not es.by_id("jikan") and not es.by_id("spotify"))

settings.DISABLED_SERVICES = "deezer"
row = {r["id"]: r for r in es.public()}
check("Settings sees each switchable service's state", row["deezer"]["switchable"] and row["deezer"]["on"] is False
      and row["tmdb"]["on"] is True and row["plex"]["switchable"] is False)
check("one tick changes only its own service", es.disabled_value({"tmdb": False}) == "tmdb,deezer"
      and es.disabled_value({"deezer": True}) == "")
from src.services.setup_wizard import _disabled_line  # noqa: E402
check("only known ids reach the .env line", _disabled_line("deezer, lastfm ,evil\nKEY=x,plex") == "lastfm,deezer")

settings.DISABLED_SERVICES, settings.TMDB_API_KEY, settings.LASTFM_API_KEY = saved
check.done()
