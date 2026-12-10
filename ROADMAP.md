# Roadmap

_Last updated: 2026-12-06. I go over this page with every release._

This is my working plan, not a promise. Things move around as I learn from
using it every day. What already shipped is in [CHANGELOG.md](CHANGELOG.md).
Missing something? Open a
[feature request](https://github.com/Randomname653/Curatarr/issues/new?template=feature_request.yml)
or start a [discussion](https://github.com/Randomname653/Curatarr/discussions).

**Contents:** [Now](#now) ·
[Next](#next) ·
[Later](#later) ·
[Done since the last update](#done-since-the-last-update) ·
[Decided against](#decided-against) ·
[Standing principles](#standing-principles)

## Now

**The curator's voice**

The curator's persona is being reworked. I'm benching prompt variants on
real cases right now, and the winners go in once they hold up on the local
models. Until then the examples in
[docs/CURATOR_EXAMPLES.md](docs/CURATOR_EXAMPLES.md) show the old voice.

**Playlists and collections, checked against the live server**

How reliably the "Curatarr Recommended" playlists and the collections
follow the recommendations (they refresh weekly, the playlists earlier when
the sync finds a member's picks all sampled), where they show up in Plex and
Jellyfin, and whether collections should go on the home screen.

**Search by look and tone**

Search finds titles by their themes today. Next it should also tell apart
how something looks and what tone it takes: glossy and formulaic vs.
experimental, or a genre piece vs. a story that takes the genre
apart. That only gets built if a measurement shows that theme search misses
these cases.

> *TL;DR: a new voice for the curator, playlists and collections checked on
> the live server, and search by look and tone.*

## Next

**An ARM image (linux/arm64)**

The container image is amd64 only, so an ARM NAS or a Raspberry Pi can't
pull it, even with Ollama on another machine. The base image and the heavy
dependencies (ChromaDB, and Ollama on the other end) exist for arm64. The
plan: build and smoke-test natively on GitHub's arm64 runner, then publish
one multi-arch tag with the plain docker CLI, the way the amd64 build works
today. CI covers building and starting. A real ARM device needs someone who
runs one.

**Taste split by what, how and how it looks**

Right now Curatarr keeps a member's taste in a category as one blend over
whole titles. Split up, it would know separately what you like a title to
be about, how it should feel and how it should look. Then deletions and
recommendations can match on the part that actually carries your taste,
not on a blend of all three.

> *TL;DR: an image for ARM boxes and taste split by what a title is about,
> how it feels and how it looks.*

## Later

- **Release watchlist.** Follow directors, studios and creators, and tell
  the household when something new comes out that fits their taste.
- **A bigger enrichment vocabulary.** The tag vocabulary is what search
  stands on. Register cases go on a running fixture list.
- **Movie-night ballot.** Nominate, vote, watch, as a household (inspired by
  SoulSync). A project of its own.
- **Tautulli importer.** The full watch history with who watched what, for
  setups that have Tautulli.
- **Emby.** A third adapter behind the media-server layer, but only with a
  test server to build against. Jellyfin forked from Emby, but the adapter
  uses the 10.9 routes Emby doesn't have, Emby has no Quick Connect, and its
  numeric item ids look like Plex keys, so the id memory would have to
  store the server kind with every key.
- **Deeper music knowledge.** The curator should know as much about music
  as it knows about films and shows. Music awards (Grammys) from Wikidata
  belong here. So do MusicBrainz links (cover of, part of), if album MBIDs
  ever get captured. I dropped them because each one queues behind
  MusicBrainz's 1.1 s limit.
- **Per-episode knowledge.** TMDB has per-episode data (titles, overviews,
  air dates), but enrichment works per series today. Watch history is
  already per episode, so the curator can say "S2E5, last night" and admit
  it doesn't know that episode's plot. Real per-episode enrichment (its own
  cache, its own refresh, about 20 times the rows) is a project of its own.
  For anime, Shoko already gives the per-episode ratings and types.
- **Unattended PC updates.** The agent updates itself when the bell says
  so. An opt-in "update while the PC is idle" could do it without the
  click. Off by default, because an update in the middle of a reply is the
  one thing nobody wants.
- **Stronger remote sign-in.** Hardware keys through the identity provider
  in front of the public address.

> *TL;DR: bigger projects without a date: release alerts, a movie-night
> vote, Tautulli, Emby, more music and per-episode knowledge.*

## Done since the last update

- **v2.0.0** ([CHANGELOG](CHANGELOG.md)): a fresh git history, cleaned of private data, and
  the Wrap-Up as a story, every outside service can be switched off,
  Settings → Health, a separate deletion model, Deletions that use your
  reasons, plays while Curatarr is off on both servers, Shoko episode data,
  a new home page and a bench set frozen from your own library.

> *TL;DR: the details are in the changelog.*

## Decided against

- **Updating the container from inside the app.** Curatarr would need the
  Docker socket, which is root on the host. The sidebar says when a new
  image is out, and the redeploy stays with the host (`pull_policy: always`
  makes it one save).
- **A facet compaction.** The rebuilt per-title graph answered worse, and
  one point per phrase (2026-10-25) made it unnecessary.
- **Resolving anime through AniDB ids.** That id space drifts. Measured, it
  led to sequels and specials. Names in the offline snapshot, with the
  year, are the fallback instead.

> *TL;DR: no Docker socket, no facet compaction, no AniDB id matching.*

## Standing principles

- Streaming availability is never a curation factor. The library replaces
  streaming, not the other way around.
- Every API we already call gets used fully before a new one is added.
- The LLM never makes up facts: verified data in, honest prose out. Thin
  evidence skips the judge instead of feeding it.
- Every miss I catch in daily use becomes a test fixture. So if something
  goes wrong for you, please
  [open an issue](https://github.com/Randomname653/Curatarr/issues).

> *TL;DR: your library over streaming, use what we already ask, no made-up
> facts, every bug becomes a test.*
