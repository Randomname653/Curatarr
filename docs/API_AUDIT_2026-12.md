# API audit, December 2026

Every outside API Curatarr calls, checked against the provider's current docs (and, for keyless public
APIs, a few live requests) by five audit agents on 2026-12-03. Each claim below was spot-checked in the code
where marked ✔. The agents' full notes are not part of the repo.

The pattern behind most bugs: a client sorts an answer into the wrong bucket.

| bucket | meaning | what should happen |
|---|---|---|
| found | a record | use it |
| miss | the provider says "no such thing" | record it, back off for days |
| transient | throttled, down, timed out | keep it due, back off, retry later |
| config | bad or revoked key, wrong URL | stop the batch, tell the owner |

## A. Answers in the wrong bucket (user-visible)

| # | API | what happens now | effect | |
|---|---|---|---|---|
| A1 ✅ #423 | Last.fm | any non-200 = transient; "not found" comes as 404 + error 6 → retried forever. Reverse: a 200 with error 29/11/16/10/26 = "not found", cached 7 days (artist and track). Single tag / similar artist arrives as a bare dict, not handled. The matcher already reads error codes; the enrichment path does not | the music lane skips ~all items as "Last.fm unavailable" | ✔ |
| A2 ✅ #423 | MusicBrainz | 400 "Invalid mbid" = transient forever; 503 Retry-After ignored, no backoff | stuck rows; we keep hammering while throttled | |
| A3 ✅ #423 | TMDB | 401 (bad/suspended key) returns `{}` like a 404 → every title stamped "not found"; reviews 404 = transient forever | a key problem poisons the library | ✔ |
| A4 ✅ #423 | OMDb | status ≠ 200 returns before reading the body; OMDb sends "Request limit reached!" / "Invalid API key!" with 401, so the quota-spent branch is dead | quota burnt all day; bad key "transient" forever | |
| A5 ✅ #423 | AniList | lookup by id: 404 = transient (live-checked); pacing ignored the live X-RateLimit-Limit (30/min degraded); reception bypassed the pacer | dead ids retried forever | |
| A6 ✅ #423 | Wikidata / Wikipedia | a 200 with an `error` object reads as "no hits" = definitive miss | a throttle stamps "no article" | ✔ |
| A7 ✅ #423 | MAL, Deezer, AnimeThemes (+ fanart.tv, OpenSubtitles) | MAL 401/403 = transient; Deezer and AnimeThemes put errors in a 200 body, read as "nothing" and cached | silent misses | |
| A8 ✅ #423 | Ollama | embed: 404 (model missing), 400 and outage all = `[]`, one bad input blanks a 32-item batch; chat stream: a mid-stream error or a cut-off answer is saved as a finished turn | missing vectors; broken chat turns kept | |

## B. A neighbour's outage counted as "not there"

| # | service | now | effect | |
|---|---|---|---|---|
| B1 ✅ #423 | Shoko | `_get` returns None for 404, 401, 5xx and timeouts alike; a play then counts an "unmatched" attempt, and after the last attempt it is never sent again | watched-state never reaches Shoko for plays synced during an outage (Curatarr's own history is unaffected) | ✔ |
| B2 ✅ #423 | SoulSync | 401/403/429/5xx/timeout = "artist not in SoulSync"; the thinner profile is cached 30 days | weaker music profiles after a SoulSync hiccup | |
| B3 ✅ #423 | Plex, Jellyfin | 401/403 = "retry next sync" (only playlists know 401) | a revoked token fails silently | |

## C. Data correctness

| # | where | now | effect | |
|---|---|---|---|---|
| C1 ✅ #423 | anime-lists mapping | TVDB → AniDB is last-row-wins, `defaulttvdbseason` ignored (e.g. one TVDB series maps to AniDB 1, 4, 5, 6) | a Sonarr anime can resolve to a later season or the specials | ✔ |
| C2 ✅ #423 | arr recent imports | one page of 250 history records read as the whole 60 days | "Just arrived" drops older imports | |
| C3 ✅ #423 | arr add | every 4xx becomes "502 add failed"; "already added" reads as an outage | confusing error | |

## D. Knocking politely

- ✅ #423 One User-Agent (`Curatarr/1.0 (+repo url)`, `http_client.USER_AGENT`) on TMDB, OMDb, AniList, MAL, Last.fm and Deezer; Plex and the LAN apps keep httpx's default (local, no etiquette asked).
- ✅ #423 AniList: the live limit is 30/min; we pace at 80/min and never read `X-RateLimit-*`; `reception.py` bypasses the limiter.
- ✅ #423 MusicBrainz: honours Retry-After (2-60 s pause). Open: the app version in the UA (all UAs say 1.0).
- TMDB: ✅ #423 one details call with `append_to_response` instead of four; the raw call sites send the UA. Open: they still bypass the shared semaphore and 429 handling (posters, search, /find).
- ✅ #423 Conditional downloads (ETag / If-Modified-Since) for anime-offline-database (60 MB) and anime-lists; a failed offline-db download rests 6 h. The update check honours GitHub's rate-limit headers instead (open: ETag there).
- Open: Plex: page the big library and ratings listings; consistent `X-Plex-*` headers (touches the sync, its own PR).
- ✅ #423 arr: a read retries 502/503/504 twice (2 s, 4 s); the API key in the X-Api-Key header everywhere. The unused Tautulli client (wrong `action=` parameter, never called) is gone.
- ✅ #423 Wikidata: SPARQL on the new query backend (`query-next.wikidata.org`); a side-by-side check gave the same rows in under a second where the old host answered 502 or took 3-9 s.

## E. Fields we pay for and drop (later)

AniList `idMal` (MAL looked up by id instead of a fuzzy title search), anime-lists tmdb/imdb/season attributes,
AnimeThemes beyond OP #1, others in the agents' notes.

## Order

1. A1 + A2: unblocks the music lane now.
2. The rest of A, plus a "config" bucket that stops the batch and says so in the bell (#391 already tells the
   owner when a service is unreachable).
3. B and C.
4. D, as one politeness pass.
5. E, feature by feature.
