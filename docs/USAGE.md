# Usage guide

How to live with a running Curatarr. Installing it is in the
[README](../README.md), a NAS with a PC helping out in [NAS.md](NAS.md), and
when something breaks, [TROUBLESHOOTING.md](TROUBLESHOOTING.md). How it works
inside is in [ARCHITECTURE.md](../ARCHITECTURE.md).

**Contents:** [The first few days](#the-first-few-days) ·
[Bringing your history](#bringing-your-history) ·
[Where things live](#where-things-live) ·
[Changing the models](#changing-the-models) ·
[Command-line helpers](#command-line-helpers)

---

## The first few days

Curatarr is useful from the first minute, but it only gets good once it
knows your library. That takes hours to days, depending on how big the
library is and how fast your card is.

1. **The first sync reads your watch history** and sorts every play to the
   member who watched it.
2. **Enrichment starts by itself.** Curatarr looks up every title and
   writes a profile for it, watched titles first. You can follow it in
   **Activity**, and Knowledge Base → **Overview** shows how far each
   library is.
3. **Taste gets real after a few hundred titles.** Before that,
   recommendations lean on genres more than on what a title is actually
   like.
4. **Deletion proposals wait for profiles.** A title without one is
   skipped, not judged on a two-line synopsis, so the list fills up as the
   profiles come in.

You can close Curatarr at any point. Nothing is lost, whatever was due gets
picked up at the next start.

**Leaving the PC alone for a while?** Open Knowledge Base → **Enrichment**,
pick the hours and press **Keep working**. Until then Curatarr works through
everything that is due on the GPU (enrichment, Wikipedia significance,
reception, lyrics, taste, recommendations) without its usual 30-minute
breaks, and keeps Windows awake. Your power settings stay as they are. It
stops by itself when nothing is left, or when you press **Stop**.

> *TL;DR: useful on day one, opinionated by day six to nine.*

## Bringing your history

Years of streaming tell the curator more than a fresh library ever could.
Spotify and Netflix both send their export by email and take their time, so
ask for it a few days before you set Curatarr up. Drop the files into the
setup's **History** step, or later under Settings → **Users**. After the
first sync you attach them to a household member there.

**Spotify**: the *extended* streaming history. It goes back to the account's
first day, the plain "account data" only covers one year.

1. Open [spotify.com/account/privacy](https://www.spotify.com/account/privacy/).
2. Tick **Extended streaming history** and request it. It arrives within
   about 30 days, usually sooner.
3. Drop the whole `my_spotify_data.zip`, or the
   `Streaming_History_Audio_*.json` files inside it.

**Netflix**: the viewing activity of every profile.

1. Open [netflix.com/account/getmyinfo](https://www.netflix.com/account/getmyinfo)
   and request your data. It arrives within about a week.
2. Drop the whole zip (Curatarr reads its `ViewingActivity.csv`), or one
   profile's `NetflixViewingHistory.csv` from **Profile → Viewing activity
   → Download all**.

Every profile in the file shows up with a household member to attach it to.
A profile left on *skip* is not imported. The plays count like plays on your
media server, matched onto the titles in your library. Importing the same
files twice adds nothing.

> *TL;DR: request the exports today. Spotify takes up to a month, Netflix
> about a week.*

## Where things live

Sorted the way the sidebar is. *(admin)* marks what only the admin sees.

**Discover**

| Task | Why you'd want it | Where |
|---|---|---|
| Sync watch history now | You just watched something and want it counted before the daily sync | History & Taste → **Force sync** |
| Recompute taste | After a big import or a lot of ratings, so recommendations catch up now and not overnight | History & Taste → **Recompute taste**, or per library under Knowledge Base → **Enrichment** |

**Library**

| Task | Why you'd want it | Where |
|---|---|---|
| Browse, or add through Sonarr, Radarr, Lidarr | Add a film or series without opening the arr, with what Curatarr knows about it right next to it | **TV Shows**, **Movies**, **Music** |
| Re-enrich one title | Its summary is wrong or outdated: a new season, a sequel, an award | Any row → **Re-enrich** (metadata, summary or both) |
| Music without Lidarr | Your music lives in Plex and you don't run Lidarr | Nothing to set up. A daily walk indexes your Plex music and the **Music** page runs on it (badge "Plex index") |
| Wanted artists (no Lidarr) | Someone wants an artist and there's no Lidarr to grab it | Recommendations → **+ Add** (owner) or **Wish** (members), or **Wish** in the Spotify backlog. Music → **Wanted** lists them with who asked, green once Plex has them. The owner fulfils them in SoulSync and can remove any, members take back their own |
| Artists you stream on Spotify but don't have | The gap between what you listen to and what's on the server | Music → **Spotify backlog**. With Lidarr one click adds them, with SoulSync **Wish** puts the played tracks on its wishlist, otherwise they go to **Wanted** |

**Curate** *(admin)*

| Task | Why you'd want it | Where |
|---|---|---|
| Go through deletion proposals | Free up space without deleting what someone still loves | **Deletions**: **Keep**, **Discuss** or **Delete** on the card, the rest under **More**. The reason you type into Keep or Delete is what Curatarr learns from. Keep pauses a title for 90 days. Tick **Protect permanently** in its dialog to stop it for good (you can lift that under Curation) |
| Say an artist can go, or only one song *(Plex stars)* | One bad song shouldn't put an artist you like up for deletion | In Plex, one star on the **artist** puts the artist forward, however often you played them. One star on songs only does when at least two different songs have it and you played the artist fewer than ten times. Either way it only counts while nothing of the artist is rated higher |
| Delete several at once | A long list you agree with, without clicking through every card | Deletions → tick the cards → **Delete selected** in the bar at the bottom. One reason for all of them, if you like |
| Titles that came back after a delete | An import list, a request or SoulSync brought back something you had deleted | Deletions → **Back after deletion** (only there when there are some): **Delete again**, **Dismiss** (back into the normal analysis) or **Keep** |
| Fix a title matched to the wrong work | Two works share a name and the profile describes the wrong one, so its verdict is off too | Proposal card → **More** → **Fix match** |
| Protected titles, learned principles, downscale and redundant storage | See what Curatarr has learned from you and undo it, or win back space without deleting anything | **Curation**, one section each |
| Anime you love on a censored release | You only have the TV broadcast, and the disc is uncensored | Curation → **Upgrade candidates** lists anime whose files are TV or web releases while AniDB says the Blu-ray/DVD is uncensored. **Search releases** asks Sonarr's indexers for uncensored or Blu-ray releases. Alpha at best, but it's there |
| Anime filed as TV, or the other way round | In the wrong library a series gets the wrong quality profile and series type in Sonarr | **Reclassify**: tick the rows, then **Apply selected** in the bar at the bottom. Sonarr gets the new root folder, series type and quality profile and moves the files. If anime and TV share one root folder, nothing moves: it only fixes series type and quality profile. Which root folder and profile count as anime is set in Settings → Arr apps → Sonarr, and new anime from Curatarr goes there too. Left alone, Curatarr reads it off Sonarr (a root folder that holds anime, a profile with "anime" in its name). With neither a root folder for anime nor an anime profile there's nothing to sort, and the page doesn't show up |

A proposal that feels wrong is best argued with: **Discuss** opens a thread
with the curator. Keeps and the reasons you give are learned and used on the
next proposals. That is how it's meant to get calibrated, not by tweaking
settings.

**System**

| Task | Why you'd want it | Where |
|---|---|---|
| What is running right now *(admin)* | Something seems slow or stuck and you want to know what it's busy with | **Activity** |
| How far each library is *(admin)* | To know whether recommendations and proposals are worth much yet | Knowledge Base → **Overview** |
| Titles that need a human *(admin)* | Wrong matches, unsure ones, titles not found again and again. Curatarr can't settle them alone, one pin settles them for good | Knowledge Base → **Needs attention**: filter by reason, then **Search & pin**, **Retry now** or **Ignore** on the row |
| Start enrichment by hand *(admin)* | Rarely needed, it runs on its own schedule. Maybe after adding a big batch of titles | Knowledge Base → **Enrichment** → **Start enrichment** |
| Work through the backlog while you're away *(admin)* | The GPU is free anyway | Knowledge Base → **Enrichment** → hours → **Keep working** |
| Find and requeue titles with missing metadata *(admin)* | A source was down for a while and left gaps | Knowledge Base → **Enrichment** → **More** → **Audit metadata** (a dry run first, it asks before it queues anything) |
| Lyrics on file, artists profiled | To see how far the music side is | Knowledge Base → **Music pipeline**, the line under the stats bar. Both walkers run with **Run maintenance now** on the Enrichment tab |
| Cache inventory (rows, age, size) *(admin)* | Disk space, or curiosity | Knowledge Base → Overview → Storage → **Cache inventory** |

**Settings**

| Task | Why you'd want it | Where |
|---|---|---|
| How the curator talks to you | Too nice for you, or too snobby | **Account** → **Tone**: Friendly, Neutral or Sharp. Each member picks their own |
| Which notifications you get | Something nags you | **Notifications**, every kind can be switched off |
| What needs fixing *(admin)* | The badge on Settings points here: a service refusing its key, an update, plays Curatarr can't place | **Health** |
| Which library holds what *(admin)* | A new library on the server, or one sorted into the wrong category | **Plex libraries** (on Jellyfin: **Jellyfin libraries**) |
| Change the models *(admin)* | A new model is out, or yours doesn't fit the card | **Integrations** → **Ollama & models**, see [Changing the models](#changing-the-models) |
| Switch an outside service off, or add a key *(admin)* | You don't want a service asked any more, or you got a new key | **Integrations**, sorted by area. Each service has its switch at the top of its block |
| MyAnimeList scores and search *(admin)* | Better anime scores and search | Integrations → **MyAnimeList client ID**, free at myanimelist.net/apiconfig (app type "other"). Without one, MyAnimeList isn't asked at all |
| Share the GPU with games and other tools *(admin)* | You game or render on the same machine | Integrations → **Sharing the graphics card** |
| Import Spotify or Netflix history *(admin)* | Years of streaming tell the curator more than your library does | **Users** |
| Switch a member off, or delete their data *(admin)* | Someone moved out, or wants Curatarr to forget them | **Users**: **Disable** switches them off and keeps the data, **Delete data** removes history, ratings, taste, chats, memories, picks and protections. See [PRIVACY.md](PRIVACY.md) |
| Where anime goes in Sonarr *(admin)* | Anime and TV live in different root folders or quality profiles | **Arr apps** → Sonarr: anime root folder and anime quality profile ("Same as TV shows" if anime shares them). Only shows where Sonarr holds anime |
| A PC lending its GPU, dependencies, model updates *(admin)* | After an update, or when a model has new weights | **Maintenance** → **Compute nodes**, **Dependencies**, **Model updates** |

**Anime and Shoko** *(admin, optional)*

| Task | Why you'd want it | Where |
|---|---|---|
| Report anime you watched to Shoko | Your Shoko collection (and AniDB MyList, if Shoko passes it on) stays up to date without Shoko's Plex plugin | Settings → **Integrations** → **Shoko (anime)**: the Shoko URL and an API key (one per Shoko user, comma-separated; each goes to the Curatarr user named in that Shoko user's Plex usernames), then **Test connection**. Every 6 hours each finished anime episode is marked watched in Shoko with the day you watched it (Activity: "Anime watched, reported to Shoko"). Whether Shoko passes that on to your AniDB MyList is Shoko's own MyList setting |
| Plays that found no Shoko episode | Some plays didn't land, usually because AniDB splits a season differently | Same card, **Without a Shoko episode**: per series and season, **Link…** searches your Shoko collection and pins the AniDB entry (episode N becomes its regular episode N, so pick the entry of that season). AniDB often splits a season into two halves (cours): link the first from episode 1, then **Link…** again with the episode the second one starts at. **Skip** stops the retries for what AniDB doesn't list (western cartoons filed as anime). **Unpin** lifts a pin, and the next run tries those plays again. Files Shoko itself didn't recognise are linked in Shoko |

> *TL;DR: the sidebar, top to bottom. If you can't see it, you're not the
> admin.*

## Changing the models

The setup wizard's Ollama step picks the models for your card. To change
them later:

1. Open Settings → Integrations → **Ollama & models**. Pick the curator
   (chat, verdicts, recommendations), the summarizer (enrichment) and the
   embedder (switching the embedder means every vector gets made again,
   which takes a while). The lists show what the benchmark recommends for your card,
   but any model from the [Ollama library](https://ollama.com/library)
   works.
2. **Save**, then **Rebuild models**. That downloads the new base models and
   builds Curatarr's own versions of them in Ollama. It can take a few
   minutes, the app keeps running.
3. Restart Curatarr.

When a model you already use gets new weights, Settings → Maintenance →
**Model updates** runs old against new on your own titles and lets you
decide. With a PC lending its GPU, its models have their own block,
**The node's models**, right below.

When the bench finds a better summarizer than the one your install runs
(currently `gemma4:12b`, or `gemma4:e4b` / `qwen3.5:4b` on smaller
cards), the bell offers the switch. **Measure time** downloads it and
re-summarizes a few titles to estimate how long the whole library takes,
then throws those results away. With the estimate in hand you pick **Switch +
re-summarize now**, **Switch, re-summarize later** (the Knowledge page has
**Re-summarize** per category) or **Keep current**. **Later** asks again in a
week.

**Without the GUI** it's the same in three steps: set `BASE_CURATOR_MODEL`
and/or `BASE_SUMMARIZER_MODEL` in `.env`, run `python build_models.py`,
restart. On Windows, `start.bat` checks the models at every start and
builds a missing one for you; the tray only warns and points you to
`start.bat`.

**Will it fit?** On a card with less than 24 GB, pick a curator whose
download size (on its Ollama library page) leaves a few GB of VRAM for the
conversation. Smaller models work. They reach the same verdicts on the clear
cases, their reasoning is just less careful in the gray zones.
`python build_models.py --check` estimates it before you load anything and
warns when the curator and its context won't fit. Once it is loaded,
`ollama ps` tells you for sure: the PROCESSOR column says `100% GPU` when it
fits and shows a CPU share when it doesn't. A model with a CPU share is an
order of magnitude slower.

**A small card (8 to 12 GB) with an 8B to 14B curator:** set the
**Curator profile** to small (`LLM_PROFILE=small`). It halves the context window to 8k tokens and
gives the deletion judge a shorter, step-by-step version of its rules, which
small models follow better. Two finer settings sit next to it:

- `CURATOR_NUM_CTX` sets the window directly (0 keeps the profile's
  default).
- `CURATOR_NUM_GPU=-1` lets Ollama split a curator that doesn't fit between
  GPU and CPU instead of failing to load it. Slower, but it runs.

Both sit in the same **Ollama & models** block (or `.env`). Rebuild the
models after changing either one.

**A few more knobs:**

- **Enrichment too slow?** A faster summarizer helps more than anything
  else. `ARR_PRE_ENRICH_BATCH` in `.env` sets how much the nightly pre-pass enriches.
- **Gaming on the same machine?** Curatarr knows the common launchers. When
  a big program it doesn't know shows up, the bell asks whether it's a
  game, and your answer sticks. For one it still misses, add
  the `.exe` to `EXTRA_GAME_PROCESSES` in `.env`. Either way the models
  leave the VRAM while it runs.
- `MAX_CONCURRENT_CURATOR` in `.env` stays at 1 on a single GPU. That's on purpose.

> *TL;DR: pick, Save, Rebuild models, restart. Then check that `ollama ps`
> says `100% GPU`.*

## Command-line helpers

You'll rarely need these. The app does all of it by itself, these just do it
now. Run them from the Curatarr folder with Curatarr's Python: activate the
venv first (`venv\Scripts\activate` on Windows, `source venv/bin/activate`
elsewhere), or call its Python directly, for example
`venv\Scripts\python update_db.py`.

| Command | What it does |
|---|---|
| `python -m src.services.data_custodian --sprint 10` | **Keep working** for 10 hours from the console. Any number up to 24 works, `1.5` too; `--sprint 0` stops it |
| `python update_db.py` | Apply database migrations without starting the server (every start does the same). Stop Curatarr first, it refuses to run while the server is up. It writes a `curatarr.pre-migrate-<date>.db` backup next to the database before it changes anything |
| `python build_models.py` | (Re)build the Ollama model tags from `.env` |
| `python import_spotify.py <dir> [--user N]` | Spotify import without the browser, the same engine as Settings → Users |
| `python run_pipeline_spotify.py` | Start the music pipeline by hand |
| `python scripts/music_enricher.py` | Clear a big music backlog in a separate process |
| `python scripts/mbid_speedrunner.py` | Look up MusicBrainz ids in bulk |
| `python scripts/facts_speedrunner.py` | Clear the archive-metadata backlog in one go (`--only wikidata` or `--only omdb` leaves the GPU alone; `--skip-significance` doesn't, reception still needs the summarizer) |
| `python -m src.services.shoko_sync --plan` | What the next Shoko sync would report, play by play, without writing anything |
| `python scripts/dedupe_watch_history.py` | Report plays that record one viewing twice (`--apply` removes them) |
| `python scripts/rebind_server.py --to jellyfin` | Move the install from Plex to Jellyfin (or back with `--to plex`) and keep history, profiles, vectors and open proposals. A dry run by default. `--write` needs Curatarr stopped, backs up the database and prints the `--undo` command. Both servers have to be set in `.env` ([JELLYFIN_DESIGN.md](JELLYFIN_DESIGN.md) §8) |

`music_enricher.py`, `mbid_speedrunner.py` and `facts_speedrunner.py` skip the
daily batch limits. The first two take the same lock as the app's music
pipeline, so only one of them runs at a time. `run_pipeline_spotify.py` takes
no lock: don't start it while the app's own music pipeline is running.

> *TL;DR: the app does all of this on its own. These are for the impatient.*
