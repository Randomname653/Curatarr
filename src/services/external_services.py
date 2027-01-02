"""Curatarr — every outside service it talks to, in one place.

The single source for "where does my data go": the setup wizard's notes,
Settings and docs/EXTERNAL_SERVICES.md all read this list, and
tests/test_external_services.py fails when the code reaches a host no entry
names, or when the doc drifts from it. A new outside call is a new entry
here first.

Fields per service:
  id, name, site            - who it is (``logo``: the setup_icons.SITES key)
  group                     - metadata | anime | music | subtitles | wrapup |
                              account | system
  area                      - where Settings -> Integrations shows it, with its
                              switch and its key: movies | anime | music | system
  purpose                   - what breaks without it
  sends                     - exactly what leaves this server (never the
                              household's people, never more than written)
  key / key_url             - the setting that holds a key, where to get one
  switch                    - the setting that turns it off: "DISABLED_SERVICES"
                              (its switch in Settings -> Integrations), another
                              setting's name, or None (no switch: the
                              household's own accounts, the system)
  guard                     - what the switch blocks: hosts ("musicbrainz.org"
                              also covers its subdomains) or host/path prefixes
  retention                 - how long Curatarr keeps what it got
  hosts                     - the hosts the code reaches
  terms_url, attribution    - the service's terms and what it asks of apps
  support_url               - where to support the project, when it takes support
"""
from __future__ import annotations

