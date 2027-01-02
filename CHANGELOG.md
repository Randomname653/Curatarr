# Changelog

Condensed release history, newest first.

---

## Unreleased
- New: a page that waits 20 seconds for its answer logs what Curatarr was busy with, so slow starts
  can be traced (#186).
- Fixed: Reconsider no longer judges on an empty model answer, and "never completed" no longer
  counts as a finished watch; German texts name the German buttons (#187).
- Fixed: a title enriched from the chat or Reconsider gets its vector retried when embedding fails,
  like the nightly run (#188).
- Fixed: "Summary" re-enrich really re-summarises; the deletion debate knows Radarr films for the
  franchise check; a principle without a verdict is no longer stored as new; plus small fixes from a
  code audit (#189).
- Fixed: model checks no longer mistake one size of a model for another; titles in other scripts
  match the library; same-named albums no longer share a cache row; plus small fixes and hardening
  from a code audit (#190).
- New: "Lighten API load" reads MusicBrainz artists from the weekly dump instead of the API. Fixed:
  times shown 1-2 hours off; double clicks on model switches, two saves of settings at once and a
  few other races; an arr answering 5xx keeps the last list (#191).
- New: the curator reads much more of the data Curatarr already has: MusicBrainz tags, years, home
  and line-up, albums and discographies, Discogs profiles, the anime database's score and status,
  and IMDb crew, cast and ratings per season. Fixed: MusicBrainz ratings shown at half their value
  (#192).
- **Fixed:** a title whose TMDB release date is unreadable keeps its profile, only the year stays
  empty (#193).
- ROADMAP.md lists the work since 2.0.0 under v2.1.0 (#194).
- Move the deletion run's comparison space out of generate_deletion_proposals (#195).
- New: the curator knows which prizes a musician won, the critics' lists an album is on, and who an
  artist worked with, and the chat names them when asked (#196).
- Move the deletion run's cosine calibration out of generate_deletion_proposals (#197).
- **Fixed:** one malformed entry in Plex's history no longer stops the "which device played this"
  backfill from ever finishing (#198).
- New: asking the chat about a musician finds the musician, not a film of the same name, and small
  chat models recognise the title far more often (#200).
- Bump the github-actions group with 5 updates (#201).
- Fixed: exact token counts keep working with tokenizers 1.0 (#202).
- Weekly dependency refresh: the locks move to the newest versions within each pin's major (0.x:
  minor); the launchers raise them at the next start (#199).
- Fixed: a chat question no longer waits behind the background recommendation refill, and short band
  names written in capitals are found (#203).
- New: Curatarr's collections and playlists get their own posters (four of their titles, the
  Curatarr mark, the name) in Plex and Jellyfin, and the collections sort right after Kometa's
  "Personal Collections" separator instead of at the end (#204).
- **Fixed:** one unreadable Plex history event no longer sends every play of that sync to the admin
  account (#205).
- **Fixed:** an anime keeps its AniList data when one field of the answer is empty (#206).
- Fixed: one star on a song no longer puts its artist up for deletion. One star on the artist does,
  or on two different songs of an artist you hardly play (#207).
- Move the deletion run's pre-judge warm-up out of generate_deletion_proposals (#208).
- **Security:** Delete data overwrites the member's text in the database file on every system, and
  text from a title's metadata can't pose as your own words in the chat (#209).
- **Fixed:** a filter's block page in place of TMDB's answer no longer empties the trending titles
  or clears the notice about a refused key (#210).
- **Fixed:** the usage guide says which helper scripts really leave the GPU alone, which ones share
  the app's lock, and when one star on an artist counts (#211).
- New: Your keep and delete reasons and memories count for every title in a deletion run, and a
  comment on a bulk delete counts once instead of once per title (#212).
- Fixed: preparing title vectors in the background pauses between portions and waits for the
  curator, so recommendations no longer time out meanwhile (#213).
- Fixed: Titles that were removed from Plex and added again no longer count as never started (#214).
- **Fixed:** arrow keys on Swipe's category tabs no longer rate the card on top (#215).
- **Fixed:** a title that sits in two Plex libraries no longer reads as watched twice after the
  daily catch-up (#216).
- Fixed: a played song no longer counts as a play of an artist with the same name, in suggestions,
  deletion proposals and chat (#217).
- New: `CURATARR_DEV_DETAILS=1` keeps a local log of deletion scores and recommendations for
  comparing rankings later. Off by default (#218).
- Fixed: HDR, audio and subtitle languages are now read from Plex, so the deletion card can show HDR
  (#219).
- New: film picks from your library also count how widely known a film is, with places kept for pure
  taste and for new films. "Why?" says which one it was (#220).
- The recommendations router no longer re-exports the deletion and card-art services' functions
  (#221).
- **Fixed:** old views of episodes simply named "Episode 1" are no longer missing from later seasons
  (#222).
- New: the nightly backup also copies the score log, if you turned it on with
  `CURATARR_DEV_DETAILS=1` (#223).
- New: film picks from your library compare a film with your taste by what sets it apart from other
  films (#224).
- Fixed: the chat, the search and "Tonight" on the home page were slow with a large play history
  (#225).
- Fixed: Curatarr no longer asks why you dropped something you are still watching or already
  finished. It asks soon after you really stopped, also in the middle of a series (#226).
- New: daily jobs move into the night bit by bit and then run at about 04:03 (#228).
- Fixed: a chat message no longer waits behind the taste rebuild, which now starts when nobody is
  chatting (#227).
- Fixed: The deletion judge and Reconsider no longer treat a comment about a few titles as a dislike
  of a whole genre when it would hit a large part of the library (#229).
- Fixed: "You just finished this series" is only asked once every episode was seen, including the
  ones missing from the library (#230).
- New: Curatarr asks how a series started for you after the first episode, newest first, and counts
  its collections and "because you watched" picks as suggestions (#231).
- Fixed: genres, similar artists and mirrored likes from newer SoulSync versions are read correctly
  again (#232).
- **Fixed:** a mouse or the keyboard can open a Swipe card's full synopsis (#233).
- **Fixed:** Reclassify says what Sonarr answered when Sonarr returns an error (#234).
- ARCHITECTURE.md: the chat and proactive message chapters match the code (triggers, repeat
  horizons, follow-up questions, left-off series, routes, module list) (#235).
- Fixed: A title you delete right after talking about keeping it no longer ends up protected (#236).
- Fixed: Animated signs in anime subtitles no longer count as dialogue, so words per minute and
  vocabulary are right again (#237).
- Fixed: In deletion chats the curator now knows when another title with the same name is in your
  library (#238).
- Fixed: The tray icon no longer goes missing when Windows starts Curatarr before Ollama (#239).
- Fixed: A title you decided to keep in a discussion no longer stays listed under Deletions for
  minutes after you leave (#240).
- Internal: Tests keep the import structure from getting more tangled (#241).
- The deletion candidates and the import history behind "Just arrived" are read in one service, with
  one shared cache and error path for Radarr, Sonarr and Lidarr (#242).
- Fixed: Something you once said no longer protects unrelated titles from being proposed for
  deletion just because they share a word (#243).
- The enrichment run's pre-filter, which decides which titles are still due, is its own set of
  functions with its own tests (#244).
- The deletion run keeps its counts in one object, and its judge loop is tested on the running code
  (#245).
- Fixed: Artists with names in other scripts, such as Cyrillic or Japanese, no longer lose their
  MusicBrainz id, and such titles are no longer mixed up in the Plex watchlist, the Shoko sync and
  discussions (#246).
- The deletion run's reasons to leave a title unjudged sit in one table instead of six copied blocks
  (#247).
- Fixed: Shutting down during a model switch or a re-summarise run stops it cleanly before the
  database closes (#248).
- The deletion run's three floors that make a verdict the owner's call sit in one place instead of
  three copied blocks (#249).
- The deletion run builds a judged proposal in one named function instead of inside the judge loop
  (#250).
- The deletion run writes its closing report in one named function instead of at the end of the
  judge loop (#251).
- **Fixed:** a library keeps its collection shelves when the curator model has no new ones for it
  (#252).
- **Fixed:** on Jellyfin, a collection shelf that could not be written no longer costs the household
  last week's shelf (#254).
- The deletion run writes its progress to the Activity card through one small class instead of two
  nested functions (#253).
- Fixed: when the node's graphics card is too full and replies slow to a crawl, chat and the
  deletion re-check move to the server (#255).
- Internal: a deletion run decides what to judge in its own function (#256).
- Internal: a deletion run handles its turn on the graphics card in one place (#257).
- Fixed: a deletion run no longer writes one more text on the graphics card after a game has started
  (#258).
- Fixed: names in other scripts are kept apart in SoulSync, lyrics, credits, Discogs and
  ListenBrainz too, and chat buttons find those titles (#259).
- Fixed: a deletion run no longer spends minutes reading Sonarr's import history (#260).
- A whole chat turn is pinned by a characterisation test (#261).
- Fixed: the curator is told not to invent facts about a title without data, also when you name it a
  second time (#262).
- Move the choice of a chat turn's title into its own service (#263).
- Move the title lookup of a chat turn into the chat context service (#264).
- **Fixed:** an unreadable answer from Plex no longer erases a section's music moods or stops the
  sections after it, and one from MyAnimeList no longer stops an anime from being enriched (#265).
- Move what the household knows about a chat's title into its own service (#266).
- ARCHITECTURE.md: the Wrap-Up chapter matches the code (periods, how long facts and stories last,
  what is written ahead, routes) (#267).
- **Fixed:** a follow-up like "who directed that film?" in the chat keeps the title you were talking
  about (#268).
- Move the album a chat message names into the album dossier service (#269).
- What a chat reply is written from besides the title (taste, library items, memories, the
  conversation, learned rules) is gathered in its own service (#270).
- **Fixed:** In a deletion discussion the curator can tell two versions of the same title apart by
  their year (#272).
- **Fixed:** The review summary of a remade title is told which version it is about (#273).
- **Fixed:** "is the film any good?" in the chat no longer switches to a title called "any good"
  (#271).
- **Fixed:** How long a title has been waiting in the library is no longer an argument for deleting
  it (#274).
- **Fixed:** A few small awards are no longer enough for Reconsider to keep a title (#275).
- **New:** Films and series are only proposed for deletion once they have been out for 31 days
  (#276).
- **Fixed:** The reply to Reconsider no longer contradicts the verdict of the check (#277).
- **Fixed:** A nomination alone (except for an Oscar) no longer turns a deletion proposal into "your
  call" (#278).
- **Fixed:** Deletion notes no longer hold missing episodes, few awards or missing reviews against a
  title (#279).
- The messages a chat turn sends to the model are built and fitted to the window in their own
  service (#280).
- **Fixed:** A refused Spotify or Netflix upload says why (too large for the reverse proxy, or the
  HTTP status) instead of "Unexpected token … is not valid JSON" (#281).
- **Fixed:** A deleted artist is now blocked in SoulSync even if it shares its MusicBrainz id with
  another blocked one (#282).
- **Fixed:** the chat counts your own plays of an album, not everyone's, and knows the album without
  Lidarr too (#283).
- A chat turn's slot on the GPU is queued for, watched and handed back in its own service (#284).
- **Fixed:** when a proxy's page comes back in place of Jellyfin's answer, the login screen stays a
  Jellyfin one and the sign-in says Jellyfin did not answer (#285).
- The chat's reply is read off Ollama's stream in its own service (#286).
- **Fixed:** when plex.tv does not answer, the setup still finishes and builds its models, and the
  Plex sign-in says what is wrong instead of "Internal Server Error" (#287).
- The chat's request to Ollama, with its wait and its move to another host, is its own service
  (#288).
- **Fixed:** on Jellyfin, a proxy's answer in place of the server's no longer counts as an empty
  library: waiting deletions, music tags, profiles and playlists stay as they are (#289).
- Load the chat's model from the same service as its request (#290).
- **Fixed:** a note on a deletion card says when the model could not read it, and can be sent again,
  instead of only "Note saved" (#291).
- What follows a finished chat reply (saving it, reading it for a keep or an answer) lives in its
  own service (#292).
- Bump the github-actions group with 2 updates (#293).
- Weekly dependency refresh: the locks move to the newest versions within each pin's major (0.x:
  minor); the launchers raise them at the next start (#294).
- **Fixed:** Keep with a reason typed in pauses a title for 90 days as the dialog says; only
  "Protect permanently" protects it for good (#295).
- The numbers a chat turn logs (prompt size, Ollama's closing figures) are worked out in one place
  (#296).
- The one-tap actions under a chat reply are put together in one place, next to the title matching
  (#297).
- **Fixed:** Anime series no longer get the data of their film, a special or a later season; wrong
  records are found and fetched again (#298).
- What a forced enrichment run clears before it starts is one step of its own, next to the
  enrichment writer (#299).
- Collect an enrichment run's items in a step of its own (#300).
- **Fixed:** A title that Reconsider wants to keep no longer stays in Deletions after leaving the
  chat (#301).
- **Fixed:** New plays only refresh the recommendations of their own category, and a failed taste
  text no longer replaces the good one (#303).
- **Fixed:** The curator no longer remembers a wish to keep a title that was deleted right after
  (#302).
- **New:** Reconsider no longer deletes a title because of the automatic taste text alone. It uses
  what you wrote about other titles, can quote it, and gives both sides before its own view (#304).
- **Fixed:** Recommendations no longer come back empty when the server needs longer to load the
  model (#305).
- **Fixed:** Swipe keeps your keyboard place after exact stars and at the end of a deck (#306).
- **Fixed:** an enrichment run that fails says so in Activity, instead of showing as running until a
  restart (#307).
- **Fixed:** The daily lookup of music prizes no longer reads the whole album file, which could slow
  down the page while it ran (#308).
- **Fixed:** Posters that did not load in time are tried again instead of staying empty (#309).
- Stop a category during an outage in a step of its own (#310).
- **Fixed:** the log files no longer quote chat messages, memories or reasons, which Delete data
  could not remove, and an unreadable score log no longer keeps a deleted member's uploaded
  histories (#311).
- **Fixed:** Rediscover no longer empties when Radarr or Sonarr does not answer (#312).
- The NAS guide says when deletion runs wait for the node, and covers its working hours (#313).
- Bump minimatch from 11.0.18 to 11.0.31 (#314).
- **New:** The bell asks about an artist after about an album's worth of songs in a row, not only
  after three hours (#315).
- **Fixed:** Recommendations shows which category you are looking at, also when you come back to it
  or change the lane (#316).
- **Security:** a damaged or crafted Netflix file can't freeze the server or hide the list of
  waiting files (#317).
- **Fixed:** keeping a film no longer overwrites or misses its protection when a series shares its
  name or TMDB number, and the other way round (#318).
- Internal: removed the old deletion pitch path and the `PILLARS_ENABLED` switch; every deletion run
  uses the pillar judge (#319).
- Internal: the prompts for deletions moved to `src/prompts`, each with a note on who reads it and
  why it is worded so. No change in behaviour (#320).
- Internal: fixed a rounding error that made the AniList rest test fail now and then on Windows
  (#321).
- Internal: the chat prompts live in `src/prompts/`, each with a note on why it is there (#322).
- Internal: the prompts for chat starters, bell messages and the baked models live in `src/prompts/`
  (#323).
- Internal: the prompts for memories, protection and learned rules live in `src/prompts/` (#324).
- Internal: the prompts for recommendations, shelves and the library search live in `src/prompts/`
  (#325).
- Internal: the prompts for metadata, lyrics, significance and reviews live in `src/prompts/`
  (#326).
- Internal: the wrap-up, model check and shared prompts moved to `src/prompts/`, wording unchanged
  (#327).
- **Fixed:** Messages and check questions in the bell follow your language setting, and a plan to
  watch a title is no longer missed as a wish to keep it (#328).
- The wrap-up suite's stored-facts checks no longer depend on the year they run in (#331).
- **Fixed:** Deletion notes, the taste text, chat openers and the labels in the library search now
  follow your language setting (#329).
- **Fixed:** Plots, genres, learned rules and protection reasons show in your language (#330).
- **Fixed:** Film and series nanogenres in the Wrap-Up show in your language (#332).
- **New:** Each newly learned rule shows your own words it is based on (#333).
- Keep fetched data during a game in a step of its own (#334).
- An enrichment run's categories take turns in a step of its own (#335).
- An enrichment run summarises and saves one fetched title in a step of its own (#336).
- An enrichment run fetches one title in a step of its own (#337).
- An enrichment run fetches its categories side by side in a step of its own (#338).
- A Plex sync reads what the libraries list in a step of its own (#339).
- The page on keep and delete reasons names every place a reason is read from, and what a chat
  remark can't do (#340).
- **Fixed:** Recommendations keeps your place when you hide a title or leave a search (#342).
- The weekly profile audit reads the anime name list once instead of once per series (#341).
- **Fixed:** Reconsider now goes beyond the card, no longer apologises by script, and says what is
  new when you ask a second time. New card wording shows up with the next deletion scan (#343).
- **Fixed:** cancelling a large enrichment run no longer blocks every later one until a restart
  (#344).
- **Fixed:** Discovery no longer suggests titles you already own while Radarr, Sonarr or Lidarr is
  down; the earlier suggestions stay until the library can be read again (#345).
- **Fixed:** a finished chat reply no longer pulls you out of what you moved on to (#346).
- SECURITY.md covers deletions on Jellyfin, the Netflix import limits, everything the PC agent
  reports, and which outside text is cleaned but not fenced (#347).
- The library page reads its stored profiles in batches instead of several queries per title (#348).
- **Security:** a crafted subtitle file or Wikipedia article can't freeze the server (#349).
- **Fixed:** chats about a title no longer turn into a talk about deleting it, unless you ask
  (#350).
- **Fixed:** Chat keeps your place when a button you press disappears (Not now, Exit discussion,
  Retry and others) (#351).
- **Fixed:** the deletion scan no longer skips a day when Radarr, Sonarr or Lidarr is down; it tries
  again, and the card and Analyze say which one did not answer (#352).
- **Fixed:** the media server page says which Jellyfin plugin covers the time Curatarr was off, and
  that Playback Reporting has to be installed before the first sync (#353).
- What a Plex sync writes to the watch history is a step of its own (#354).
- **Fixed:** Chat's "Couldn't load this conversation's history" goes away when Retry works and there
  are no messages yet (#356).
- **Fixed:** a sentence you type in the chat is no longer searched as a title on TMDB and the other
  metadata services (#355).
- The daily search for anime stored under the wrong title opens its lookup files once per run
  instead of three times per series (#357).
- **Fixed:** talking about a deletion proposal is shorter and to the point: the curator names who
  else watches the title, believes what you say about yourself and stops once you have decided
  (#358).
- The lyrics job reads the artists' cache entries in batches instead of one by one (#360).
- Services reach Radarr, Sonarr and Lidarr without going through the library router (#359).
- Internal: the OSV scan skips a Pillow advisory in a part Curatarr does not use (#361).
- **Fixed:** an analysis queued on the Deletions page is no longer lost when Radarr, Sonarr or
  Lidarr is down as it starts (#362).
- The architecture page describes how recommendations and deletion proposals really run (#363).
- A chat message that agrees to a deletion no longer runs the keep check, whose answer was ignored
  anyway (#364).
- **Fixed:** a film or episode finished twice between two Plex syncs keeps both plays (#365).
- **New:** The deletion scan and Reconsider use one rule: top prizes, top ratings or a household
  member who watched it keep a title, "Delete" needs more than a taste mismatch, and everything else
  is your call with the reason on the card (#366).

## 2026-12-19, v2.1.0: progress you can see, a curator that sticks to the evidence
- **Fixed:** OpenSubtitles signs in again after a 401, new credentials lift the pause.
- **Security:** four `orjson` advisories are documented as unreachable (only ChromaDB's HTTP client
  and server use it, Curatarr runs neither) and excepted in the dependency scan until a fix ships
  (#2).
- Wrap-Up openings test answers from its fake services instead of the live archive (#3).
- Extract the OMDb client and its daily budget from media_enricher (#4).
- Extract Wikipedia significance fetcher from media_enricher (#5).
- Extract verified-data builder and formatter from media_enricher (#6).
- Extract AniList client and its shared pacer from media_enricher (#7).
- **Fixed:** the Level-2 scan reads a title's dialogue in a separate pass and judges from the full
  Wikipedia plot, ending included, instead of a raw subtitle dump and the one-paragraph teaser (#8).
- The bulk and on-demand enrichment paths share one id resolution (#9).
- **Fixed:** curator principle capture and recommendation follow-up feedback no longer fail with an
  `UnboundLocalError` when the memory pre-gate skips LLM extraction (#10).
- Deletion candidates and "Just arrived" read Radarr, Sonarr and Lidarr through the shared arr
  client (#11).
- Move the music wishes logic out of the library router into its own service (#12).
- The bulk and on-demand enrichment paths share one anime cross-reference lookup (#13).
- Radarr and Sonarr deletion-candidate listings read with the ARR_LISTING_TIMEOUT_S budget (#14).
- Single-item re-enrich logic moved from the library router into its own service (#15).
- Move chat title recognition out of the chat router into its own service (#16).
- Match-override candidate search, pin and unpin live in their own service module (#17).
- **Fixed:** pinning a match with a non-numeric ID shows "must be a number" instead of a server
  error (#18).
- Move the deletion executor out of the recommendations router into its own service (#19).
- Enrichment item collectors move from the enrichment router into their own service module (#20).
- Extract the enrichment DB writer from routers/enrichment.py (#21).
- Move the enrichment pipeline runner out of routers/enrichment.py (#22).
- Extract the small enrichment job runners from routers/enrichment.py (#23).
- Extract the chat discussion context builder from the chat router (#24).
- Extract the TMDB client from media_enricher (#25).
- Extract deletion scoring helpers from recommendations_engine (#26).
- Extract Plex technical profiles from plex_sync (#27).
- **Fixed:** an uploaded Spotify history is stored without the account name and IP address of each
  play (#28).
- Wrap-Up sound test no longer depends on live AniList and fanart.tv answers (#29).
- Move the single-delete orchestration out of the recommendations router into deletion_actions
  (#30).
- Move the bulk-delete runner into the deletion actions service (#31).
- Tests pin a whole deletion-proposal run end to end (#32).
- Move the taste summary and chat taste context out of plex_sync (#33).
- Protection-intent detection moves out of episodic_memory into its own module (#34).
- Move the deletion-comment and recommendation-feedback analysers into protection_intent (#35).
- **Fixed:** after condensing learned principles, the report says which rules said the same thing
  and which one replaced them (#36).
- **New:** the first enrichment run takes the biggest unwatched files first, so the first deletion
  suggestions come sooner (#37).
- **New:** the container takes `PUID`/`PGID` (default 568:568) and hands its data folder to that
  user; an Unraid template is in `deploy/unraid/` (#38).
- **New:** the delete dialog has a "Block re-import" box: untick it and an Arr import list may add
  the title again (#39).
- **Fixed:** Delete data on a member also deletes the Spotify and Netflix history files imported for
  them (#40).
- New: docs page on how keep and delete reasons work (docs/KEEP_REASONS.md) (#42).
- **Fixed:** a keep reason from a memory you later contradicted no longer keeps protecting that
  title (#43).
- New: the node's tray has Stop working (15 min to 4 hours, until restart, or until Resume working);
  Curatarr leaves the card alone meanwhile and unloads its models (#41).
- **Fixed:** a title whose model answer contains a stray backslash keeps its full profile instead of
  the thin fallback (#44).
- New: Deletions cards show the folder and the date the arr added the title (#45).
- Test fixtures use invented ids instead of real ids of well-known titles (#47).
- Subtitle lookups for anime no longer block the server while they read the enrichment cache (#48).
- **Fixed:** an uploaded Netflix history is stored without the country of each play (#50).
- Container test suite skips the publish-script checks when bash is missing (#51).
- Fixed: the chat counts its prompt with the model's own tokenizer, trims an over-long first message
  too, says when it is still waiting on the model, and no longer shows the data blocks' marker lines
  (#46).
- Extract poster and Deezer art fetching from the recommendations router (#49).
- Move chat memory extraction out of episodic_memory into its own service (#52).
- Fixed: the curator's re-check quotes the evidence on both sides and hands the call to you when the
  data is thin; titles enriched on demand now get reception, awards and significance too (#53).
- **Security:** the OpenSubtitles download link is fetched only from the internet, never from an
  address on your network (#54).
- **Fixed:** music enrichment no longer retries the same unknown titles every half hour after an
  aborted run; they now back off like any other miss (#55).
- Discussion prompt rules are tested on the built prompt instead of the source text (#56).
- Opening the chat no longer reads a music-only listener's whole history to build the opener chips
  (#57).
- **Security:** outside text in recommendation and deletion pitches reaches the model as data (#58).
- Fix an intermittent failure in the enrichment jobs test suite (#59).
- Deletion-candidate collection moves from the recommendations router into its own service module
  (#60).
- **Security:** outside text in the chat's title metadata reaches the model as data (#61).
- **Fixed:** missing data counts as neutral; IMDb votes for every title (#62).
- Extract chat title detection from the chat router into its own service (#63).
- **Security:** band members and AniDB tags in the chat's title metadata reach the model as data
  (#64).
- Chat hidden-context builder moved from the chat router into its own service module (#65).
- Wikipedia article-choice guards are tested on the running fetcher instead of the source text
  (#66).
- **Fixed:** the curator's stance after a Level-2 scan is recorded again (#67).
- Wikidata identity-join guards are tested on the running resolver instead of the source text (#68).
- **Fixed:** a busy MusicBrainz is named as such when music enrichment stops (#69).
- The significance version stamp is tested on the running code instead of the source text (#70).
- Test that studio notes, MusicBrainz lookups and memory extraction never cache a silent upstream,
  on the running code (#71).
- The franchise top-up's handling of a silent AniList is tested on the running code instead of the
  source text (#72).
- **Security:** outside text in "Because you watched" reaches the model as data (#73).
- Test the curator's shutdown eviction through the running lifespan instead of source text (#75).
- Test the curator monologue's one named retry on the running code instead of source text (#76).
- The judge's season note, novelist line and reception warm-up are tested on the running code
  instead of source text (#77).
- Fixed: the Level-2 scan no longer counts missing awards or critic scores against a title; Curatarr
  decides the verdict from quoted data lines and the curator explains it (#79).
- Significance-unchecked deferral guards are tested on the running code instead of source text
  (#80).
- **Security:** outside text in a title's metadata can no longer decide the Level-2 scan verdict
  (#82).
- The size line and the deletion-talk rules are tested on the running code instead of source text
  (#81).
- Bump the github-actions group with 3 updates (#74).
- Weekly dependency refresh: the locks move to the newest versions within each pin's major (0.x:
  minor); the launchers raise them at the next start (#78).
- The consistency-sweep prompt rules are tested on the running code instead of source text (#83).
- New: chats started from a home-page pill now teach the curator lasting rules (shown in the bell
  for review), and their memories keep the title they were about (#84).
- The last evidence-guard probes are tested on the running code instead of source text (#85).
- New: Deletions cards say when a title came via torrent, since deleting a seeding hardlink frees no
  space (#86).
- New: Challenge verdict asks before a second scan of the same proposal and can show the last answer
  instead (#87).
- New: the Level-2 scan is called Reconsider (Neu abwägen) (#90).
- New: the container image is published for arm64 as well as amd64 (#88).
- Fixed: one played episode no longer reads as "stopped after episode 4", and the storage line says
  it means the files on disk (#89).
- The subtitle service's request and permanent-flag contract is tested on the running code instead
  of source text (#92).
- Test the subtitle source order and transcript sampling on the running code instead of grepping the
  source (#93).
- Docs: the roadmap is sorted by status (in development, researching, idea) and brought up to date
  (#94).
- Test the subtitle metrics top-up and its tri-state on the running code instead of grepping the
  source (#95).
- The judge's dialogue evidence and its law are tested on the running code instead of by source
  greps (#96).
- Fixed: music recommendations rank by your listening taste first again; the theme match only orders
  artists Curatarr has no profile vector for (#97).
- Discussion dialogue evidence is tested on the running code instead of by source greps (#98).
- **Fixed:** a title introduced with "called", "named" or "titled" in chat keeps all its words
  (#99).
- **Security:** subtitle text read for a Reconsider scan is treated as outside text, so it can't
  steer the curator (#100).
- Test the dialogue top-up before the GPU gate on the running code (#101).
- **Fixed:** screen readers get page landmarks and a heading outline without gaps (#102).
- The custodian's Activity-card wiring is tested by running it instead of grepping its source
  (#103).
- **Security:** a plot or article cannot stand in for the household's watch record in a Reconsider
  scan (#104).
- **Security:** a line break in a title or a genre cannot add lines to the evidence a Reconsider
  scan decides on (#105).
- The facet backfill's Activity progress is tested by running it instead of grepping its source
  (#106).
- **Fixed:** a Reconsider scan keeps a title you gave positive feedback on instead of handing it
  back as your call (#107).
- The rec-cache refresh's Activity card is tested by running it instead of grepping its source
  (#108).
- Docs: roadmap updated after the taste-split measurement (#109).
- Fixed: swipe cards highlight the genres and themes you like again (#110).
- Chat memory extraction's Activity cards are tested by running them instead of grepping their
  source (#111).
- The reception and significance walkers' Activity progress is tested by running them instead of
  grepping their source (#112).
- Test the manual deletion analysis' Activity card on the running code (#113).
- Fixed: uploading a Spotify export again fills in album, listening time and skips for plays an
  earlier import stored without them (#114).
- Docs: taste from poster images is on the roadmap's Decided against list for now (#115).
- New: music recommendations match an artist against the artists you play most, not an average
  (#116).
- Test the catalog sync's Activity card progress on the running code (#117).
- New: the chat carries the app's manual only for the page a message asks about, which leaves more
  room for your taste, memories and library (#118).
- Test the music pipeline's Activity card progress on the running code (#119).
- Test the Discogs dump stream's Activity card progress on the running code (#120).
- Fixed: the deletion judge no longer re-judges every unwatched title after one unrelated play, and
  Reconsider no longer runs a needless protection check (#121).
- New: the log shows where a chat turn spends its time before the first word (#122).
- Test the enrichment audit's Activity card stages on the running code (#123).
- Fixed: retrieval in a chat no longer stalls behind a curator reload started by background
  summarising - New: `CHAT_PROMPT_LAYOUT=cache` keeps the chat's system prompt stable between turns
  so the model can reuse its prompt cache (opt-in) (#124).
- Fixed: the background protection check no longer throws away the chat's prompt cache between two
  turns (#125).
- Fixed: the chat no longer pulls in app help when a page name is just an everyday word in the
  message (#126).
- The custodian's CPU-lane roles are tested on the running code instead of grepped (#128).
- Fixed: after a Reconsider, later turns of the discussion still know where the verdict came from
  instead of making up a reason (#129).
- **Security:** starting wrap-up stories has a per-member limit, like chat and recommendation
  refreshes (#127).
- **Fixed:** one movie or series with missing genres or size no longer hides all of Radarr's or
  Sonarr's deletion candidates (#130).
- Move the curator-stance reader and the service-configured check out of the recommendations router
  (#131).
- New: live progress everywhere you wait (chat, Activity, Recommendations, search, Wrap-Up, setup),
  with a named step, honest bars and Cancel; Reconsider gives no verdict without its check (#132).
- New: model downloads, builds and the speed check show their progress (gigabytes, steps, time left)
  and can be cancelled (#133).
- Fixed: the taste rebuild no longer claims nearly every title needs a fresh embedding; it says
  where each vector came from (#134).
- Fixed: a chat reply can be stopped while it is being written, and the Radarr/Sonarr connection
  test shows the same wait panel as the other tests; the time left on Activity no longer flickers
  (#135).
- New: the roadmap lists notifications outside the app as an idea, and an OpenAI-compatible endpoint
  under Decided against for now (#136).
- Fixed: the roadmap lists the curator's new voice as done instead of in development (#137).
- Tests: no function over 300 lines; the 18 that still are may only shrink (#138).
- Lint: ruff runs in CI; unused imports cleaned up across the code (#139).
- Move the deletion run's input loads out of generate_deletion_proposals (#140).
- Fixed: a proxy's HTML error page no longer shows up as text in an error box (#141).
- Move the deletion run's learned keep-values out of generate_deletion_proposals (#142).
- Types: the deletion path is type-checked in CI (#143).
- Fixed: deletion refusals and notes read in the UI's language; a returned title deleted again keeps
  its link; a negated "reversed" is no longer read as the curator changing its mind (#144).
- Move the deletion run's SoulSync follow veto out of generate_deletion_proposals (#145).
- **Fixed:** the database copy made before a Plex/Jellyfin switch, which keeps every member's token,
  is deleted 30 days after the switch (#146).
- **Fixed:** a Netflix history file whose dates cannot be read is no longer deleted as "imported 0":
  it stays pending and the import says which file (#147).
- ARCHITECTURE.md: boot steps and OpenSubtitles gating match the code (#148).
- Fixed: the PC poll and the game-mode watcher no longer pile up when the gaming PC or Ollama is
  slow to answer (#149).
- Move the deletion run's per-candidate pass out of generate_deletion_proposals (#150).
- Fixed: before a curator call, a slow Ollama no longer leaves other big models loaded next to it
  (#151).
- **Fixed:** the README and .env.example say OpenSubtitles needs your own login, not a key (#152).
- Fixed: the Knowledge page no longer waits for its counts on every refresh while enrichment runs
  (#153).
- ARCHITECTURE.md: the enrichment cache table says which profile copy has the long TTL and who reads
  it (#154).
- New: when the server's worker threads stall, the log says what they were doing (#155).
- ARCHITECTURE: the enrichment chapter matches where the run, the caps and the profile keys live
  (#156).
- A stall in the first minutes after boot still logs what the threads were doing (#159).
- ARCHITECTURE: the status-poll memos' stale window and the stall watch (#158).
- Move the deletion run's music play-map read out of generate_deletion_proposals (#157).
- **Fixed:** Cancel keeps keyboard focus when the chat reply starts writing (#161).
- Deletion-run test fixtures use invented artist names (#160).
- ARCHITECTURE: the status-poll memos name each memoized endpoint by its path (#162).
- Fixed: the Reclassify entry in the sidebar no longer reads all of Sonarr on every page load
  (#163).
- Fixed: the Tonight card on the home page loads faster: the arr picture index is built once per
  library refresh, not on every load (#164).
- Fixed: the chat's starter chips load much faster on libraries with Shoko (#165).
- Test-only: the setup suite no longer depends on real DNS (#166).
- Move the deletion run's scoring pass out of generate_deletion_proposals (#167).
- **Fixed:** a failed Wish to SoulSync explains itself in the UI's language (#168).
- Fixed: the Knowledge page and the chat's admin tile no longer wait for the enrichment counts on
  every refresh, and the principles list loads less (#169).
- Move the deletion run's legacy pitch path out of generate_deletion_proposals (#171).
- Fixed: card posters are kept across restarts (links only, 14 days), so the first pages after an
  update no longer wait for them (#170).
- **Fixed:** a failed Test connection on an arr app explains itself in the UI's language (#172).
- ARCHITECTURE.md: the taste engine's memory carry-over and recompute triggers match the code
  (#173).
- Fixed: the "Your week" card on the chat landing no longer takes up to a minute on Sunday evenings
  and Mondays (#174).
- Fixed: the history page's status no longer reads every play on each poll, so it answers at once on
  large libraries (#175).
- ARCHITECTURE.md: the status-poll memos name the enrichment /status counts and their stale window
  (#176).
- Fixed: a chat message no longer embeds the same text up to three times before the curator answers
  (#177).
- Move the deletion run's judge setup out of generate_deletion_proposals (#178).
- **Fixed:** a bulk delete that skips an item says why in the UI's language (#179).
- Fixed: a Plex sync with new plays rebuilds only the taste profiles whose plays changed, instead of
  every member's whole profile with a new summary each hour (#180).
- Fixed: a chat reply no longer waits up to 30 s when the curator's quick "which page is this about"
  question hangs. - Fixed: discovery recommendations fill their list instead of mostly suggesting
  titles already in the library (#181).
- Fixed: plays stored twice at the same second no longer count twice; the orphan repair no longer
  adds such copies (#182).
- Fixed: when the curator fails on the gaming PC, the fallback uses the PC's own base model, and it
  no longer loads a second model after a timeout (#183).
- Fixed: bell notes and expired messages no longer stop new curator messages from coming (#184).
- Fixed: quitting the PC's tray takes Curatarr's models off its card instead of leaving the
  curator loaded for an hour (#185).
- Version 2.1.0 (#185).

## 2026-12-10, v2.0.0: a fresh history, cleaned of private data

The git history starts over with this release. An outside review found titles from my own
library, household numbers and lines from my chats in old commits, tests and comments. The code
is cleaned up, and because old commits can't be cleaned reliably, the whole history is now one
commit. Nothing about how Curatarr works changes because of that; the lines below are everything
merged since v1.3.0.

**Upgrade:** containers pull as usual. A desktop install from a git checkout can't fast-forward
across the new history: run `git fetch origin` and `git reset --hard origin/main` once, or clone
again. `.env` and `data/` stay where they are. Older builds won't show this release under "Update
available", the new one does again from here on.

- **New:** Settings → Users → **Delete data** deletes everything Curatarr stored about a
  member: history, ratings, taste, chats, memories, picks and protections. The account stays
  switched off and starts from nothing if it's switched on again. **Disable** still keeps the
  data. Not for admins (#453).
- **New:** Settings → Arr apps → Sonarr has an anime root folder and an anime quality profile,
  like Overseerr's ("Same as TV shows" if anime shares them). Anime added from Curatarr (an
  anime pick, or a title AniDB lists) goes there instead of the TV root, and Reclassify sorts by
  the same choice. Never saved, both use what Curatarr reads off Sonarr. The fields only show
  where Sonarr holds anime (#451).
- **Fixed:** Reclassify only shows up where it has something to sort: anime in a Sonarr root
  folder of its own, or an anime quality profile. With anime and TV in one root it no longer
  asks TMDB about every series and only fixes series type and quality profile, and two roots
  without any anime are no longer mistaken for an anime library (#450).
- **New:** the update check has its own switch in Settings → Integrations (GitHub, under System), like
  every other outside service; switched off, it asks GitHub nothing and the sidebar shows no update
  hint. `UPDATE_CHECK=false` still works (#449).
- **Fixed:** the Music page shows artist pictures again without Lidarr. They come from the Deezer id
  in the SoulSync catalogue; the artist profile it looked in hardly ever had one, so nearly every
  artist was a letter (#448).
- **Fixed:** music art is square like its source, no longer a circle (on a wide start page the
  circle was stretched into an oval under Last played) (#447).
- **Fixed:** the Wrap-Up after its first live run. Its music and pictures are ready before it opens
  (worked out in the nightly pass, kept for a day); a title's theme plays only on its own slide,
  other slides play your own songs, a song starts again from its start point, and a film's trailer
  plays with its sound. Covers stay sharp and move slowly instead of turning blurred; a dark cover
  gives a dark slide; roast and toast are amber. Lists take longer per title and load the next
  pictures ahead. The opening shows the hours by medium, the moods say one mood once, "New to
  you" arrives one by one, a story no longer prints "300 days | ten months" (stories already
  written are written once more), and a period shows its own marks ("2,000 hours in the year").
  A proxy's error page shows as a short notice (#421).
- **New:** the bell says when Curatarr cannot reach Plex, Jellyfin, Radarr, Sonarr or Lidarr
  for six hours and more: since when, how many attempts, the last error (tokens blanked) and
  Retry now. It goes away by itself once the service answers again (#391).
- **New:** the setup suggests a separate deletion model where it judges better than the chat
  model: gemma4:12b on cards from 4 to 20 GB, switched on and preselected. It also replaces
  qwen3.8:27b as the recommended deletion model: on 103 test titles it agreed more often with
  the reference, wrongly cut a title the reference keeps once instead of four times, and needs
  9 GB instead of 18. An update changes nothing on a running install: if you use a separate
  deletion model on qwen3.8, the bell offers the switch once (Switch rebuilds only the deletion
  model; Keep current is remembered) (#392).
- **New:** with a second machine, the deletion model goes where it helps: the bell's offer now
  looks at each machine's card and chat model. A 16 GB server gets gemma4:12b; a 24 GB PC needs
  none, because its gemma4:31b judges deletions better itself. Deletion runs wait for the PC only
  while its model judges clearly better than the server's. With the 12b on the server they no
  longer wait for a PC that is off or running a game (#393).
- **Fixed:** after the deletion model switch the bell now says it is done, as it promised: what
  judges deletions where now, whether runs still wait for the PC, and which old model still
  takes disk space. Before, the "Changing the deletion model" notice only disappeared (#394).
- **Fixed:** the setup's step bar marks finished steps with a check mark and "done" for screen readers, not only a slightly different colour (#395).
- **Fixed:** the nightly backup no longer fails on a database that still holds sign-in session rows;
  the backup copy now has them emptied, as it already had the Plex tokens blanked (#396).
- **New:** a better search model. embeddinggemma finds what you describe better than
  nomic-embed-text-v2-moe, above all in German, and tells a real match from a near miss more
  reliably (embedding bench, 2026-12). New installs start on it. An update changes nothing on a
  running install: the bell offers the switch once, with the time it takes for your library.
  Switch re-embeds the library, its theme phrases, chat memories and principles in the
  background on the CPU; everything keeps working on the old model until it flips. Undo goes
  back for a week, and the bell then offers to remove the old index (#397).
- **Fixed:** the setup no longer suggests the separate deletion model on 4 GB cards. A misread
  benchmark log made it look as if gemma4:12b fit there; it runs too slowly, with 1 of its 49
  layers on the card. From 6 GB up nothing changes. The benchmark also rules out judges that
  cut more than half the titles (#397).
- **New:** the search model switch can run on the graphics card. When the machine has one, the
  bell asks where: on the GPU it takes minutes instead of hours, and the card is used only while
  no other model needs it, so a chat or a curation run takes it back at once. The time left is
  now right (documents and phrases no longer counted at one rate), and Cancel in Activity is
  shown in the bell at once and leaves the offer as it was (#398).
- **New:** a tab left open across an update says so and offers a reload, as the *arr apps do.
  Before, it kept the old version's buttons and new bell notices showed up without any (#398).
- **Fixed:** the search model offer now really asks about the graphics card. Ollama kept the
  embedder on the CPU when a request did not name the GPU layers, so the card's timing ran on
  the CPU and the question never came; earlier measurements are taken again (#399).
- **Fixed:** the search model offer waits until this machine is timed, CPU and graphics card,
  and then comes once with every number. Before, it showed a guess first (90 minutes, no GPU
  choice), and a timing taken beside a running switch put the card at 13 hours; the card does
  123 documents a second on its own (#400).
- **New:** after an update an open tab says "Curatarr was updated", with Reload and the
  changes, as Sonarr does: after every deploy, not only when the pages themselves changed, and
  at once when the connection comes back (#400).
- **Fixed:** "Your month is ready" and "Your year is ready" on the chat landing open that
  month or year for all media and play its story. Before, the Wrap-Up opened on the media tab
  you last picked (Music, say), played nothing, and the chip said "This month" over last
  month's numbers; the chip now names the month a card opened (#403).
- **New:** the bell tells every member when their month or year is ready (Play, or Not now),
  and the Wrap-Up opens on that story until it was played, instead of the last selection. A
  "Your wrap-ups" row on top keeps every written month, season and year to play again, and a
  story of a period still running says how far its data goes ("As of 1 December") (#403).
- **New:** the Wrap-Up story fills a phone screen and scales with it (a 9:16 card on a wide
  screen) instead of a narrow column of small type. Each slide takes its colours from its
  cover, or a bold palette without one; the next slide opens as a circle from where you
  tapped, headlines rise word by word, rings, dots and the period's name move behind them.
  Holding stops everything, and the slide keeps the time it had left (#403).
- **New:** the Wrap-Up story has sound, from your own server: your most-played track opens and
  closes it, an artist's slide plays your most-played song by them, a series or an anime its
  theme song. On Plex a song starts at its loudest part (the loudness curve Plexamp draws),
  on Jellyfin a quarter in. Songs cross-fade, a quiet whoosh opens each slide, "Now playing"
  names the song, and the speaker in the corner turns it off (remembered). The links are
  signed for you, the song and two hours; Plex and Jellyfin keep their tokens (#403).
- **New:** more of the story in Spotify's and Apple's manner: your number one says how many it
  beat and since when ("#1 of 48 · First played in 2023"), your top five follow it, music
  gets a top album slide, and a longer period runs month by month with the genre phase a
  month was in. A year opens with when your story here began. Milestones count different
  songs heard (100 up to 10,000). One medium's tab (Anime, say) tells the all-media story's
  slides of that medium instead of having none (#403).
- **New:** on Plex, a film's slide in the Wrap-Up story plays the film's trailer behind the
  words, muted and dimmed into the slide's colour, while the music goes on. The trailer comes
  through Curatarr from Plex's trailer service; the Plex token never leaves the server (#403).
- **New:** an anime's slide can play its opening, with sound, from animethemes.moe (off by
  default until AnimeThemes confirms apps may stream it; Settings → Integrations), and a
  title's slide shows its characters as AniList draws them, or its scenes from TMDB - never
  a cast photo. Only the AniList or TMDB id leaves your server (#403).
- **Fixed:** the Wrap-Up's chapters, roast and toast and the closing challenge no longer show
  the curator's source codes ("[I02, F50]") or a title's code where its name belongs; stories
  already written are cleaned too. A chapter about a number no longer borrows another title's
  picture, and Deezer's blank artist picture counts as none (#403).
- **New:** "Where your data goes" in the setup wizard and Settings → Integrations, and
  [docs/EXTERNAL_SERVICES.md](docs/EXTERNAL_SERVICES.md): every outside service Curatarr
  talks to, what it is for, exactly what it receives, where its key comes from, its terms
  and how to support it. A test now fails when the code reaches a service the list does not
  name (#405).
- **New:** a **Credits** button in the sidebar, for every member (not only admins): TMDB's
  required notice, Last.fm, MyAnimeList, AniList, MusicBrainz and OMDb as sources, and
  Wikipedia's CC BY-SA 4.0 line, each with a link, as those services' terms ask. The README's
  credits name MyAnimeList too (#405).
- **Fixed:** the README's privacy notes now say what was missing: the Ollama registry check, the
  Plex watchlist title and Wrap-Up trailers also leave the server; which services' terms bind
  your own keys; how long raw answers, finished profiles and pictures are kept (#405).
- **New:** [docs/PRIVACY.md](docs/PRIVACY.md): what Curatarr stores and for how long, what leaves your
  server, who is responsible (the person who runs the instance; the project sees nothing), how to
  delete everything (#405).
- **Fixed:** Last.fm calls keep to Last.fm's terms: two a second (were four), at most
  `LASTFM_MONTHLY_BUDGET` (45,000, under the 50,000 cap) a month, one gate for every caller; when the
  month is spent the work waits. The Last.fm picture host left the image proxy (its licence excludes
  pictures; nothing used it) (#405).
- **Fixed:** Deezer's artist pictures pass through the image proxy and are never stored, on disk or in
  the browser, as its terms (27 October 2026) ask: no local copy of its content. Other hosts are unchanged (#405).
- **New:** every outside service can be switched off: a tick per service in "Where your data goes"
  (Settings → Integrations and the setup wizard). A service that is off gets no request at all (#405).
- **Fixed:** Last.fm is off until you switch it on: its API terms need a Last.fm Pro account and allow
  only a temporary cache of 50 MB with no pictures. Music genres now come from MusicBrainz first, also
  for plays nothing had looked up yet; Last.fm, when on, fills only what MusicBrainz has none for (#405).
- **Fixed:** Curatarr no longer asks Spotify's API: its developer terms forbid feeding Spotify content
  to an AI model, and the genres it fetched went into the taste profile the curator reads. The Spotify
  keys left the setup; an imported Spotify history stays on your server and gets MusicBrainz genres (#405).
- **Fixed:** Jikan is gone from the code: it scraped MyAnimeList against its terms and has been down since
  August. MyAnimeList is asked only through its official API with your own client id: scores, rank and
  the content rating; its synopsis only when AniList and TMDB have no text (its agreement forbids
  altering its content). An anime only MyAnimeList knew now finds AniList through the offline
  database's cross-reference (nearly all of them on a large library) (#405).
- **Fixed:** nothing from TMDB is kept longer than its terms allow (six months): a title's profile built
  on TMDB data is rebuilt after 150 days, and credit entries no fresh TMDB answer confirmed for 180 days
  are removed. Where OMDb has a plot, the curator reads that one instead of TMDB's. TMDB can be
  switched off like every service (#405).
- **Fixed:** the anime offline database comes from its continuation (cedya77/anime-offline-database, same
  ODbL licence): the original was archived in July, and Curatarr had downloaded the same frozen file
  every week since, without any anime from the summer on. The Credits name it with its ODbL notice (#405).
- **Fixed:** the Credits window links the licence of Wikipedia (CC BY-SA 4.0), MusicBrainz
  (CC BY-NC-SA 3.0) and OMDb (CC BY-NC 4.0), and credits Last.fm as "powered by AudioScrobbler and Last.fm" (#405).
- **Security:** an API key that travels in a URL (TMDB, OMDb, Last.fm take it as `?api_key=`)
  can no longer reach the log: every line and traceback is scrubbed of `api_key=`,
  `apikey=`, `token=` and `client_secret=` values before it is written, and a refused TMDB
  scene-stills request in the Wrap-Up reports only the status, not the URL that held the key (#405).
- **Fixed:** the Wrap-Up's anime slides show their characters: the AniList and TMDB ids now
  also come from the enrichment, because Plex names only TVDB for series. A media server that
  refuses Curatarr (an expired token) no longer keeps the story silent for hours after it is
  fixed, and the log says when the soundtrack got no answer (#406).
- **Fixed:** a Wrap-Up slide replaces the last one at once instead of opening over it, and on a
  computer the story fills the screen instead of a phone-shaped card in the middle (#406).
- **New:** Wrap-Up slides about a series or film lie on its fanart, the wide background Sonarr
  and Radarr already hold, and on a computer its logo stands for the title. With a fanart.tv
  key (Settings → Integrations, optional) a music slide gets the artist's background and logo;
  only the artist's MusicBrainz id and the key are sent; it is listed under where your data goes (#408).
- **New:** the Wrap-Up gives each medium its number one - your top anime, series, film and artist -
  with the next four, and walks its lists like Spotify's top songs: the first long enough for
  its opening or trailer, then each title with its own picture, colour and music. With a fanart.tv
  key, series and films get their logo and a series its characters as drawn, cut out (#409).
- **New:** Wrap-Up slides take their colours from the cover in OKLCH, with an accent that always
  reads, and a slide without fanart has its cover moving slowly behind it. The slide pulses with
  the music's beat, its parts come in one after another, and on a computer the number one's
  cover stands big beside its words, the top five as a row of covers and the months as a grid (#409).
- **Fixed:** artists no longer get a namesake's MusicBrainz id, and with it its picture and genres.
  The name search took the first artist of that name (an author for a rapper, a tribute band
  for the artist, a dance trio for a metal band); it no longer guesses between namesakes, and
  the music server's own id comes first where MusicBrainz knows it by that name. A nightly
  step corrects the ids already on the plays, the disagreements with the library first, and
  swaps the genres the wrong id brought (#404).
- **Fixed:** Deletions no longer quote a keep-reason you gave about another title. A shared
  filler word ("but", "from", "new") counted as a shared topic, and a few broadly worded
  memories matched almost every title of their kind; now a memory has to fit this title
  better than titles in general. Learned principles are ranked the same way, and standing
  proposals get the current breakdown under "Why?" with the next run. A rework of how
  memories are stored and matched follows (#407).
- Behind the scenes: the reasons you give for keeping or deleting (keep notes, delete comments,
  and what you said in deletion discussions) are now read at night into typed reasons: a
  person, a franchise, a genre, a theme. For now they only go into the log next to each
  deletion run, to be checked before they move any score (#410).
- **New:** Deletions use the reasons you gave. A person whose work you value, a franchise you keep
  or no longer want, a genre you named more than once now moves a title's deletion score, and
  "Why?" says which reason and where you said it ("you said so in a chat, 10 Oct 2026"). The
  curator reads the same reasons when it judges. Such memories are no longer matched as
  sentences, which is how notes about other titles got onto the wrong card (#411).
- **New:** every artist in your music library gets a profile, not only the ones someone played.
  Without Lidarr, the artists you never played were never looked up, and they are exactly the
  ones music deletions are about. They are now enriched behind the played ones. SoulSync's
  catalogue is read in pages once a day (about 30 requests instead of one search per artist),
  and its data comes first. The Knowledge Base also counts music vectors by artist, so the
  Music card no longer shows 1 (#412).
- **Fixed:** the library pages name what they run on: the Music page said "via Plex · Lidarr",
  and TV Shows / Movies said "· Sonarr" / "· Radarr" even with nothing set up. A Deletions tab
  that is empty because its library is not connected says so, with "Configure …" for an admin.
  A music pick gets no Add button where nothing can take it (it showed an error), a wish says
  why it waits when SoulSync is not set up, and the chat bar's buttons sit on its middle line
  (#413).
- **New:** a new look for the home page. The numbers are small chips at the top. Tonight's pick lies
  on its backdrop, with its poster, beside the Wrap-Up cards. The last-played posters and the
  conversation starters run across a wider page on a big screen; a phone keeps one column. The
  backdrop comes from whatever the install has: the arr's fanart, else the media server's own
  picture (behind a signed link, the server's token never reaches the page), else the card keeps
  its colours, so no key is needed for any of it (#414).
- Behind the scenes: the check that keeps the page from serving files outside its own folder is
  written the way code scanning recognises (it was correct, the scanner kept flagging it), with
  tests that try the ways around it (#415).
- **Fixed:** the Music card in Knowledge Base counts artists profiled from a play. Their profile is
  filed under the play, so the card showed most artists as never enriched; it now matches them by
  name (#416).
- **Fixed:** films and series that share their name with another title get a profile. Enrichment
  kept one title per name, so a remake stayed behind the original, a series behind a film of the
  same name, and a watched series' Sonarr entry sat at "queued" for good. A shared-id finding now
  lands only on the holder that is wrong (the one your pin or AniList's own names do not back), so
  pinning the right one no longer brings it back to Needs attention a week later (#417).
- **New:** Deletions also weigh the themes and styles you named. A theme or style you gave as a reason
  is matched against each title's own theme phrases. A plain one is a small nudge (8 points); a
  strong statement ("I can't stand courtroom dramas") counts like a person you named (20). One
  that most titles share counts for none of them. One you said once while discussing a single
  title stays with that title, unless you said it strongly or said it again. "Why?" says which,
  and the curator reads them when it judges (#418).
- **Fixed:** Pages stay responsive while background work runs. A page's database reads now
  have their own threads. Before, they waited behind an enrichment run or a music import, and
  Wrap-Up could take minutes to load (#419).
- **Fixed:** "Something else" and "Not now" on the home page's Tonight and moment cards keep keyboard focus instead of dropping it to the top of the page (#420).
- **Fixed:** A title no source knows is no longer retried every hour. The hourly upgrade pass now
  waits out its not-found backoff, as a normal run does, instead of rebuilding your taste each
  time. The slow-request log line shows how full the default thread pool is on Linux too (#422).
- **Fixed:** Curatarr reads every outside service's answer for what it says (#423). Music profiles
  move again: Last.fm's "not found" was read as an outage, and a throttled answer was kept for a
  week as "not found". A refused key or token (TMDB, OMDb, Last.fm, MyAnimeList, fanart.tv,
  OpenSubtitles, SoulSync, Shoko, Plex, Jellyfin) now shows in the bell instead of marking titles
  "not found" or failing silently. A throttle or an outage (AniList, Wikipedia, Wikidata,
  MusicBrainz, Deezer, Shoko, SoulSync) leaves the work due instead of recording a miss, and a chat
  reply that broke off is no longer saved as a whole one. A Sonarr anime maps to its first season,
  "Just arrived" reads the full 60 days, and adding a title the arr already has says so. Curatarr
  names itself to the APIs with its real version, keeps the arr key out of URLs and fetches the
  weekly anime lists only when they changed. OpenSubtitles now works the way its terms ask: Curatarr
  brings its own app key and each user signs in with their own OpenSubtitles account (Settings no
  longer asks for a key; an old one in .env is ignored and leaves with the next save). A wrong MyAnimeList client id, an AniList outage and a Shoko series hidden
  from one user are read for what they are, and a key notice leaves the bell once that key is gone.
- **Fixed:** Syncing a very large Plex library no longer asks the server for a whole section or
  your whole play history in one request. Those lists are now read page by page, and every Plex
  request identifies Curatarr the same way (name, version, device) (#425).
- **Fixed:** Music profiles fill again when Last.fm or MusicBrainz cannot answer (#424). A Last.fm key
  without a Pro subscription (error 33) or a refused key now pauses Last.fm for a day, with a notice
  in the bell, instead of keeping every artist waiting. When MusicBrainz is busy, a request is asked
  again after the short wait MusicBrainz names, so a few busy answers no longer stop the music part
  of a run.
- **Fixed:** Settings → Integrations is sorted by area: Core, Movies & TV, Anime, Music and
  System. Each outside service has its own block with its logo, its on/off switch, its key, what it
  is for and exactly what it sends, so a service can be switched off where its key is. Clearing a
  key now points to the switch, which keeps the key (#426).
- **New:** Settings → Health lists what needs a hand: a service that refuses its key or does not
  answer, a model or the PC with an update, and plays from Plex libraries Curatarr has no category
  for (this was a chat message every week). The Settings bubble counts these; the bell keeps only
  the questions answered right there and one line pointing to Health. Messages from the curator
  moved out of the bell into a card on the chat start page, with Respond and Not now.
- **Fixed:** Plays no longer land on a show nobody watched. Plex gives a deleted item's internal
  id to the next one added, and its history then names the new show for the old plays. A sync now
  spots an id holding plays of different episodes, moves each play to its own show when another
  play of that episode names it, and otherwise keeps the play without the wrong show. The chat
  start page also uses big screens again (up to 1560 px), and the curator's card no longer pushes
  Tonight under the Wrap-Up cards.
- **Fixed:** Jumping to the end of a film to check a transcode or a subtitle no longer counts as
  watching it. Plex records a play once it passes about 90 %, so every such check read as a whole
  film. The session watcher now keeps its reads for two weeks, and a film it saw playing for less
  than a quarter of its length is stored as seen, not as a viewing, rewatch or hours watched.
  Plays from times Curatarr was not running count as before.
- **Fixed:** The curator's own messages start from facts. Each one now gets what is known about
  its subject (how many plays, from when to when, what was watched in between) and a long view
  of the whole history, instead of a genre name and a number it filled with guesses. Late-night
  messages need two nights on your own clock and name what played. A look back picks a stretch
  that ended half a year ago and says when it was. A dropped show is judged by the show, not by
  one episode stopped early. "Gone silent" no longer fires for a genre whose artists still play.
  A new genre for someone who plays everything is replaced by a genre coming back after a long
  pause. In a blind comparison with the old messages the new ones won 12 of 12.
- **Fixed:** Wrap-Up, after an audit of its timing, matching and display. The rolling month and
  the year in December are rewritten once a week again, not every night, and no longer say "your
  numbers moved" when nothing was played. The story's opening song is your most played one also
  when most of its plays came from a Spotify import, and the music no longer falls silent when a
  song ends. A media tab shows every chapter of its medium (rituals, night series, moods were
  missing), switching tabs quickly cannot show one medium's numbers under another's name, and the
  curator's text is no longer sent back for a library title that is also an everyday word, for
  the year of the period, or for a German date. A finished month or year now takes in plays that
  arrive later (a Spotify or Netflix import, a phone that synced late). The page opens with the
  numbers it has and updates them a moment later, and the nightly preparation also covers the last
  30 days and, in January, the year just ended, and no longer waits while a game uses the graphics
  card. An anime's opening is the one that ran where you watched, never a version marked as a
  spoiler (#430).
- **Fixed:** Music artists no longer end up in Needs attention because Last.fm is off. Without a
  Last.fm key every artist counted as "unknown to Last.fm", and an artist MusicBrainz knew but had
  no genres for was written off as not found. Now SoulSync answers in every enrichment run (its
  daily catalogue read no longer times out on the first page), Wikidata adds an artist's genres and
  the Wikipedia intro by the MusicBrainz id, the Discogs styles fill in when nothing else has
  genres, and an artist known only by its id gets a short profile without the model instead of
  "not found". Library artists already written off are tried again over the next two days. Each
  member's 50 most played artists of the last four weeks also get Wikidata's genres and the
  Wikipedia intro in what the curator reads about them (#431).
- **Fixed:** Music played before Plex rebuilt its music library counts again. A rebuilt library
  gives every track a new id, and the plays kept the old one: their moods, the Wrap-Up's songs and
  clips, the lyrics' listen counts and the track ratings found nothing for them. Once a night
  Curatarr now moves the plays under an id Plex no longer has to the same song's id today (same
  artist and title; the length, the album or the earliest album where there are several), and a
  track rating moves with them unless the new id is rated already. Every move is recorded with its
  old id, and a song without a match is tried again a month later (#433).
- **New:** Wrap-Up: Share at the end of a story (and on the page) now makes one picture of the
  period - its name, the archetype, the hours and your top five with their covers - drawn in
  your browser, nothing uploaded. The Wrap-Up playlist holds your hundred most played songs of
  the period instead of five, and a song you only skipped is not one of them. Each medium's slide
  now walks only the titles the story has not shown yet and says the number one's share of that
  medium and its place among everything, so the same titles no longer pass by several times (#432).
- **New:** A year's Wrap-Up reads the year against the ones before it: your years side by side,
  each with its hours and its number one; the title that stayed in your top five year after year
  next to the one that was new; the title that was there nearly every month next to the one
  whose year fell inside three weeks. The curator can pick these up in the story (#432).
- **New:** Wrap-Up: your sound. Where the media server has analysed your music (Plex), a slide
  shows how loud and how dynamic it was by the time of day, with the loudest and the most dynamic
  of your most played songs, and another the year your music is from next to the year of what you
  watched. The values are read from your own server at night and kept; each slide says how much of
  your music time it was measured on (#432).
- **Fixed:** Wrap-Up music and playlist after a library rebuild: a song is looked up by the id of
  its newest play. Old plays keep an id the media server no longer has, and those songs had no
  sound in the story (#432).
- **Fixed:** Wrap-Up, the rest of the audit: your top songs count listens, not skips, and the story
  opens with the page's number one; the top album is one artist's album; "on repeat" names your
  own day; a night of music no longer hides the series of the night; a slide without a cover no
  longer keeps the last one's colours; music returns when an opening does not start; a story left
  open for hours gets fresh links; Ask on a media tab knows the chapters shown there. Every stored
  Wrap-Up is computed once more for this; a finished month or year may then say its numbers moved
  and offer a rewrite (#432).
- **New:** Wrap-Up: the story ends with Make it a playlist and Ask about it next to Share. An
  anime's opening is the one of the season you watched. A year and an anime season now run from
  your own midnight (they were UTC's), and the Wrap-Up playlist is named in your language - the
  one with the English name is replaced (#435).
- **Fixed:** Wrap-Up: an artist and a series of the same name no longer share a theme song or a
  background; lifetime milestones no longer count episodes that were only marked as played, and
  their hours match the Wrap-Up's; the story's pulse no longer fires while a song fades in. Every
  stored Wrap-Up is computed once more for the new year boundaries (#435).
- **New:** Wrap-Up: what became of your decisions - a title the curator was sure should go, that you
  kept and then really played; how many deleted titles came back to the library. Comebacks get
  their own slide, one per medium, so a film is no longer buried under artists. And how you
  listen to an artist: three songs over and over, or far into the catalogue. Each only appears
  where your own history really shows it - a title you kept and never played is never named (#437).
- **Fixed:** the Wrap-Up page opens faster: the years you have plays in come from the history's
  index instead of a read of every play (#434).
- **Fixed:** Health's "orphan sections" no longer comes back after you dealt with it. It counts
  only plays Curatarr is missing (most plays of a deleted library were stored long ago), a section
  you leave out stays out, a library Plex still has is mapped like any other, and a deleted
  library's plays come in even when Plex lists them without an item id: songs are matched through
  the track index, everything else through the plays already stored. The item clears right after
  the repair, not a week later (#436).
- **Fixed:** household members' plays are no longer lost when Plex fails to hand over their
  history: the sync keeps its place and asks again next time, as it already did for a library.
  A subtitle download link that answers with an error counts as "try again later" instead of
  failing with an internal error. The music pipeline is no longer blocked until a restart when
  it fails just as it starts. History, chat, Spotify backlog and profile pages refuse or bound a
  negative page size instead of returning everything (#438).
- **Fixed:** game mode holds when the lane reading for the status badge fails: the flag every
  model job checks is written anyway. Proactive messages reach every member when one member's
  check fails, and a run skipped for a game is tried again instead of counted as done. A long
  chat reply or recommendation refresh no longer lets a third run start beside the second.
  Saving a Radarr, Sonarr or Lidarr address with an empty key keeps the saved key instead of
  erasing it. Scheduled jobs running at shutdown are stopped and finish their cleanup before
  the database is closed (#439).
- Removed dead code the reliability audit found: an unused Plex client and Radarr/Sonarr/Lidarr
  helpers, a superseded embedding-text builder and a few unused helpers (#441).
- **Fixed:** the Wrap-Up after its first evening on real data. "Your years" and the cards under it
  read the year before for a member east of UTC (2026 in review showed 2025); its years and the
  genre months are now counted on the member's clock like the rest. A story rewritten
  a minute ago no longer says "numbers moved": a running period's story stands for a week, a
  closed one's for exactly its numbers. "Yours alone" needs a title the community is lukewarm on
  (under 7 of 10). Music: nothing from your music library starts under an anime, a series or a
  film (its theme, its opening's sound, or what plays), the song before fades when the next one
  sounds instead of leaving a gap, a song that comes back starts at another of its loud places,
  and the next slide's song and video load while the slide before is read. Backgrounds: a cover
  across a large screen is fetched larger, and a title without fanart from Sonarr/Radarr
  takes a wide scene from TMDB. A cover without colour left the big number white and every bar
  empty. One glass card for everything a slide shows as separate facts; milestones are badges
  with a medal, and several artists read "A, B". While you read one period, the ones you open
  next are computed behind the page (#440).
- Removed 13 API routes that nothing called (no frontend, script or test caller and no hits
  in the access log), with the helpers only they used (#442).
- Removed unused imports, variables, four JS symbols and about 25 CSS rules, and documented
  `scripts/nas_rambench.py` among the command-line helpers (#443).
- **Fixed:** the Wrap-Up after a restart or an update. Its music, the media server's answers and
  the openings are kept on disk instead of in memory only, so a story opens ready and with sound
  instead of resolving its music while it plays. A click on a period that is already being
  computed waits for that computation instead of starting a second one beside it, and an
  artist's picture behind a slide is fetched large instead of as a blurred thumbnail. A music
  library without a song index no longer looks for it once per song (#444).
- **Fixed:** the curator sees its own last answer again. A follow-up in a long
  discussion (a deletion talk above all) was answered without any earlier
  turn: the chat now counts its prompt with the model's own vocabulary
  instead of a rough estimate (gemma and qwen bakes; others keep the
  estimate), and when a turn really does not fit, the library matches and
  then the memories go before the last answer does. A title whose Wikipedia
  entry is one section of a collection article (an anthology's single
  series) now reads that section and the article's opening, not the other
  entries' plots and casts, in the discussion and in the significance facts.
  A new custodian task finds the significance facts already read from a
  whole collection article and has them read again. A library title typed
  with one letter wrong is still found, and "What should I watch tonight?"
  also offers a series you stopped in weeks ago with episodes left, in the
  chat and on the Tonight card (#445).
- **Fixed:** a play is stored once again. Since the reused-key repair
  every Plex sync filed some older episode plays a second time,
  many copies of one viewing, and the curator read them as replays
  (one episode "played" dozens of times). The sync no longer adds a play the repair
  already moved, and the copies are deleted on the next sync. A series
  marked as played after watching no longer counts every episode twice, and
  the curator now sees whether a series is finished: "all 12 episodes
  played, series ended" or "7 of 12 episodes in the library played" (#445).
- **Fixed:** a keep reason like "no violence, thankfully" no longer turns into a
  reason to keep gore. A reason now says whether you want titles with
  something or without it, whatever happened to the title you said it
  about, and "lacks depth" counts as a verdict on that one title, not as a
  reason for others. The reasons stored so far are read again overnight (#454).
- **Fixed:** saying "nicht löschen, bleibt hier" in a deletion talk keeps the
  title again. The check that stops a keep when you actually agreed to delete
  read "löschen" in "nicht löschen" as agreement and threw the keep away; a
  negated word ("nicht löschen", "lösch das bitte nicht", "don't get rid of
  it") no longer counts as a yes to the deletion (#452).
- **Fixed:** the Wrap-Up keeps keyboard focus on the chip, tab or button you pressed when the page repaints (#446).
- **Security:** filelock 4.3.3 in the tested install (4.2.1 had 30 published
  advisories, 5 of them medium). The launchers raise it at the next start (#455).
- Stale code comments brought in line with the code (music pipeline phases without the Spotify
  API, MyAnimeList without Jikan, OMDb concurrency), and the unused `ENRICHMENT_TTL_DAYS` /
  `ENRICHMENT_REFRESH_BATCH_SIZE` settings removed; an old `.env` line is ignored (#456).
- Dependency updates arrive as one pull request a week: a workflow recompiles the locks with uv,
  lets the direct pins move within their major, runs the battery and lists newer majors as held
  back (`python -m src.deps_lock --refresh`). Dependabot groups all GitHub Actions into one
  pull request (#459).
- Weekly dependency refresh: the locks move to the newest versions within each pin's major (0.x: minor); the launchers raise them at the next start (#460).
- fastapi 0.165.2, uvicorn 0.55.0 and httpx 0.29.0, the three pins the first weekly refresh
  held back (newer 0.x minors). With `--reload`, keep-alive requests no longer wait about 40 ms (#462).
- Bandit's three SQL warnings in the play digest marked as reviewed: the queries splice in one
  constant expression, every value is a bound parameter (#461).
- The Wrap-Up page opens faster for a month or year: the series new to a member come from one index probe per medium (#457).
- **Fixed:** **Delete data** also clears a member's Jellyfin history bookmarks and Wrap-Up choices:
  switched on again, their Jellyfin plays come back as promised, and they are out of the household
  comparison until they say yes again (#458).
- CHANGELOG.md lines are written on merge from each PR's `## Changelog` section (or its title), so
  two open PRs no longer conflict there (#463).
- **New:** the update dialog shows the installed and the new version side by side, everything that
  changed in between (one list across skipped releases, security first) and the install steps for
  your setup with copy buttons (#464).
- **New:** sharper prompts for chat, card notes, pitches and summaries; gemma4:12b as the default
  summariser (gemma4:e4b or qwen3.5:4b on small cards, partly in RAM); a bell notice that offers the
  switch with a measured time estimate, and Re-summarise on the Knowledge page to bring older
  summaries up to the new prompts (#465).
- **Fixed:** the docs match the app as it is today, every page in one format (contents, TL;DRs), and
  the English UI says "summarizer" (#467).
- Older CHANGELOG sections condensed to one line per change (#469).
- **Fixed:** Settings → Users keeps keyboard focus on the button you pressed after Enable, Disable
  or Delete data (#466).
- New: a node only works while it runs the server's version and models; Update brings it there
  (forward or back), Rebuild fixes drifting models from the bell, and with ENRICH_ON_PC both cards
  enrich at once (#468).
- Fixed: README and third-party licenses match today's app (curator per card size, current outside
  services) (#470).
- Fixed: the TV-cut badge reads like the other upgrade badges (#471).
- Fixed: a node update the node refuses shows the reason instead of "already up to date", and a node
  one changelog commit away from its server keeps getting work (#472).
- New: Settings → Maintenance → Compute nodes has a "Help with enrichment" switch, no .env edit
  needed (#473).
- New: bell, Health, notification settings and node errors follow the UI language (English/German)
  (#473).
- New: the Activity page (job names, scheduled jobs, run results and log lines) follows the UI
  language (English/German) (#474).
- Fixed: main's newest commit shows the test check mark again (tests run once on it after the
  changelog update) (#476).
- New: every Activity card, also from enrichment, imports, deletions, music and model switches,
  follows the UI language (English/German) (#475).
- New: error messages from the server (sign-in, imports, wishes, deletions, users, Wrap-Up and more)
  follow the UI language (English/German) (#477).
- New: every main build has a number (like 1.3.0+47) in the sidebar and the update dialog, so two
  builds of main can be told apart (#478).
- New: the setup wizard and "Test connection" answer in the UI language (English/German), refusals
  and failed checks included (#479).
- New: a recommendation's "Why?" lines and the server's remaining English/German word lists (chat
  chips, playlist names, Wrap-Up, Tonight card) follow the UI language from the dictionaries (#480).
- New: the Wrap-Up cards' texts come from the English/German dictionaries; the court card names the
  Curator, not a judge (#481).
- New: the Wrap-Up writer's stand-in headlines, archetype names and fact notes come from the
  English/German dictionaries (#482).
- Fixed: the German UI calls the Curator by its name instead of "Kurator" (#483).
- New: the tray menu and its messages follow the Windows language, and a node's "cannot update"
  reasons follow the UI language (English/German) (#484).
- Fixed: the Knowledge Base page (states, needs-attention reasons, why an item is still open,
  archive sources) is fully translated (#485).
- Fixed: the setup wizard's model labels and notes, the Activity scheduler notes and the last
  Settings and Libraries labels follow the UI language (#486).
- Fixed: main's newest commit shows the test check mark (the dispatched run reports a commit status)
  (#487).
- Fixed: the Deletions card's "Why?" panel (score factors and your own keep reasons) follows the UI
  language (#488).
- Fixed: watchlist errors and the Shoko connection test follow the UI language (#489).
- Fixed: the Upgrades list's badges and reasons follow the UI language (#490).
- Fixed: the app's install name, shortcuts and offline page follow the browser language, and
  CHANGELOG lines no longer carry the PR footer (#491).
- Fixed: toasts and chat banners from the server (history sync, delete, SoulSync ban, match picker,
  chat CPU and save warnings) follow the UI language (#492).
- Fixed: the CHANGELOG lines of #472 to #490 no longer carry the pull requests' footer (#494).
- Fixed: bell notes about stuck deletions, a restored vector store and a protection from the chat
  follow the UI language (#493).
- Fixed: the update dialog is wider, and a change's PR number no longer wraps onto its own line
  (#495).
- Fixed: the fixed reasons on Deletions and protection cards ("Back in the library after it was
  deleted on …", "Kept from the chat", …) follow the UI language, old entries included (#496).
- Fixed: errors and notices from the syncs, history cleanup, SoulSync bans, match pins, connection
  tests, deletion analysis and setup follow the UI language (#497).
- Fixed: the Activity lines of deletion runs, maintenance jobs, music, lyrics and model updates
  follow the UI language, and so does the Deletions banner's reason a run stopped (#498).
- Fixed: why a deletion run failed or stopped, its closing line in Activity and the "too many
  requests" messages follow the UI language (#499).
- New: the hardware bench scores with two graders in neutral slots, and the benchmark runbook says
  how to pick them (#500).
- New: hear the curator's three tones before you pick one: the setup asks right after the model, new
  members are asked once, and Settings → Account → Tone and a start card show examples (#501).
- New: working hours for the node: let the gaming PC help only at night, with "Help now" for two
  hours (#502).
- New: bench freeze - capture every prompt Curatarr sends, with your own data, so new models can be
  benchmarked on all of them (#503).
- Fixed: errors from the model switches, the media server switch, setup, model updates, Shoko pins
  and adding to an arr follow the UI language (#506).
- Fixed: the sign-in screen and a few labels no longer show English for a moment before switching to
  your language (#507).
- New: a Deletions card shows the year, the file's quality and who in the household played it, with
  a link straight into Radarr, Sonarr or Lidarr (#508).
- Docs: the roadmap lists the bench set frozen from your own library as done (#509).
- **Fixed:** no real library titles or household details left in the code, tests, prompts and docs
  (#511).
- Fixed: the last real titles left in code comments are gone; they hid behind a line break (#512).
- Household comparison on the Wrap-Up page checks which top titles the other members played with
  indexed lookups instead of a scan of their plays (#510).
- (none - test only) (#513).
- Fixed: the README screenshots show joke numbers (69 %, 420 GB, 9001 …) instead of the real
  library's counts and sizes, and no stored model text from the live install (#514).
- Fixed: the rest of the real library titles, household numbers and network details are out of the
  code, docs and tests (#515).
- Fixed: the README screenshots are retaken; every number on them is a placeholder (#516).
- Fixed: the last real numbers, ids and chat lines are out of the code (#517).

---

## 2026-11-30, v1.3.0: what changed since your build, sortable Deletions, request bodies capped

The update dialog lists what changed, Deletions sorts and takes one-star artists seriously, and there are three security fixes.

- **New:** "Update available" lists what changed since the running build, the way Sonarr and Radarr do: New, Fixed and Security. It uses the titles of merged pull requests for a `:main` image or a desktop checkout, and the release notes of every version in between for a `:latest` image. A pull request's title is its changelog line from now on (#379).
- **New:** Deletions can be sorted: strongest case, biggest first, "Cut" or "Your call" first, newest proposals, title. "Back after deletion" gains Dismiss, and Keep there now holds a title off like a Keep on a card (#385).
- **Fixed:** the Sharp voice teases your pick, not you. Dry wit about titles stays, contempt for the user, their reasons or their household does not (#380, #381).
- **Fixed:** an artist you rated one star or less reaches Deletions. Its highest rating counts, it passes the 90-day recent-play veto, and a judge keep on anything but the household becomes "Your call" (#383).
- **Fixed:** the bell panel takes keyboard focus when it opens and keeps it after Skip (#377). Back after deletion keeps keyboard focus when a title is dismissed, kept or deleted again (#386).
- **Security:** an answer from the own subtitle service is capped while it streams, not read whole first (#378).
- **Security:** the live task list in an open tab stops after a sign-out or deactivation, and drops the server's tasks when the admin role is taken away (#387).
- **Security:** request bodies are capped before sign-in is checked: 16 MB, and 20 files of 200 MB for the Spotify and Netflix imports, whose files are read only after the admin check (#389).
- Internal: chat openers read two columns of the music history instead of whole rows (#376). The hardware matrix ranks only scored runs and checks a quantised KV cache more strictly; the recommendation per tier is unchanged (#380, #381). Pull requests carry their own changelog line under "Unreleased" (#384).

---

## 2026-11-28, v1.2.1: backups without tokens, one play per song, room for your own GPU work

Fixes found in the two weeks after 1.2.0, on a NAS and a PC install.

- **New:** Curatarr steps aside for training and tagging runs, not only for games. A script interpreter that is not Curatarr's own process and draws 30 % or more of the card on two readings in a row makes the PC count as busy, on a NAS-plus-PC install and on a desktop install alike.
- **Fixed:** one song played is one play. Plex gave every copy of a track (album, remaster, compilation) the same "last played" time, and a song stored from the library listing and from the history could land twice. One copy is kept per song and play, and a one-time repair removes the duplicates already stored. The taste profile had counted them.
- **Fixed:** the setup's logo fetch and the arr discovery follow a redirect only on the app's own scheme, host and port. SoulSync's logo shows again.
- **Fixed:** the setup wizard moves focus to the new step's heading, tab rows have one Tab stop and move with the arrow keys, and the Wrap-Up's comebacks and discoveries find a title's earlier plays through the title indexes.
- **Fixed:** the milestone announcement window read the real clock while its test used a fixed date, so every CI run turned red from 2026-11-22. Behaviour in the app is unchanged.
- **Security:** the nightly backup blanks the users' Plex tokens in its copy; after a restore each member signs in once. Backups stay 0600, `BACKUP_GROUP_READABLE=true` makes them 0640 for a NAS user in the app's group. The cache and vector-store snapshot from 1.2.0 is off by default (`BACKUP_CACHES=true` keeps it); switched off, an existing snapshot is removed.
- **Security:** the nightly backup also drops the Jellyfin webhook secret, and a media-server switch's restore point, which keeps every token, stays 0600 whatever `BACKUP_GROUP_READABLE` says. The arr discovery checks each redirect hop.

---

## 2026-11-15, v1.2.0: a setup a stranger gets through, one design language, music from Plexamp

A week after 1.1.0, the release for the first people outside the household: a fresh install walked through as a stranger, one design language, a German UI, Plexamp plays, and a Wrap-Up that covers weeks and months.

- **New:** a fresh install and the Docker route were walked through as a stranger. The setup is taken over in the running server without a restart, one plex.tv sign-in finds your servers and signs you in, the AI step detects Ollama and the card and shows per role what runs and what still downloads, and the arr apps and SoulSync are found on the network. The wizard shows the services' logos, fetched live from their own sites; none ships with the repository.
- **New:** onboarding starts its sync by itself and shows real progress, maintenance starts right after the first sync, and without an arr app the media server's own film and series libraries are enriched, watched titles first. Tasks for services that are not set up neither run nor show.
- **New:** `:latest` is a release now and `:main` follows every merge. A `vX.Y.Z` tag publishes `:X.Y.Z` and moves `:latest`; "Update available" offers a `:latest` install the next release and a `:main` install the next merge, naming the tag to pull. If you want every merge as before, change your image to `:main`.
- **New:** one design language, checked screen by screen after a full UI audit: one dialog shell, one type scale, shadow, duration and radius set, skeletons where a list is about to appear, a first-run empty state, a More menu for the rarer toolbar actions on History and the Knowledge Base, 44 px touch targets, tab roles for screen readers, and no internal names (judge, arr, custodian, bake) in the UI.
- **New:** Curatarr speaks German. Settings → Account has "Language: Automatic / English / Deutsch" for every user. Automatic is the language you write to the curator in; a pick wins over it. It decides the UI and every text the server writes for that user, never the language of a chat answer. Done in three rounds: the everyday screens (navigation, chat landing, bell, Account, Recommendations), then Swipe, the Wrap-Up and History, then the admin views (Deletions, Curation, Knowledge Base, Activity, remaining Settings, setup, onboarding, sign-in). The curator's map of the app names buttons in the user's language.
- **New:** the Activity page has three tabs: Queue, Scheduled and History. Queue shows only running and queued work, finished runs fade out and move to History. Scheduled (admin) lists every background job with interval, last and next run, last result and **Run now**. History keeps the last 300 runs across restarts, with filters and "Hide empty runs".
- **New:** the nightly backup also keeps one snapshot of the enrichment cache, the music index, the lyrics, the anime maps and the vector store (`backups/caches`, newest only, skipped when the disk is short). `scripts/demo/build_demo.py` builds the README's demo household from these snapshots and captures the screenshots.
- **New:** the chat landing speaks to the member. It offers chips in the member's own voice built from their daypart, weekday, series in progress and music on rotation, and the newest unanswered "how did it land?" message sits there as a card with four one-tap answers. A returning visit opens on the landing with the last conversation folded behind "Continue our last conversation". Owner-only entries stay owner-only.
- **New:** a "how did it land?" answer (Loved it / Liked it / It was okay / Not for me) now shapes the taste. It replaces the completion and drop guesses for that play, and "Not for me" pushes the taste away from the title. "Tell the curator why" opens the thread.
- **New:** a Tonight card on the chat landing offers one pick for this moment of the member's own week: a series in progress on a weeknight, a film on Friday and Saturday evening, a rewatch on a Sunday afternoon. Facts only, no model. "Open in Plex" or "Open in Jellyfin", "+ Watchlist" and "Something else" are on it. "What should I watch tonight?" is answered from what the member can start tonight: series in progress, stored recommendations and Swipe "want to watch" answers, nothing already played.
- **New:** under a chat reply, every title the curator set in bold that is in the library gets a row: "Open in Plex" or "Open in Jellyfin", "+ Watchlist" and "Keep". Keep is written and confirmed at once; for the owner it is a protection, for a member a household voice. Recommendation cards gained "Open in …" and "+ Watchlist". Links go through app.plex.tv.
- **New:** Swipe comes in decks of ten. After ten answers a screen says what went on the watchlist and what you loved, with "Another 10" or "Done for tonight". Each card names one reason, shows one line of the synopsis, and the stack no longer runs three of one genre in a row. A member with no profile in a category gets a calibration deck of the most central library titles, and their fifth seen-it answer builds a first taste profile.
- **New:** a "Loved" shows at once. The member's stored picks nearest the loved title move up, marked "moved up" on the card and first in the next playlist push. Undoing a Loved swipe takes its lift back.
- **New:** the Wrap-Up gains "This week" (Monday to Sunday) and "This month" on the member's own clock, and tells the shape of the period: a ritual, the genre came back to, the title a month belonged to, late-night series. The chat landing shows "Your week" from Sunday 17:00 to the end of Monday, "Your October is ready" in a month's first seven days, and "Your 2026 is ready" from 1 December to 14 January. Facts only, no streaks, every card has "Not now".
- **New:** "Make it a playlist" answers with a play card that opens the playlist on the member's server, on Plex as on Jellyfin. A week's and a month's playlist is one rolling playlist each, replaced in place. Every Wrap-Up slide has "Share": an image drawn in the browser and handed to the phone's share sheet, with no server, user or household name on it.
- **New:** the crowd slide of the Wrap-Up is now one title with its poster and its two places among the same titles of the period, yours by hours and the community's by score. With nothing yours alone it shows the community's favourite you barely touched.
- **New:** the curator knows who is in a band. The MusicBrainz artist lookup reads the band's members too, and the curator's music block names them or says the band lists none. Replaying a recorded conversation, several answers contradicted the user without the line-up and none with it.
- **New:** music recommendations rank by the themes you listen to. Measured against newly heard artists that were played again, this beat both the whole-profile embedding and the genre overlap the ranking fell back to. Video is unchanged.
- **New:** Shoko, phase 2. A daily read-only job copies, for the anime the household watches, every episode's AniDB type, number and rating with its votes, and the series' tags. An episode's rating is pulled toward its season's median by how few votes it has, and a series left after episode 1 or 2 whose first episode is among the season's weakest becomes an opener of its own. Recaps (AniDB files them as specials) count neither as a finished episode nor a drop, and the curator's anime block gains the series' AniDB tags with spoilers and empty tags left out. `python -m src.services.shoko_meta` shows what it found.
- **Fixed:** music from Plexamp reaches Curatarr. A library without a saved mapping showed its suggested category like a saved one and Save stayed grey, so no Plexamp play arrived. Such a library now has a "Not saved" badge. Mapping a library after the first sync now reads its whole history, and a loved genre counts as gone only when its own kind of media went on without it.
- **Fixed:** the setup's logo fetch checks every address first (a website's on public https hosts, a LAN app's on its own host), sandboxes the response and keeps logos in the data folder.
- **Fixed:** deletion scores against one taste centre, which separated kept from deleted titles better than four interest clusters. Recommendations split into clusters only with three interests of at least 15 % each.
- **Fixed:** the enrichment page loads in a blink again after its status poll took tens of seconds on a NAS: a covering index on the play titles, vector counts read again only after a write, and the music taste rebuild keeps its phrase mean between runs.
- **Fixed:** the hourly source upgrade promoted fast-tier profiles with an empty category list, which triggered a full taste rebuild of all four profiles every hour. A run that enriched nothing now leaves the taste profiles alone.
- **Fixed:** the app starts again instead of the Setup wizard. The start code could miss the page's load event and leave a configured install on the Setup screen. Relative times ("2 h ago") work again after throwing "t is not a function".
- **Fixed:** conversation starters reach every member again after the first member with a new batch ended the job in an error.
- **Fixed:** Last played shows the pinned title's poster, taking the owner's match pin first and then the ids Plex files for the library item, and searching by title only when there is neither.
- **Fixed:** a German Wrap-Up is written in German, with German numbers, archetype names and the "Your week" card. A story never says a field name, and the device card says the kind of device, never the name it was given. A slide the writer could not write now says its fact with the headline and the warm line of that fact.
- **Fixed:** Delete & exit closes its own discussion only. A pane that moved on keeps its discussion and gets a toast.
- **Fixed:** Activity says "Queued" only when the run will really reach the task, "Hide empty runs" decides per job whether a run was empty, the Arr sync bar moves while scoring and judging, and runs under a second show "<1s". Activity's running row tint follows its bar.
- **Fixed:** three labels said a variable's name ("Auth state.token") and say "token" again. The Integrations hint names the "Arr apps" tab. The setup wizard keeps keyboard focus on the radio it redraws.
- **Fixed:** less RAM. Chroma lets go of its loaded indexes after 10 idle minutes, the taste rebuild reads its calibration corpus in pages, the Plex history sync, the significance pass, the tech sync, the music matcher and the lyrics walk work page by page, and freed memory goes back to the OS after big jobs. A new test caps the startup import.
- **Security:** the lock moves the opentelemetry packages from 1.45.1 to 1.45.2 for GHSA-mf5v-w3w3-f6cg (moderate). The Plex account names left the INFO log. Two scanner findings were fixed at the source.

---

## 2026-11-08, v1.1.0: Wrap-Up for everyone, a tactile glass UI on desktop and phone, Curatarr on a NAS, one SQLite writer

Four weeks after 1.1.0-beta, the first release without the suffix (the badge next to the logo still says beta). The main themes: a Wrap-Up for every household member, a new interface, a container image for a NAS with the gaming PC as a compute node, Jellyfin as an alternative to Plex, and one SQLite writer with no silent failures.

- **New:** the Wrap-Up replaces the owner-only Curation Report. Every household member gets their own period in review (30 days, 6 months, a calendar year or all time, for everything or one medium). Every number is computed in code before the curator writes about it: played hours, the listening clock, the biggest day, the 48-hour binge, comfort rewatches, the contrarian gem, the acclaimed title you walked away from, decades, comebacks, genre drift, taste clusters, and the Curatarr side (GB freed, titles you kept over the curator, the most debated). The curator writes an archetype, chapters, a roast, a toast and a look-ahead; an editor picks the story and a writer tells it, and every sentence is checked against the facts it cites. There is a quiz before the reveal, "Ask about it", a Plex playlist of the period and share cards. The owner's curation ledger is a section at the bottom; `#report` opens the Wrap-Up.
- **New:** the Wrap-Up story mode: a paced, full-screen sequence with a cold-open number, a prediction, the reveal, a heatmap of every day, the curator's slides, roast and toast, the archetype with a six-axis taste radar, and a send-off. Tap the sides to move, hold to pause, arrows and Escape on a keyboard; reduced motion turns off animation and auto-advance. Slides stay as long as their text takes to read. Later views add a rhythm clock, a taste river (the five leading nanogenres by month) and "you and the crowd".
- **New:** "Compare with the household" in the Wrap-Up is opt-in and off by default. Members who turn it on see their rank by hours, a title in their top five that none of the others played, and the household median on the taste radar. No other member's name, title or number is shown, and nothing is stored.
- **New:** the Wrap-Up also covers how the music felt (leading moods and styles over the played time and per part of the day, from Plex's own tags), the player of the night ("After 23:00 it was the iPhone"), "Your decades", an "Anime season" period (started, finished, dropped), and milestones (the 10th, 50th, 100th film, series, episodes, hours, artists, years since the first play) shown as a timeline and offered once as a chat opener.
- **New:** nanogenres: titles whose themes sit together are clustered once and named by the summariser ("serial killer psychological thriller"), and the Wrap-Up reports hours per nanogenre.
- **New:** Netflix viewing history for household members (Settings → Users → Netflix history import). Both the data export's zip and a profile's `NetflixViewingHistory.csv` work, each profile is attached to a member, and imported rows count like Plex plays for taste, the household protection, watch status, comfort replays and series completion. Importing the same files again adds nothing.
- **New:** Jellyfin support (docs/JELLYFIN_DESIGN.md). `MEDIA_SERVER_TYPE=jellyfin` runs the install on Jellyfin 10.9+ instead of Plex. Sign-in through Quick Connect or the Jellyfin password, play history from live session polling, a delta poll of each user's played state and, when installed, the Webhook and Playback Reporting plugins, and writes that match Plex's: "Curatarr Recommended" playlists per member, collections, watchlist, mark played, deletes. Setup finds and connects the server on the web page, and Settings → Media server moves the install between Plex and Jellyfin in either direction, with a check first and an undo. `scripts/rebind_server.py` does the same from a shell. A permanent id memory means a move back finds every title again.
- **New:** a light interface instead of lines: panels and dialogs lit from above, frosted-glass topbar and sidebar, posters that shimmer until they arrive and give their colour to the card as a soft glow, deletion cards that lead with the curator's pitch and "frees 4.2 GB", pressed-state feedback, a floating chat input and a "New reply" pill. Settings use switches and segmented controls, the Knowledge Base overview is one card per library, and a library is a poster grid whose details open on tap.
- **New:** Curatarr on your phone as an installable app (PWA) with a bottom tab bar (For you, Swipe, Chat, Deletions or History, More), edge swipe to open the drawer, pull to refresh, bottom sheets, tables that turn into stacked rows, notification count on the app icon and an "offline" marker. Vibration can be Off, Light or Full (Settings → Account → This device; Android only).
- **New:** Swipe walks the library titles closest to your taste that you have not played, one card at a time, with five reactions (Not seen, Disliked, Meh, Liked, Loved), exact stars on a long press, "Want to watch" to add a title to your Plex watchlist, and drag gestures in four directions. Seen-and-rated titles join your taste profile, so what you watched on Netflix or in the cinema counts. Each card says why it is there, loving a title pulls its neighbours forward, and undo flies the card back.
- **New:** a new logo (a C with a diamond at its heart) for favicon, phone and PWA icons, tray, sidebar and README, with the classic ring icon kept as a per-device choice. The curator's avatar thinks while a reply is on its way, the top-bar diamond breathes ruby while a model works, your own messages get your Plex or Jellyfin picture, and Wrap-Up cards carry the mark.
- **New:** Curatarr's icon and description in the TrueNAS app list (`deploy/truenas/apply_metadata.py`), and the app in the official catalog's format (`deploy/truenas/catalog/curatarr`) with a workflow that runs the catalog's own test script. A release tag `vX.Y.Z` also publishes the image as `:X.Y.Z` (docs/RELEASING.md).
- **New:** a container image (`ghcr.io/randomname653/curatarr`) built from the hash-checked lock on a pinned Python 3.12 base, running as a non-root user with everything in one `/app/data` volume. `deploy/docker-compose.yml` is ready for a TrueNAS custom app. With `AUTO_BUILD_MODELS` the main host's missing model bakes are built in the background after start.
- **New:** the gaming PC as a named compute node. Its tray agent (`PC_AGENT_TOKEN`) reports its programs and GPU so game detection keeps protecting it, `OLLAMA_PC_ENDPOINT` adds its card as a second host with its own queue, and chat, background curator work and the deletion run use it while it is free. A game takes it out within seconds. Settings → Maintenance → Compute nodes names the node, shows its state, renames it and updates it. "Run analysis" waits for the node, and a run that did not judge everything no longer wipes proposals. `docs/NAS_MOVE.md` walks the move, rollback included.
- **New:** new games are caught by what they do to the card: an unclassified program drawing 30 % or more of the 3D engine for about 10 seconds takes the PC out at once. The tray's "Check for updates" and "Update now" fast-forward the checkout, and the NAS's bell says when the PC runs an older Curatarr. Hourly update checks, and the sidebar footer shows the version and an "Update available" hint with how to update (`UPDATE_CHECK=false` turns it off).
- **New:** per-machine model bakes (`build_models.py --host main|pc`, `--suggest <GB>`, `--check`), and a setup wizard that recommends a measured curator per card size from 4 to 24 GB (from `src/services/model_matrix.json`) and runs a one-minute mini-bench on a fictional owner's titles after the bake. The wizard saves the curator profile; Settings → Integrations → Ollama & models shows the bench's advice per machine and a second card for the node. AMD cards are read too (amdgpu files or `amd-smi`).
- **New:** model updates are noticed and tested before you switch. A daily check compares each bake's weights with the registry; the admin can test the update on the same ten library titles and three chat questions, see changed verdicts, speed and VRAM, and "Take the update" or "Stay". A failed or interrupted test rolls itself back.
- **New:** a hardware bench (`tests/benchmarks/hwbench`) measures which curator runs how well on which card size. The wizard's model sizes now match the installed files.
- **New:** a pool of deletion proposals, ten at a time. Each category keeps up to `DELETION_POOL_SIZE` (50) open proposals, a run judges only as many new titles as the pool lacks, and each tab reads its own proposals with "Show more". Verdicts are reused while nothing that decides them changed. With the node away for `JUDGE_FALLBACK_HOURS` (72), the server judges with its own model, and the node re-judges when it is back.
- **New:** a title with a major honour (Emmy, Grammy, Oscar, BAFTA, Golden Globe, National Film Registry and the like) is never cut by the judge: it becomes "Your call" with a note saying why. Deletion scoring now counts the household's taste ("Close to a member's taste" under "Why?"), card tags tell titles apart (rarest genre first, short themes in a quieter chip), and a member's keep makes a title the owner's call.
- **New:** a wish goes to SoulSync's wishlist. Without Lidarr, the owner's "Wish" on the Spotify backlog puts the tracks streamed by that artist on SoulSync's wishlist, most played first, at most 100. A member's wish waits for "Send to SoulSync" on the Wanted list. Curatarr never calls the download trigger. Household members can wish for music too, with a small hourly budget.
- **New:** anime watched is reported to an optional Shoko Server (`SHOKO_URL`, `SHOKO_API_KEY`). Every finished anime episode is marked watched with its day; what cannot be placed is listed per series and season under Settings → Integrations → Shoko, where the owner links it to its AniDB entry or skips it.
- **New:** Plex plays arrive within minutes. A watcher looks at Plex's sessions every 5 minutes while something played in the last hour (every 15 otherwise, `PLEX_SESSION_POLL_S`, 0 is off) and runs the incremental history sync after a session ends. Jellyfin plays are caught up after Curatarr was off, with the extra plays dated from Jellyfin's activity log.
- **New:** a third recommendation lane, "Because you watched A, B and C", for owned unwatched titles close to all three of a member's recent finishes, plus "Rediscover" (owned titles untouched for two years) and "A year ago". Curatarr's collections stay on every home screen and are edited in place instead of recreated weekly, a season shelf follows the household's moment of the year, and playlists are named in the member's language.
- **New:** the curator's tone is chosen per user (Settings → Account → Curator): Friendly, Neutral (the default for household members) or Sharp (the admin's default). Every tone judges the work, never the person: an explanation is taken as fact, and a pattern needs more than one title. In German the curator says "du".
- **New:** chat no longer waits on background work. A message goes ahead of every queued job, chat no longer loads the small model before the reply, the curator stays loaded for 5 minutes after a reply, and focusing the chat box starts loading it. Chat openers no longer scold the user's own pace: each title fact carries a "pause" measured against that user's own rhythm for the title.
- **New:** the bell says when this server's Ollama stops answering, with what waits and what to do. Recommendation cards have a "Why?" listing what each pick was based on, and the pages are easier to use with a keyboard and a screen reader. An optional `ALLOWED_HOSTS` setting refuses requests for other names, which blocks DNS-rebinding pages.
- **New:** the Knowledge Base gets a model check that names bakes that no longer match the code, and the summariser bake follows the code by itself. The setup's anime crossref (TVDB, AniDB, AniList) re-resolves flagged anime automatically. Settings → Maintenance → Compute nodes shows what each card is doing.
- **New:** Cloudflare Access at the origin: requests under a `CF_ACCESS_HOSTS` name must carry a valid Cloudflare Access token, while the LAN address is never checked.
- **New:** a library ledger records what arrived when and what left, from the Radarr and Sonarr history and the Plex walk, and the credits index keeps who made what (directors, cast, studios) durably. The judge's verdicts and protections are kept as a record, plays of removed media are hidden instead of deleted ("Hide history"), taste snapshots keep what each month of watching looked like, and each user has their own clock, DST included.
- **Fixed:** a household member's plays reach watch history. The Plex sync listed watched items with the admin's token, so a title only a member watched never showed up and the household rule could not protect it. Members' plays now come from their own Plex play history, and a member's playlists land in their own account instead of replacing the owner's.
- **Fixed:** "marked as played" is no viewing. Plex's "Mark as played" writes no history event; marks, singly or in bulk, are now stored as seen but excluded from what the Wrap-Up counts. Music plays from Plex's history no longer read as 0 h. The owner's plays are one row each instead of one per item, and an unfinished play no longer counts as watched.
- **Fixed:** the deletion run no longer skips every short title: the check for titles the curator took a position on matched short titles as substrings of every reply, and hid hundreds of titles. A title with a year in its name ("Title (2026)") gets its poster again.
- **Fixed:** Plex reads no longer delete watch history: the orphan clean-up compared episode and track plays with the top level of each library and could delete all of them in one click, and a single 404 deleted a library's settings. An outage no longer caches "no such artist" for a week.
- **Fixed:** music enrichment no longer loops on credit lines ("A & B", "A feat. B"), stray tags, or artists a source knows without data, which stopped music as "upstream degraded" every 30 minutes. MusicBrainz now finds artists under another name or alias.
- **Fixed:** the deletion scan reads ratings safely (one profile with "N/A/10" stopped every scheduled scan), the summariser no longer writes the title and year itself, and lyrics profiles ask for their JSON shape (half the artists failed one night before). The lyrics run says why a text did not come.
- **Fixed:** Lidarr's artist list no longer times out (`ARR_LISTING_TIMEOUT_S`, 240 s), and chat and the judge no longer download the whole list for every message.
- **Fixed:** a slow first token no longer drops a chat reply, a stalled reply can no longer lock the chat box, "+ New" inside a discussion no longer deletes the free chat, and a reply is saved into its own thread. After a Plex sign-in on a phone, the returning tab loads signed in.
- **Fixed:** recommendations, Wrap-Up and Swipe stay members' own: a keep by a member is heard, re-filing a show as anime takes its protections along, the SoulSync ban of a deleted artist uses Lidarr's MusicBrainz id, and a deleted title no longer shows up twice in search.
- **Fixed:** members can no longer overload the box (per-user budgets for taste rebuilds, live arr refreshes and metadata re-fetches), an admin cannot deactivate themselves or the last active admin, and members no longer get root folders, library paths, arr addresses or raw error text.
- **Fixed:** several checks used to read an unreadable value as "all clear". An unreadable game flag now counts as a game, a name lookup that times out is refused, and screens that showed a failure as real data now say what could not be loaded. A corrupt taste profile is flagged on the deletion run.
- **Fixed:** taste counts per series, not per episode, so a 300-episode sitcom no longer outweighs a 6-episode miniseries, a NaN in the taste data no longer scores a title as maximal clutter, and a contradicting memory marks the old one replaced instead of deleting it.
- **Fixed:** the deletion judge fails closed. Unreadable watch history defers a title, verdicts are checked against a schema with one repair turn, a CUT on a title another member has watched becomes "Your call", the run stops when a game starts, and the banner names why titles could not be judged. A pillar finding that is only a label goes back for repair. 277 silent error handlers now log, narrow or fail closed, and a test refuses new ones.
- **Fixed:** the server no longer waits on the database. 561 database calls moved to worker threads, a runtime guard (`CURATARR_LOOP_GUARD`) logs any new one, the vector store and heavy jobs run off the event loop, and SQLite has one writer. A fresh install no longer loses four columns of the deletion proposals table on first start, and the music matcher no longer holds the write lock across an await.
- **Fixed:** memory stays bounded over months: capped phrase vectors in search, smaller SQLite page caches, streamed enrichment and taste rebuilds, `MALLOC_ARENA_MAX=2`, and a facet index with one point per phrase (a third of the size, searches find the right titles; search recall 0.65 to 0.96). Retention removes old retired rows, VACUUM runs weekly, and a database restored without its vector store is noticed and healed.
- **Fixed:** faster deletion scans and taste rebuilds (watch-history indexes, batched embedding calls, gathering the next title's evidence during a verdict), gzip for pages over 1 KB, a game check that answers from the last result, and a certificate list loaded once at startup.
- **Fixed:** the Knowledge Base's "N tasks due" no longer counts every-tick tasks, the anime card counts what carries an AniList id, and Needs attention no longer lists Plex-index artists as "No id in the arr". Wrong-entity findings no longer fire when a shared TMDB, TVDB or IMDb id says it is the same work.
- **Fixed:** the deletion discussion read the wrong film for a same-name title; its Wikipedia read now resolves the article by IMDb id through Wikidata, and a cut that became the owner's call gets a note with both sides.
- **Fixed:** "Loved it" and other Wrap-Up and Swipe details: Swipe reaction buttons show their colour, the selection bar sits flush at the bottom, "Install app" behind Cloudflare Access shows Curatarr's icon, and the music artists show their Deezer picture again.
- **Fixed:** Deletions: "Matches something you said you value" no longer shows a memory that only stood out of a cluster of unrelated ones, and post-enrichment questions about a binge no longer crash whenever a series qualified.
- **Fixed:** Windows: no console window flashes up during games, a logoff or shutdown stops Curatarr cleanly, Stop under `--reload` frees the port, and `.stignore` is no longer rewritten at every start.
- **Security:** the AppSec review of 2026-10-10 (`docs/security/appsec-audit-2026-10-10.md`). The first-run exemption for a local browser needs a browser that addresses Curatarr as localhost, "Test connection" sends a saved Plex token or arr key only to the saved address, service URLs must be plain http(s) base URLs (no credentials, no link-local or cloud-metadata address, including decimal, hex or IPv6-mapped spellings), failed tests answer with a classified sentence only, malformed delete ids are refused before any request, the image proxy serves raster images only under a sandbox CSP, and the arr profiles endpoint is admin-only. The unused encryption passphrase (PIN) is gone.
- **Security:** sign-out or a deactivated account ends the session in every open tab, Spotify uploads are bounded, sign-in errors no longer echo library or plex.tv text, and two first-time logins at the same moment can no longer both become admin.
- **Security:** dependencies: aiohttp 3.14.5 (GHSA-2g87-pp6c-29x5, GHSA-5wr8-gcqf-gqf3, GHSA-494j-54xm-rwp3), Pillow 13.0.0 (38 advisories in 12.3.0), certifi 2026.10.19 and OpenTelemetry 1.45.1. The LLM security scan that sent changed files to a hosted model on every PR is gone; CodeQL, Bandit, OSV-Scanner and Scorecard stay.
- Internal: the README shows the app as it is now, with a demo household built on a scrubbed copy of real data; docs are checked against the code, `.env.example` gained the settings it was missing and a test keeps it complete, and `docs/README.md` sorts the docs into guides, references, design records and audit reports. Prompts fit the window on purpose (`LLM_PROFILE=small`, `CURATOR_NUM_CTX`, `CURATOR_NUM_GPU`), and `OLLAMA_USE_MMAP` keeps a second copy of the model out of RAM.

---

## 2026-10-10, v1.1.0-beta: enrichment that heals itself, deletions that explain themselves

Five weeks after 1.0.1: the enrichment pipeline heals itself and says what it is waiting for, deletions explain themselves, views can be linked and bookmarked, MyAnimeList's official API replaces Jikan, SoulSync's follows and likes shape music taste, and the custodian keeps the GPU busy while you are away.

- **New:** one honest state model for enrichment. The Knowledge Base said "nearly all enriched" while the libraries reported far less. One classifier now serves the tile, the breakdown and the producer, with the states enriched, dead cache, rule-based, awaiting LLM, retry due, not found (waiting), queued, processing error, ignored and never processed. Every count opens the list behind it, each item with its attempts, next retry, per-source outcomes and a one-sentence reason.
- **New:** not-found rows retry on a back-off (two quick tries, then 3, 6, 12 and 24 days, then monthly) and nothing is given up on. An upstream outage is recorded as unavailable and keeps the item due.
- **New:** a Needs attention panel (badge in the nav) lists what the pipeline cannot settle alone: found under the wrong year, refused as too far off, middling confidence, not found after two or more tries, audit findings, or no external id in the arr. Owner tools: Search & pin from the arr's lookup, TMDB, AniList or a typed id (also from deletion cards), "Not this one", Retry now, Ignore and Dismiss finding. Middling matches are accepted but flagged, far-off ones with a disagreeing year are refused.
- **New:** the audit's verdicts persist as a findings inbox with a lifecycle. Each finding gets exactly one automatic re-resolution before it escalates to a human, and pinned items are skipped unless the profile contradicts the pin.
- **New:** the Knowledge Base has five tabs (Overview, Needs attention, Maintenance, Music pipeline, Profile browser) instead of nine stacked panels.
- **New:** one UI grammar down to the deepest view, taken from tools like Sonarr, Plex and Jellyfin: one toast, one modal, one confirm dialog, one More menu, one pager, one empty state, one dirty-form guard, and a selection bar that appears only with a selection. It applies to Deletions, Curation, Recommendations, Report, Activity, Settings, Libraries, the arr browser and Reclassify. A "showToast" that was called but never defined had silently broken the coverage banner's "Enrich library now" for months.
- **New:** views have addresses. The sidebar is links grouped Discover, Library, Curate and System; `#recs` or `#settings/users` can be bookmarked, Back and Forward work, and focus lands on the new view's heading. Libraries and Users are now only Settings → Plex libraries and Settings → Users, and Stop server moved to Settings → Maintenance.
- **New:** the card on Deletions says Cut or Your call instead of a percentage that was only the shortlist score divided by 100, and **Why?** lists the strongest signals in that score ("+66 Far from your watch history").
- **New:** Keep pauses a title for 90 days, and its dialog can protect it for good. Delete dialogs read each arr's Recycle Bin setting and say where the files go, name the import-list exclusion, and bulk delete lists every title.
- **New:** deleted titles that come back are shown. A daily check looks every deleted proposal up in its library, and the Deletions view lists the returns under "Back after deletion" with Delete again and Keep.
- **New:** a deleted artist is blocked in SoulSync, so a liked song of that artist no longer goes back on its wishlist. Curatarr reads the entry back, warns when the ban did not hold and retries once a day. It is Curatarr's only write to SoulSync and it never starts a download.
- **New:** SoulSync follows and likes shape music taste. An artist followed in SoulSync counts like a 5-star rating in the music taste vector and is never proposed for deletion, and a Spotify like still on its wishlist counts like 4 stars.
- **New:** **The curator reads lyrics.** Sidecar lyrics that SoulSync leaves next to tracks and Plex serves are condensed into a per-artist profile (subjects, themes, languages, explicit flag, motifs, tone, up to three short verbatim lines). The music summariser makes lyrical claims only from that profile, and raw lyrics never reach a prompt or the UI.
- **New:** "Which cut do you own, and is there an uncensored one?" A weekly walk reads every Sonarr series' episode files and the AniDB tags of the offline snapshot. The curator's verified block names the edition, and the Curation upgrade list shows titles where an uncensored disc release exists, with a Search-releases button that asks your indexers live.
- **New:** the curator has more than one voice. Every proactive message draws a register (provocative, curious, dry, warm or analytic), never the same twice in a row, and quotes your answer to an earlier nudge about the same title. A "Morning line" (Settings → Notifications) sums up last night's watching between five and eleven in the morning, once a day.
- **New:** the bell stops repeating itself. Every subject is remembered for weeks and the pick rotates towards quiet types, binges are measured from real sittings instead of a six-hour window, and "mark as watched" rows no longer pass as viewing.
- **New:** MyAnimeList's official API replaces Jikan, which has failed since 2026-08-28. With a free MyAnimeList client ID (Settings → Integrations) Curatarr asks it for scores, genres, content rating and title search. Without one it still asks Jikan, but no more than three failures in a row before an hour's pause.
- **New:** Keep working (Knowledge Base → Maintenance) with an hour picker. Until then the custodian looks for due GPU work every two minutes with large budgets and asks Windows not to idle-sleep. It ends at that time, on Stop, or once nothing is due.
- **New:** when the GPU is busy the work moves instead of stopping. Enrichment, significance, reception, memory extraction, taste vectors and lyrics profiles keep going on the processor (six threads, memory checked first), while a conversation needs the card back and says so in plain words. A GPU saturated by something other than Ollama counts as a game after 45 seconds (`GPU_PRESSURE_GATE=0` switches it off). The top-bar badge says which state it is, and Settings → Integrations → "Sharing the graphics card" changes the behaviour without a restart.
- **New:** **Lidarr is optional.** Three set-ups now work: Lidarr alone, Lidarr with SoulSync, and no Lidarr at all. Without it the daily Plex walk is the music index (artists with MusicBrainz ids, albums, tracks), and deletion candidates, the deletion itself, the Music page with a Wanted tab, the curator's discography and the Knowledge Base counts read it. Wanted artists become wishes you fulfil in SoulSync.
- **New:** the pinned install is written down. The lock is a universal, hash-pinned requirements file, `lock/requirements.txt` lists every package at the versions the tests ran with, and the launchers compare pinned versions with their interpreter before the first import and install what is missing or outdated. Settings → Maintenance shows the comparison. `start.bat` picks a venv in the folder, else `py -3.12`, else PATH, and prints the choice.
- **New:** the Deletions entry in the sidebar pulses while an analysis runs in any tab, and the sidebar is usable from the keyboard. The frontend is now modules with delegated event handling and a `script-src 'self'` and `style-src 'self'` Content-Security-Policy, so injected markup cannot execute code.
- **Fixed:** the curator's duplicate claims are true again. Technical profiles were kept per Plex rating key for ever, so many titles looked duplicated; the tech sync now prunes profiles Plex no longer has, and the curator is told it executes nothing itself, so the real outcome of a keep or watchlist add arrives as a notification instead of a claim.
- **Fixed:** movies are not anime because their title says "to". A title guess treated "to", "no", "de" and "san" as Japanese particles, so many movies went to the anime catalogues and many never got a profile. The library's own filing decides now.
- **Fixed:** watchlist adds land. Every add from a deletion debate died with "plex.tv returned 400"; the search now sends the parameters plex.tv's own clients send, and the add was proved end to end against a real account.
- **Fixed:** the Knowledge Base no longer waits for Lidarr (minutes per load): an expired list is served at once and refreshed behind the request. Proposals of a switched-off service are retired instead of parking in limbo.
- **Fixed:** a restart no longer hangs on the custodian, GPU work no longer holds up the rest (model tasks run in one queue, everything else in a second), and the Activity view patches task rows in place instead of rebuilding them on every progress event.
- **Fixed:** fewer "is this a game?" questions (one answer covers every version of a program, installers and updaters are never asked about) and Steam games are recognised again.
- **Fixed:** clean genres from SoulSync. Its artist genres arrived as a JSON list cut at the commas and reached the profile as broken pieces.
- **Fixed:** music that arrives later finds the plays that were waiting, a music lookup that finds nothing waits two weeks, then a month, then a quarter instead of being asked every night, and the pipeline no longer calls itself finished after a batch of names that answered nothing. The chat's watch status for a music artist says plays and distinct tracks, not "15 episodes".
- **Fixed:** the metadata audit no longer fails its run when it meets the same finding twice, and a failed custodian step no longer puts the whole database error into the status pill.
- **Fixed:** a UI audit end to end: every hint, table header and empty state clears 4.5:1 contrast, reduced motion is honoured, touch screens get 44 px targets, and copy says one thing one way (no env-var names in empty states, "Arr apps" instead of ARR). A failed analysis is no longer a clean library: failures are counted per run, shown in a banner that stays, and error toasts stay until dismissed.
- **Fixed:** the audit's residuals: a member's Activity view lists only their own tasks, OMDb calls are counted per day and stop at the budget (`OMDB_DAILY_LIMIT`, 1,000), the protection classifier splits only before a known field label, a failing Plex library no longer moves the sync watermark past its plays, and one model check serves every launcher. The pipeline no longer reports an unreachable Ollama as every model missing.
- **Fixed:** a household member's Activity view, the Spotify statistics, the Knowledge Base counts and the proactive triggers load with one query instead of several, and the user pill in the top bar opens Settings → Account (#129).
- **Fixed:** seven hardening pull requests (#122 to #128) from a review of the auth, deletion, sync, chat and enrichment paths: model output can no longer fire app actions, the setup gate honours logout and deactivation, a deletion re-checks Keep and protection right before the DELETE and verifies a timed-out delete by GET, the Plex sync's watermark is the fetch time, re-enrichment replaces vectors instead of keeping the old one, and a job that merely waits leaves no Activity card.
- **Security:** a second angle on what a household member can make the server do, checked with a probe instance and a minted member token. Per-user budgets on the endpoints that turn one request into GPU or API work (chat 30 messages per 5 minutes and one reply in flight, semantic search 20 per minute, arr lookups 30 per minute, recommendation generation 2 per 10 minutes), one Plex sync at a time, bounded bodies (OpenSubtitles 4 MB, image proxy 5 MB while reading, Spotify zip members 50 MB each and 400 MB per archive), and request shapes (chat messages 8,000 characters, music batch 2,000).
- **Security:** third-party text is data, not instructions. Overviews, reviews, Wikipedia extracts and bios are fenced with markers and scrubbed of markup, chat special tokens and role markers before they reach a model, and model output is stripped of tag-like markup before it is stored.
- **Security:** code scanning: CodeQL alert #54 (a tag regex replaced by an HTML parser in the frontend syntax test), alert #53 (the `.env` writer; clear-text storage is by design, and the temp file is now owner-only from the first byte) and Bandit #52 (a stray marker in a prompt).
- **Security:** the weekly LLM sweep gets a memory. Its first run filed ten issues (#74 to #83), all re-reports of findings closed as by-design; it now covers server code only, dedupes against every issue ever filed and files issues from critical severity up by default.
- **Security:** the image proxy fetches and keys its cache by the parsed URL it validated, resolves a whitelisted name and refuses private, loopback and link-local answers before every connection.
- **Security:** dependencies: pydantic 2.13.5, uvicorn 0.53, SQLAlchemy 2.0.54, PyJWT 2.15.0 (GHSA-42vr-xj54-vc7v), oauthlib 4.0.0, multidict 6.9.1, 47 packages raised in the lock by Dependabot's first weekly round (one of which was impossible and recompiled with uv), workflows moved to github-script 9 and upload-artifact 7 (#71 to #73). A partial Dependabot round showed up as an osv-scanner flag rejection and a CodeQL init/analyze version split; both are fixed and a test keeps every action family on one commit. Every pip install on a runner carries `--require-hashes`.
- Internal: `frontend/index.html` was split into markup, CSS and JS, then into an entry file plus 25 modules, then to event delegation (217 inline handlers). Review of the agent's work fixed several runtime errors the tests could not see, and the hygiene test now checks every identifier in handler code. 278 inline style attributes became classes.

---

## 2026-09-05, v1.0.1-beta: the security pass the release deserved

A patch release one day after the first tag, after the first real boundary audit: who can call what, with whose identity, before and after setup. Two parallel audits and a live probe (a fresh clone with no `.env`, poked unauthenticated from localhost and from a LAN address) found things no scanner had, and every fix was re-verified against that instance. The only known deployment was checked and unaffected. Upgrade: pull, restart; the `users.token_version` column is added automatically and existing sessions stay valid.

- **Fixed:** `write_env` no longer regenerates `JWT_SECRET` on every wizard re-run (which logged the whole household out), keeps tuned sync and binge values, writes atomically, narrows the Windows ACL of `.env`, and rejects blank Plex fields instead of flipping `FIRST_RUN`. Blank URL values in an existing `.env` no longer brick startup. The wizard's Build-models step no longer crashes on a cp1252 Windows console.
- **Security:** forgeable sessions after an ordinary admin action. Reconfiguring an arr service through the Library panel handed `write_env` the secret objects for `JWT_SECRET` and `PLEX_TOKEN`, which would have been saved as a ten-character mask and reloaded live. `write_env` now unwraps secrets and refuses to write a mask.
- **Security:** any plex.tv account could log in, and the first one became admin. New accounts must now be known to the configured Plex server, and the first account must be the server owner. `PLEX_LOGIN_REQUIRE_MEMBERSHIP=false` is the escape hatch.
- **Security:** deactivating a user and signing out were cosmetic. Every request now consults the live account row plus a per-user token version, so Sign out revokes on every device and deactivation is immediate.
- **Security:** household members could read each other's current chat topic. The anchor cache is now user-scoped.
- **Security:** first-run setup was open to the whole LAN until the first admin existed. A one-time setup code, printed to the console and log at startup, is now required from any non-localhost device.
- **Security:** the OpenAPI spec was public at `/openapi.json` despite `ENABLE_DOCS` being off. It is gated together with the Swagger UI now.
- **Security:** a Content-Security-Policy and Permissions-Policy on every response, no `server` banner, a size budget for the unauthenticated poster cache, admin-only force-resync, a shared music pipeline that only its starter or an admin can stop, constant-time PIN comparison, a rate-limited `/plex/pin`, no credentials with a wildcard CORS origin, and PyJWT instead of `python-jose` (drops the python-ecdsa advisory).
- Internal: the scanner fleet is complete (Bandit, OSV-Scanner and OSSF Scorecard join CodeQL), all findings triaged to zero, the Best Practices badge entry exists, and the full commit history was swept for leaked secrets with a clean result.

---

## 2026-09-04, v1.0.0-beta: the first tagged release

The repo went public on 2026-08-31; this is the first cut considered stable enough to hand a version number. The days in between went into making the public-facing posture real.

- **New:** music evidence grew reception mass. ListenBrainz global popularity (free account token) gives the judge catalogue listens and ranks a discussed album inside the artist's own catalogue, and Lidarr's secondary types show the Live, Compilation and Remix share of an artist's disk footprint.
- **New:** "fully harvest every API we already call". TMDB, OMDb, MAL and AniList vote counts ride the Rating line (7.4/10 from 51 votes and from 500k are different facts), movies print their runtime, MusicBrainz disambiguation and Last.fm artist playcount reach the block, and OMDb's MPAA rating and TMDB's production countries are extracted.
- **Fixed:** Lidarr deletion candidates carried the artist MBID under a key the judge never read, so every automated music scan had matched by name only.
- **Fixed:** day-named conversation starters die at local midnight instead of surfacing "It is Friday evening" on a Saturday.
- **Security:** the scanner fleet is armed: CodeQL, an LLM security scan, Bandit, OSV-Scanner (its PR job hard-fails a change that introduces a known-vulnerable dependency) and OSSF Scorecard with the badge in the README. All findings were triaged to zero: two real CodeQL hits fixed (unescaped regex interpolation), the marked.js XSS class closed by vendoring DOMPurify around the one `marked.parse` to `innerHTML` sink, the rest documented as false positives or by design.
- **Security:** the full 896-commit history was swept for leaks (private keys, tokens, JWTs, API-key shapes, real IPs, committed `.env` files) with a clean result.
- Internal: seven bot PRs were reviewed and merged (one stripped of a misleading benchmark), including SQL-side aggregation for the Knowledge Base overview and batch-scoped Spotify dedup that no longer loads the whole listening history into a set.

---

## 2026-09-02: The UI grows up, and the curator learns to converse

- **New:** a frontend worth looking at: an emoji sweep, unified big poster cards across Recommendations, Deletions and Add-New, amber hover language, sidebar collapse, global search, an at-a-glance panel, a last-played strip and a curator avatar. Posters are w500 instead of a 92-pixel thumbnail stretched to card size (the stored URLs were migrated in place), and poster bytes are cached as immutables so view switches stop re-downloading every image.
- **New:** clicking a recently-played title starts a conversation, not a tribunal. The strip's posters open a chat anchored on the user's own watch-history row, with the episode stated as a fact from the log, watch depth, viewing pattern, verified data and the measured dialogue line riding along, and none of the deletion machinery. One thread per work.
- **New:** conversation starters with enforced variety. The three hardcoded landing-page prompts become a background-generated pool anchored on concrete facts, with the anti-sameness rules in code (one form per starter per batch, no repeated openings, generic candidates dropped, daypart tagging). The pool decays by TTL, click retirement and an impression cap, and an unclicked proactive bubble now expires instead of sitting at the head of the queue for days.
- **Fixed:** a used session never expires mid-click. The JWT carried a hard 24h expiry and nothing renewed it. Tokens now live 7 days and are silently reissued in a response header once a day old, so a session lives as long as it is used and dies after a week idle.
- **Fixed:** slow endpoints name themselves (a middleware logs any request over 300 ms to first byte), and the Maintenance view's status endpoints no longer recompute full-table aggregates on every 10-second poll; payloads are memoized for 10 to 30 seconds.
- **Fixed:** the curator stops inventing motives and arguing from the wrong profile. Two umlauts from a keyboard typo no longer flip the conversation to German, a movie discussion argues from the movie taste profile instead of every category's, and the measured dialogue numbers now reach every discussion turn (the curator had said it had no subtitle data while the number sat in the database).

---

## 2026-08-31: The record and the work

- **Fixed:** a documentary is not condemned for wearing another film's plot. Sonarr carried a wrong TMDB id, every lookup returned another work, its plot was cached under the documentary's keys, and the deletion judge proposed deleting the documentary because its metadata contradicted its genre. Four guards had to fail together and all four are fixed: TMDB's own tvdb-to-tmdb index is now the authority for series (an owner's pinned match still outranks everything, and a TMDB outage never re-points an entry), the monthly refresher anchors on the live arr record instead of the blob it refreshes, the judge's path passes a year to the wrong-entity delta-check, and a candidate whose title and year both diverge from its record is skipped before the judge sees it. The owner's "Fix match" pin now also holds on the live-enrichment path.
- **Fixed:** the security scanner no longer congratulates itself on scanning nothing. A scan workflow template had discarded every response (the model wrapped its JSON in a markdown fence), reported "no vulnerabilities" after 63 minutes, executed the scanner from the PR checkout, interpolated filenames into a shell and pinned an action by mutable tag. It was rebuilt: PR runs scan only changed files with the scanner taken from the trusted base commit, filenames travel NUL-delimited, fenced JSON parses, a failed analysis is an ERROR instead of a clean bill, and issues are filed only from the trusted weekly sweep.
- **Security:** the discarded scan findings were reconstructed from the CI log (317 findings, 82 Critical or High). Triage of all 82 against the source found none real, four hardening notes and 78 noise. The one change worth making: the Wikidata SPARQL query now accepts only canonical `tt`-shaped IMDb ids, so a quote in a corrupt id cannot rewrite the query.
- Internal: a dead helper was removed and the GPU/VRAM picker got its label association; a proposed switch away from psutil's batched attrs form was declined because per-process accessors open a handle per process on Windows.

---

## 2026-08-28: No verdict on data we don't have

- **New:** the curator can finally hear the film. Deletion candidates now carry a DIALOGUE line derived from their subtitle track: words per minute, how much of the runtime passes without dialogue, and lexical diversity. The measured spread on one library was a factor of three. The numbers describe a subtitle track, so the caveat travels with every figure, and the rules state that sparse dialogue is not thin writing. Forced tracks (signage only), SDH cues, lyrics and speaker labels are stripped or refused, scripts written without word spaces (CJK, Thai, Lao, Khmer, Burmese, Tibetan) are refused, and language is read from the text, never the track's tag. Where no reachable track exists the line is absent: silence beats a guess.
- **New:** ASS subtitles, the format anime ships in. The parser reads each file's own `Format:` field order and centisecond timestamps, skips styles named for signs, songs, karaoke, credits or typesetting, skips `Comment:` events, treats the ASS line-break escape as a break, and ignores events that are only vector drawings.
- **New:** an optional subtitle service of your own. Operators who run one can point Curatarr at it (an HTTP contract; nothing is bundled and the module stays inert when unset). Order of preference: the local file, then your service, then the public fallback that costs quota. Where Plex has no downloadable track, OpenSubtitles fills the gap, matched by the IMDb id Plex hands over, with a daily budget checked before any connection is opened.
- **New:** in a discussion, "look deeper" on a single title also pulls the cleaned dialogue text into the conversation, sampled beginning, middle and end and labelled as evidence of register, not a transcript.
- **New:** a declared intention to watch now acts. saying you'll put a title on your watchlist protects it and adds it to the discussing user's own plex.tv watchlist, with a cautious title match (same-name twins without a year are refused). A downscale flag is decided by the tech profile, never by the curator's prose, and the work list shows both judge-granted and discussion-reached flags.
- **New:** the setup wizard learned what fits your GPU. The Ollama step probes the host GPU (with a manual VRAM picker for remote Ollama boxes) and recommends models from a bench-verified catalog with honest fit verdicts. Installed models are marked as zero-download choices, and after the bake a warm-up check flags a model that silently spills onto the CPU.
- **Fixed:** a misconfigured subtitle URL is no longer mistaken for a verdict. A base URL missing its path prefix returned 404, which would have marked a whole library subtitle-less. An HTML page instead of subtitle data is now transient, and a bare host gets the default path prefix.
- **Fixed:** a subtitle longer than its own episode is somebody else's file. Coverage above 1.3 is refused and the figure is recorded as measured, not clamped.
- **Fixed:** a dialogue-track filter matched `title` without a word boundary, which also matches "Subtitles", the commonest name a dialogue track has; a fansub whose dialogue style is named that would have had every line discarded. All alternatives are word-bounded now.
- **Fixed:** file size argues the file, never the work. A scan conceded a title was a documented landmark and a taste fit, then recommended deletion on bitrate, because the size context line licensed size as a secondary argument against the pillar framework. Size may now argue only a downscale of the file on a keep. A scan whose own findings concede a keep must move its verdict, a STAGNANT verdict is a hand-off to the owner, and the forbidden-contempt register is banned by shape, not by a phrase list.
- **Fixed:** a declaration closes the talk, a question earns an honest answer. A declared intention ("I want to watch this") is first-party evidence and closes the deletion talk; a question mandates nothing and may be answered "no, the pitch stands", but a curator that says a title is worth watching cannot offer the delete button in the same breath.
- **Fixed:** the law is one law at every site. The legacy pitch prompt (the `PILLARS_ENABLED=false` path, the `.env.example` default) still made size a secondary point and now carries the downscale-only doctrine. First-party evidence is a fourth valid reason to reverse a position, a keep conceded in a thread binds every later turn, ambiguous owner signals read as the stronger one, and a bitrate outlier can no longer demote a hard keep to "gray zone".
- **Fixed:** reordered romanised names are the same work. A drama with a reachable Wikipedia article scanned as "lean data" because the search returned the article under a title with the name order swapped. The hit guard now accepts word-multiset equality, and the retrieval version bump re-offers every title stamped empty under the old rule.
- **Fixed:** the judge defers titles whose data isn't there yet. A silently absent significance line read as "no documented stature" and condemned titles the pipeline had not fetched. Significance never successfully checked defers the candidate, while checked-and-empty remains judgeable.
- **Fixed:** the fuller plot wins, whoever wrote it. The verified block preferred OMDb's plot by source, so a one-line entry displaced a rich TMDB overview.
- **Fixed:** playlist pushes resolve their Plex sections once instead of per item, and a Spotify ban seen on the retry is remembered across restarts, so Curatarr stops knocking and restarting the 24-hour window.
- **Security:** one bot-found PII leak: a benchmark comment still named the author's Windows user. Unused process-scan attributes were removed and unlabeled selects got aria-labels.
- Internal: thirteen bot PRs of tests were reviewed and mutation-tested; seven new suites survived (57 to 64 suites). Two of them exposed tests that passed with their guard removed, one by quietly hitting the live database, and both now fail when they should.

---

## 2026-08-25: The benchmarks go public, and the docs stop lying

- **New:** Spotify listening history imports through the GUI. Drop the extended streaming history (single files or the whole `my_spotify_data.zip`) into Setup → Import or the Admin view, pick whose listening it is, and follow progress in Activity. It is duplicate-safe, and the basic export is refused with an explanation because it lacks the completion signal replay counting depends on.
- **New:** the model benchmarks are in the repo: five candidates, 740 hand-scored pitches, a JSON stress gate and a 33-case chat bench, with method, verdict and raw data in [docs/BENCHMARKS.md](docs/BENCHMARKS.md). The pipeline winner and the chat winner were different models, and the pipeline's quality lead lost to a sycophancy collapse once the metadata anchor was removed.
- **New:** the repo is armed for public operation: a Dependabot config, a CodeQL workflow that stays dormant until the repo is public, issue forms that ask for scrubbed logs, and a PR template whose checklist is the house rules.
- **New:** the setup wizard catches up with the app. It asks for OMDb (a key entered there was silently dropped until now) and the optional SoulSync neighbour, model pickers fall back to the benchmarked pair, and a test asserts the schema's three homes agree.
- **New:** wikidata joins Wikipedia rather than replacing it. The source of an adaptation and its named awards are looked up from a graph of statements, with no model, and sit on separate evidence lines. The novelist, playwright or original author behind an adaptation is now fetched and named separately from the adapter.
- **New:** the Knowledge Base shows a "Finish the backfill" panel with coverage per source and a button each, and it removes itself once a source is well covered. `scripts/facts_speedrunner.py` does the same from a terminal, with `--skip-significance` for a run that never touches the GPU.
- **Fixed:** disagreement got a register, and unknown categories get learned. The forbidden register ("hoarding", "storage tax") is named verbatim, the curator may disagree exactly once before presenting the paths neutrally, and weak attachment ("I kinda like it") counts as attachment. When the owner invokes a retention category the constitution lacks (camp, "so bad it's good"), the curator offers to record it as a learned curation principle instead of denying it.
- **Fixed:** the owner's word about their own life is evidence, not testimony. Claims about the work stay unverified testimony, but claims about the owner's own viewing and attachment are first-party evidence that wins a graceful concession. No contempt, no re-offered deletion after the owner decides, and an overruled bitrate outlier gets one constructive downscale offer.
- **Fixed:** the pitch can no longer recite the owner back at themselves. A shape check on the output detects recitation (a second-person possessive reaching a taste-noun, or you/your-library carrying a claim-verb) and size-talk, regenerates once with the violation named, and logs if the retry still fails.
- **Fixed:** community reception was broken, not slow. One exit from the reception builder returned two values where the others returned four, so it raised on every film and show, logged at debug level. A test now asserts every exit agrees.
- **Fixed:** the Wikipedia distiller read the wrong article. The plausibility check scanned past the lead sentence into a passing mention, so a lookup accepted the page on something else and stamped "no significance" as a permanent verdict. It judges on the lead sentence now and catches the whole family of disambiguation phrasings. Thousands of titles carried an empty stamp. A failed second fetch is no longer a permanent verdict, Wikipedia gained backoff, and the stamp covers how the article was chosen as well as the prompt.
- **Fixed:** transient failures are not permanent verdicts, in four more places: studio and director notes cached "NONE" for ten years when Wikipedia or the summariser merely failed (the poisoned rows purged), Last.fm negative-cached a 429 as "no such artist" for a week, the MusicBrainz to Deezer resolver froze a thrown request as "no link" for 60 days, and the chat-memory extractor advanced its cursor past windows the model never processed. TMDB's 429 and "this film has no reviews" are now told apart, and OMDb's "Movie not found!" now stamps instead of staying pending.
- **Fixed:** the article is resolved by identity, then by name. Of the titles stamped "no significance" that carry an IMDb id, most had an English article the name search could not reach. The IMDb id now resolves the exact article through its Wikidata sitelink first, and every name a work is filed under (the library's title as an alias) gets a Wikipedia turn.
- **Fixed:** a walker could not find the row it was meant to write because raw cache entries are filed under the library's title while the inner title is the enriched one. most pending Wikidata titles were unreachable; the key a row was read from is now carried into the work list.
- **Fixed:** the arr services already knew the ids we were missing. Harvesting IMDb ids from Sonarr lifted id coverage to nearly all. An id join comes first and reads no title, the name is consulted afterwards, and the year holds a veto over it.
- **Fixed:** cast lists are no longer mistaken for cultural significance, episode counts carry the season they sit in, distilled answers carry the version of the rules that produced them, and community reception is gathered before the verdict instead of after.
- **Fixed:** a silent regression caught by its own class: `cache_id` used inside functions that never got the parameter broke `topup_franchise` and the chat's deletion discussion (a 500). A test now walks the AST and asserts every function declares the names it uses.
- **Fixed:** shutdown frees the GPU instead of abandoning a timer. Stopping the app inside the curator's idle window left the model in VRAM until Ollama's keep_alive expired; teardown now evicts curator and pitcher immediately.
- **Fixed:** the setup wizard no longer eats hand-added settings. Re-running it rebuilt `.env` from its template and destroyed every key outside it (most of them on a long-running install). Unknown keys are carried over verbatim.
- **Fixed:** dead cache rows are collected again (a sizeable share had accumulated), and the backfill keeps a couple of titles in flight, worth a good share per significance title.
- **Fixed:** the docs recommended a model the benchmark disqualified (600-second stalls from VRAM starvation at 16k context on 24 GB). README, wizard, config defaults and ARCHITECTURE now name the benchmarked production pair, and every command and setting in the usage guide was verified against the code.
- **Fixed:** the privacy section said less than the code does. Enrichment searches TMDB, Wikipedia, Jikan, AniList, MusicBrainz and Last.fm by name, so those services learn which titles and artists a library holds; OMDb is queried by id only. Titles go out, behaviour does not: watch history, ratings, the taste vector and anything typed stay on the machine.
- **Security:** the taste-vector "encryption" was removed instead of shipped. Two parallel implementations existed without a single caller, and the design cannot work because background jobs run when nobody is present to type the PIN. README and SECURITY now say data at rest is unencrypted and recommend disk encryption.
- **Security:** the owner's taste left the constitution. The deletion judge's Pillar-0 text hardcoded one person's taste profile into public code, a privacy leak and a correctness bug. The constitution is now taste-blind and defers to the per-user OWNER TASTE evidence line, and an absent line cannot condemn.
- **Security:** the unauthenticated PIN rate limiter is capped at 1,000 buckets with amortised eviction, and the SQLite files under `data/` get `0600` like `.env` on POSIX. Commit identity moved to GitHub's noreply address and history was rewritten once to scrub the personal address.
- Internal: bot PRs were read and adopted where they held up (keyboard `:focus-visible` styles, label `for=` attributes, a rate limiter that no longer sleeps while holding its lock, a disabled chat send button while processing, hoisted regexes in the title-match scorer, aria-labels, the last German strings in the UI).

---

## 2026-08-21: Beta hardening

- **New:** the app reports `1.0.0-beta` and says so in the UI. The number is declared in one place instead of across two dozen file headers that had drifted apart.
- **Fixed:** play counts mean what they claim. Replays were counted from raw history rows, which mistook an episode logged once partway and again when it finished, and repeated abandoned starts, for rewatches. Views are now filtered by completion and collapsed inside the same viewing window, and abandoned starts are reported separately.
- **Fixed:** resumed views no longer leave two rows. The finished view now promotes the unfinished row it belongs to, and `scripts/dedupe_watch_history.py` repairs earlier data (dry run by default, only removes unfinished rows).
- **Fixed:** duplicate detection respects external-id namespaces. TMDB numbers films and series separately, so grouping on the bare id paired unrelated works. Lookups are scoped by media type and an unknown type is refused rather than guessed.
- **Fixed:** listening depth counts listens, not skips. Music deletion protection now requires a play that finished or ran past two minutes.
- **Fixed:** non-fiction is judged as non-fiction. A documentary was measured against the criteria of prestige drama; the judge now gets a form line for factual work.
- **Fixed:** background text has a deterministic language. Surfaces with no live message answer in English instead of scanning unrelated chat history; chat still follows the language it is spoken to.
- **Fixed:** fewer round-trips. Deletion scoring, library ranking, cache invalidation, the downscale list and the backlog page issued one query per item and now issue one per batch (the backlog page measured 35 times faster). Metadata lookups against the optional LAN neighbour run concurrently, and a partial result is no longer cached as complete.
- Internal: search evidence scoring was split into named steps with scores verified unchanged, markup no longer leaks into generated prose, and the test battery pins UTF-8 for child processes.

---

## 2026-08-20: Public release

- **New:** went public under [AGPL-3.0](LICENSE); ported components remain under their original licenses (see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)). The README became a project front page, with daily operation in an [operator guide](docs/USAGE.md) and internals in [ARCHITECTURE.md](ARCHITECTURE.md). Added `.env.example`, `CONTRIBUTING.md`, `SECURITY.md` and a pinned `requirements.txt`.
- **Fixed:** accessibility: labels on icon-only buttons and unlabeled inputs, decorative graphics hidden from screen readers. Deletion scoring and library ranking no longer issue one vector-store call per item.
- **Security:** response-header middleware (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`), implemented as pure ASGI so server-sent event streams stay untouched.
- Internal: one battery command, `python tests/run_all.py`, runs every suite and CI runs exactly that. Several suites that silently executed nothing under the old convention now run for real.

---

## 2026-08: Curation quality: search, judge, integrity

- **New:** curated semantic search. The model only parses the query; scoring is deterministic against real metadata tags, with lexical-first matching, concept and tone families, negation, demographic and comedy guards, per-constraint evidence notes and an honest coverage banner.
- **New:** multi-vector theme facets. Each title's theme phrases become individual points in a separate collection, so a query combining opposed qualities can match a title in both regions.
- **New:** a 4-pillar deletion judge (taste, household use, custodianship, resonance), ruled per title from verified evidence, with learned curation principles extending the constitution, durable protections for what it keeps, and a thin-evidence gate so titles without enrichment data are skipped rather than judged blind.
- **New:** a two-bake model split (conversation and batch deletion pitches on separately baked tags, with residency-guarded VRAM eviction) and live progress for every maintenance task.
- **Fixed:** data-integrity sweep: domain migration, tri-state significance so transient failures no longer stamp a permanent verdict, self-healing for orphaned vector documents, an adult-genre merge guard and corrupt-source-id detection.
- **Fixed:** a robustness layer (ported, MIT): durable entity pins with a "Fix match" action for same-named-work collisions, playlist reconcile instead of delete-and-recreate, and a mass-staleness guard so an unreachable service is never mistaken for a deleted library.

---

## 2026-06: Grounding, learning, multi-user recovery

- **New:** verified-data evidence everywhere. Pitches, discussions and re-evaluations reason from cached facts (creators, plot, themes, awards, cultural significance) instead of model memory.
- **New:** a curator that learns. Keep-feedback becomes standing considerations that protect similar titles in future proposals, and episodic memory extraction handles conflicts by semantic similarity.
- **Fixed:** entity resolution: year and MusicBrainz-id disambiguation so same-named works are judged as themselves, and watch status comes from real history.
- Internal: embedding-stack v2 (prefix-aware model, new collection, eval-gated migration), concurrency lifecycle hardening, and recovery flows for deleted library sections and re-attributed users.

---

## 2026-05 and earlier: the hardening passes

An audit-driven refactor arc that took the codebase from prototype to a working household deployment.

- **New:** a music pipeline cascade (library match, id resolve, genre fill, fallback), a synopsis browser, the add-new flow, anime id mapping, vector-based recommendations, a server-side game watcher with VRAM hand-off, and protection-intent detection. Listening-history import and user ratings folded into taste.
- **Fixed:** critical-path fixes, multi-user attribution, scheduler reliability and missed-job replay, numeric correctness, database-lock cascades, negative caching and proposal re-evaluation.
- Internal: a settings surface, concurrency lifecycle, service caches, a media-identity store and the unified per-library breakdown panel.
