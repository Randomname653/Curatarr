# Privacy

Curatarr is software you run yourself. This page says what it stores, what
leaves your server, and what the project itself can see (nothing).

## Who is responsible

The project (the code on GitHub) runs no server, no accounts and no
telemetry: it never receives your data, and it cannot see who uses
Curatarr. **You, the person who runs an instance, decide what happens to
that instance's data** and are the one to ask members of your household
about it.

The only contacts the project's own code makes are anonymous downloads from
GitHub (the update check and two anime id lists, below). They carry your IP
address and nothing else. Each outside service can be switched off in
Settings → Integrations (`DISABLED_SERVICES`); a service that is off gets no
request at all.

## What is stored on your server

Everything lives under `data/` (and your tokens in `.env`), in plain files:

| What | Where | How long |
|---|---|---|
| Watch and listening history, ratings, taste profile, chat | SQLite and ChromaDB in `data/` | until you delete it |
| Sign-in tokens, API keys | `.env` | until you change them |
| Raw answers from outside services | metadata cache | 90 days, then deleted daily |
| TMDB's data in a title's profile and the credits index | metadata cache, SQLite | under six months (TMDB's terms): refreshed after 150 days, unconfirmed credits removed after 180 |
| Curatarr's own profile of each title (written by your local model from those answers) | metadata cache | until its sources change |
| Pictures for the cards | `data/cache/images/` | up to `IMAGE_CACHE_MAX_MB` (1 GB), oldest first; Deezer pictures are never stored (its terms bar local copies) |
| Logs | `data/logs/` | rotating, 5 MB × 3; API keys are scrubbed before a line is written |
| Backups | `data/backups/` | nightly copies, rotated; they hold no tokens |

Nothing is encrypted by the app. Use disk encryption (BitLocker, LUKS) if
someone else can reach the machine.

## What leaves your server

Every outside service, what it is for, exactly what it receives and where
its key comes from is in [EXTERNAL_SERVICES.md](EXTERNAL_SERVICES.md); the
setup wizard and Settings → Integrations show the same list. In short:

- **Titles and artist names** go to the metadata services that are on
  (TMDB, OMDb, AniList, MyAnimeList with your own client id, Wikipedia,
  Wikidata, MusicBrainz, Deezer; Last.fm only if you switch it on), so they
  learn what your library holds. OMDb, OpenSubtitles and ListenBrainz are
  asked by id only.
- **An imported Spotify listening history** stays on your server: nothing
  of it goes to Spotify. Its artists get their genres from MusicBrainz (and
  from Last.fm if you switched that on).
- **Plex:** the "add to watchlist" button sends the title to plex.tv under
  that member's own account.
- **Models:** the update check asks the Ollama registry about the names of
  the models you run.

**Never sent:** who in your household watched or listened, when, how often,
their ratings, the taste profile, what anyone typed to the curator, or
anything from the media server's user accounts. Prompts go to your own
Ollama, never to a hosted model. Your browser talks only to your server;
pictures come through its image proxy.

## Keys, accounts and terms

Each outside service that needs a key needs **your own**, and its terms bind
that key, not the project. Several limit use to private, non-commercial
installs and some restrict AI use or caching; the list says which, with a
link to each service's terms. Services that need no key take no account.

## Members of your household

Members sign in through your Plex or Jellyfin server. Curatarr keeps what
that server shares (names, ids, plays, ratings) and what members do inside
Curatarr (chat, swipes, picks). Whoever runs the instance can reach
that data; the project cannot.

## Deleting data

Stop Curatarr and delete `data/` (and `.env`) to remove everything it
stored. Nothing about you sits anywhere else: the outside services only ever
received the titles, ids and names listed above, under your own keys.

## Changes and contact

This page and the list change with the code; the history is in git. Questions
and corrections: open an issue at
<https://github.com/Randomname653/Curatarr/issues>. Security problems:
[SECURITY.md](../SECURITY.md).