SERVICES: list = [
    # ── metadata ────────────────────────────────────────────────────────────
    {"id": "tmdb", "name": "TMDB", "site": "https://www.themoviedb.org", "logo": "tmdb", "group": "metadata", "area": "movies",
     "purpose": "Movie and series metadata, posters, credits, reviews; scene stills in the Wrap-Up.",
     "sends": "A title and its year when searching, otherwise the TMDB/TVDB/IMDb id; the API key.",
     "key": "TMDB_API_KEY", "key_url": "https://www.themoviedb.org/settings/api", "switch": "DISABLED_SERVICES",
     "guard": ["api.themoviedb.org", "image.tmdb.org"],
     "hosts": ["api.themoviedb.org", "image.tmdb.org"],
     "retention": "Answers at most 6 months: refreshed before then, as TMDB's terms ask.",
     "terms_url": 'https://www.themoviedb.org/api-terms-of-use', "attribution": "This product uses the TMDB API but is not endorsed or certified by TMDB. (TMDB's terms ask for this notice and its logo, limit caching to 6 months, bar derivatives and AI use of TMDB content, and treat a chatbot over it as commercial: your own key, your own terms. Where OMDb has a plot, the curator reads that one.)", "support_url": None},
    {"id": "omdb", "name": "OMDb", "site": "https://www.omdbapi.com", "logo": "omdb", "group": "metadata", "area": "movies",
     "purpose": "IMDb rating, awards, Rotten Tomatoes and Metascore; the plot the curator reads first.",
     "sends": "The IMDb id; the API key.",
     "key": "OMDB_API_KEY", "key_url": "https://www.omdbapi.com/apikey.aspx", "switch": "DISABLED_SERVICES",
     "guard": ["www.omdbapi.com"], "hosts": ["www.omdbapi.com"],
     "retention": "Answers 90 days; the title's profile until its sources change.",
     "terms_url": 'https://www.omdbapi.com/legal.htm', "attribution": 'Content CC BY-NC 4.0 (credit OMDb, keep it non-commercial); not affiliated with IMDb.', "support_url": 'https://www.patreon.com/join/omdb'},
    {"id": "imdb", "name": "IMDb datasets", "site": "https://developer.imdb.com/non-commercial-datasets/",
     "logo": None, "group": "metadata", "area": "movies",
     "purpose": "Every title's IMDb rating and vote count, niche ones included: how many people rated it.",
     "sends": "Nothing: the ratings file is downloaded whole.",
     "key": None, "key_url": None, "switch": "DISABLED_SERVICES",
     "guard": ["datasets.imdbws.com"], "hosts": ["datasets.imdbws.com"],
     "retention": "The local copy, refreshed weekly; switched off, the copy on disk stays in use.",
     "terms_url": 'https://developer.imdb.com/non-commercial-datasets/', "attribution": 'Information courtesy of IMDb (https://www.imdb.com). Used with permission. Personal and non-commercial use only; each install keeps its own copy and never passes it on.', "support_url": None},
    {"id": "wikipedia", "name": "Wikipedia & Wikidata", "site": "https://www.wikipedia.org", "logo": "wikipedia",
     "group": "metadata", "area": "movies",
     "purpose": "What a title is known for (the curator's significance evidence); ids and studios; "
                "an artist's genres and the Wikipedia intro; the awards, notable works, labels and "
                "influences of artists and albums; the winners of Crunchyroll's two main prizes.",
     "sends": "A title with its year as a search, the IMDb id, an artist's MusicBrainz id, "
              "or the Wikidata ids of artists and albums.",
     "key": None, "key_url": None, "switch": "DISABLED_SERVICES",
     "guard": ["wikipedia.org", "wikidata.org"],
     "hosts": ["en.wikipedia.org", "www.wikidata.org", "query-next.wikidata.org"],
     "terms_url": 'https://en.wikipedia.org/wiki/Wikipedia:Reusing_Wikipedia_content', "attribution": 'Wikipedia text is CC BY-SA 4.0 (credit with a link to the article); Wikidata is CC0.', "support_url": 'https://donate.wikimedia.org/'},
    # ── anime ───────────────────────────────────────────────────────────────
    {"id": "anilist", "name": "AniList", "site": "https://anilist.co", "logo": "anilist", "group": "anime", "area": "anime",
     "purpose": "Anime metadata and the anime id spine; characters in the Wrap-Up.",
     "sends": "An anime's title as a search, otherwise its AniList id.",
     "key": None, "key_url": None, "switch": "DISABLED_SERVICES",
     "guard": ["graphql.anilist.co", "s4.anilist.co"],
     "hosts": ["graphql.anilist.co", "s4.anilist.co"],
     "terms_url": 'https://docs.anilist.co/guide/terms-of-use', "attribution": 'No notice required; non-commercial use.', "support_url": None},
    {"id": "myanimelist", "name": "MyAnimeList", "site": "https://myanimelist.net", "logo": "myanimelist",
     "group": "anime", "area": "anime",
     "purpose": "Scores, rank, popularity and the content rating; genres and studios where AniList has none; "
                "the synopsis only when no other source has a text.",
     "sends": "An anime's title as a search, otherwise its MAL id; your own client id.",
     "key": "MAL_CLIENT_ID", "key_url": "https://myanimelist.net/apiconfig", "switch": "DISABLED_SERVICES",
     "guard": ["api.myanimelist.net"], "hosts": ["api.myanimelist.net"],
     "retention": "Answers 90 days; scores in the title's profile until its sources change.",
     "terms_url": 'https://myanimelist.net/static/apiagreement.html', "attribution": "Its API agreement: one client id per application, never shared; no altering MyAnimeList's content (so its synopsis is a last resort); a privacy policy (docs/PRIVACY.md); tell MyAnimeList when you publish an application.", "support_url": None},
    {"id": "animethemes", "name": "AnimeThemes", "site": "https://animethemes.moe", "logo": "animethemes",
     "group": "wrapup", "area": "anime",
     "purpose": "An anime's opening, played on its slide in the Wrap-Up story.",
     "sends": "The anime's AniList id; the video file's name to its CDN.",
     "key": None, "key_url": None, "switch": "WRAPUP_OPENINGS",
     "hosts": ["rs.animethemes.moe", "v.animethemes.moe"],
     "terms_url": 'https://animethemes.moe/about/terms-of-service', "attribution": "Its terms say nothing about apps streaming its videos (no commercial use); hence off by default.", "support_url": 'https://www.patreon.com/AnimeThemes'},
    {"id": "anime-lists", "name": "Anime-Lists & anime-offline-database", "site": "https://github.com/Anime-Lists/anime-lists",
     "logo": "github", "group": "anime", "area": "anime",
     "purpose": "Which TVDB, AniDB, AniList and MAL ids are the same anime.",
     "sends": "Nothing: both lists are downloaded whole.",
     "key": None, "key_url": None, "switch": "DISABLED_SERVICES",
     "guard": ["raw.githubusercontent.com/Anime-Lists/", "github.com/cedya77/anime-offline-database",
               "github.com/manami-project/"],
     "hosts": ["raw.githubusercontent.com", "github.com"],
     "retention": "The local copies, refreshed weekly; switched off, the copy on disk stays in use.",
     "terms_url": None, "attribution": "Contains information from anime-offline-database (manami-project, continued by cedya77), made available under the ODbL 1.0; its contents under the DbCL 1.0.", "support_url": None},
    # ── music ───────────────────────────────────────────────────────────────
    {"id": "musicbrainz", "name": "MusicBrainz", "site": "https://musicbrainz.org", "logo": "musicbrainz",
     "group": "music", "area": "music",
     "purpose": "Music ids, genres and band members; album art (Cover Art Archive).",
     "sends": "An artist's or album's name as a search, otherwise its MusicBrainz id.",
     "key": None, "key_url": None, "switch": "DISABLED_SERVICES",
     "guard": ["musicbrainz.org", "coverartarchive.org"],
     "hosts": ["musicbrainz.org", "coverartarchive.org"],
     "terms_url": 'https://musicbrainz.org/doc/About/Data_License', "attribution": 'Core data CC0; tags and ratings CC BY-NC-SA 3.0, credit MusicBrainz.', "support_url": 'https://metabrainz.org/donate'},
    {"id": "listenbrainz", "name": "ListenBrainz", "site": "https://listenbrainz.org", "logo": "listenbrainz",
     "group": "music", "area": "music",
     "purpose": "How widely an artist's albums are listened to (curator evidence).",
     "sends": "An artist's MusicBrainz id; your ListenBrainz token.",
     "key": "LISTENBRAINZ_TOKEN", "key_url": "https://listenbrainz.org/settings/", "switch": "DISABLED_SERVICES",
     "guard": ["api.listenbrainz.org"], "hosts": ["api.listenbrainz.org"], "terms_url": None, "attribution": None, "support_url": 'https://metabrainz.org/donate'},
    {"id": "lastfm", "name": "Last.fm", "site": "https://www.last.fm", "logo": "lastfm", "group": "music", "area": "music",
     "purpose": "Off unless you switch it on: music tags and similar artists, and genres MusicBrainz has none for.",
     "sends": "Artist, album and track names - for tracks from an imported listening history too; the API key. "
              "Never who listened or when.",
     "key": "LASTFM_API_KEY", "key_url": "https://www.last.fm/api/account/create", "switch": "DISABLED_SERVICES",
     "guard": ["ws.audioscrobbler.com"], "hosts": ["ws.audioscrobbler.com"],
     "retention": "Answers temporarily; at most 2 requests a second and a monthly budget (LASTFM_MONTHLY_BUDGET).",
     "terms_url": 'https://www.last.fm/api/tos', "attribution": "Powered by AudioScrobbler and Last.fm (credit with a link back). Its terms (2026) need an active Last.fm Pro account, allow personal non-commercial use only, a temporary cache of at most 50 MB with no permanent copy, no images, at most 2 requests a second and 50,000 a month, no AI training, and deleting what was kept when you stop. Hence off by default.", "support_url": None},
    {"id": "deezer", "name": "Deezer", "site": "https://www.deezer.com", "logo": "deezer", "group": "music", "area": "music",
     "purpose": "Artist pictures on cards, for artists your library has none for.",
     "sends": "An artist's name or Deezer id.",
     "key": None, "key_url": None, "switch": "DISABLED_SERVICES",
     "guard": ["api.deezer.com", "dzcdn.net"], "hosts": ["api.deezer.com", "dzcdn.net"],
     "retention": "Nothing: pictures pass through, never stored, not kept by the browser.",
     "terms_url": 'https://developers.deezer.com/termsofuse', "attribution": "Its terms (27 October 2026): private non-commercial use, no local copy of any content, no use with AI systems; Curatarr shows its pictures and never gives them to the curator.", "support_url": None},
    {"id": "discogs", "name": "Discogs data dump", "site": "https://data.discogs.com", "logo": "discogs",
     "group": "music", "area": "music",
     "purpose": "Music styles (sub-genres) and artist profiles (bio, projects, line-up), looked up offline.",
     "sends": "Nothing: the masters and artists dumps are downloaded whole, once a month (about 1.1 GB).",
     "key": None, "key_url": None, "switch": "DISABLED_SERVICES",
     "guard": ["data.discogs.com"], "hosts": ["data.discogs.com"], "terms_url": None, "attribution": 'The data dumps are CC0.', "support_url": None},
    {"id": "imdb-details", "name": "IMDb datasets (details)", "site": "https://developer.imdb.com/non-commercial-datasets/",
     "logo": None, "group": "metadata", "area": "movies",
     "purpose": "Lighten API load: IMDb's own files for the library's titles: the crew behind the look and sound, the cast with their roles, years on air, each season's rating.",
     "sends": "Nothing: four IMDb files are downloaded whole, once a week (about 1.5 GB).",
     "key": None, "key_url": None, "switch": "LIGHTEN_API_LOAD",
     "guard": ["datasets.imdbws.com"], "hosts": ["datasets.imdbws.com"],
     "retention": "Rebuilt weekly with only the library's titles; deleted when switched off.",
     "terms_url": "https://developer.imdb.com/non-commercial-datasets/", "attribution": "Information courtesy of IMDb (https://www.imdb.com). Used with permission, for personal and non-commercial use.", "support_url": None},
    {"id": "musicbrainz-dump", "name": "MusicBrainz data dump", "site": "https://data.metabrainz.org/pub/musicbrainz/data/json-dumps/",
     "logo": "musicbrainz", "group": "music", "area": "music",
     "purpose": "Lighten API load: artists and their albums looked up on this machine (genres, tags, ratings, members, discography, links) instead of one MusicBrainz request a second.",
     "sends": "Nothing: the artist and album dumps are downloaded whole, once a week (about 3.1 GB).",
     "key": None, "key_url": None, "switch": "LIGHTEN_API_LOAD",
     "hosts": ["data.metabrainz.org"],
     "retention": "Rebuilt weekly with only the library's artists and their albums; deleted when switched off.",
     "terms_url": 'https://musicbrainz.org/doc/About/Data_License', "attribution": 'Core data CC0; tags and ratings CC BY-NC-SA 3.0, credit MusicBrainz.', "support_url": 'https://metabrainz.org/donate'},
    # ── subtitles ───────────────────────────────────────────────────────────
    {"id": "opensubtitles", "name": "OpenSubtitles", "site": "https://www.opensubtitles.com", "logo": "opensubtitles",
     "group": "subtitles", "area": "movies",
     "purpose": "Dialogue lines for the curator when a title has no subtitle file.",
     "sends": "The IMDb id with season and episode, the languages; Curatarr's app key and your own OpenSubtitles login.",
     "key": "OPENSUBTITLES_USERNAME", "key_url": "https://www.opensubtitles.com", "switch": "DISABLED_SERVICES",
     "guard": ["opensubtitles.com"], "hosts": ["api.opensubtitles.com"],
     "retention": "The figures (words per minute, quiet stretches), not the subtitle file.",
     "terms_url": "https://opensubtitles.stoplight.io/docs/opensubtitles-api/f43c0749230b3-terms-of-use-for-integrators",
     "attribution": "Data sourced from OpenSubtitles.com — not affiliated with or endorsed by OpenSubtitles. One app key for Curatarr (their rule); each user signs in with their own account and downloads on its quota (20 a day free, more with VIP). Curatarr counts against OPENSUBTITLES_DAILY_BUDGET and stops first. No training on subtitles.",
     "support_url": "https://www.opensubtitles.com/en/vip"},
    {"id": "artwork", "name": "TheTVDB & fanart.tv artwork", "site": "https://fanart.tv", "logo": None,
     "group": "metadata", "area": "movies",
     "purpose": "Posters and pictures your Sonarr and Radarr point to, through Curatarr's image proxy.",
     "sends": "Nothing but the image's address, which Sonarr or Radarr gave.",
     "key": None, "key_url": None, "switch": "DISABLED_SERVICES",
     "guard": ["artworks.thetvdb.com", "assets.fanart.tv"],
     "hosts": ["artworks.thetvdb.com", "assets.fanart.tv"],
     "terms_url": None, "attribution": None, "support_url": None},
    {"id": "fanart", "name": "fanart.tv", "site": "https://fanart.tv", "logo": "fanart", "group": "wrapup", "area": "movies",
     "purpose": "The Wrap-Up's pictures: an artist's wide background and logo; a series' or film's logo and background; a series' characters as drawn.",
     "sends": "The artist's MusicBrainz id, a series' TheTVDB id or a film's TMDB id; your fanart.tv key (personal or project), in a header.",
     "key": "FANART_API_KEY", "key_url": "https://fanart.tv/get-an-api-key/", "switch": "DISABLED_SERVICES",
     "guard": ["webservice.fanart.tv"],
     "hosts": ["webservice.fanart.tv", "assets.fanart.tv"],
     "retention": "The image addresses a week, in memory; the pictures in the image cache like every poster.",
     "terms_url": None, "attribution": "Its terms ask no notice. The images' copyright stays with their owners: shown only on the household's own screens, never in a shared slide picture (those carry text only).", "support_url": None},
    # ── accounts and media ──────────────────────────────────────────────────
    {"id": "plex", "name": "plex.tv", "site": "https://www.plex.tv", "logo": "plex", "group": "account", "area": "system",
     "purpose": "Plex sign-in for every member, finding your server, adding to a member's watchlist; "
                "trailers in the Wrap-Up (from Plex's trailer service).",
     "sends": "The member's plex.tv token; a title when searching the watchlist. Trailers: a range request "
              "to the trailer service's CDN, without any token.",
     "key": None, "key_url": None, "switch": None,
     "hosts": ["plex.tv", "app.plex.tv", "clients.plex.tv", "discover.provider.plex.tv",
               "video.internetvideoarchive.net", "cloudfront.net"],
     "terms_url": None, "attribution": None, "support_url": None},
    # ── system ──────────────────────────────────────────────────────────────
    {"id": "logos", "name": "Service logos (setup only)", "site": "https://github.com/Randomname653/curatarr",
     "logo": None, "group": "system", "area": "system",
     "purpose": "The logos in the setup wizard and on this page, fetched from each service's own website "
                "(src/services/setup_icons.py); none ships with Curatarr.",
     "sends": "Nothing but the request for the page and its icon.",
     "key": None, "key_url": None, "switch": None, "hosts": [],
     "terms_url": None, "attribution": None, "support_url": None},
    {"id": "github", "name": "GitHub", "site": "https://github.com", "logo": "github", "group": "system", "area": "system",
     "purpose": "Whether a newer Curatarr build exists (at most hourly).",
     "sends": "Nothing but the request itself.",
     "key": None, "key_url": None, "switch": "DISABLED_SERVICES",
     "guard": ["api.github.com/repos/Randomname653/Curatarr"],
     "hosts": ["api.github.com"], "terms_url": None, "attribution": None, "support_url": None},
    {"id": "ollama", "name": "Ollama registry", "site": "https://ollama.com", "logo": "ollama", "group": "system", "area": "system",
     "purpose": "Whether a model you run has new weights.",
     "sends": "The model's name (e.g. gemma4:31b).",
     "key": None, "key_url": None, "switch": None,
     "hosts": ["registry.ollama.ai"], "terms_url": None, "attribution": None, "support_url": None},
]

