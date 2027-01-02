# Roadmap

_Last updated: 2026-12-23. I go over this page with every release._

This is my working plan, not a promise. Things move around as I learn from
using it every day. What already shipped is in [CHANGELOG.md](CHANGELOG.md).
Missing something? Open a
[feature request](https://github.com/Randomname653/Curatarr/issues/new?template=feature_request.yml)
or start a [discussion](https://github.com/Randomname653/Curatarr/discussions).

Every item has a status:

- **In development**: being built or benched right now.
- **Researching**: I measure first whether it pays off. It only gets built
  if it does.
- **Idea**: worth thinking about, nothing decided yet.

**Contents:** [In development](#in-development) ·
[Researching](#researching) ·
[Ideas](#ideas) ·
[Done since the last update](#done-since-the-last-update) ·
[Decided against](#decided-against) ·
[Standing principles](#standing-principles)

## In development

**Playlists and collections, in daily use**

The "Curatarr Recommended" playlists and the collections arrive on the
server and follow the recommendations (weekly, the playlists earlier when
the sync finds a member's picks all sampled). What I'm still finding out is
how they feel to use: where they should show up in Plex and Jellyfin, and
whether collections belong on the home screen. They now have their own
posters (four of the titles, the Curatarr mark, the shelf's name), and the
collections sort near the top instead of at the end of the list.

> *TL;DR: playlists and collections tried out in daily use, now with posters and in their place.*

**Deeper music knowledge, and a chat that uses what it knows**

The curator now learns which prizes an artist or album won (Wikidata, wins
only, nominations are too many to mean much), which critics' lists an album
is on, and who an artist founded, split into or worked with (both from the
MusicBrainz dump). A won major prize counts as strong acclaim in Reconsider.
The chat gets one new rule: name the verified lines when a question touches
them. Benched against the current code: no verdict changed in the judge or in
Reconsider, and the chat now names prizes with their category and year. The
bench also showed most MusicBrainz "lists" were compilation lines, charts and
sales certifications; only lists that rank or award are kept now.

> *TL;DR: music awards, critics' lists and related artists, and a chat that talks about them.*

**Reconsider listens to what you said, not to what it guessed**

The automatic taste text no longer deletes a title on its own. A comment you
wrote on another title counts when it names something this one has too, and
the curator can quote it. When the call is yours, it gives the best point on
each side first and then its own view, without ratings or prizes as the reason.

**One rule for what gets proposed**

The scan and Reconsider now label a title by the same rule. The very top
prizes, top ratings from two sources, or someone in the household who really
watched it: kept. "Delete" only when the curator wants it gone and no rating
is above average for its kind, or when the ratings are really bad. Everything
else is your call, with the reason. The averages come from public datasets,
not from anyone's library. Open: Crunchyroll's awards come without their
category, so an anime of the year is not recognised yet.

**Music questions in the chat land on the artist**

Asked about a band by name, the chat sometimes picked a film or short of the
same name, and a plain "did Artist X win anything?" was not always read as
naming a title at all. Now the chat knows the household's artists (Lidarr's,
or the Plex music index without it): a name written as the artist writes it
counts as a title, and an artist of the household is looked up as music
first. A one-word name counts when a music word stands next to it (album,
award, Preis, worked with); alone ("Window", "Lantern") it is left to the
model. German music words (Musik, Sänger, Konzert) count too. Small chat
models (profile "small") get worked examples for naming the title: without
them the 4 GB model answered no title for most musicians.

> *TL;DR: asking about a musician finds the musician, not a film of the same name.*

**Better film picks from your own library**

Taste alone rarely puts the film you start next near the top. The library
picks for films now also look at how widely known a film is. Some places
stay reserved for pure taste and for new films. The taste comparison itself
got sharper for films, too.

## Researching

**Comparing against your closest titles, not one average**

For movies and series Curatarr matches a title against one average of your
taste. On public data (MovieLens, about 3,000 users) matching against the
titles closest to it does clearly better, and more so the longer someone's
history. On my own library it's a tie so far, there isn't enough signal
yet. Music now works this way: an artist is matched against the 200
artists you play most and most recently.

**How likely will you play this?**

I'm trying out a small model that guesses how likely you are to start a
title or come back to it, for movies, series, anime and music. I'd like to
use it for better recommendations and for deletion proposals that fit you
better, and maybe the chat can use it too.

## Ideas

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
- **Notifications outside the app.** Today everything lands in the bell.
  The plan is one URL field per target through Apprise (Discord, Telegram,
  ntfy, Gotify, email and many more) with a Test button, for three things:
  new deletion proposals are ready, a job failed or a service is down, and
  an update is out. One message per run, not one per title. Off by
  default, and counts only unless you turn titles on, because the titles
  would end up on someone else's server.

> *TL;DR: bigger projects without a date: release alerts, a movie-night
> vote, Tautulli, Emby, more music, per-episode knowledge and
> notifications outside the app.*

## Done since the last update

- **v2.0.0** ([CHANGELOG](CHANGELOG.md)): a fresh git history, cleaned of private data, and
  the Wrap-Up as a story, every outside service can be switched off,
  Settings → Health, a separate deletion model, Deletions that use your
  reasons, plays while Curatarr is off on both servers, Shoko episode data,
  a new home page, a bench set frozen from your own library, and the
  curator's new voice (the prompts that won the bench, with a sample
  answer per voice in the setup and in [docs/CURATOR_EXAMPLES.md](docs/CURATOR_EXAMPLES.md)).
- **v2.1.0** ([CHANGELOG](CHANGELOG.md)): the image for
  ARM boxes (linux/arm64), Reconsider (the verdict on a second look comes
  from the data, the curator explains it), chats started from a home-page
  pill teach the curator lasting rules, and Deletions cards that show the
  folder, the date the arr added a title and whether it came via torrent,
  and music recommendations that rank by your listening taste first again,
  matched against the artists you actually play most rather than an average.
  Every wait now shows live progress with a named step and Cancel (chat,
  Activity, Recommendations, search, Wrap-Up, setup), and model downloads
  and builds are cards in Activity with the gigabytes downloaded.

- **Since 2.1.0** (in the `:main` image): "Lighten API load", one switch in
  Settings → Integrations that reads MusicBrainz and four IMDb files from
  their weekly dumps instead of the APIs, and keeps only the library's part.
  The curator now reads much more of what Curatarr already has: MusicBrainz
  tags, years, home and line-up, albums and discographies, Discogs profiles,
  the anime database's score and status, and the crew, cast and per-season
  ratings from IMDb. Music ratings are no longer shown at half their value.
  One star on a song no longer puts its artist up for deletion; one star
  on the artist does.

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
- **Requests through Overseerr or Jellyseerr.** They are mature apps that
  do requests well. Curatarr stays out of their job instead of copying it.
- **A "Leaving soon" grace period before a delete.** Tools that delete by
  rule on their own need one. Here nothing is deleted without your click
  and a countdown, a member's Keep protects a title, the card shows who
  watched it, and the arr's recycle bin catches the rest.
- **Splitting taste into what, how and look.** Measured on my library and
  on MovieLens: separate profiles predicted worse than the one blend, at
  every history size. Tone is already in the blend.
- **Taste from poster images, for now.** Tested on my library and on
  MovieLens: posters looked like a gain, but almost all of it was release
  year and how well known a film is. With those two taken out, too little
  is left to justify a vision model. Worth another look only for very
  long histories.
- **An OpenAI-compatible endpoint, for now.** Curatarr is built around
  local models on your own card through Ollama: the curator, the summaries
  and the benches all assume it. A second kind of backend doesn't fit that
  right now.

> *TL;DR: no Docker socket, no facet compaction, no AniDB id matching, no
> request handling, no grace period before a delete, no taste split, no
> poster taste and no OpenAI-compatible endpoint for now.*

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
