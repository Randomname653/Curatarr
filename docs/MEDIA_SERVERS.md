# Media servers: what works where

Curatarr runs on **one** media server at a time: Plex or Jellyfin today,
Emby planned. You can switch between Plex and Jellyfin both ways under
Settings → Media server → **Move to Jellyfin** (or **Move to Plex**), and
the history comes along. This page says what every server gets, what each
one adds or lacks, and which optional plugins close a gap.

_Last checked: 2026-11-08, against Plex Media Server and Jellyfin 12.4. The
Jellyfin test server ran without plugins first, then with them, to see what
it takes to get everything on Jellyfin too._

**Contents:** [At a glance](#at-a-glance) · [Choosing](#choosing) ·
[The same everywhere](#the-same-everywhere) · [Plex](#plex) ·
[Jellyfin](#jellyfin) · [Emby](#emby-planned)

---

## At a glance

| | Plex | Jellyfin | Emby (planned) |
|---|---|---|---|
| Members sign in with | their Plex account | Quick Connect, or name and password | name and password |
| Every play with its time | yes | yes while Curatarr runs; for the time it was off, with Playback Reporting | like Jellyfin |
| The device of each play | yes | while Curatarr runs; for the time it was off, with Playback Reporting or Webhook | like Jellyfin |
| What's playing right now | no, Curatarr checks every few minutes | yes, within a minute | yes |
| Ratings | stars (Plexamp too) | likes and favourites, no stars | not decided |
| Watchlist | Plex's own | a playlist "Curatarr Watchlist" per member | not decided |
| Music moods | Plex's moods and styles | genres and tags only | not decided |
| Collections on the home screen | yes, for the whole household | no, they sit in the Collections view | each member adds the row once by hand |

> *TL;DR: Plex knows more about the past, Jellyfin more about right now.*

## Choosing

- **Plex** if you want the complete history without any extras, and
  collections on everyone's home screen.
- **Jellyfin** if you want open source and the live view. Without plugins
  you only lose the device of plays made while Curatarr was off, and the
  time of repeat plays if it stays off for more than about two weeks.
  Playback Reporting brings both back.

> *TL;DR: use what you already run. Switching later works.*

## The same everywhere

The curator doesn't care about the server. On any of them you get:

- enrichment from TMDB, OMDb, AniList, MusicBrainz, Last.fm, Wikipedia and
  Wikidata, the taste vectors, the search and the chat,
- deletion proposals with the curator's verdicts, carried out through
  Radarr, Sonarr and Lidarr (music from the server's own index is deleted
  on the server),
- the Wrap-Up for every member of the household,
- per-member "Curatarr Recommended" playlists (movies, shows, anime,
  music) and a Wrap-Up playlist, each in the member's own account,
- the curator's themed collections, rotated every week and edited in place
  (a shelf keeps its spot, only its name and titles change),
- sign-in for every member with their own server account, and a household
  that only sees what the server shares with it.

> *TL;DR: the curator is the same everywhere. Only the server's side
> differs.*

## Plex

Everything above, plus:

| Feature | Notes |
|---|---|
| One event per play | Plex keeps every play with its time, device and account, so plays while Curatarr was off arrive complete with the next sync. |
| Star ratings | Plexamp stars feed the music taste. |
| Watchlist | Plex's own Discover watchlist. |
| Music moods and styles | Plex's tags feed the Wrap-Up's moods by time of day. |
| Collections on the home screen | `COLLECTIONS_ON_HOME`: `all` (the owner's home and everyone else's), `owner`, or `off`. |

Limits:

- **No live view.** Curatarr shows no "now playing" for Plex. It looks at
  Plex's sessions every 5 minutes while something played in the last hour
  (every 15 otherwise, `PLEX_SESSION_POLL_S`) and fetches a play's history
  a few minutes after it ends.
- **Collections are for the whole household.** Plex shows a collection on
  the owner's home and on "everyone else's" home, never per account. That's
  why personal picks live in each member's playlists.
- **Plex Pass isn't needed.** Without it you miss moods per song (they come
  from Plex's sonic analysis, a Plex Pass feature; artist and album moods
  stay), Plex's own cinema trailers in the Wrap-Up (your local trailers
  still play) and lyrics from LyricFind. Curatarr doesn't use Plex's
  webhooks, so nothing else depends on it.

> *TL;DR: Plex remembers everything, it just doesn't tell you live.*

## Jellyfin

Jellyfin 10.9 or later. Everything above, plus:

| Feature | Notes |
|---|---|
| Live sessions | What plays right now is seen within a minute (`JELLYFIN_SESSION_POLL_S`), with its device. |
| Better ids | Jellyfin carries MusicBrainz ids per track, album and artist. |
| Sign-in | Quick Connect (a code), or name and password. |

Limits, and how far Curatarr closes them **without any plugin**. That's how
I tested Jellyfin myself:

| Gap | Without a plugin | With an optional plugin |
|---|---|---|
| Jellyfin keeps no history, only each title's current state (played, how often, when last) | Curatarr builds the history itself: live sessions while it runs, and the play counts when it comes back. A title played three times while Curatarr was off counts three times. | [Playback Reporting](https://github.com/jellyfin/jellyfin-plugin-playbackreporting): every play with its time and device, also from before Curatarr. |
| Times of plays while Curatarr was off | The last play has its time. Earlier ones get theirs from Jellyfin's activity log (Dashboard → Activity, 30 days) when start to stop covers 80 % of the runtime. The rest are dated by day. | Playback Reporting has every time. |
| The device of plays while Curatarr was off | Unknown. | Playback Reporting, or the [Webhook](https://github.com/jellyfin/jellyfin-plugin-webhook) plugin (it reports as the play ends). |
| Ratings | Likes and favourites count as a positive signal. There are no stars. | none |
| Watchlist | A per-member playlist "Curatarr Watchlist". | none |
| Music moods | Only Jellyfin's genres and tags, thinner than Plex's moods. | none |
| Collections on the home screen | Jellyfin's home screen has no row for a single collection, and its collections span every library. The shelves are in the Collections view, and each one says so in its description. | The [Home Screen Sections](https://github.com/IAmParadox27/jellyfin-plugin-home-sections) plugin (with File Transformation and Plugin Pages, tied to the Jellyfin version) can show rows a plugin registers. Curatarr would need a small plugin of its own for that. Not built. |

> [!NOTE]
> **Run Curatarr at least once every two weeks** if it doesn't run all the
> time (a PC that's on for a few hours, a NAS that sleeps). Nothing gets
> lost after a longer break, every play still counts. But the times of
> repeat plays come from Jellyfin's activity log, which keeps 30 days by
> default (Dashboard → Activity → settings), and two weeks leave room to
> spare. A longer break is logged when Curatarr comes back.

> *TL;DR: no plugin needed. Playback Reporting if you want every detail.*

## Emby (planned)

Not built yet. Jellyfin started as a fork of Emby, so most of the Jellyfin
support carries over: libraries, users, playlists, collections, live
sessions. What's different:

- **Sign-in** is name and password only, Emby has no Quick Connect.
- **History** has the same gap as Jellyfin. Emby's own webhooks need an
  Emby Premiere licence, Playback Reporting exists for Emby too.
- **Collections on the home screen:** Emby 4.10 and later can show a single
  collection as a home row, per account. There is no API for it yet, so a
  member would add the row once by hand.

I'll build it once someone wants it, against a real Emby server to test with. The technical
details are in [JELLYFIN_DESIGN.md](JELLYFIN_DESIGN.md#appendix-b-emby-and-plex-home-tokens).

> *TL;DR: coming, once someone asks for Emby or I try it myself. I haven't
> wanted to yet.*