GROUPS = ("metadata", "anime", "music", "subtitles", "wrapup", "account", "system")
AREAS = ("movies", "anime", "music", "system")


def by_id(service_id: str) -> dict | None:
    return next((s for s in SERVICES if s["id"] == service_id), None)


def switchable() -> list:
    """The ids a switch in Settings -> Integrations turns off."""
    return [s["id"] for s in SERVICES if s.get("switch") == "DISABLED_SERVICES"]


def public() -> list:
    """The list as the setup wizard and Settings show it, with whether each
    switchable service is on now."""
    from src.config import settings
    keep = ("id", "name", "site", "logo", "group", "area", "purpose", "sends", "key", "key_url", "switch",
            "retention", "terms_url", "attribution", "support_url")
    out = []
    for s in SERVICES:
        row = {k: s.get(k) for k in keep}
        row["switchable"] = s.get("switch") == "DISABLED_SERVICES"
        row["on"] = settings.service_on(s["id"]) if row["switchable"] else True
        out.append(row)
    return out


def disabled_value(on: dict) -> str:
    """The DISABLED_SERVICES line for ``on`` ({id: bool}) over the current
    one: only switchable ids, in the list's order."""
    from src.config import settings
    known = switchable()
    now = {sid for sid in known if not settings.service_on(sid)}
    for sid, want in (on or {}).items():
        if sid in known:
            (now.discard if want else now.add)(sid)
    return ",".join(sid for sid in known if sid in now)


