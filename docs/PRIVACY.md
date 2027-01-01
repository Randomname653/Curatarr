# Privacy

Curatarr is software you run yourself. This page says what it stores, what
leaves your server, and what I as the project can see: nothing.

**Contents:** [Who is responsible](#who-is-responsible) ·
[What is stored](#what-is-stored-on-your-server) ·
[What leaves](#what-leaves-your-server) ·
[Keys and terms](#keys-accounts-and-terms) ·
[Your household](#members-of-your-household) ·
[Deleting data](#deleting-data) · [Contact](#changes-and-contact)

---

## Who is responsible

The project (the code on GitHub) runs no server, no accounts and no
telemetry. It never receives your data and can't see who uses Curatarr.
**Whoever runs an instance decides what happens to its data**, and is the
one the household asks about it.

The code itself only fetches a few things on its own, none with anything
about you in it beyond your IP address:

- the update check (GitHub),
- the two anime id lists (GitHub) and the Discogs masters and artists dumps,
- with "Lighten API load" on, the MusicBrainz artist and album dumps and four
  IMDb files once a week (data.metabrainz.org, datasets.imdbws.com); off, it is never fetched and the local copy is deleted,
- whether your models have new weights (the Ollama registry, by model name),
- the service logos in the setup wizard, from each service's own site,
- on a PC that lends its card, an hourly `git fetch` of its checkout
  (GitHub) to see whether an update is waiting,
- on Windows, the launchers' package check, which asks PyPI (Python's
  package index) when a package is missing or needs its checksums.

Everything else is a service you switched on. Each one can be switched off
in Settings → Integrations (`DISABLED_SERVICES`), and a service that is off
gets no request at all. The update check sits there too (GitHub, under
System), and `UPDATE_CHECK=false` still works. The exceptions: the
Wrap-Up's anime openings have their own `WRAPUP_OPENINGS`, and plex.tv,
the Ollama registry, the setup logos, the PC's `git fetch` and the
launchers' PyPI check have no switch.

> *TL;DR: you run it, you own it. I never see any of it, and honestly, I
> don't want to see your Linux ISOs.*

## What is stored on your server

Everything lives in `data/` and `.env`, in plain files:

| What | Where | How long |
|---|---|---|
| Watch and listening history, ratings, taste profile, chat | SQLite and ChromaDB in `data/` | until you delete it |
| The sentence of yours a learned rule rests on, quoted from the chat | SQLite in `data/` | until you clear the whole chat |
| Translations of your taste text, the learned rules, the reasons of protected titles and the nanogenre names (your own model makes them) | SQLite in `data/` | until the text changes |
| Your API keys and logins | `.env` | until you change them |
| Each member's plex.tv token, sign-in sessions | SQLite in `data/` | the next sign-in replaces the token |
| Raw answers from outside services | metadata cache | 90 days, then deleted daily |
| TMDB's data in a title's profile and the credits index | metadata cache, SQLite | under six months (TMDB's terms): refreshed after 150 days, unconfirmed credits removed after 180 |
| Curatarr's own profile of each title (your model writes it from those answers) | metadata cache | until its sources change |
| Whether something you said fits a title (your model's yes, partly or no, without the words themselves) | metadata cache | 60 to 90 days, then asked again |
| Library titles as number vectors, made from name, genres and the start of the plot | metadata cache | 60 to 90 days, then made again |
| Last.fm's answers (only if you switched it on) | metadata cache | temporary, 50 MB at most (Last.fm's terms) |
| OpenSubtitles | SQLite | only the figures (words per minute, quiet stretches), never the subtitle file |
| Poster links and plots for the cards, one plot per language in use (TMDB, Deezer) | metadata cache | 14 days, so a restart does not ask again for every card. Links only: the pictures are fetched when shown |
| Pictures for the cards | `data/cache/images/` | up to `IMAGE_CACHE_MAX_MB` (1 GB), oldest first. Deezer pictures are never stored, its terms bar local copies |
| Uploaded Spotify and Netflix histories | `data/imports/` | kept after the import, so a later version can read them again, in one folder per member: a Netflix export with several profiles keeps only the rows of the profiles you assigned, each member's in their own copy. A Spotify file keeps only what the import reads, not the account name, IP address or client of each play, and a Netflix export not the country of each play |
| Logs | `data/logs/` | rotating, 5 MB × 3. Keys and tokens in URLs and query strings are blanked before a line is written. At the default log level, titles and account names can be in them, but not chat messages, memories or the reasons a member gives (lines an older version wrote rotate out) |
| Score log, only with `CURATARR_DEV_DETAILS=1` (off by default) | `data/score_log.db` | until you delete it. The owner's deletion scores once a month and what each recommendation run offered, with IMDb's vote counts for anime, to compare rankings later. Never leaves the server |
| Backups | `data/backups/` | nightly copies of the database and, if there is one, the score log, the last seven. Tokens and sessions are blanked in them. The one exception is the copy made right before a switch between Plex and Jellyfin: it keeps them, so you can switch back, and is deleted 30 days after the switch (or its undo) |

The app encrypts nothing. On Linux and a NAS the database and `.env` are
readable only by the user Curatarr runs as (with `BACKUP_GROUP_READABLE=true`
the backups are readable by its group too). If someone else can reach the
machine, use disk encryption (BitLocker, LUKS).

> *TL;DR: everything sits in `data/` and `.env` on your own disk.*

## What leaves your server

[EXTERNAL_SERVICES.md](EXTERNAL_SERVICES.md) lists every outside service:
what it's for, exactly what it receives and where its key comes from. The
setup wizard and Settings → Integrations show the same list. In short:

- **Titles and artist names** go to the metadata services you have on
  (TMDB, Wikipedia, Wikidata, AniList, MyAnimeList with your own client id,
  MusicBrainz, Deezer, Last.fm only if you switch it on). So they learn
  what your library holds. OMDb, ListenBrainz, OpenSubtitles, fanart.tv and
  AnimeThemes are asked by id only.
- **An imported Spotify history** stays on your server. Its artists get
  their genres from MusicBrainz (and Last.fm, if it's on), by name.
- **An imported Netflix history** stays on your server too. Titles that
  aren't in your library are looked up on TMDB by name, so they can join
  the library once they arrive.
- **Plex:** members sign in through plex.tv. The watchlist button sends the
  title to plex.tv under that member's own account, and the Wrap-Up's
  trailers come from Plex's trailer service, without a token.
- **Jellyfin:** nothing goes outside. Sign-in, watchlist and playlists stay
  on your Jellyfin.

**Never sent:** who in your household watched or listened, when, how often,
their ratings, the taste profile, what anyone typed to the curator, or
anything from the media server's accounts. Prompts go to the Ollama you
point Curatarr at; the project has no hosted model. Your browser only talks
to your server, and pictures come through its image proxy.

> *TL;DR: services may learn which titles you have, never who watched them.*

## Keys, accounts and terms

Every service that needs a key needs **your own**, and its terms bind that
key, not the project. Several allow only private, non-commercial use, and
some restrict AI use or caching. The list says which, with a link to each
service's terms. Services without a key need no account.

> *TL;DR: your keys, your terms. Read them once.*

## Members of your household

Members sign in through your Plex or Jellyfin server. Curatarr keeps what
that server shares (names, ids, plays, ratings) and what members do inside
Curatarr (chat, swipes, picks). Whoever runs the instance can reach that
data. The project can't.

- **Disable** (Settings → Users) switches a member off and ends their
  sessions. What Curatarr stored about them stays, so the account can come
  back as it was.
- **Delete data** next to it deletes everything Curatarr stored about that
  member: history, ratings, taste, chats, memories, picks and protections,
  and the Spotify and Netflix files imported for them. Files imported
  before an install had the per-member folders don't say whose they are
  and stay in `data/imports/*/imported/`. Backups made before still hold
  the member until they are removed: a nightly copy rotates out after
  seven days, the copy made before a Plex/Jellyfin switch 30 days after
  the switch.
  The account stays switched off, and if you switch it on again it starts
  from nothing. Plex or Jellyfin still have their own history and hand the
  plays back with the next sync. Playlists in the member's own server
  account stay there. Admins can't be deleted this way, demote them first.
- **A PC that lends its card** (see [NAS.md](NAS.md#a-pc-that-lends-its-card))
  reports the names of its running programs to your server, so the server
  can tell when someone is gaming. Tell whoever uses that PC.

> *TL;DR: you can see what your household does in Curatarr. Say so.*

## Deleting data

One member: **Delete data** in Settings → Users (above). Everything: stop
Curatarr and delete `data/` and `.env`, and everything it stored is gone. Nothing about you sits anywhere else: the outside services only got
the titles, ids and names listed above, under your own keys.

> *TL;DR: delete the folder, it's gone.*

## Changes and contact

This page and the list change with the code, the history is in git.
Questions and corrections: open an
[issue](https://github.com/Randomname653/Curatarr/issues). Security
problems: [SECURITY.md](../SECURITY.md).

> *TL;DR: changes are in git. Questions go in an issue, security
> problems to SECURITY.md.*
