# Screenshots

The images the README shows, and how to make them again.

```
docs/screenshots/
├── desktop/        1440×900 at 1x       scripts/capture_screenshots.py
└── mobile/         390×844, stored at 1.5x   scripts/capture_screenshots.py
```

**Contents:** [The demo household](#the-demo-household) ·
[Capturing](#capturing) ·
[The shot list](#the-shot-list) ·
[Before you commit a capture](#before-you-commit-a-capture)

## The demo household

The README shows a demo household on a real library, not anyone's real
viewing: Jane Doe, the fictional owner of
[CURATOR_EXAMPLES.md](../CURATOR_EXAMPLES.md), and Sam, who shares the home.
The titles on the frames come from that real library. The numbers do not:
every count, size and percentage is a joke placeholder (69 %, 420 of 690,
9001, 80.08 GB), so no frame tells how big anyone's library or server is.
One script builds it and takes the frames, the same every time:

```bash
python scripts/demo/build_demo.py --source <the live install's data folder>
```

1. **This checkout's code** (`git archive HEAD`) in a demo folder
   (`%TEMP%/curatarr-demo` by default; it carries a `.curatarr-demo` marker
   and nothing else is ever deleted).
2. **The live install's newest nightly backup** (`backups/curatarr_*.db`)
   as the database, and the nightly cache snapshot (`backups/caches`: the
   enrichment cache, music index, lyrics, anime maps and the vector store),
   both made with SQLite's backup API, so the demo has today's library and
   today's schema. The source install needs `BACKUP_CACHES=true` in its
   `.env` (the snapshot is off by default) and, to copy backups off a share,
   `BACKUP_GROUP_READABLE=true`. A running install's own files are never copied: they
   are open, and a share refuses them. Each copied database is checked.
3. **Its own `.env`:** a fresh JWT secret; from your `.env` only the model
   names, Ollama, the metadata keys, and Radarr/Sonarr (read only, for the
   deletion analysis). The media server, SoulSync and the node are blank,
   so the copy can write to nothing outside itself. No value is printed.
4. **Scrubbed** (`scripts/demo/seed.py`): every row that belongs to a
   person goes (watch history, chats, discussions, proposals, memories,
   principles, swipes, ratings, protections, messages, recommendations,
   taste vectors, Wrap-Ups, any other table with a `user_id`, and the app
   state that names anyone). The two accounts become Jane Doe (the admin)
   and Sam, with no Plex token. Text a model wrote in the live install's
   context goes too, though no person row holds it: stored deletion
   verdicts and their pitches, Wrap-Up answers, nanogenre names, notes on
   findings and matches, live session snapshots; step 7 writes what the
   frames need again. Plot summaries and studio notes stay: they describe
   the titles, not the household or the server.
5. **An invented 2026.** Jane: slow-burn horror and sharp satire (films,
   Severance, Dark, Midnight Mass, late-night anime) and trip-hop and dream
   pop; three episodes of The Big Bang Theory, then nothing. Sam: The Big
   Bang Theory from the start, and back to it. Only world-famous titles and
   artists, so the picks say nothing about whose library it is. Episode
   lists and runtimes from TMDB, tracks from the Plex music index. A title
   the library no longer has is skipped and named.
6. **Served without its scheduler** on loopback, with tokens minted from
   the copy's own secret.
7. **Real output on top,** through the app's own API with the production
   models, as much as the frames show: nanogenre names, Jane's taste
   profile and recommendations, the household Wrap-Up 2026 with its story,
   one chat question ("tell me something about the big bang theory"), a
   deletion analysis of the films, every film judged afresh (no stored
   verdict is left to reuse, so this step takes the longest). Close games
   first: they share the GPU.
8. **The frames** below, written into this checkout's `docs/screenshots`,
   with every household number swapped for a joke (see
   [Capturing](#capturing)).

`--stages serve,capture` shoots again without rebuilding; `--stages serve
--keep-running` leaves the copy running to look at by hand.

> *TL;DR: a real library's titles, an invented household, joke numbers,
> one script.*

## Capturing

You need a configured instance: libraries mapped and history synced. Until
then, the admin's onboarding takes the page and no view can open. Use an
admin session, because Deletions and Curation are admin views.

```bash
pip install playwright && python -m playwright install chromium
# Browser console on the running Curatarr, signed in as the admin:
#   localStorage.curatarr_token
export CURATARR_TOKEN=...            # keeps it out of the shell history
python scripts/capture_screenshots.py --url http://localhost:8000
python scripts/capture_screenshots.py --only phone      # one viewport
python scripts/capture_screenshots.py --only wrapup     # one view, both viewports
```

The script is read-only: it navigates, opens the More drawer, the install
dialog and the Wrap-Up story, and never approves, rejects, sends or starts
anything. Every run gives the same frames:

- fixed viewports;
- dark scheme and reduced motion, so springs and fades are captured at
  rest;
- posters that are on screen are loaded before each shot;
- the Wrap-Up on the calendar year 2026; the bento with its story closed,
  the story shots stepped to the slide they name;
- the account name replaced with `--name` (default "Jane Doe");
- every household number a joke. Before each shot, counts of ten and
  more, sizes (KB to TB), percentages, badge counters and compact counts
  (1.2K) in the page's text, tooltips and placeholders become meme values:
  69 %, 42 need attention, 420 of 690 movies, 670 shows, 6,967 music
  titles, 1,337, 9,001, 404, 80.08 GB, 4.20 TB. Within a frame the same
  number always gets the same joke, and "N of M" stays N ≤ M. Model text
  on screen (a deletion reason, a Wrap-Up story) is masked the same way.
  What stays: years (1968), dates, clock times, durations (45 min, every
  24 hours), version strings (v1.3.0), episode markers (S01E03, Season 2),
  ratings (7.8, 8.1/10), tech labels (1080p, 4K, HDR10), numbers below
  ten, 0 and 100 %, and the numbers in a title's own element ("12 Angry
  Men" on its card). After the shot the page is read again; if the app
  drew a new number in between, the frame is masked and taken again,
  three tries, then the shot fails. The rules are in
  `scripts/demo/meme_numbers.py`, tried on sample strings by
  `tests/test_demo_meme_numbers.py`. `--real-numbers` turns this off for a
  look at your own install, never for frames you commit.

It exits non-zero when any shot fails, names the shot and the reason (a
refused token, a view that did not open, numbers that would not hold
still), and still writes the others.
The phone frames are captured at 3x and stored at 1.5x: the README shows
them 200 px wide.

> *TL;DR: admin token in, the same frames out with joke numbers, and
> nothing gets clicked that changes anything.*

## The shot list

| File | View | What it shows off | Used in |
|---|---|---|---|
| `desktop/home.png` | `#chat` landing | The start page: Tonight card, last plays, chips | README → hero |
| `desktop/history.png` | `#history` | Sync, stats, taste per category, recent plays | README → Features → History and taste |
| `desktop/swipe.png` | `#swipe` | One title at a time | README → Features → Swipe |
| `desktop/curation.png` | `#curation` | Protected, downscale, upgrade, redundant, rules | README → Features → Curation |
| `desktop/activity.png` | `#tasks` | Background tasks with live progress | README → Features → Activity |
| `desktop/movies.png` | `#arr-radarr` | The Radarr library | README → Features → Movies and music |
| `desktop/music.png` | `#arr-lidarr` | The music index, Wanted, streamed backlog | README → Features → Movies and music |
| `mobile/home.png` | `#chat` landing | The start page on a phone | README → Features → On a phone |
| `desktop/wrapup.png` | `#wrapup`, year | Hero archetype over the bento grid of earned tiles | README → Features → Wrap-Up |
| `mobile/story-clock.png` | story → clock | The hours round the clock | README → Features → Wrap-Up |
| `mobile/story-river.png` | story → river | Nanogenre hours month by month | README → Features → Wrap-Up |
| `mobile/story-consensus.png` | story → consensus | Your hours against the community's score | README → Features → Wrap-Up |
| `mobile/story-pair.png` | story → roast and toast | The curator's two lines | README → Features → Wrap-Up |
| `desktop/chat.png` | `#chat` | The curator's answer from the viewing record | README → Features → Chat |
| `desktop/deletions.png` | `#deletions` | Proposal cards with verdict, case and Why? | README → Features → Deletion proposals |
| `mobile/chat.png` | `#chat` | The floating glass dock with the raised Chat button | README → Features → On a phone |
| `mobile/swipe.png` | `#swipe` | One title at a time | README → Features → Swipe |
| `mobile/deletions.png` | `#deletions` | Proposals as cards | README → Features → On a phone |
| `mobile/bottom-sheet.png` | `#chat` + install dialog | A dialog as a glass bottom sheet | README → Features → On a phone |
| `desktop/recommendations.png` | `#recs` → Movies | Pitches with posters | README → Features → Recommendations |
| `desktop/knowledge-base.png` | `#enrich` | Coverage per library | README → Features → Library care |
| `mobile/history-cards.png` | `#history` | History and taste on a phone | README → Features → On a phone |
| `mobile/wrapup.png` | `#wrapup`, year | The bento in two columns | README → Features → On a phone |
| `mobile/more-drawer.png` | `#recs` + More | The drawer behind More | README → Features → On a phone |

Breakpoints, from `frontend/css/app.css`: the phone shell (glass dock,
bottom sheets, drawer) starts at **≤ 768 px**. Card-stack tables and the
two-column bento start at **≤ 640 px**. The 390 px frame is below both.

> *TL;DR: 24 frames, each with the README spot it fills.*

## Before you commit a capture

- [ ] Every title on screen is one you are happy to publish. The titles
      are a real library's.
- [ ] No real number on any frame. Every count, size and percentage reads
      as a joke (69, 420, 690, 1,337, 9,001, 404, 80.08 GB). A plausible
      one slipped past the masking: add its shape to
      `scripts/demo/meme_numbers.py` and its test, then capture that shot
      again. A number inside a title in running text ("12 Film KI" in a
      chat answer) may come out as a joke too; capture again or pick
      another question if it reads wrong.
- [ ] No real household member's name is visible: chat text, discussion
      threads, Activity rows, the bell. Only the account pill is replaced
      automatically.
- [ ] No LAN address, token or path: avoid Settings → Integrations and the
      arr views' root folders.
- [ ] Posters loaded. A grey `?` tile means the image proxy could not reach
      TMDB at capture time; capture that shot again.

> *TL;DR: if you wouldn't post it, don't commit it.*