# ── the guard: a switched-off service gets no request ─────────────────────────
# Each fetcher also checks its switch (a key reads as unset, a planner skips
# the source), so the guard only catches what a fetcher missed - and it is
# what tests/test_service_switches.py proves: no request leaves for a
# service that is off.


def blocked_by(url) -> str | None:
    """The id of the switched-off service ``url`` belongs to, or None."""
    from src.config import settings
    try:
        host = (url.host if hasattr(url, "host") else "").lower()
        path = url.path if hasattr(url, "path") else ""
    except Exception:  # noqa: BLE001 - not a URL we can read: not ours to stop
        return None
    for s in SERVICES:
        if s.get("switch") != "DISABLED_SERVICES" or settings.service_on(s["id"]):
            continue
        for g in s.get("guard") or ():
            g_host, _, g_path = g.partition("/")
            if host == g_host or host.endswith("." + g_host):
                if not g_path or (path.lstrip("/") + "/").startswith(g_path.rstrip("/") + "/") \
                        or path.lstrip("/").startswith(g_path):
                    return s["id"]
    return None


_guard = {"on": False}


def install_guard() -> None:
    """Stop every httpx request to a switched-off service (once per process)."""
    if _guard["on"]:
        return
    import httpx
    real_async, real_sync = httpx.AsyncClient.send, httpx.Client.send

    async def send_async(self, request, *a, **kw):
        sid = blocked_by(request.url)
        if sid:
            raise httpx.ConnectError(f"{sid} is switched off (DISABLED_SERVICES)", request=request)
        return await real_async(self, request, *a, **kw)

    def send_sync(self, request, *a, **kw):
        sid = blocked_by(request.url)
        if sid:
            raise httpx.ConnectError(f"{sid} is switched off (DISABLED_SERVICES)", request=request)
        return real_sync(self, request, *a, **kw)

    httpx.AsyncClient.send, httpx.Client.send = send_async, send_sync
    _guard["on"] = True


