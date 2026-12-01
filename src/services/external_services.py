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
  purpose                   - what breaks without it
  sends                     - exactly what leaves this server (never the
                              household's people, never more than written)
  key / key_url             - the setting that holds a key, where to get one
  switch                    - the setting that turns it off ("" = by its key
                              being empty; None = no switch)
  hosts                     - the hosts the code reaches
  terms_url, attribution    - the service's terms and what it asks of apps
  support_url               - where to support the project, when it takes support
"""
from __future__ import annotations

SERVICES: list = [
    # ── metadata ────────────────────────────────────────────────────────────
    {"id": "tmdb", "name": "TMDB", "site": "https://www.themoviedb.org", "logo": "tmdb", "group": "metadata",
     "purpose": "Movie and series metadata, posters, credits, reviews; scene stills in the Wrap-Up.",
     "sends": "A title and its year when searching, otherwise the TMDB/TVDB/IMDb id; the API key.",
     "key": "TMDB_API_KEY", "key_url": "https://www.themoviedb.org/settings/api", "switch": "",
     "hosts": ["api.themoviedb.org", "image.tmdb.org"],
     "terms_url": 'https://www.themoviedb.org/api-terms-of-use', "attribution": "This product uses the TMDB API but is not endorsed or certified by TMDB. (TMDB's terms ask for this notice and its logo. They also limit caching to 6 months, bar derivatives and AI use of TMDB content, and treat a chatbot over it as commercial: your own key, your own terms.)", "support_url": None},
    {"id": "omdb", "name": "OMDb", "site": "https://www.omdbapi.com", "logo": "omdb", "group": "metadata",
     "purpose": "IMDb rating, awards, Rotten Tomatoes and Metascore.",
     "sends": "The IMDb id; the API key.",
     "key": "OMDB_API_KEY", "key_url": "https://www.omdbapi.com/apikey.aspx", "switch": "",
     "hosts": ["www.omdbapi.com"], "terms_url": 'https://www.omdbapi.com/legal.htm', "attribution": 'Content CC BY-NC 4.0 (credit OMDb, keep it non-commercial); not affiliated with IMDb.', "support_url": 'https://www.patreon.com/join/omdb'},
    {"id": "wikipedia", "name": "Wikipedia & Wikidata", "site": "https://www.wikipedia.org", "logo": "wikipedia",
     "group": "metadata",
     "purpose": "What a title is known for (the curator's significance evidence); ids and studios.",
     "sends": "A title with its year as a search, or the IMDb id.",
     "key": None, "key_url": None, "switch": None,
     "hosts": ["en.wikipedia.org", "www.wikidata.org", "query.wikidata.org"],
     "terms_url": 'https://en.wikipedia.org/wiki/Wikipedia:Reusing_Wikipedia_content', "attribution": 'Wikipedia text is CC BY-SA 4.0 (credit with a link to the article); Wikidata is CC0.', "support_url": 'https://donate.wikimedia.org/'},
    # ── anime ───────────────────────────────────────────────────────────────
    {"id": "anilist", "name": "AniList", "site": "https://anilist.co", "logo": "anilist", "group": "anime",
     "purpose": "Anime metadata and the anime id spine; characters in the Wrap-Up.",
     "sends": "An anime's title as a search, otherwise its AniList id.",
     "key": None, "key_url": None, "switch": "WRAPUP_CHARACTERS (the Wrap-Up's character art only)",
     "hosts": ["graphql.anilist.co", "s4.anilist.co"],
     "terms_url": 'https://anilist.gitbook.io/anilist-apiv2-docs/docs/guide/terms-of-use', "attribution": 'No notice required; non-commercial use.', "support_url": None},
    {"id": "jikan", "name": "Jikan (MyAnimeList)", "site": "https://jikan.moe", "logo": "jikan", "group": "anime",
     "purpose": "MyAnimeList scores and genres when no MAL client id is set.",
     "sends": "An anime's title as a search, otherwise its MAL id.",
     "key": None, "key_url": None, "switch": "MAL_CLIENT_ID",
     "hosts": ["api.jikan.moe"], "terms_url": None, "attribution": "Unofficial MyAnimeList API (MIT); MyAnimeList's terms apply.", "support_url": 'https://www.patreon.com/jikan'},
    {"id": "myanimelist", "name": "MyAnimeList", "site": "https://myanimelist.net", "logo": "myanimelist",
     "group": "anime",
     "purpose": "Official MyAnimeList scores and genres (instead of Jikan).",
     "sends": "An anime's title as a search, otherwise its MAL id; the client id.",
     "key": "MAL_CLIENT_ID", "key_url": "https://myanimelist.net/apiconfig", "switch": "",
     "hosts": ["api.myanimelist.net"], "terms_url": 'https://myanimelist.net/static/apiagreement.html', "attribution": 'Credit MyAnimeList as the source; non-commercial use.', "support_url": None},
    {"id": "animethemes", "name": "AnimeThemes", "site": "https://animethemes.moe", "logo": "animethemes",
     "group": "wrapup",
     "purpose": "An anime's opening, played on its slide in the Wrap-Up story.",
     "sends": "The anime's AniList id; the video file's name to its CDN.",
     "key": None, "key_url": None, "switch": "WRAPUP_OPENINGS",
     "hosts": ["rs.animethemes.moe", "v.animethemes.moe"],
     "terms_url": 'https://animethemes.moe/about/terms-of-service', "attribution": "Its terms say nothing about apps streaming its videos (no commercial use); hence off by default.", "support_url": 'https://www.patreon.com/AnimeThemes'},
    {"id": "anime-lists", "name": "Anime-Lists & anime-offline-database", "site": "https://github.com/Anime-Lists/anime-lists",
     "logo": "github", "group": "anime",
     "purpose": "Which TVDB, AniDB, AniList and MAL ids are the same anime.",
     "sends": "Nothing: both lists are downloaded whole.",
     "key": None, "key_url": None, "switch": None,
     "hosts": ["raw.githubusercontent.com", "github.com"],
     "terms_url": None, "attribution": 'anime-offline-database is ODbL 1.0 + DbCL 1.0.', "support_url": None},
    # ── music ───────────────────────────────────────────────────────────────
    {"id": "musicbrainz", "name": "MusicBrainz", "site": "https://musicbrainz.org", "logo": "musicbrainz",
     "group": "music",
     "purpose": "Music ids, tags and band members; album art (Cover Art Archive).",
     "sends": "An artist's or album's name as a search, otherwise its MusicBrainz id.",
     "key": None, "key_url": None, "switch": None,
     "hosts": ["musicbrainz.org", "coverartarchive.org"],
     "terms_url": 'https://musicbrainz.org/doc/About/Data_License', "attribution": 'Core data CC0; tags and ratings CC BY-NC-SA 3.0, credit MusicBrainz.', "support_url": 'https://metabrainz.org/donate'},
    {"id": "listenbrainz", "name": "ListenBrainz", "site": "https://listenbrainz.org", "logo": "listenbrainz",
     "group": "music",
     "purpose": "How widely an artist's albums are listened to (curator evidence).",
     "sends": "An artist's MusicBrainz id; your ListenBrainz token.",
     "key": "LISTENBRAINZ_TOKEN", "key_url": "https://listenbrainz.org/settings/", "switch": "",
     "hosts": ["api.listenbrainz.org"], "terms_url": None, "attribution": None, "support_url": 'https://metabrainz.org/donate'},
    {"id": "lastfm", "name": "Last.fm", "site": "https://www.last.fm", "logo": "lastfm", "group": "music",
     "purpose": "Music tags and similar artists; genres of played tracks Spotify does not know.",
     "sends": "Artist, album and track names - for tracks from an imported listening history too; the API key. "
              "Never who listened or when.",
     "key": "LASTFM_API_KEY", "key_url": "https://www.last.fm/api/account/create", "switch": "",
     "hosts": ["ws.audioscrobbler.com"],
     "terms_url": 'https://www.last.fm/api/tos', "attribution": "Credit Last.fm with its logo and a link. Its terms need a Last.fm Pro account, personal non-commercial use, caching only temporarily (50 MB in all), at most 2 requests a second and 50,000 a month, no images, and no AI training.", "support_url": None},
    {"id": "spotify", "name": "Spotify", "site": "https://open.spotify.com", "logo": "spotify", "group": "music",
     "purpose": "Genres of the tracks in an imported Spotify listening history.",
     "sends": "The Spotify ids of tracks and artists from that history; the app's client id and secret. "
              "Never who listened or when.",
     "key": "SPOTIFY_CLIENT_ID", "key_url": "https://developer.spotify.com/dashboard", "switch": "",
     "hosts": ["accounts.spotify.com", "api.spotify.com"],
     "terms_url": 'https://developer.spotify.com/terms', "attribution": "Spotify content shown to people carries Spotify's branding; Curatarr shows none, it reads genres.", "support_url": None},
    {"id": "deezer", "name": "Deezer", "site": "https://www.deezer.com", "logo": "deezer", "group": "music",
     "purpose": "Artist pictures on cards.",
     "sends": "An artist's name or Deezer id.",
     "key": None, "key_url": None, "switch": None,
     "hosts": ["api.deezer.com", "dzcdn.net"],
     "terms_url": 'https://developers.deezer.com/termsofuse', "attribution": 'Private, non-commercial use.', "support_url": None},
    {"id": "discogs", "name": "Discogs data dump", "site": "https://data.discogs.com", "logo": "discogs",
     "group": "music",
     "purpose": "Music styles (sub-genres), looked up offline.",
     "sends": "Nothing: the dump is downloaded whole.",
     "key": None, "key_url": None, "switch": None,
     "hosts": ["data.discogs.com"], "terms_url": None, "attribution": 'The data dumps are CC0.', "support_url": None},
    # ── subtitles ───────────────────────────────────────────────────────────
    {"id": "opensubtitles", "name": "OpenSubtitles", "site": "https://www.opensubtitles.com", "logo": "opensubtitles",
     "group": "subtitles",
     "purpose": "Dialogue lines for the curator when a title has no subtitle file.",
     "sends": "The IMDb id with season and episode, the languages; the API key and, if set, your login.",
     "key": "OPENSUBTITLES_API_KEY", "key_url": "https://www.opensubtitles.com/en/consumers", "switch": "",
     "hosts": ["api.opensubtitles.com"], "terms_url": None, "attribution": "Free API: 5 subtitle downloads a day without an account, 20 with a free one; VIP raises it. Curatarr counts its downloads against OPENSUBTITLES_DAILY_BUDGET and stops first.", "support_url": 'https://www.opensubtitles.com/en/vip'},
    {"id": "artwork", "name": "TheTVDB & fanart.tv artwork", "site": "https://fanart.tv", "logo": None,
     "group": "metadata",
     "purpose": "Posters and pictures your Sonarr and Radarr point to, through Curatarr's image proxy.",
     "sends": "Nothing but the image's address, which Sonarr or Radarr gave.",
     "key": None, "key_url": None, "switch": None,
     "hosts": ["artworks.thetvdb.com", "assets.fanart.tv"],
     "terms_url": None, "attribution": None, "support_url": None},
    # ── accounts and media ──────────────────────────────────────────────────
    {"id": "plex", "name": "plex.tv", "site": "https://www.plex.tv", "logo": "plex", "group": "account",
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
     "logo": None, "group": "system",
     "purpose": "The logos in the setup wizard and on this page, fetched from each service's own website "
                "(src/services/setup_icons.py); none ships with Curatarr.",
     "sends": "Nothing but the request for the page and its icon.",
     "key": None, "key_url": None, "switch": None, "hosts": [],
     "terms_url": None, "attribution": None, "support_url": None},
    {"id": "github", "name": "GitHub", "site": "https://github.com", "logo": "github", "group": "system",
     "purpose": "Whether a newer Curatarr build exists (at most hourly).",
     "sends": "Nothing but the request itself.",
     "key": None, "key_url": None, "switch": "UPDATE_CHECK",
     "hosts": ["api.github.com"], "terms_url": None, "attribution": None, "support_url": None},
    {"id": "ollama", "name": "Ollama registry", "site": "https://ollama.com", "logo": "ollama", "group": "system",
     "purpose": "Whether a model you run has new weights.",
     "sends": "The model's name (e.g. gemma4:31b).",
     "key": None, "key_url": None, "switch": None,
     "hosts": ["registry.ollama.ai"], "terms_url": None, "attribution": None, "support_url": None},
]

GROUPS = ("metadata", "anime", "music", "subtitles", "wrapup", "account", "system")


def by_id(service_id: str) -> dict | None:
    return next((s for s in SERVICES if s["id"] == service_id), None)


def public() -> list:
    """The list as the setup wizard and Settings show it."""
    keep = ("id", "name", "site", "logo", "group", "purpose", "sends", "key", "key_url", "switch",
            "terms_url", "attribution", "support_url")
    return [{k: s.get(k) for k in keep} for s in SERVICES]


def markdown() -> str:
    """docs/EXTERNAL_SERVICES.md, rendered (tests/test_external_services.py
    keeps the file equal to this)."""
    out = ["# External services", "",
           "Every outside service Curatarr talks to, what it is for, and exactly what leaves your",
           "server. Generated from `src/services/external_services.py`, which the setup wizard and",
           "Settings read too; `tests/test_external_services.py` fails when the code reaches a host",
           "this list does not name.", "",
           "What never leaves: who in your household watched or listened, when, how often, ratings,",
           "taste profiles, chats. Your own servers (Plex or Jellyfin, the *arr apps, Ollama, Shoko,",
           "SoulSync) are not listed: they are yours.", ""]
    for g in GROUPS:
        rows = [s for s in SERVICES if s["group"] == g]
        if not rows:
            continue
        out += [f"## {g.capitalize()}", ""]
        for s in rows:
            out.append(f"### [{s['name']}]({s['site']})")
            out.append("")
            out.append(f"- **For:** {s['purpose']}")
            out.append(f"- **Sends:** {s['sends']}")
            if s.get("key"):
                where = f" ([get one]({s['key_url']}))" if s.get("key_url") else ""
                out.append(f"- **Key:** `{s['key']}`{where}")
            else:
                out.append("- **Key:** none")
            sw = s.get("switch")
            out.append("- **Off:** " + (f"leave `{s['key']}` empty" if sw == "" else
                                         f"`{sw}=false`" if sw and sw.isupper() and sw != "MAL_CLIENT_ID" else
                                         "set `MAL_CLIENT_ID` (MyAnimeList's own API replaces it)" if sw == "MAL_CLIENT_ID"
                                         else "no switch"))
            if s.get("attribution"):
                out.append(f"- **Attribution:** {s['attribution']}")
            if s.get("terms_url"):
                out.append(f"- **Terms:** {s['terms_url']}")
            if s.get("support_url"):
                out.append(f"- **Support the project:** {s['support_url']}")
            out.append("")
    return "\n".join(out).rstrip() + "\n"
