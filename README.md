<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/curatarr-logo.svg">
  <img src="assets/brand/curatarr-logo-dark.svg" alt="Curatarr" width="300">
</picture>

**A self-hosted AI curator for Plex or Jellyfin and the \*arr stack.**

Built with a lot of AI help and used every day on a real household library. [How it's built](#how-its-built)

[![Release][badge-release]][link-release]
[![Tests][badge-tests]][link-tests]
[![License][badge-license]][link-license]
[![Local LLM][badge-local]][link-ollama]

</div>

![Curatarr's start page: Jane's pick for tonight, a series left halfway through season 1, the last plays and the curator's chips](docs/screenshots/desktop/home.png)

**Contents:** [What it does](#what-it-does) ·
[Why I built it](#why-i-built-it) ·
[Alternatives](#alternatives) ·
[Features](#features) ·
[Services it talks to](#services-it-talks-to) ·
[Getting started](#getting-started) ·
[Configuration](#configuration) ·
[Documentation](#documentation) ·
[Privacy](#privacy) ·
[How it's built](#how-its-built) ·
[Contributing](#contributing) ·
[License](#license) ·
[Acknowledgements](#acknowledgements)

## What it does

Curatarr learns what everyone in your household actually watches and
listens to. It tells you what is worth adding, and it makes a case for what
can go, with the reasons written out. You can argue with it. Nothing gets
deleted unless *you* click.

Every prompt runs on your own GPU through [Ollama][link-ollama]. Cards from
4 GB up work, the setup picks a model for yours ([benchmarks](docs/BENCHMARKS.md)).

> *TL;DR: a very opinionated roommate for your media server, minus the
> dishes.*

## Why I built it

I had an idea and close to no idea how to build it. How that went is in
[How it's built](#how-its-built).

This is a hobby. I kept inventing features, talked to other small home
server people I know (no GPU, so sadly no option for them), and the thing
got better and more useful for my niche. About four months of free time
later I figured I can't be the only one with this problem: the \*arr apps
keep filling the disk and still nobody knows what to watch tonight.

This repository is younger than the project. In the beginning it was never
meant to go public, so I wasn't careful about what ended up in the history.
The first months went into a private archive and the public history starts
from a clean squash.

I still run it every day. I push fixes and features, let them run on my own
server for a while, and when nothing major breaks I make a stable release.
If it helps one person with the same set of needs, it was worth it.

> *TL;DR: a hobby that got out of hand, and I can't stop.*

## Alternatives

Curatarr needs a GPU and takes a while to learn your library. If that is
not for you, these are good tools:

- **[Maintainerr](https://github.com/jorenn92/Maintainerr)**: rule-based
  cleanup with a "leaving soon" collection. No GPU, quick to set up.
- **[Tautulli](https://github.com/Tautulli/Tautulli)**: stats and history
  for Plex.
- **[Kometa](https://github.com/Kometa-Team/Kometa)**: collections and
  overlays from lists.
- **[OrchestratedChaos/curatarr](https://github.com/OrchestratedChaos/curatarr)**:
  same name, no relation. A few weeks older than this one and public for
  about six months longer. Multi-user Plex recommendations from TMDB
  scoring, no LLM.

> *TL;DR: no GPU? Maintainerr. Same name? Not us. They were first, and they're different.*

## Features

- **Deletion proposals with a reason.** A judge looks at your taste, who
  else in the house watches it and how much the title matters outside your
  four walls, then writes why it can go or should stay. Keep, discuss or
  delete. A title with a *big* award is never a cut, only your call.
- **A curator you can talk to.** Ask about anything you own. The answers
  come from your play history and looked-up facts, not from what the model
  guesses. Library search understands "like X but darker and
  shorter" and says so when nothing fits.
- **Recommendations** from your own library or new discovery, in lanes
  (because you watched, rediscover, from your library, discovery), each with
  a short pitch why it fits you.
- **Made for a household.** Every member gets their own taste, picks,
  playlists and chat. When it comes to keep or cut, what the others watch
  beats the owner's taste, so you don't delete what the others still watch.
- **A start page that knows your evening.** The Tonight card picks one
  thing for this moment of your week: the series you are in, one you left
  lying, a film on Friday, a rewatch on Sunday. No model involved, every
  word is a fact.
- **It learns from arguments.** Tell it once that you care about a
  franchise or someone's favourite, and similar titles are protected from
  then on. Rules it picks up from your arguments wait for your OK.
- **Wrap-Up** for every member: the last 30 days, six months, a year or all
  time as a story, with an archetype, a roast and a toast. Numbers are
  counted in code first, the curator only tells them.
- **Swipe** to rate things you watched anywhere, one card at a time. It
  feeds your taste, "want to watch" goes to your watchlist.
- **Spotify and Netflix history** can be imported per member and count like
  Plex plays.
- **Writes back to your server**: a per-user "Curatarr Recommended"
  playlist, rotating collection shelves and the Plex watchlist. The shelves
  it invents on its own, with some guidance from the code.
- **Your hardware only.** A NAS can borrow your gaming PC's GPU when nobody
  is playing, and game mode gets out of the way when a game starts. The
  setup measures which model fits your card. Whether a PC helps out is your
  call, it also runs on the NAS alone.
- **Works on a phone** as an installable app with a tab bar, cards and
  bottom sheets. And it looks quite nice, if I may say so.

<details>
<summary><b>Misc: everything else it does</b></summary>

- **Proactive messages**: a new season of something you binged, a check-in
  after a long break, and after a play it asks how it landed. Every kind
  can be switched off in Settings → Notifications if it annoys you.
- **Notification bell** for questions, rule reviews, a finished Wrap-Up and
  outages.
- **Back after deletion**: titles that came back through an import list, a
  request or SoulSync show up with Delete again, Dismiss (back into the
  normal analysis) or Keep.
- **Fix match** when two titles share a name: pick the right one and it
  stays pinned. I *try* to avoid that in code, but there are a lot of names
  out there.
- **Curation view** (owner): protected titles, downscale candidates,
  upgrade candidates (for anime: uncensored or Blu-ray releases), redundant
  storage and the learned rules. For now mostly a list with Done and Open
  in Radarr; more direct work with the arrs might come later.
- **Reclassify**: if you keep anime and TV apart in Sonarr, an audit of what
  sits on the wrong side. Tick and apply, and Sonarr gets the new root
  folder, series type and quality profile and moves the files.
- **Knowledge Base**: coverage per library, what needs attention (Search &
  pin, Retry, Ignore), maintenance buttons and every title profile.
- **Activity**: over 40 maintenance tasks with their own schedules, live
  progress and a cancel button.
- **Music without Lidarr**: Curatarr indexes your Plex music itself, with a
  Wanted list and a backlog of artists you streamed but don't own.
- **[SoulSync](https://github.com/Nezreka/SoulSync)**: followed artists and
  liked songs count as taste, Wish puts tracks on its wishlist, and a deleted
  artist goes on its blocklist so the playlist sync doesn't fetch them again.
- **[Shoko](https://shokoanime.com)**: every anime episode you finish is
  marked watched there, with the day you watched it. A personal one: I
  never got Shoko's Plex integration running, and this just works™.
- **Curator voice** per member: Friendly, Neutral or Sharp. The owner starts
  on Sharp, because anyone reading a README this long is clearly a person of
  taste. Everyone else starts on Neutral and can change it under Settings →
  Account.
- **On this day**: what you finished a year ago, as a quiet row in
  Recommendations.
- **Curation ledger** at the bottom of the owner's Wrap-Up, including a
  Stubbornness Index. Yes, it keeps score.
- **Switch between Plex and Jellyfin** without losing your curation. Back
  and forth and back again should also just work™.
- **Model updates**: it notices new weights for your models and can test
  them in the app before you switch. I usually test new models myself first,
  so the defaults should know what works, *but* I don't sit in front of my
  PC all day and new models come out fast. The app runs old against new,
  shows you the difference and recommends one. You decide.
- **Setup wizard** that finds your servers, reads your graphics card and
  runs a short test of the model it picked. Tested on NVIDIA, AMD in theory.
- **Update check** with a "what changed since your build" window.
- **Nightly backups** of the database, tokens blanked.
- **English and German** for the UI, picked per member. The curator
  answers in whatever language you write to it.
- **Credits** button with everything the data services ask for.
- **Tray app** on Windows with autostart and a clean shutdown. The
  container shuts down cleanly too.

> *TL;DR: if you remember all of this, congrats, you know basically every
> feature.*

</details>

<details>
<summary><b>Screenshots of every feature</b></summary>

*The screenshots show a demo household on a real library: Jane Doe, the
fictional owner from [CURATOR_EXAMPLES.md](docs/CURATOR_EXAMPLES.md), and
Sam, who lives with them. Their 2026 is made up. The titles, the metadata and
every word the curator wrote are real output.*

### Deletion proposals

![Deletions: proposal cards with their verdict, the case for it and a Why? line](docs/screenshots/desktop/deletions.png)

### Chat

![Chat: asked about The Big Bang Theory, the curator answers that Jane stopped after three episodes, but Sam has watched 135, so it stays](docs/screenshots/desktop/chat.png)

### Recommendations

![Recommendations: picks from the library with a written pitch each](docs/screenshots/desktop/recommendations.png)

### Wrap-Up

![Wrap-Up: Jane's 2026 as an archetype over a bento grid of earned tiles](docs/screenshots/desktop/wrapup.png)

<p align="center">
  <img src="docs/screenshots/mobile/story-clock.png" width="200" alt="Story: the hours round the clock, most at 23:00, busiest on Saturdays">
  <img src="docs/screenshots/mobile/story-river.png" width="200" alt="Story: how the taste moved, nanogenre hours month by month">
  <img src="docs/screenshots/mobile/story-consensus.png" width="200" alt="Story: your hours against the community's score">
  <img src="docs/screenshots/mobile/story-pair.png" width="200" alt="Story: a roast and a toast">
</p>

### Swipe

![Swipe: one title at a time, six reactions](docs/screenshots/desktop/swipe.png)

### History and taste

![History: sync, stats, the taste profile per category and recent plays](docs/screenshots/desktop/history.png)

### Curation

![Curation: protected titles, downscale and upgrade candidates, redundant storage, learned rules](docs/screenshots/desktop/curation.png)

### Knowledge Base

![Knowledge Base: enrichment coverage per library and what it costs on disk](docs/screenshots/desktop/knowledge-base.png)

### Activity

![Activity: the background tasks with live progress](docs/screenshots/desktop/activity.png)

### Movies and music

![Movies: the Radarr library with its coverage](docs/screenshots/desktop/movies.png)

![Music: the Plex music index with the Wanted list and the streamed backlog](docs/screenshots/desktop/music.png)

### On a phone

<p align="center">
  <img src="docs/screenshots/mobile/home.png" width="200" alt="Phone: the start page">
  <img src="docs/screenshots/mobile/chat.png" width="200" alt="Phone: chat above the floating glass tab bar">
  <img src="docs/screenshots/mobile/deletions.png" width="200" alt="Phone: deletion proposals as cards">
  <img src="docs/screenshots/mobile/swipe.png" width="200" alt="Phone: Swipe, rating one title at a time">
</p>
<p align="center">
  <img src="docs/screenshots/mobile/wrapup.png" width="200" alt="Phone: the Wrap-Up bento in two columns">
  <img src="docs/screenshots/mobile/history-cards.png" width="200" alt="Phone: history and taste">
  <img src="docs/screenshots/mobile/more-drawer.png" width="200" alt="Phone: the drawer behind More">
  <img src="docs/screenshots/mobile/bottom-sheet.png" width="200" alt="Phone: a dialog as a bottom sheet">
</p>

### How it works

```mermaid
flowchart LR
  plex["Plex / Jellyfin<br/>plays per member"] --> sync
  imports["Spotify / Netflix<br/>exports"] --> sync
  arr["Radarr · Sonarr<br/>(Lidarr optional)"] <-->|"library · deletions"| core
  apis["TMDB · OMDb · AniList<br/>MusicBrainz · Wikipedia"] --> enrich
  subgraph core["Curatarr"]
    sync["Sync"] --> taste["Taste vectors<br/>per member"]
    enrich["Enrich"] --> embed["Embed<br/>ChromaDB"] --> taste
    taste --> act["Recommend · Judge<br/>Chat · Wrap-Up"]
  end
  act <-->|prompts| ollama["Ollama<br/>this machine, or a PC that lends its card"]
  act -->|"playlists · collections"| plex
```

Plays come in per member, every title gets looked up and profiled, the
profiles plus the history become a taste vector per member, and that drives
everything else. The details are in [ARCHITECTURE.md](ARCHITECTURE.md).

</details>

> *TL;DR: it does a lot. Probably too much. I know, and I don't care. You can
> switch some of it off, though.*

## Services it talks to

| | |
|---|---|
| **Needed** | Plex or Jellyfin 10.9+, and [Ollama][link-ollama] |
| **Makes it good** | a TMDB key, Radarr and Sonarr (they unlock adds and deletes for their category) |
| **Comfort** | Lidarr and [SoulSync](https://github.com/Nezreka/SoulSync) if your music lives on the server too, [Shoko](https://shokoanime.com), OMDb, MyAnimeList, OpenSubtitles, ListenBrainz, fanart.tv, Last.fm (off until you switch it on, needs Last.fm Pro) |
| **Automatic, no key** | AniList, MusicBrainz, Wikipedia and Wikidata, Deezer pictures, the Discogs dump, the anime id lists, GitHub for the update check, the TheTVDB and fanart.tv pictures your Sonarr and Radarr point to |

Every service can be switched off in Settings → Integrations, and a service
that is off gets no request at all.
[docs/EXTERNAL_SERVICES.md](docs/EXTERNAL_SERVICES.md) explains each one:
what it gets, where its key comes from and its terms.

<details>
<summary>Every key and where it goes</summary>

All of these can be set in the setup wizard or later in Settings →
Integrations; the env names are for `.env`.

| Service | Env | What for |
|---|---|---|
| TMDB | `TMDB_API_KEY` | movie and show metadata, posters, credits |
| Radarr / Sonarr / Lidarr | `RADARR_URL`, `RADARR_API_KEY` (same for the others) | the library, adds and deletes |
| SoulSync | `SOULSYNC_URL`, `SOULSYNC_API_KEY` | music taste signals, wishlist, blocklist |
| Shoko | `SHOKO_URL`, `SHOKO_API_KEY` | anime watched sync, one key per Shoko user |
| OMDb | `OMDB_API_KEY` | IMDb rating, awards, Rotten Tomatoes, plots |
| MyAnimeList | `MAL_CLIENT_ID` | anime scores, rank and content rating |
| OpenSubtitles | `OPENSUBTITLES_*` | dialogue numbers when Plex has no subtitle file |
| ListenBrainz | `LISTENBRAINZ_TOKEN` | artist listen counts |
| fanart.tv | `FANART_API_KEY` | Wrap-Up backgrounds and logos |
| Last.fm | `LASTFM_API_KEY` | tags and similar artists, off by default |

</details>

> *TL;DR: Plex or Jellyfin plus Ollama are a must, TMDB and the arrs make it
> good, the rest is comfort.*

## Getting started

### Requirements

Curatarr runs on a Windows desktop (with launchers and a tray app), by hand
on Linux or macOS (not tested, but it should work), or as a container on a
NAS or server. Ollama can run on another machine, as long as Curatarr can
reach it. The container does not include it.

| | |
|---|---|
| **Plex Media Server** or **Jellyfin 10.9+** | one per install; on Plex you sign in as the server owner, on Jellyfin as an administrator |
| **[Ollama][link-ollama]** | installed and running before the first start |
| **GPU** | 24 GB VRAM for the default curator model. Smaller cards work too: every card from 4 to 20 GB gets `gemma4:26b-a4b-it-qat`, a computer with little RAM `gemma4:e4b-it-qat`, measured in the [bench](docs/BENCHMARKS.md). NVIDIA, or AMD where Ollama runs on ROCm (not benchmarked yet) |
| **RAM** | about 6 GB for the system, Curatarr and Ollama. With a smaller card the part of the model that doesn't fit runs from RAM on top: up to about 19 GB in total with a 4 GB card ([table](docs/BENCHMARKS.md)) |
| **Disk** | about 28 GB for the default models on a 24 GB card: the curator `gemma4:31b` (19 GB), the summarizer `gemma4:12b` (8 GB) and the embedder `embeddinggemma` (0.6 GB) |
| **Python** | 3.12 or newer |
| **[Git](https://git-scm.com)** | to clone the repository and to update it |
| **Docker** | only for the container, which needs neither Python nor Git |
| **Radarr / Sonarr / Lidarr** | optional, but Radarr and Sonarr are where adds, deletion proposals and deletes for films and series happen; without them there are none for those, and Curatarr learns the library from Plex or Jellyfin. Music works without Lidarr (next row) |
| **Music index** | nothing to set up. Without Lidarr, Curatarr indexes your Plex or Jellyfin music itself: deletion proposals, deletes through the server (on Plex its *Allow media deletion* setting) and a Wanted list instead of adds. Lidarr is optional and often slow to answer |
| **Keys** | a TMDB key is recommended, everything else is optional, see [Services it talks to](#services-it-talks-to) |

The default models are `gemma4:31b` as the curator (it won a five-model
benchmark on chat character and sticking to the facts, see
[docs/BENCHMARKS.md](docs/BENCHMARKS.md)), `gemma4:12b` as the
summarizer (it replaced `granite4.1:8b` in December 2026: blind graders
preferred its summaries in 63 % of the comparisons) and `embeddinggemma` for
embeddings, which runs on the CPU. Smaller cards get `gemma4:e4b` or
`qwen3.5:4b` as the summarizer, partly from system RAM when the card is too
small. An install that already has a library keeps its old models until it
takes the switch the bell offers. The first start downloads what is missing.
Any Ollama model can be swapped in, see
[Changing the models](docs/USAGE.md#changing-the-models).

> [!NOTE]
> **About deleting.** Curatarr never deletes on its own, there is simply no
> code path for it. The model can only propose. A delete needs your click and then a three-second confirm, and it
> goes through Radarr, Sonarr or Lidarr. The dialog tells you whether their
> recycle bin keeps the files and for how many days. Deletes through Plex or
> Jellyfin are final. An arr delete also adds an import list exclusion,
> so a list doesn't grab the title again (untick "Block re-import" in the
> dialog if you want it back later), and a deleted artist is blocked in
> SoulSync. The software comes as-is, without warranty.

> *TL;DR: a GPU, Docker or Python, and some patience.*

### Installation

**Docker (NAS, server)**

```bash
mkdir -p /srv/curatarr
docker run -d --name curatarr --restart unless-stopped \
  -p 8000:8000 -v /srv/curatarr:/app/data -e TZ=Europe/Berlin \
  -e OLLAMA_ENDPOINT=http://192.168.1.50:11434 \
  ghcr.io/randomname653/curatarr:latest
docker logs curatarr        # the one-time SETUP CODE, in a box
```

`:latest` is the newest *stable* release, `:main` follows every merge.
`OLLAMA_ENDPOINT` is the machine that runs Ollama (inside the container,
`localhost` is the container itself). Leave it out and the setup wizard
looks for Ollama on your network. It looks for Jellyfin and your arr apps
there too; your Plex servers come from your plex.tv account.

Everything lives in that one volume: database, vector store, logs, backups
and the `.env` with all your tokens. The app runs as `PUID`:`PGID`,
568:568 by default (TrueNAS SCALE's *apps* user); at start the container
hands the folder to that user. Want another owner? Add `-e PUID=1000 -e
PGID=1000`. For compose or a TrueNAS custom app there is
[`deploy/docker-compose.yml`](deploy/docker-compose.yml), for Unraid the
template [`deploy/unraid/curatarr.xml`](deploy/unraid/curatarr.xml)
(PUID 99, PGID 100). Lending a gaming
PC's GPU to the NAS is explained in
[Running on a NAS](docs/NAS.md) and [the NAS move](docs/NAS_MOVE.md).

**Windows**

1. Make sure Ollama is running (its icon sits in the system tray).
2. Clone the repository and create a virtual environment:

   ```bat
   git clone https://github.com/Randomname653/Curatarr.git curatarr
   cd curatarr
   py -3.12 -m venv venv
   ```

3. Start it (in PowerShell `.\start.bat`, in the classic command prompt
   `start.bat`):

   ```bat
   .\start.bat
   ```

The first start takes a while: `start.bat` installs the dependencies into
`venv` and downloads the models. Curatarr is up and your browser opens when
the console shows:

```text
 Running at http://localhost:8000  |  Press Ctrl+C to stop
```

> [!TIP]
> For everyday use start `start_tray.bat` instead. It runs in the background
> as a tray icon, with autostart, log access and a clean shutdown.

**Linux / macOS**

```bash
git clone https://github.com/Randomname653/Curatarr.git curatarr
cd curatarr
python3 -m venv venv     # Python 3.12 or newer
source venv/bin/activate
pip install -r requirements.txt
python build_models.py
python -m uvicorn src.main:app --host 0.0.0.0 --port 8000
```

`build_models.py` downloads the base models and builds Curatarr's own model
tags from them. Curatarr is up when uvicorn prints `Application startup
complete.` There is no launcher here, so after every update repeat the
`pip install` line and restart.

**Optional: SoulSync**

If you run [SoulSync](https://github.com/Nezreka/SoulSync), give Curatarr
its address and an API key from SoulSync's settings, in the setup wizard,
under Settings → Integrations or as `SOULSYNC_URL` and `SOULSYNC_API_KEY`.
Curatarr mostly reads: artist and album metadata, the artists you follow and
your liked songs as taste. It writes exactly two things. Wish puts tracks on
SoulSync's wishlist, and deleting an artist puts them on its blocklist.
Without SoulSync, wishes wait in Curatarr's Wanted list.

> *TL;DR: docker run, open the browser, follow the wizard, go to bed while it
> learns. Leave the machine on, though: if you sleep and it sleeps, nobody
> learns.*

### First run

1. Open `http://localhost:8000` on the machine running Curatarr. The setup
   wizard opens. From any other device, or in a container, it first asks
   for the one-time setup code from the console or `docker logs curatarr`.
   The code changes at every start until the first admin exists.
2. Sign in with the Plex account that **owns** the server (Curatarr opens
   plex.tv for you, no token to copy), check the model it picked for your
   card, add a TMDB key and optionally the \*arr apps, SoulSync and a
   Spotify or Netflix export, plus the optional keys from
   [Services it talks to](#services-it-talks-to).
3. Pick which library holds what. The first sync reads your watch history
   and Curatarr starts learning your library, watched titles first. You can
   follow it in **Activity**.

On **Jellyfin**, pick it in the media-server step and enter the server URL
and an API key. Members sign in with Quick Connect or their Jellyfin
password. What works on which server, and which optional plugin helps
where: [docs/MEDIA_SERVERS.md](docs/MEDIA_SERVERS.md).

Curatarr is useful right away and only gets better as it learns your library,
which takes hours to days. [The first few days](docs/USAGE.md#the-first-few-days)
explains what to expect.

> [!NOTE]
> Curatarr listens on `0.0.0.0` so the rest of the household can reach it at
> `http://<this-machine's-IP>:8000`. It is built for a trusted home network.
> Read [SECURITY.md](SECURITY.md) before you put it anywhere else.

### Updating

Stop Curatarr (Ctrl+C, or **Shutdown** in the tray menu), then:

```bat
git pull
.\start.bat
```

The launchers install changed dependencies and missing models by
themselves, and the database migrates at startup. Your `data/` and `.env`
stay. On Windows the tray menu can do it too: **Check for updates**, then
**Update now**. If a PC lends its GPU through the agent, the app offers its
update too.

In a container, pull the new image and recreate the container (on TrueNAS,
edit the app and save it). The data volume stays:

```bash
docker pull ghcr.io/randomname653/curatarr:latest
docker stop -t 30 curatarr && docker rm curatarr   # then the same docker run as above
```

Admins see **Update available** in the sidebar when there is a new build.

> *TL;DR: TrueNAS: wait until it tells you. Docker: stop, delete, start.
> Git: pull, restart.*

## Configuration

Settings live in `.env` (in a container `/app/data/.env`). The setup wizard
writes it. Connections, the media server, members and models can be
changed in **Settings**; the finer options below live in `.env` only.
[`.env.example`](.env.example) has every option with its default. If you
edit `.env` by hand, restart Curatarr. The ones people change most:

| Env var | What it does |
|---|---|
| `PLEX_URL`, `PLEX_TOKEN` | Plex server and admin token |
| `MEDIA_SERVER_TYPE`, `JELLYFIN_URL`, `JELLYFIN_API_KEY` | `jellyfin` to run on Jellyfin instead of Plex (unset = Plex), its address and API key |
| `OLLAMA_ENDPOINT` | Default `http://localhost:11434` |
| `BASE_CURATOR_MODEL` | Model baked into the `curatarr-curator` tag |
| `BASE_SUMMARIZER_MODEL` | Model baked into the `curatarr-summarizer` tag |
| `LLM_PROFILE`, `CURATOR_NUM_CTX`, `CURATOR_NUM_GPU` | The curator's profile (`large` / `small`), context window and GPU layers; the setup writes the bench's values for your card |
| `DELETION_POOL_SIZE` | Open deletion proposals each category keeps (default 50) |
| `COLLECTIONS_ON_HOME` | Curatarr's collections as home-screen rows on Plex: `all` (default), `owner`, `off` |
| `RADARR_URL` / `SONARR_URL` / `LIDARR_URL` (+ API keys) | \*arr connections |
| `TMDB_API_KEY` | Main metadata source |
| `SHOKO_URL`, `SHOKO_API_KEY` | Optional [Shoko Server](https://shokoanime.com): finished anime episodes are reported there as watched. One key per Shoko user, comma-separated |
| `SYNC_INTERVAL_HOURS` | Plex history pull cadence (default 24) |
| `PLEX_SESSION_POLL_S` | Plex: seconds between checks whether a play ended (default 300, tripled when idle; 0 = off) |
| `EXTRA_GAME_PROCESSES` | Extra `.exe` names that should pause the LLM |
| `ALLOWED_HOSTS` | Opt-in guard against DNS rebinding: the host names Curatarr answers to ([SECURITY.md](SECURITY.md#first-run-setup)) |
| `OLLAMA_PC_ENDPOINT`, `PC_AGENT_*` | A second machine's GPU ([how](docs/NAS.md#a-pc-that-lends-its-card)) |
| `JUDGE_FALLBACK_HOURS` | How long deletion runs wait for that machine before the server judges itself (default 72; -1 always waits) |

> *TL;DR: the wizard builds it, you can watch it, and here's what's what.*

## Documentation

| Document | What's in it |
|---|---|
| [Usage guide](docs/USAGE.md) | The first few days, where things are in the UI, changing models, maintenance commands |
| [Running on a NAS](docs/NAS.md) | The container, Ollama on another machine, a PC lending its GPU |
| [Troubleshooting](docs/TROUBLESHOOTING.md) | Symptoms and fixes |
| [Media servers](docs/MEDIA_SERVERS.md) | What works on Plex, Jellyfin and (planned) Emby, and the optional plugins |
| [Moving onto a NAS](docs/NAS_MOVE.md) | Curatarr in a container, with the main PC as a second GPU |
| [Benchmarks](docs/BENCHMARKS.md) | How the models were picked: method, data and raw scores |
| [How the curator judges](docs/CURATOR_EXAMPLES.md) | The recommended models judging the same made-up library, word for word |
| [Architecture](ARCHITECTURE.md) | Data flow, internals, design decisions |
| [All docs](docs/README.md) | Which document is a guide, a reference, a design record or an audit |
| [Configuration reference](.env.example) | Every setting with defaults and comments |
| [Roadmap](ROADMAP.md) | What's planned and what's parked |
| [Changelog](CHANGELOG.md) | Release history |
| [Contributing](CONTRIBUTING.md) | Dev setup, test conventions, code style |
| [Privacy](docs/PRIVACY.md) | What is stored, what leaves your server |
| [Security](SECURITY.md) | Threat model and how to report a vulnerability |

> *TL;DR: more docs than users. Trust me™.*

## Privacy

- **No hosted LLM.** Every prompt goes to your own Ollama.
- **Your history stays home.** Who watched what, when, how often, ratings,
  taste and chats never leave your server. SQLite and ChromaDB live under
  `data/`.
- **Titles go out, people don't.** Metadata lookups (TMDB, Wikipedia,
  MusicBrainz and the others) learn which titles your library holds, nothing
  about who watches them. Your browser never talks to them; pictures come
  through Curatarr's own proxy.
- **Every service can be switched off** in Settings → Integrations ("Where
  your data goes"). A service that is off gets no request at all, and a test
  checks that.
- **Every outside service is listed** in
  [docs/EXTERNAL_SERVICES.md](docs/EXTERNAL_SERVICES.md): what it gets,
  where its key comes from and its terms. A test fails when the code calls a
  host that list doesn't name.

<details>
<summary>The details: services, their terms, what is kept</summary>

- **Three more things leave the server, each with a reason.** The model
  update check asks the Ollama registry about the models you run (their
  names go in the request). The "add to Plex watchlist" button sends the
  title to plex.tv under that member's own account. Wrap-Up trailers on
  Plex stream from Plex's trailer CDN, asked by the server alone.
- **Your own keys, their terms.** TMDB, OMDb, Last.fm and MyAnimeList
  each need a key you register yourself, and each service's terms apply to
  that key. OpenSubtitles allows one key per app, so Curatarr brings its
  own and you sign in with your own account. TMDB, OMDb, AniList, Deezer
  and MusicBrainz allow private, non-commercial use. What Curatarr does about the stricter ones:
  - **TMDB** caps caching at six months and bars derivatives and AI use of
    its content. Curatarr keeps nothing from TMDB older than six months
    (profiles on TMDB data are rebuilt after 150 days, unconfirmed credit
    entries removed after 180), and where OMDb has a plot the curator reads
    that one instead. The curator is still an AI application, so TMDB stays
    your call; it can be switched off like every service.
  - **Last.fm** requires a Last.fm Pro account, a temporary cache of at
    most 50 MB and no pictures, so it is **off until you switch it on**;
    MusicBrainz supplies the genres. Switched on, Curatarr keeps to its
    limits (two calls a second, a monthly budget, no pictures). Since Pro
    became a must I try to do without it; SoulSync covers most of it.
  - **Deezer** allows no local copy of its content: its artist pictures
    pass through and are never stored. No cache allowed, so give a picture
    a second to show up.
  - **MyAnimeList** wants one client id per application and its content
    unaltered: Curatarr takes its scores, rank and content rating, and its
    synopsis only when no other source has a text.
  - **Spotify's** developer terms forbid feeding its content to an AI
    model, so Curatarr doesn't ask Spotify's API at all. That makes the
    Spotify import a bit harder: Spotify names things a little differently,
    and the code has to find every title in your library on its own.

  TMDB, OMDb and Last.fm take the key as `?api_key=` in the request URL;
  Curatarr scrubs `api_key=`, `apikey=`, `token=` and `client_secret=`
  values from every log line and traceback before it is written.
- **What is kept of their answers.** Raw API answers are kept for 90 days,
  then deleted by a daily job. The curator's own profile of a title is kept
  until its sources change. Pictures for the cards sit in
  `data/cache/images/` up to `IMAGE_CACHE_MAX_MB` (1 GB), oldest out first;
  Deezer's pictures are never stored.
- **The Wrap-Up story's extras ask by id only.** Anime openings from
  animethemes.moe are off by default (`WRAPUP_OPENINGS`, until AnimeThemes
  confirms apps may stream them); character art from AniList and scene
  stills from TMDB are on (`WRAPUP_CHARACTERS`). No trailer in Plex, no
  clip.
- **Credits.** The **Credits** button in the sidebar shows every member
  what the services' terms ask for, among them TMDB's notice and
  Wikipedia's CC BY-SA 4.0. The curator reads Wikipedia's article text as
  evidence and may paraphrase it; it does not show the article.
- **The setup wizard shows the services' logos** by fetching them from
  each service's own website (or your arr apps on the LAN) while it runs.
  Nothing about you goes with the request.
- **Bulk downloads and the update check carry nothing of yours.** Two
  anime id lists from GitHub (weekly) and the Discogs data dump (monthly)
  are fetched whole and anonymously. The update check asks GitHub's API at
  most hourly. Each of them has its switch in Settings → Integrations like
  every other service.
- **Subtitle sources are opt-in.** Dialogue numbers come from the file
  Plex already has whenever there is one. OpenSubtitles is only asked if
  you sign in with your account, matched by IMDb id, under a daily budget
  you set.
- **Data at rest is not encrypted by the app.** Watch history, taste and
  chat live in plain SQLite under `data/`. If disk theft is in your threat
  model, use disk encryption (BitLocker / LUKS).

[docs/PRIVACY.md](docs/PRIVACY.md) has what is stored and for how long.

</details>

> *TL;DR: your titles go out to look things up, your people never do.*

## How it's built

I knew Python before this project, just nowhere near enough for what it
turned into. The first scripts were copy-pasted from Stack Overflow, and it
was clear that would take forever and never get usable. So I hooked a few
local coding models into VS Code, moved on to the models on GitHub, and then
went back and forth between local models, Gemini, Grok Code, GPT and whatever
else could write code, copy-pasting between them. Painfully slow, but doing
it by hand you learn a thing or two. It also got messy. Claude Code is
what brought it back down to earth, and it writes most of it today.

So practically every line of backend, frontend and tests, and parts of this
README, was written or rewritten by AI. I decide what gets built,
cross-check things with other models, read the diffs or at least scan them,
test every change on my own household's library first and merge it myself.
But my brain can't hold over 200,000 lines of code, more than a third of
them tests, and I won't pretend it can.

That should factor into your risk calculus, it factors into mine. What I
trust is the process, not who typed it:

- around 420 test suites that CI runs on every push, the same single
  command you can run yourself
- CodeQL, Bandit and OSV scans on every pull request
- [![OpenSSF Scorecard][badge-scorecard]][link-scorecard]
  [![OpenSSF Best Practices][badge-cii]][link-cii]
- a [changelog](CHANGELOG.md) that lists what broke as well as what's new

Read it and judge for yourself. If you have questions or doubts, open an
issue.

> *TL;DR: Python → Stack Overflow → too many local models and copy-pasting →
> Claude, and me as a reviewer of sorts. My own server gets to break first.
> Hasn't happened yet.*

## Contributing

Issues and pull requests are welcome, see [CONTRIBUTING.md](CONTRIBUTING.md)
for dev setup and conventions. The test battery is one command, and CI runs
exactly that:

```bash
python tests/run_all.py
```

> *TL;DR: one command. If it fails, bring a fix.*

## License

[GNU AGPL-3.0][link-license]: free to use, change and self-host; derived
work and network-hosted forks must stay open source. Ported components keep
their original licenses, listed in
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

The Curatarr name, logo and wordmark (everything in `assets/brand/` and the
icons made from it) are not covered by the AGPL-3.0: all rights reserved. A
fork is welcome to the code, under its own name and logo. What you can do
with them is in [assets/brand/README.md](assets/brand/README.md).

> *TL;DR: fork away, but get your own logo. I paid my artist, go pay yours.*

## Acknowledgements

- [SoulSync](https://github.com/Nezreka/SoulSync): several robustness
  patterns (entity pins, playlist reconcile, staleness guards) are ported
  from it under MIT.
- [Ollama](https://ollama.com), [ChromaDB](https://www.trychroma.com) and
  [FastAPI](https://fastapi.tiangolo.com) carry the stack.
- The [\*arr](https://wiki.servarr.com) projects,
  [Plex](https://www.plex.tv) and [Jellyfin](https://jellyfin.org), which
  Curatarr is useless without. No watch history, and it's just a snobby
  media critic burning your time and electricity.
- [Shoko](https://shokoanime.com), whose server keeps the anime collection
  matched to AniDB and takes Curatarr's watched reports.
- Metadata from [TMDB](https://www.themoviedb.org),
  [OMDb](https://www.omdbapi.com), [AniList](https://anilist.co),
  [MyAnimeList](https://myanimelist.net),
  [MusicBrainz](https://musicbrainz.org), [Last.fm](https://www.last.fm)
  and [Wikipedia](https://www.wikipedia.org) (text under
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)).
  Contains information from
  [anime-offline-database](https://github.com/cedya77/anime-offline-database)
  (manami-project, continued by cedya77), made available under the
  [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/). The same
  credits sit behind the **Credits** button in the app's sidebar.

> *TL;DR: standing on a lot of shoulders. Let's hope they hold.*

> This product uses the TMDB API but is not endorsed or certified by TMDB.

<!-- badges -->
[badge-release]: https://img.shields.io/github/v/release/Randomname653/Curatarr
[link-release]: https://github.com/Randomname653/Curatarr/releases/latest
[badge-license]: https://img.shields.io/badge/license-AGPL--3.0-blue
[badge-tests]: https://github.com/Randomname653/Curatarr/actions/workflows/tests.yml/badge.svg
[badge-local]: https://img.shields.io/badge/LLM-100%25%20local-E5A00D
[badge-scorecard]: https://api.scorecard.dev/projects/github.com/Randomname653/Curatarr/badge
[link-scorecard]: https://scorecard.dev/viewer/?uri=github.com/Randomname653/Curatarr
[badge-cii]: https://www.bestpractices.dev/projects/14459/badge
[link-cii]: https://www.bestpractices.dev/projects/14459
[link-license]: LICENSE
[link-tests]: https://github.com/Randomname653/Curatarr/actions/workflows/tests.yml
[link-ollama]: https://ollama.com