# The page's words around the list: section titles and the TL;DR that closes
# each section (the docs' style: first person, a TL;DR at the end of every
# section). The facts per service stay in SERVICES; these only frame them.
_GROUP_TITLES = {"metadata": "Metadata", "anime": "Anime", "music": "Music", "subtitles": "Subtitles",
                 "wrapup": "Wrap-Up", "account": "Sign-in", "system": "Curatarr itself"}
_GROUP_TLDR = {
    "metadata": "films and series go out as titles and ids, nothing about who watched them.",
    "anime": "titles and ids again, plus two lists downloaded whole.",
    "music": "artist and album names or ids. Last.fm stays off until you pay for it.",
    "subtitles": "OpenSubtitles hands over the dialogue, Curatarr keeps the numbers and bins the file.",
    "wrapup": "pictures and openings for the story, the openings only if you switch them on.",
    "account": "signing in with Plex needs plex.tv. No way around that one.",
    "system": "it asks whether there's a newer Curatarr or newer model weights, and the setup shows a few logos. That's it.",
}


def _off(s: dict) -> str:
    sw = s.get("switch")
    if sw == "DISABLED_SERVICES":
        return ("its switch in Settings → Integrations (`DISABLED_SERVICES`)"
                + (", off until you switch it on" if s["id"] == "lastfm" else "")
                + (", or `UPDATE_CHECK=false`" if s["id"] == "github" else ""))
    return f"`{sw}=false`" if sw else "no switch"


