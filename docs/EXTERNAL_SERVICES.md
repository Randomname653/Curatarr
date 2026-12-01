# External services

Every outside service Curatarr talks to, what it is for, and exactly what leaves your
server. Generated from `src/services/external_services.py`, which the setup wizard and
Settings read too; `tests/test_external_services.py` fails when the code reaches a host
this list does not name.

What never leaves: who in your household watched or listened, when, how often, ratings,
taste profiles, chats. Your own servers (Plex or Jellyfin, the *arr apps, Ollama, Shoko,
SoulSync) are not listed: they are yours.

## Metadata

### [TMDB](https://www.themoviedb.org)

- **For:** Movie and series metadata, posters, credits, reviews; scene stills in the Wrap-Up.
- **Sends:** A title and its year when searching, otherwise the TMDB/TVDB/IMDb id; the API key.
- **Key:** `TMDB_API_KEY` ([get one](https://www.themoviedb.org/settings/api))
- **Off:** leave `TMDB_API_KEY` empty
- **Attribution:** This product uses the TMDB API but is not endorsed or certified by TMDB. (TMDB's terms ask for this notice and its logo. They also limit caching to 6 months, bar derivatives and AI use of TMDB content, and treat a chatbot over it as commercial: your own key, your own terms.)
- **Terms:** https://www.themoviedb.org/api-terms-of-use

### [OMDb](https://www.omdbapi.com)

- **For:** IMDb rating, awards, Rotten Tomatoes and Metascore.
- **Sends:** The IMDb id; the API key.
- **Key:** `OMDB_API_KEY` ([get one](https://www.omdbapi.com/apikey.aspx))
- **Off:** leave `OMDB_API_KEY` empty
- **Attribution:** Content CC BY-NC 4.0 (credit OMDb, keep it non-commercial); not affiliated with IMDb.
- **Terms:** https://www.omdbapi.com/legal.htm
- **Support the project:** https://www.patreon.com/join/omdb

### [Wikipedia & Wikidata](https://www.wikipedia.org)

- **For:** What a title is known for (the curator's significance evidence); ids and studios.
- **Sends:** A title with its year as a search, or the IMDb id.
- **Key:** none
- **Off:** no switch
- **Attribution:** Wikipedia text is CC BY-SA 4.0 (credit with a link to the article); Wikidata is CC0.
- **Terms:** https://en.wikipedia.org/wiki/Wikipedia:Reusing_Wikipedia_content
- **Support the project:** https://donate.wikimedia.org/

### [TheTVDB & fanart.tv artwork](https://fanart.tv)

- **For:** Posters and pictures your Sonarr and Radarr point to, through Curatarr's image proxy.
- **Sends:** Nothing but the image's address, which Sonarr or Radarr gave.
- **Key:** none
- **Off:** no switch

## Anime

### [AniList](https://anilist.co)

- **For:** Anime metadata and the anime id spine; characters in the Wrap-Up.
- **Sends:** An anime's title as a search, otherwise its AniList id.
- **Key:** none
- **Off:** no switch
- **Attribution:** No notice required; non-commercial use.
- **Terms:** https://anilist.gitbook.io/anilist-apiv2-docs/docs/guide/terms-of-use

### [Jikan (MyAnimeList)](https://jikan.moe)

- **For:** MyAnimeList scores and genres when no MAL client id is set.
- **Sends:** An anime's title as a search, otherwise its MAL id.
- **Key:** none
- **Off:** set `MAL_CLIENT_ID` (MyAnimeList's own API replaces it)
- **Attribution:** Unofficial MyAnimeList API (MIT); MyAnimeList's terms apply.
- **Support the project:** https://www.patreon.com/jikan

### [MyAnimeList](https://myanimelist.net)

- **For:** Official MyAnimeList scores and genres (instead of Jikan).
- **Sends:** An anime's title as a search, otherwise its MAL id; the client id.
- **Key:** `MAL_CLIENT_ID` ([get one](https://myanimelist.net/apiconfig))
- **Off:** leave `MAL_CLIENT_ID` empty
- **Attribution:** Credit MyAnimeList as the source; non-commercial use.
- **Terms:** https://myanimelist.net/static/apiagreement.html

### [Anime-Lists & anime-offline-database](https://github.com/Anime-Lists/anime-lists)

- **For:** Which TVDB, AniDB, AniList and MAL ids are the same anime.
- **Sends:** Nothing: both lists are downloaded whole.
- **Key:** none
- **Off:** no switch
- **Attribution:** anime-offline-database is ODbL 1.0 + DbCL 1.0.

## Music

### [MusicBrainz](https://musicbrainz.org)

- **For:** Music ids, tags and band members; album art (Cover Art Archive).
- **Sends:** An artist's or album's name as a search, otherwise its MusicBrainz id.
- **Key:** none
- **Off:** no switch
- **Attribution:** Core data CC0; tags and ratings CC BY-NC-SA 3.0, credit MusicBrainz.
- **Terms:** https://musicbrainz.org/doc/About/Data_License
- **Support the project:** https://metabrainz.org/donate

### [ListenBrainz](https://listenbrainz.org)

- **For:** How widely an artist's albums are listened to (curator evidence).
- **Sends:** An artist's MusicBrainz id; your ListenBrainz token.
- **Key:** `LISTENBRAINZ_TOKEN` ([get one](https://listenbrainz.org/settings/))
- **Off:** leave `LISTENBRAINZ_TOKEN` empty
- **Support the project:** https://metabrainz.org/donate

### [Last.fm](https://www.last.fm)

- **For:** Music tags and similar artists; genres of played tracks Spotify does not know.
- **Sends:** Artist, album and track names - for tracks from an imported listening history too; the API key. Never who listened or when.
- **Key:** `LASTFM_API_KEY` ([get one](https://www.last.fm/api/account/create))
- **Off:** leave `LASTFM_API_KEY` empty
- **Attribution:** Credit Last.fm with its logo and a link. Its terms need a Last.fm Pro account, personal non-commercial use, caching only temporarily (50 MB in all), at most 2 requests a second and 50,000 a month, no images, and no AI training.
- **Terms:** https://www.last.fm/api/tos

### [Spotify](https://open.spotify.com)

- **For:** Genres of the tracks in an imported Spotify listening history.
- **Sends:** The Spotify ids of tracks and artists from that history; the app's client id and secret. Never who listened or when.
- **Key:** `SPOTIFY_CLIENT_ID` ([get one](https://developer.spotify.com/dashboard))
- **Off:** leave `SPOTIFY_CLIENT_ID` empty
- **Attribution:** Spotify content shown to people carries Spotify's branding; Curatarr shows none, it reads genres.
- **Terms:** https://developer.spotify.com/terms

### [Deezer](https://www.deezer.com)

- **For:** Artist pictures on cards.
- **Sends:** An artist's name or Deezer id.
- **Key:** none
- **Off:** no switch
- **Attribution:** Private, non-commercial use.
- **Terms:** https://developers.deezer.com/termsofuse

### [Discogs data dump](https://data.discogs.com)

- **For:** Music styles (sub-genres), looked up offline.
- **Sends:** Nothing: the dump is downloaded whole.
- **Key:** none
- **Off:** no switch
- **Attribution:** The data dumps are CC0.

## Subtitles

### [OpenSubtitles](https://www.opensubtitles.com)

- **For:** Dialogue lines for the curator when a title has no subtitle file.
- **Sends:** The IMDb id with season and episode, the languages; the API key and, if set, your login.
- **Key:** `OPENSUBTITLES_API_KEY` ([get one](https://www.opensubtitles.com/en/consumers))
- **Off:** leave `OPENSUBTITLES_API_KEY` empty
- **Attribution:** Free API: 5 subtitle downloads a day without an account, 20 with a free one; VIP raises it. Curatarr counts its downloads against OPENSUBTITLES_DAILY_BUDGET and stops first.
- **Support the project:** https://www.opensubtitles.com/en/vip

## Wrapup

### [AnimeThemes](https://animethemes.moe)

- **For:** An anime's opening, played on its slide in the Wrap-Up story.
- **Sends:** The anime's AniList id; the video file's name to its CDN.
- **Key:** none
- **Off:** `WRAPUP_OPENINGS=false`
- **Attribution:** Its terms say nothing about apps streaming its videos (no commercial use); hence off by default.
- **Terms:** https://animethemes.moe/about/terms-of-service
- **Support the project:** https://www.patreon.com/AnimeThemes

## Account

### [plex.tv](https://www.plex.tv)

- **For:** Plex sign-in for every member, finding your server, adding to a member's watchlist; trailers in the Wrap-Up (from Plex's trailer service).
- **Sends:** The member's plex.tv token; a title when searching the watchlist. Trailers: a range request to the trailer service's CDN, without any token.
- **Key:** none
- **Off:** no switch

## System

### [Service logos (setup only)](https://github.com/Randomname653/curatarr)

- **For:** The logos in the setup wizard and on this page, fetched from each service's own website (src/services/setup_icons.py); none ships with Curatarr.
- **Sends:** Nothing but the request for the page and its icon.
- **Key:** none
- **Off:** no switch

### [GitHub](https://github.com)

- **For:** Whether a newer Curatarr build exists (at most hourly).
- **Sends:** Nothing but the request itself.
- **Key:** none
- **Off:** `UPDATE_CHECK=false`

### [Ollama registry](https://ollama.com)

- **For:** Whether a model you run has new weights.
- **Sends:** The model's name (e.g. gemma4:31b).
- **Key:** none
- **Off:** no switch
