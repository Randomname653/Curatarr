# External services

Every outside service Curatarr talks to: what it's for, exactly what leaves your server
and how to switch it off. I don't write this page by hand. It's generated from
`src/services/external_services.py`, the same list the setup wizard and Settings read,
and `tests/test_external_services.py` fails when the code reaches a host the list doesn't
name. So the page can't fall behind the code.

**What never leaves:** who in your household watched or listened, when, how often,
ratings, taste profiles, chats. Your own servers (Plex or Jellyfin, the *arr apps,
Ollama, Shoko, SoulSync) aren't listed: they're yours.

**What's on by default:** everything with a switch, except Last.fm and the Wrap-Up's
anime openings (AnimeThemes). Their terms leave too much open, so you switch those on
yourself. No switch at all: plex.tv (Plex sign-in needs it), the service logos in the
setup and the Ollama registry. Everything with a switch is in Settings → Integrations.

**Contents:** [At a glance](#at-a-glance) · [Metadata](#metadata) · [Anime](#anime) · [Music](#music) · [Subtitles](#subtitles) · [Wrap-Up](#wrap-up) · [Sign-in](#sign-in) · [Curatarr itself](#curatarr-itself) · [For your firewall](#for-your-firewall)

> *TL;DR: titles, ids and names go out. Who watched what never does.*

---

## At a glance

| Service | What leaves | Key | Off |
|---|---|---|---|
| [TMDB](https://www.themoviedb.org) | A title and its year when searching, otherwise the TMDB/TVDB/IMDb id; the API key. | `TMDB_API_KEY` | switch |
| [OMDb](https://www.omdbapi.com) | The IMDb id; the API key. | `OMDB_API_KEY` | switch |
| [IMDb datasets](https://developer.imdb.com/non-commercial-datasets/) | Nothing: the ratings file is downloaded whole. | none | switch |
| [Wikipedia & Wikidata](https://www.wikipedia.org) | A title with its year as a search, the IMDb id, an artist's MusicBrainz id, or the Wikidata ids of artists and albums. | none | switch |
| [IMDb datasets (details)](https://developer.imdb.com/non-commercial-datasets/) | Nothing: four IMDb files are downloaded whole, once a week (about 1.5 GB). | none | `LIGHTEN_API_LOAD`, off by default |
| [TheTVDB & fanart.tv artwork](https://fanart.tv) | Nothing but the image's address, which Sonarr or Radarr gave. | none | switch |
| [AniList](https://anilist.co) | An anime's title as a search, otherwise its AniList id. | none | switch |
| [MyAnimeList](https://myanimelist.net) | An anime's title as a search, otherwise its MAL id; your own client id. | `MAL_CLIENT_ID` | switch |
| [Anime-Lists & anime-offline-database](https://github.com/Anime-Lists/anime-lists) | Nothing: both lists are downloaded whole. | none | switch |
| [MusicBrainz](https://musicbrainz.org) | An artist's or album's name as a search, otherwise its MusicBrainz id. | none | switch |
| [ListenBrainz](https://listenbrainz.org) | An artist's MusicBrainz id; your ListenBrainz token. | `LISTENBRAINZ_TOKEN` | switch |
| [Last.fm](https://www.last.fm) | Artist, album and track names - for tracks from an imported listening history too; the API key. Never who listened or when. | `LASTFM_API_KEY` | switch, off by default |
| [Deezer](https://www.deezer.com) | An artist's name or Deezer id. | none | switch |
| [Discogs data dump](https://data.discogs.com) | Nothing: the masters and artists dumps are downloaded whole, once a month (about 1.1 GB). | none | switch |
| [MusicBrainz data dump](https://data.metabrainz.org/pub/musicbrainz/data/json-dumps/) | Nothing: the artist and album dumps are downloaded whole, once a week (about 3.1 GB). | none | `LIGHTEN_API_LOAD`, off by default |
| [OpenSubtitles](https://www.opensubtitles.com) | The IMDb id with season and episode, the languages; Curatarr's app key and your own OpenSubtitles login. | `OPENSUBTITLES_USERNAME` | switch |
| [AnimeThemes](https://animethemes.moe) | The anime's AniList id; the video file's name to its CDN. | none | `WRAPUP_OPENINGS`, off by default |
| [fanart.tv](https://fanart.tv) | The artist's MusicBrainz id, a series' TheTVDB id or a film's TMDB id; your fanart.tv key (personal or project), in a header. | `FANART_API_KEY` | switch |
| [plex.tv](https://www.plex.tv) | The member's plex.tv token; a title when searching the watchlist. Trailers: a range request to the trailer service's CDN, without any token. | none | no switch |
| [Service logos (setup only)](https://github.com/Randomname653/curatarr) | Nothing but the request for the page and its icon. | none | no switch |
| [GitHub](https://github.com) | Nothing but the request itself. | none | switch |
| [Ollama registry](https://ollama.com) | The model's name (e.g. gemma4:31b). | none | no switch |

> *TL;DR: one table, every outside call. The details are below.*

---

## Metadata

### [TMDB](https://www.themoviedb.org)

- **For:** Movie and series metadata, posters, credits, reviews; scene stills in the Wrap-Up.
- **Sends:** A title and its year when searching, otherwise the TMDB/TVDB/IMDb id; the API key.
- **Key:** `TMDB_API_KEY` ([get one](https://www.themoviedb.org/settings/api))
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Kept:** Answers at most 6 months: refreshed before then, as TMDB's terms ask.
- **Hosts:** `api.themoviedb.org`, `image.tmdb.org`
- **Attribution:** This product uses the TMDB API but is not endorsed or certified by TMDB. (TMDB's terms ask for this notice and its logo, limit caching to 6 months, bar derivatives and AI use of TMDB content, and treat a chatbot over it as commercial: your own key, your own terms. Where OMDb has a plot, the curator reads that one.)
- **Terms:** https://www.themoviedb.org/api-terms-of-use

### [OMDb](https://www.omdbapi.com)

- **For:** IMDb rating, awards, Rotten Tomatoes and Metascore; the plot the curator reads first.
- **Sends:** The IMDb id; the API key.
- **Key:** `OMDB_API_KEY` ([get one](https://www.omdbapi.com/apikey.aspx))
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Kept:** Answers 90 days; the title's profile until its sources change.
- **Hosts:** `www.omdbapi.com`
- **Attribution:** Content CC BY-NC 4.0 (credit OMDb, keep it non-commercial); not affiliated with IMDb.
- **Terms:** https://www.omdbapi.com/legal.htm
- **Support the project:** https://www.patreon.com/join/omdb

### [IMDb datasets](https://developer.imdb.com/non-commercial-datasets/)

- **For:** Every title's IMDb rating and vote count, niche ones included: how many people rated it.
- **Sends:** Nothing: the ratings file is downloaded whole.
- **Key:** none
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Kept:** The local copy, refreshed weekly; switched off, the copy on disk stays in use.
- **Hosts:** `datasets.imdbws.com`
- **Attribution:** Information courtesy of IMDb (https://www.imdb.com). Used with permission. Personal and non-commercial use only; each install keeps its own copy and never passes it on.
- **Terms:** https://developer.imdb.com/non-commercial-datasets/

### [Wikipedia & Wikidata](https://www.wikipedia.org)

- **For:** What a title is known for (the curator's significance evidence); ids and studios; an artist's genres and the Wikipedia intro; the awards, notable works, labels and influences of artists and albums; the winners of Crunchyroll's two main prizes.
- **Sends:** A title with its year as a search, the IMDb id, an artist's MusicBrainz id, or the Wikidata ids of artists and albums.
- **Key:** none
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Hosts:** `en.wikipedia.org`, `www.wikidata.org`, `query-next.wikidata.org`
- **Attribution:** Wikipedia text is CC BY-SA 4.0 (credit with a link to the article); Wikidata is CC0.
- **Terms:** https://en.wikipedia.org/wiki/Wikipedia:Reusing_Wikipedia_content
- **Support the project:** https://donate.wikimedia.org/

### [IMDb datasets (details)](https://developer.imdb.com/non-commercial-datasets/)

- **For:** Lighten API load: IMDb's own files for the library's titles: the crew behind the look and sound, the cast with their roles, years on air, each season's rating.
- **Sends:** Nothing: four IMDb files are downloaded whole, once a week (about 1.5 GB).
- **Key:** none
- **Off:** `LIGHTEN_API_LOAD=false`
- **Kept:** Rebuilt weekly with only the library's titles; deleted when switched off.
- **Hosts:** `datasets.imdbws.com`
- **Attribution:** Information courtesy of IMDb (https://www.imdb.com). Used with permission, for personal and non-commercial use.
- **Terms:** https://developer.imdb.com/non-commercial-datasets/

### [TheTVDB & fanart.tv artwork](https://fanart.tv)

- **For:** Posters and pictures your Sonarr and Radarr point to, through Curatarr's image proxy.
- **Sends:** Nothing but the image's address, which Sonarr or Radarr gave.
- **Key:** none
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Hosts:** `artworks.thetvdb.com`, `assets.fanart.tv`

> *TL;DR: films and series go out as titles and ids, nothing about who watched them.*

---

## Anime

### [AniList](https://anilist.co)

- **For:** Anime metadata and the anime id spine; characters in the Wrap-Up.
- **Sends:** An anime's title as a search, otherwise its AniList id.
- **Key:** none
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Hosts:** `graphql.anilist.co`, `s4.anilist.co`
- **Attribution:** No notice required; non-commercial use.
- **Terms:** https://docs.anilist.co/guide/terms-of-use

### [MyAnimeList](https://myanimelist.net)

- **For:** Scores, rank, popularity and the content rating; genres and studios where AniList has none; the synopsis only when no other source has a text.
- **Sends:** An anime's title as a search, otherwise its MAL id; your own client id.
- **Key:** `MAL_CLIENT_ID` ([get one](https://myanimelist.net/apiconfig))
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Kept:** Answers 90 days; scores in the title's profile until its sources change.
- **Hosts:** `api.myanimelist.net`
- **Attribution:** Its API agreement: one client id per application, never shared; no altering MyAnimeList's content (so its synopsis is a last resort); a privacy policy (docs/PRIVACY.md); tell MyAnimeList when you publish an application.
- **Terms:** https://myanimelist.net/static/apiagreement.html

### [Anime-Lists & anime-offline-database](https://github.com/Anime-Lists/anime-lists)

- **For:** Which TVDB, AniDB, AniList and MAL ids are the same anime.
- **Sends:** Nothing: both lists are downloaded whole.
- **Key:** none
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Kept:** The local copies, refreshed weekly; switched off, the copy on disk stays in use.
- **Hosts:** `raw.githubusercontent.com`, `github.com`
- **Attribution:** Contains information from anime-offline-database (manami-project, continued by cedya77), made available under the ODbL 1.0; its contents under the DbCL 1.0.

> *TL;DR: titles and ids again, plus two lists downloaded whole.*

---

## Music

### [MusicBrainz](https://musicbrainz.org)

- **For:** Music ids, genres and band members; album art (Cover Art Archive).
- **Sends:** An artist's or album's name as a search, otherwise its MusicBrainz id.
- **Key:** none
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Hosts:** `musicbrainz.org`, `coverartarchive.org`
- **Attribution:** Core data CC0; tags and ratings CC BY-NC-SA 3.0, credit MusicBrainz.
- **Terms:** https://musicbrainz.org/doc/About/Data_License
- **Support the project:** https://metabrainz.org/donate

### [ListenBrainz](https://listenbrainz.org)

- **For:** How widely an artist's albums are listened to (curator evidence).
- **Sends:** An artist's MusicBrainz id; your ListenBrainz token.
- **Key:** `LISTENBRAINZ_TOKEN` ([get one](https://listenbrainz.org/settings/))
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Hosts:** `api.listenbrainz.org`
- **Support the project:** https://metabrainz.org/donate

### [Last.fm](https://www.last.fm)

- **For:** Off unless you switch it on: music tags and similar artists, and genres MusicBrainz has none for.
- **Sends:** Artist, album and track names - for tracks from an imported listening history too; the API key. Never who listened or when.
- **Key:** `LASTFM_API_KEY` ([get one](https://www.last.fm/api/account/create))
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`), off until you switch it on
- **Kept:** Answers temporarily; at most 2 requests a second and a monthly budget (LASTFM_MONTHLY_BUDGET).
- **Hosts:** `ws.audioscrobbler.com`
- **Attribution:** Powered by AudioScrobbler and Last.fm (credit with a link back). Its terms (2026) need an active Last.fm Pro account, allow personal non-commercial use only, a temporary cache of at most 50 MB with no permanent copy, no images, at most 2 requests a second and 50,000 a month, no AI training, and deleting what was kept when you stop. Hence off by default.
- **Terms:** https://www.last.fm/api/tos

### [Deezer](https://www.deezer.com)

- **For:** Artist pictures on cards, for artists your library has none for.
- **Sends:** An artist's name or Deezer id.
- **Key:** none
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Kept:** Nothing: pictures pass through, never stored, not kept by the browser.
- **Hosts:** `api.deezer.com`, `dzcdn.net`
- **Attribution:** Its terms (27 October 2026): private non-commercial use, no local copy of any content, no use with AI systems; Curatarr shows its pictures and never gives them to the curator.
- **Terms:** https://developers.deezer.com/termsofuse

### [Discogs data dump](https://data.discogs.com)

- **For:** Music styles (sub-genres) and artist profiles (bio, projects, line-up), looked up offline.
- **Sends:** Nothing: the masters and artists dumps are downloaded whole, once a month (about 1.1 GB).
- **Key:** none
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Hosts:** `data.discogs.com`
- **Attribution:** The data dumps are CC0.

### [MusicBrainz data dump](https://data.metabrainz.org/pub/musicbrainz/data/json-dumps/)

- **For:** Lighten API load: artists and their albums looked up on this machine (genres, tags, ratings, members, discography, links) instead of one MusicBrainz request a second.
- **Sends:** Nothing: the artist and album dumps are downloaded whole, once a week (about 3.1 GB).
- **Key:** none
- **Off:** `LIGHTEN_API_LOAD=false`
- **Kept:** Rebuilt weekly with only the library's artists and their albums; deleted when switched off.
- **Hosts:** `data.metabrainz.org`
- **Attribution:** Core data CC0; tags and ratings CC BY-NC-SA 3.0, credit MusicBrainz.
- **Terms:** https://musicbrainz.org/doc/About/Data_License
- **Support the project:** https://metabrainz.org/donate

> *TL;DR: artist and album names or ids. Last.fm stays off until you pay for it.*

---

## Subtitles

### [OpenSubtitles](https://www.opensubtitles.com)

- **For:** Dialogue lines for the curator when a title has no subtitle file.
- **Sends:** The IMDb id with season and episode, the languages; Curatarr's app key and your own OpenSubtitles login.
- **Key:** `OPENSUBTITLES_USERNAME` ([get one](https://www.opensubtitles.com))
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Kept:** The figures (words per minute, quiet stretches), not the subtitle file.
- **Hosts:** `api.opensubtitles.com`
- **Attribution:** Data sourced from OpenSubtitles.com — not affiliated with or endorsed by OpenSubtitles. One app key for Curatarr (their rule); each user signs in with their own account and downloads on its quota (20 a day free, more with VIP). Curatarr counts against OPENSUBTITLES_DAILY_BUDGET and stops first. No training on subtitles.
- **Terms:** https://opensubtitles.stoplight.io/docs/opensubtitles-api/f43c0749230b3-terms-of-use-for-integrators
- **Support the project:** https://www.opensubtitles.com/en/vip

> *TL;DR: OpenSubtitles hands over the dialogue, Curatarr keeps the numbers and bins the file.*

---

## Wrap-Up

### [AnimeThemes](https://animethemes.moe)

- **For:** An anime's opening, played on its slide in the Wrap-Up story.
- **Sends:** The anime's AniList id; the video file's name to its CDN.
- **Key:** none
- **Off:** `WRAPUP_OPENINGS=false`
- **Hosts:** `rs.animethemes.moe`, `v.animethemes.moe`
- **Attribution:** Its terms say nothing about apps streaming its videos (no commercial use); hence off by default.
- **Terms:** https://animethemes.moe/about/terms-of-service
- **Support the project:** https://www.patreon.com/AnimeThemes

### [fanart.tv](https://fanart.tv)

- **For:** The Wrap-Up's pictures: an artist's wide background and logo; a series' or film's logo and background; a series' characters as drawn.
- **Sends:** The artist's MusicBrainz id, a series' TheTVDB id or a film's TMDB id; your fanart.tv key (personal or project), in a header.
- **Key:** `FANART_API_KEY` ([get one](https://fanart.tv/get-an-api-key/))
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`)
- **Kept:** The image addresses a week, in memory; the pictures in the image cache like every poster.
- **Hosts:** `webservice.fanart.tv`, `assets.fanart.tv`
- **Attribution:** Its terms ask no notice. The images' copyright stays with their owners: shown only on the household's own screens, never in a shared slide picture (those carry text only).

> *TL;DR: pictures and openings for the story, the openings only if you switch them on.*

---

## Sign-in

### [plex.tv](https://www.plex.tv)

- **For:** Plex sign-in for every member, finding your server, adding to a member's watchlist; trailers in the Wrap-Up (from Plex's trailer service).
- **Sends:** The member's plex.tv token; a title when searching the watchlist. Trailers: a range request to the trailer service's CDN, without any token.
- **Key:** none
- **Off:** no switch
- **Hosts:** `plex.tv`, `app.plex.tv`, `clients.plex.tv`, `discover.provider.plex.tv`, `video.internetvideoarchive.net`, `cloudfront.net`

> *TL;DR: signing in with Plex needs plex.tv. No way around that one.*

---

## Curatarr itself

### [Service logos (setup only)](https://github.com/Randomname653/curatarr)

- **For:** The logos in the setup wizard and on this page, fetched from each service's own website (src/services/setup_icons.py); none ships with Curatarr.
- **Sends:** Nothing but the request for the page and its icon.
- **Key:** none
- **Off:** no switch

### [GitHub](https://github.com)

- **For:** Whether a newer Curatarr build exists (at most hourly).
- **Sends:** Nothing but the request itself.
- **Key:** none
- **Off:** its switch in Settings → Integrations (`DISABLED_SERVICES`), or `UPDATE_CHECK=false`
- **Hosts:** `api.github.com`

### [Ollama registry](https://ollama.com)

- **For:** Whether a model you run has new weights.
- **Sends:** The model's name (e.g. gemma4:31b).
- **Key:** none
- **Off:** no switch
- **Hosts:** `registry.ollama.ai`

> *TL;DR: it asks whether there's a newer Curatarr or newer model weights, and the setup shows a few logos. That's it.*

---

## For your firewall

Every host the app reaches, from the same list. Block one and only the service behind it
stops; the rest keeps working. The service logos in the setup come from each service's
own website, so they have no fixed host. Outside the app itself: the Windows launchers
ask PyPI for missing packages, and a PC that lends its card fetches its checkout from
GitHub (see [PRIVACY.md](PRIVACY.md)).

- `api.deezer.com`
- `api.github.com`
- `api.listenbrainz.org`
- `api.myanimelist.net`
- `api.opensubtitles.com`
- `api.themoviedb.org`
- `app.plex.tv`
- `artworks.thetvdb.com`
- `assets.fanart.tv`
- `clients.plex.tv`
- `cloudfront.net`
- `coverartarchive.org`
- `data.discogs.com`
- `data.metabrainz.org`
- `datasets.imdbws.com`
- `discover.provider.plex.tv`
- `dzcdn.net`
- `en.wikipedia.org`
- `github.com`
- `graphql.anilist.co`
- `image.tmdb.org`
- `musicbrainz.org`
- `plex.tv`
- `query-next.wikidata.org`
- `raw.githubusercontent.com`
- `registry.ollama.ai`
- `rs.animethemes.moe`
- `s4.anilist.co`
- `v.animethemes.moe`
- `video.internetvideoarchive.net`
- `webservice.fanart.tv`
- `ws.audioscrobbler.com`
- `www.omdbapi.com`
- `www.wikidata.org`

> *TL;DR: allow these and Curatarr has everything it needs. Block them and I could have left the switch out.*