def _off_short(s: dict) -> str:
    sw = s.get("switch")
    if sw == "DISABLED_SERVICES":
        return "switch" + (", off by default" if s["id"] == "lastfm" else "")
    return f"`{sw}`, off by default" if sw else "no switch"


def _cell(text: str) -> str:
    return (text or "").replace("|", "\\|")


def markdown() -> str:
    """docs/EXTERNAL_SERVICES.md, rendered (tests/test_external_services.py
    keeps the file equal to this)."""
    groups = [g for g in GROUPS if any(s["group"] == g for s in SERVICES)]
    anchor = {g: _GROUP_TITLES[g].lower().replace(" ", "-") for g in groups}
    # The "no switch" sentence names them in prose; a new one has to be named here too.
    assert {s["id"] for s in SERVICES if not s.get("switch")} == {"plex", "logos", "ollama"}, \
        "a service without a switch: name it in the 'What's on by default' sentence"
    ordered = [s for g in groups for s in SERVICES if s["group"] == g]
    out = ["# External services", "",
           "Every outside service Curatarr talks to: what it's for, exactly what leaves your server",
           "and how to switch it off. I don't write this page by hand. It's generated from",
           "`src/services/external_services.py`, the same list the setup wizard and Settings read,",
           "and `tests/test_external_services.py` fails when the code reaches a host the list doesn't",
           "name. So the page can't fall behind the code.", "",
           "**What never leaves:** who in your household watched or listened, when, how often,",
           "ratings, taste profiles, chats. Your own servers (Plex or Jellyfin, the *arr apps,",
           "Ollama, Shoko, SoulSync) aren't listed: they're yours.", "",
           "**What's on by default:** everything with a switch, except Last.fm and the Wrap-Up's",
           "anime openings (AnimeThemes). Their terms leave too much open, so you switch those on",
           "yourself. No switch at all: plex.tv (Plex sign-in needs it), the service logos in the",
           "setup and the Ollama registry. Everything with a switch is in Settings → Integrations.", "",
           "**Contents:** [At a glance](#at-a-glance) · "
           + " · ".join(f"[{_GROUP_TITLES[g]}](#{anchor[g]})" for g in groups)
           + " · [For your firewall](#for-your-firewall)", "",
           "> *TL;DR: titles, ids and names go out. Who watched what never does.*", "",
           "---", "",
           "## At a glance", "",
           "| Service | What leaves | Key | Off |",
           "|---|---|---|---|"]
    for s in ordered:
        out.append(f"| [{_cell(s['name'])}]({s['site']}) | {_cell(s['sends'])} | "
                   + (f"`{s['key']}`" if s.get("key") else "none") + f" | {_cell(_off_short(s))} |")
    out += ["", "> *TL;DR: one table, every outside call. The details are below.*", ""]
    for g in groups:
        out += ["---", "", f"## {_GROUP_TITLES[g]}", ""]
        for s in (s for s in SERVICES if s["group"] == g):
            out += [f"### [{s['name']}]({s['site']})", ""]
            out.append(f"- **For:** {s['purpose']}")
            out.append(f"- **Sends:** {s['sends']}")
            if s.get("key"):
                where = f" ([get one]({s['key_url']}))" if s.get("key_url") else ""
                out.append(f"- **Key:** `{s['key']}`{where}")
            else:
                out.append("- **Key:** none")
            out.append(f"- **Off:** {_off(s)}")
            if s.get("retention"):
                out.append(f"- **Kept:** {s['retention']}")
            if s.get("hosts"):
                out.append("- **Hosts:** " + ", ".join(f"`{h}`" for h in s["hosts"]))
            if s.get("attribution"):
                out.append(f"- **Attribution:** {s['attribution']}")
            if s.get("terms_url"):
                out.append(f"- **Terms:** {s['terms_url']}")
            if s.get("support_url"):
                out.append(f"- **Support the project:** {s['support_url']}")
            out.append("")
        out += [f"> *TL;DR: {_GROUP_TLDR[g]}*", ""]
    hosts = sorted({h for s in SERVICES for h in s.get("hosts") or []})
    out += ["---", "", "## For your firewall", "",
            "Every host the app reaches, from the same list. Block one and only the service behind it",
            "stops; the rest keeps working. The service logos in the setup come from each service's",
            "own website, so they have no fixed host. Outside the app itself: the Windows launchers",
            "ask PyPI for missing packages, and a PC that lends its card fetches its checkout from",
            "GitHub (see [PRIVACY.md](PRIVACY.md)).", ""]
    out += [f"- `{h}`" for h in hosts]
    out += ["", "> *TL;DR: allow these and Curatarr has everything it needs. Block them and I could have left the switch out.*", ""]
    return "\n".join(out).rstrip() + "\n"
