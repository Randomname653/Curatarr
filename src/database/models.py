"""
ARR Suite LLM - Database Models (Phase A)

SQLite database models for users, sessions, and encrypted user data.
"""

from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Index, Integer,
    LargeBinary, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import declarative_base
from datetime import datetime

Base = declarative_base()


class User(Base):
    """User model with Plex OAuth integration."""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    plex_user_id = Column(String(64), unique=True, nullable=False, index=True)
    plex_username = Column(String(256), nullable=False)
    is_admin = Column(Boolean, default=False)
    is_active = Column(Boolean, default=True)
    # Bumped on logout and deactivation; JWTs carry it as "ver" and are
    # rejected on mismatch - the revocation a stateless token otherwise lacks.
    token_version = Column(Integer, default=0)
    # IANA zone the user's browser reports (e.g. "Europe/Berlin"): their
    # evening is a local notion, and a container clock is often UTC.
    timezone = Column(String(64), nullable=True)
    # The language of the UI and of every server-written text (cards, chips,
    # playlist names, the Wrap-Up): "en" / "de", or NULL for "Automatic" (the
    # language the user writes to the curator in). Never the chat answer's
    # language - that follows each message (services/user_language).
    ui_language = Column(String(8), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_login = Column(DateTime, nullable=True)
    # The user's OWN plex.tv token, captured at PIN login. Powers per-account
    # Plex writes ("Curatarr Recommended" playlists are account-private — the
    # owner token cannot create them for other household members). Plaintext
    # by design: same trust level as PLEX_TOKEN in .env on this single-
    # household box, and UserResponse serializes explicit fields only, so
    # there is no API leak path. NULL = hasn't logged in since this column
    # landed → playlist push skips them until their next login (which also
    # self-heals revoked tokens, since every login re-stores the newest one).
    plex_token = Column(String(512), nullable=True)


class Session(Base):
    """User session management."""
    __tablename__ = "sessions"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    access_token = Column(String(512), unique=True, nullable=False, index=True)
    refresh_token = Column(String(512), unique=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    ip_address = Column(String(45), nullable=True)  # IPv6 capable
    user_agent = Column(String(512), nullable=True)
    
    # Index for quick lookups
    __table_args__ = (
        Index("idx_user_expires", "user_id", "expires_at"),
    )


# Pass 48: ``ChatInteraction`` was a write-only table — chat.py wrote a
# row per turn but nothing in src/ ever queried it. The redundant copy
# of (user message, assistant response) duplicated ``ConversationMessage``,
# and the ``feedback`` column belonged to a removed thumbs-up/down UI
# with no learning loop on the other end. Model class deleted; the
# physical SQLite table is left in place for old DBs so we don't risk a
# destructive migration on someone's running install. A follow-up
# migration can DROP TABLE chat_interactions; until then it just doesn't
# accumulate new rows.


class WatchHistoryEntry(Base):
    """Single playback event from Plex, per user."""
    __tablename__ = "watch_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    plex_user_id = Column(String(64), nullable=False)
    plex_item_id = Column(String(64), nullable=False)
    title = Column(String(512), nullable=False)
    media_type = Column(String(32), nullable=True)
    series_title = Column(String(512), nullable=True)
    season = Column(Integer, nullable=True)
    episode = Column(Integer, nullable=True)
    viewed_at = Column(DateTime, nullable=False, index=True)
    duration_ms = Column(Integer, nullable=True)
    view_offset_ms = Column(Integer, nullable=True)
    completed = Column(Boolean, default=False)
    genres = Column(Text, nullable=True)
    tmdb_id = Column(Integer, nullable=True)
    # Music / Spotify
    spotify_uri = Column(String(100), nullable=True)   # full spotify:track:xxx URI
    source      = Column(String(16),  nullable=True)   # NULL (Plex) | "spotify" | "marked" | "netflix"
    # Pass 16f: pre-resolved MusicBrainz artist ID — populated by Phase 1.4
    # (resolve_artist_mbids) so the Spotify-Backlog → Lidarr add flow has
    # the MBID immediately, no live lookup at click time.
    artist_mbid = Column(String(40), nullable=True, index=True)
    # Music context: the album a track was played from, and for
    # Spotify what the export says about the play itself — how long it ran,
    # on what, why it ended, shuffled or not. NULL on older rows (Spotify's
    # are re-read from the imported files once, services/spotify_import).
    album       = Column(String(512), nullable=True)
    listened_ms = Column(Integer, nullable=True)
    platform    = Column(String(64), nullable=True)
    reason_end  = Column(String(32), nullable=True)
    shuffle     = Column(Boolean, nullable=True)
    # A Plex play's device ("iPhone"; platform holds its OS), from the
    # history event's deviceID (plex_plays.player_of, services/plex_players).
    player      = Column(String(64), nullable=True)
    # Set by the orphan cleanup when the item left every Plex library
    # The play happened, so the row stays for the year's
    # record; every ORM read hides it unless the session asks for it
    # (database/orphaned).
    orphaned_at = Column(DateTime, nullable=True)
    # Netflix plays (services/netflix_import): the title's own
    # id there (stable while the matcher rewrites plex_item_id), and True
    # when the export gave the day only - no clock time, no duration.
    source_ref  = Column(String(64), nullable=True)
    date_only   = Column(Boolean, nullable=True)

    __table_args__ = (
        Index("idx_wh_user_item", "user_id", "plex_item_id"),
    )


class TextTranslation(Base):
    """An English text of a member, translated for their screen
    (services/translations). Found by the text's hash, so a changed text has
    no translation until the next run and the old one is deleted."""
    __tablename__ = "text_translations"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    user_id     = Column(Integer, ForeignKey("users.id"), nullable=False)
    source_hash = Column(String(64), nullable=False)
    lang        = Column(String(8), nullable=False)
    text        = Column(Text, nullable=False)
    created_at  = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (UniqueConstraint("user_id", "source_hash", "lang", name="uq_text_translation"),)


class TasteVectorEntry(Base):
    """Computed taste vector per user, refreshed after each Plex sync.

    COLUMN NAMES LIE (eval 1.11) — they predate the per-category rework and
    a SQLite rename means a copy-migration, so they are documented instead:
      genre_affinity    = the FULL per-category summary dict
                          {cat: {genre_affinity, themes, moods, top_titles,
                           watch_count, avg_completion, temporal, …}}
      actor_affinity    = per-category THEME lists (never actors)
      director_affinity = per-category MOOD lists (never directors)
    Writer: taste_engine.compute_all_taste_vectors; readers:
    recommendations_engine (type_data) + chat context builders."""
    __tablename__ = "taste_vectors"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False)
    genre_affinity = Column(Text, nullable=True)        # JSON — see docstring: full summary dict
    actor_affinity = Column(Text, nullable=True)        # JSON — see docstring: themes
    director_affinity = Column(Text, nullable=True)     # JSON — see docstring: moods
    top_titles = Column(Text, nullable=True)            # JSON list
    watch_count = Column(Integer, default=0)
    avg_completion = Column(Float, default=0.0)
    computed_at = Column(DateTime, default=datetime.utcnow)
    summary_text = Column(Text, nullable=True)          # LLM plain-text taste summary


class LibraryConfig(Base):
    """User-configured mapping of Plex library sections to media types."""
    __tablename__ = "library_config"

    id = Column(Integer, primary_key=True, autoincrement=True)
    plex_section_key = Column(String(64), nullable=False, unique=True)
    plex_section_title = Column(String(256), nullable=False)
    plex_section_type = Column(String(32), nullable=False)   # artist/show/movie
    media_category = Column(String(32), nullable=False)      # music/anime/show/movie
    configured_at = Column(DateTime, default=datetime.utcnow)
    configured_by = Column(Integer, ForeignKey("users.id"), nullable=True)


class ProactiveMessage(Base):
    """Messages generated by the curator without user prompting."""
    __tablename__ = "proactive_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    trigger_type = Column(String(64), nullable=False)
    trigger_data = Column(Text, nullable=True)   # JSON
    message = Column(Text, nullable=False)
    read = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    # A bubble the user ignores is not a message, it is a nag. Unclicked
    # messages expire (TTL set at creation) and every surfacing counts —
    # past the impression cap the queue moves on without them.
    expires_at = Column(DateTime, nullable=True)
    impressions = Column(Integer, default=0)


class ChatStarter(Base):
    """Pooled conversation starters for the chat landing view.

    Generated in background batches (custodian task, LLM-phrased from
    deterministic watch-history facts), then consumed like the proactive
    pool: rotation per page load, retired on click, on TTL expiry, or
    after sitting unclicked through too many impressions. ``form`` and
    ``daypart`` exist so selection can enforce variety and fit the hour —
    the anti-sameness rules live in code, not in the prompt.
    """
    __tablename__ = "chat_starters"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    text = Column(String(300), nullable=False)
    form = Column(String(24), nullable=True)     # question|observation|challenge|callback|tonight_pick
    daypart = Column(String(12), nullable=True)  # morning|day|evening|night|any
    fact_used = Column(String(200), nullable=True)
    # The title the starter is ABOUT, when it is about one — clicking the
    # chip opens a discussion anchored on it (verified data, watch status),
    # the same way a proposal click anchors on its title.
    anchor_title = Column(String(512), nullable=True)
    anchor_media_type = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=True)
    impressions = Column(Integer, default=0)
    used_at = Column(DateTime, nullable=True)


class EncryptedTasteVector(Base):
    """AES-256-GCM encrypted taste vector per user per media category."""
    __tablename__ = "encrypted_taste_vectors"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    media_category = Column(String(32), nullable=False)   # music/movie/show/anime
    salt = Column(String(64), nullable=False)             # hex, 32 bytes
    encrypted_blob = Column(Text, nullable=False)         # JSON {ciphertext,nonce,tag,version}
    computed_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    watch_count = Column(Integer, default=0)
    summary_text = Column(Text, nullable=True)

    __table_args__ = (
        Index("idx_etv_user_cat", "user_id", "media_category", unique=True),
    )


class DeletionProposal(Base):
    """Deletion candidate with user feedback."""
    __tablename__ = "deletion_proposals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    media_id = Column(String(64), nullable=False)
    title = Column(String(512), nullable=False)
    service = Column(String(32), nullable=False)          # radarr/sonarr/lidarr
    arr_url = Column(String(512), nullable=True)          # direct link to ARR entry
    reason = Column(Text, nullable=True)
    confidence = Column(Float, default=0.5)
    storage_mb = Column(Float, default=0.0)
    status = Column(String(32), default="pending")        # pending/approved/rejected/deleted
    user_comment = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)
    category  = Column(String(32), nullable=True)         # movie/show/anime/music
    poster_url = Column(String(512), nullable=True)
    synopsis   = Column(Text, nullable=True)
    genres     = Column(String(300), nullable=True)
    # Resolving IDs captured from the ARR item at proposal-generation time, so
    # the DISCUSSION path can pass them to ensure_verified_data and on-demand
    # fast-enrich + cache an un-enriched title (themes / year / significance)
    # instead of cold-reading a thin synopsis. Without these the discussion only
    # had the Sonarr/Radarr id, which can't resolve a show by title alone (the
    # thin-synopsis case — confident confabulation on zero verified data).
    tvdb_id = Column(Integer, nullable=True)
    tmdb_id = Column(Integer, nullable=True)
    # Pass 17: most recent file-level activity timestamp (latest episode
    # file imported / movie file added / track file added). Distinct from
    # ``created_at`` (when this proposal row was generated) and from
    # series.added (when Sonarr added the series). Powers the "🆕 Just-
    # arrived" filter — items that came alive recently regardless of
    # when the parent entity was first added to the arr.
    latest_activity_at = Column(DateTime, nullable=True)
    # RESONANCE 4-pillar judge: a "merely fine" title is verdict STAGNANT —
    # surfaced as a proposal but flagged in the UI as a soft "your call" review,
    # not a hard cut. Legacy taste-mismatch proposals are never stagnant.
    stagnant = Column(Boolean, default=False)
    # The deletion score taken apart (engine.deletion_score_factors), as JSON
    # {"total": n, "factors": [{key, points, label}]} — what the card's "Why?"
    # shows. NULL on rows written before it existed; the card then has no Why.
    score_factors = Column(Text, nullable=True)
    # A deleted artist's ban in SoulSync (music only): JSON {ok, id, at,
    # error, mbid}. Set by the delete; the daily returns check retries it
    # until it holds, and never touches it again once it did.
    soulsync_ban = Column(Text, nullable=True)
    # Deleted, then in the library again (src/services/deletion_returns.py):
    # when the library added it back, and JSON {kind, service, media_id,
    # title, size_mb, match, state}; state "open" until the owner keeps it
    # or deletes it again.
    returned_at = Column(DateTime, nullable=True)
    returned_info = Column(Text, nullable=True)
    # The profile of the host whose model judged it ("large" / "small",
    # ollama_hosts.OllamaHost.profile). A split install's PC re-judges what
    # the first host judged while it was away. NULL on older rows: they stand.
    judged_on = Column(String(16), nullable=True)
    # Where it lives and since when, as the arr said at analysis time: the
    # card's fact line (services/deletion_facts).
    file_path = Column(String(1024), nullable=True)
    added_at = Column(DateTime, nullable=True)
    # usenet / torrent / mixed from the arr's grab history (deletion_facts.grab_protocols)
    download_via = Column(String(16), nullable=True)
    # when the owner's last re-evaluation scan of this proposal finished
    scanned_at = Column(DateTime, nullable=True)
    # that scan's verdict and the data lines it was decided from, carried
    # into every later turn of the discussion (scan_verdict.carried_block)
    scan_result = Column(Text, nullable=True)

    __table_args__ = (
        Index("idx_dp_user_status", "user_id", "status"),
        Index("idx_dp_latest_activity", "latest_activity_at"),
        # ``autoincrement=True`` alone emits a plain INTEGER PRIMARY KEY on
        # SQLite (a ROWID alias that reuses freed ids). Without this flag a
        # fresh install's create_all built that table, and the Pass-90c
        # rebuild in connection.py then ran on every first boot.
        {"sqlite_autoincrement": True},
    )


class SeriesEdition(Base):
    """Per Sonarr series: which cut is on disk, and what AniDB
    says about the editions. Owned from the episode files (quality source,
    release names, custom formats), exists from the AniDB tags of the
    offline snapshot (anime only, by AniDB's own definitions). Kept by the
    weekly editions_sync walker — see src/services/editions.py."""
    __tablename__ = "series_editions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    service = Column(String(32), nullable=False, default="sonarr")
    arr_id = Column(Integer, nullable=False, index=True)
    title = Column(String(512), nullable=True)
    category = Column(String(32), nullable=True)          # show / anime
    tvdb_id = Column(Integer, nullable=True)
    title_slug = Column(String(256), nullable=True)
    year = Column(Integer, nullable=True)
    episode_files = Column(Integer, default=0)
    files_disc = Column(Integer, nullable=True)            # Sonarr quality source bluray / dvd (NULL: not counted yet → re-walked)
    files_uncensored = Column(Integer, default=0)          # release name or custom format says uncensored/uncut/unrated
    files_censored = Column(Integer, default=0)            # …says censored
    custom_formats = Column(String(300), nullable=True)   # names seen, comma-joined
    sample_release = Column(String(300), nullable=True)
    anidb_uncensored = Column(Boolean, default=False)      # tags "tv censoring" / "uncensored version available": an uncensored version exists
    anidb_censored = Column(Boolean, default=False)        # any censoring tag: the airing was censored
    anidb_disc_censored = Column(Boolean, default=False)   # tag "censored uncensored version": even the disc release keeps censoring
    anidb_tags = Column(String(200), nullable=True)        # the censoring tags seen, comma-joined
    checked_at = Column(DateTime, nullable=True)


class MusicLookupMiss(Base):
    """A music lookup that found nothing, so it is not asked again tomorrow
    Phase 1.4 of the music pipeline selected on "artist_mbid
    IS NULL" and wrote nothing on a miss, so every unresolvable artist was
    re-queried against MusicBrainz every night forever. The empty-string
    trick the genre phase uses is not available here: too many readers take
    "artist_mbid is not null" as "resolved". Each miss earns a longer wait
    than the last — see src/services/music_misses.py."""
    __tablename__ = "music_lookup_misses"
    id = Column(Integer, primary_key=True, autoincrement=True)
    kind = Column(String(24), nullable=False, default="artist_mbid", index=True)
    name = Column(String(512), nullable=False, index=True)
    attempts = Column(Integer, default=0)
    last_attempt_at = Column(DateTime, nullable=True)
    next_retry_at = Column(DateTime, nullable=True, index=True)
    last_reason = Column(String(200), nullable=True)


class MusicWish(Base):
    """Lidarr optional: without an arr to add to, a wanted
    artist is a wish the owner fulfils in SoulSync (or wherever). One open
    row per artist — by MusicBrainz id when known, else by name; resolved_at
    closes it (removed, or fulfilled)."""
    __tablename__ = "music_wishes"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    title = Column(String(512), nullable=False)
    mbid = Column(String(40), nullable=True, index=True)
    source = Column(String(16), nullable=False, default="manual")   # rec | backlog | manual
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)
    # JSON {at, sent, added, already, refused, rejected}: the last time the
    # owner sent this wish to SoulSync's wishlist; NULL = never.
    soulsync = Column(Text, nullable=True)


class ShokoWatchSync(Base):
    """One finished anime play and what Shoko made of it (services/
    shoko_sync). status: "sent" (Shoko holds it as watched), "already"
    (Shoko had it watched on that day or later), "unmatched" (no Shoko
    episode for the file yet; retried while attempts last), "skipped" (the
    owner's pin says the series is not in Shoko). A play is
    reported once; a re-watch is its own play and its own row."""
    __tablename__ = "shoko_watch_sync"
    id = Column(Integer, primary_key=True, autoincrement=True)
    watch_history_id = Column(Integer, ForeignKey("watch_history.id"), nullable=False,
                              unique=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    status = Column(String(16), nullable=False)
    shoko_episode_ids = Column(String(200), nullable=True)   # comma-joined
    matched_by = Column(String(8), nullable=True)            # path | tmdb | title | pin
    attempts = Column(Integer, default=0)
    last_attempt_at = Column(DateTime, nullable=True)
    sent_at = Column(DateTime, nullable=True)


class ShokoSeriesMeta(Base):
    """What Shoko keeps locally about one anime series (an AniDB entry, so
    one season or cour): every episode with its AniDB type, number and
    rating, and the series' tags (services/shoko_meta). Read-only copies,
    refreshed weekly for the series the household watches."""
    __tablename__ = "shoko_series_meta"
    id = Column(Integer, primary_key=True, autoincrement=True)
    shoko_series_id = Column(Integer, nullable=False, unique=True, index=True)
    anidb_id = Column(Integer, nullable=True)
    title = Column(String(512), nullable=True)
    episodes = Column(Text, nullable=True)   # JSON [{id, type, number, title, air_date, rating, votes}]
    tags = Column(Text, nullable=True)       # JSON [{name, weight, spoiler}]
    fetched_at = Column(DateTime, nullable=True)


class ShokoPin(Base):
    """The owner's word on a series of the watch history that the Shoko
    sync cannot place by itself (services/shoko_pins): "link" = its plays
    of this season are episodes of this AniDB anime, "skip" = not in
    Shoko, stop trying. Keyed by the normalized series title as the history
    spells it, the season (NULL = plays without one, films) and the first
    episode the pin covers: AniDB splits a season into cours (a
    23-episode season 1 can be two entries of 11 and 12), so a second
    pin "from episode 12" makes episode 12 the next entry's episode 1. A
    pin covers its episodes up to the next pin's. The AniDB id, not Shoko's
    own series id: that one changes when Shoko re-imports."""
    __tablename__ = "shoko_pins"
    id = Column(Integer, primary_key=True, autoincrement=True)
    series_key = Column(String(512), nullable=False, index=True)
    series_title = Column(String(512), nullable=False)
    season = Column(Integer, nullable=True)
    from_episode = Column(Integer, nullable=False, default=1)
    action = Column(String(8), nullable=False)          # link | skip
    anidb_id = Column(Integer, nullable=True)
    shoko_title = Column(String(512), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ProtectedMedia(Base):
    """Permanent whitelist for media that should never be proposed for deletion."""
    __tablename__ = "protected_media"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    # Stores either the external ID (TMDB / AniList) or the exact title.
    identifier = Column(String(255), nullable=False, index=True)
    category = Column(String(32), nullable=True)  # movie, show, anime
    reason = Column(Text, nullable=True)          # manual: short note; judge: pillar reasoning (Begründung)
    # Pillar judge: this table now also holds AUTOMATIC protections the 4-pillar
    # curation judge grants, not just the manual whitelist. ``source`` tells them
    # apart; ``verdict`` records which call protected it (KEEP_WITH_FLAG items also
    # feed the separate "downscale to reclaim space" list).
    source = Column(String(16), default="manual")  # "manual" (user whitelist) | "judge" (auto)
    verdict = Column(String(20), nullable=True)     # judge: HARD_KEEP | KEEP_WITH_FLAG
    title = Column(String(512), nullable=True)      # human-readable name for the admin debug view
    arr_url = Column(String(512), nullable=True)    # jump link into Radarr/Sonarr/Lidarr (downscale work list)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("idx_protected_lookup", "user_id", "identifier"),
    )


class MediaMatchOverride(Base):
    """Owner-pinned entity resolution for ONE arr item — durable across
    rescans and re-enrichments (ported from SoulSync's match-override layer,
    MIT). The failure class: Radarr holds BOTH of two same-named recent films
    and a title's profile is confabulated from a mis-attributed
    source — automatic resolution guards can shrink that class, only an
    owner pin can CLOSE a case. Read at the very start of
    fetch_and_prepare_raw: pinned external ids override whatever the arr
    item or a title search would have produced, before any fuzzy logic.
    Applying an override purges the item's cached raw/enriched rows and
    flips its enrichment status, so the pipeline rebuilds on the pin."""
    __tablename__ = "media_match_overrides"

    id = Column(Integer, primary_key=True, autoincrement=True)
    service = Column(String(32), nullable=False)    # radarr | sonarr | lidarr
    arr_id = Column(Integer, nullable=False)
    category = Column(String(32), nullable=True)    # movie | show | anime | music
    title = Column(String(512), nullable=True)      # human-readable, for the admin view
    # The pinned ids — only the set ones override; NULL = leave resolution alone.
    tmdb_id = Column(Integer, nullable=True)
    tvdb_id = Column(Integer, nullable=True)
    anilist_id = Column(Integer, nullable=True)
    mal_id = Column(Integer, nullable=True)
    imdb_id = Column(String(20), nullable=True)
    mbid = Column(String(64), nullable=True)        # MusicBrainz artist id
    # Negative pin ("Not this one"): JSON list of candidate ids the owner
    # excluded, e.g. [{"tmdb_id": 123}, {"mbid": "…"}]. The title-search
    # resolvers skip them; survives a later positive pin and re-enrichment.
    rejected_ids = Column(Text, nullable=True)
    note = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("service", "arr_id", name="uq_match_override_item"),
    )


class EnrichmentFinding(Base):
    """The audit's persisted verdicts — an inbox, not a log (SoulSync's
    repair_findings contract, MIT). One row per (item, kind): a pending
    finding is refreshed in place, a dismissed one stays silent, a resolved
    one re-opens after a grace week if still detected. ``detail`` (JSON)
    holds what was compared plus ``requeued_at`` — the loop guard: the audit
    re-queues a finding ONCE; a second detection escalates it to Needs
    attention instead of purging the same cache row every week forever."""
    __tablename__ = "enrichment_findings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    plex_rating_key = Column(String(64), nullable=False, index=True)
    service = Column(String(20), nullable=True)
    arr_id = Column(Integer, nullable=True)
    category = Column(String(20), nullable=True)
    title = Column(String(512), nullable=True)
    kind = Column(String(40), nullable=False)        # wrong_entity:title | id_conflict:tmdb_id | pin_violated | zero_rating | malformed
    detail = Column(Text, nullable=True)             # JSON
    severity = Column(String(10), default="info")    # info | warning | error
    status = Column(String(12), default="pending")   # pending | resolved | dismissed
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)
    dismissed_at = Column(DateTime, nullable=True)
    resolved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    note = Column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("plex_rating_key", "kind", name="uq_enrichment_finding"),
    )


class CuratorPrinciple(Base):
    """A generalizable curation PRINCIPLE the curator learned from a debate with
    the owner — the autonomous self-learning layer.

    Distinct from EpisodicMemory (title-scoped, decays) and ProtectedMedia (a
    per-title whitelist): a principle is a lasting, title-agnostic RULE the owner
    established or endorsed in conversation, injected into the judge's
    constitution so the curator's taste sharpens over time instead of staying
    sharp-but-amnesiac (brilliant per-chat, forgetful across threads).

    Lifecycle:
      status 'shadow'   — captured + surfaced to the owner, NOT yet affecting
                          judgments (the trust-building rollout).
      status 'active'   — promoted; injected into the judge + chat framework.
      status 'rejected' — the owner dismissed it.
    novelty 'contradiction' is the one human touch-point: it conflicts with an
    existing active principle, so it always waits for the owner regardless of
    rollout state (the self-correction / anti-gaming guard).
    """
    __tablename__ = "curator_principles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    text = Column(Text, nullable=False)               # the principle — ONE sentence
    basis = Column(String(32), nullable=True)         # user_established / user_endorsed_curator / converged
    category = Column(String(32), nullable=True)      # movie/show/anime/music, or NULL = global
    status = Column(String(16), default="shadow")     # shadow / active / rejected
    novelty = Column(String(16), nullable=True)       # new / refinement / contradiction
    related = Column(Text, nullable=True)             # the existing rule it refines / contradicts
    origin_thread_id = Column(String(128), nullable=True)
    origin_summary = Column(Text, nullable=True)      # short note on the debate it came from
    quote = Column(Text, nullable=True)               # the owner's own words it rests on (NULL on older rows)
    embedding_json = Column(Text, nullable=True)      # for novelty-check + per-title retrieval
    times_reinforced = Column(Integer, default=0)     # recurrence = confidence booster, not a gate
    created_at = Column(DateTime, default=datetime.utcnow)
    activated_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index("idx_cp_user_status", "user_id", "status"),
    )


class KeepAspect(Base):
    """One REASON the owner gave for keeping or dropping media, as a typed
    aspect (services/keep_aspects).

    A keep-memory is one sentence; matching that sentence against a synopsis
    compared two kinds of text and quoted memories about other titles under
    "Why?" (#407). An aspect is matched against item data of its own kind:
    a person against the credits, a franchise against the collection, a
    theme against the title's theme phrases, the title against its ids.

    One row per aspect of one source statement (a memory or a debate). A
    source that yielded no aspect gets one row with kind "none", so the
    night job does not ask about it again. Phase A: rows are
    written and matched in shadow only; nothing reads them for a score.
    """
    __tablename__ = "keep_aspects"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    source_kind = Column(String(16), nullable=False)   # memory / debate
    source_id = Column(Integer, nullable=False)
    kind = Column(String(16), nullable=False)          # title/franchise/person/theme/style/genre/format/social/none
    value = Column(String(256), nullable=False, default="")
    scope = Column(String(16), nullable=False, default="this_title")   # this_title / franchise / general
    polarity = Column(String(8), nullable=False, default="keep")       # keep / drop
    intensity = Column(String(8), nullable=False, default="clear")     # mild / clear / strong
    qualifier = Column(String(128), nullable=True)     # "only the original", "not the extended cut"
    subject_title = Column(String(512), nullable=True)
    category = Column(String(32), nullable=True)       # movie/show/anime/music or NULL
    ref_json = Column(Text, nullable=True)              # resolved ids: {"collection_id", "name_key"}
    status = Column(String(16), nullable=False, default="active")      # active / superseded
    invalid_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("idx_ka_user_kind", "user_id", "kind"),
        Index("idx_ka_source", "source_kind", "source_id"),
    )


class CuratorResolutionLog(Base):
    """Append-only history of how each keep/delete debate resolved.

    Pass 66. Distinct from ``ProtectedMedia`` (the current whitelist
    STATE): this is the HISTORY of every settled deletion debate — the
    data foundation for the year-in-review recap.

    One row per resolved title:

      outcome          "kept" | "deleted"
      resolution_type  "consensus" — the two sides ended up agreeing: the
                         user convinced the curator, or the curator
                         convinced the user. A genuine meeting of minds.
                       "override"  — the title was kept OVER the curator's
                         standing objection. The curator never conceded the
                         title has merit; it only accepted that the title
                         stays. The user overruled it.
      curator_stance   the curator's FINAL take, short ("disposable
                       franchise noise"). On an override this is the
                       objection it never dropped; on a consensus it's
                       where it actually landed.
      override_reason  CATEGORY of why the user overrode ("Sentimental/
                       Partner", "Completionism", "Nostalgia", …) — NULL on
                       consensus.

    The recap is then a single ``SELECT … GROUP BY`` over this table.
    Nothing migrates ``ProtectedMedia`` — state and history stay separate.

    The structured columns (services/debate_outcome) tie a row to what the
    judge proposed: ``proposal_id``, the judge's ``score`` (0-100) and
    ``verdict`` (CUT / STAGNANT), the ``storage_mb`` at stake, the debate's
    ``thread_id`` and how many times the user spoke in it (``user_turns``).
    ``persuader`` says who moved: "user" (the curator proposed the cut and
    conceded), "curator" (the user argued to keep it, then agreed to the
    delete), "none" (an override, or no debate). ``persuader_basis``: "rule"
    when the columns above decide it, "llm" when the summarizer read the
    debate, "pending" until it has.
    """
    __tablename__ = "curator_resolution_log"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    user_id         = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    title           = Column(String(512), nullable=False)
    category        = Column(String(32), nullable=True)   # movie/show/anime/music
    outcome         = Column(String(16), nullable=False)  # kept / deleted
    resolution_type = Column(String(16), nullable=False)  # consensus / override
    curator_stance  = Column(Text, nullable=True)
    override_reason = Column(String(64), nullable=True)
    created_at      = Column(DateTime, default=datetime.utcnow, index=True)
    proposal_id     = Column(Integer, nullable=True, index=True)
    score           = Column(Float, nullable=True)        # judge's 0-100
    verdict         = Column(String(16), nullable=True)   # CUT / STAGNANT
    storage_mb      = Column(Float, nullable=True)
    thread_id       = Column(String(64), nullable=True)
    user_turns      = Column(Integer, nullable=True)
    persuader       = Column(String(8), nullable=True)    # user / curator / none
    persuader_basis = Column(String(8), nullable=True)    # rule / llm / pending

    __table_args__ = (
        Index("idx_crl_user_created", "user_id", "created_at"),
        Index("idx_crl_user_title", "user_id", "title"),
    )


class SwipeRating(Base):
    """One answer from the Swipe view: has the user seen this
    library title (anywhere - Netflix, cinema, a friend's place), and if so,
    how many stars out of 10. Seen-and-rated titles join the user's taste
    vector (taste_engine via services/swipe.load_swipe_entries); "not seen"
    only keeps the title out of the next stack. ``want`` (not seen, wants to
    watch it) is intent, not experience: it never reaches the taste vector,
    the router puts the title on the user's plex.tv watchlist.

    ``doc_id`` is the title's vector-store id ({service}:{arr id} or a Plex
    ratingKey) - the key its enriched profile is cached under."""
    __tablename__ = "swipe_ratings"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    user_id    = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    category   = Column(String(16), nullable=False)          # movie | show | anime
    doc_id     = Column(String(128), nullable=False)
    title      = Column(String(512), nullable=True)
    seen       = Column(Boolean, nullable=False)
    stars      = Column(Integer, nullable=True)               # 1-10, only when seen
    want       = Column(Boolean, nullable=False, default=False)  # only when not seen
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "category", "doc_id", name="uq_swipe_user_cat_doc"),
    )


class PostWatchVerdict(Base):
    """The member's one-tap verdict on something they PLAYED (
    docs/UX_RETENTION_DESIGN.md §2.5): "Loved it / Liked it / It was okay /
    Not for me" on the landing's follow-up card.

    It is a weight on the play that is already there, never a play of its
    own: the taste rebuild multiplies the matching history row's weight by
    the verdict's factor (services/post_watch), as it does with a Plex star
    rating on a music row. A film matches by ``item_key`` (the play's key),
    a series by its ``title`` - its episodes carry keys of their own and the
    rebuild weighs the series as one. swipe_ratings stays the record of what
    was seen OUTSIDE the server.

    One verdict per work: a new answer replaces the old one (same user,
    category and key for a film; same title for a series)."""
    __tablename__ = "post_watch_verdicts"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    user_id    = Column(Integer, ForeignKey("users.id"), nullable=False)
    item_key   = Column(String(128), nullable=True)            # the judged play's plex_item_id
    title      = Column(String(512), nullable=False)           # film title / series title
    category   = Column(String(16), nullable=False)            # movie | show | anime
    verdict    = Column(String(16), nullable=False)            # loved | liked | okay | not_for_me
    source     = Column(String(32), nullable=False, default="followup_card")
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("ix_pwv_user_category", "user_id", "category"),
    )


class PlexRating(Base):
    """User-set Plex star ratings (1-5 ★), captured from PlexAmp / Plex Web.

    Pass 82. Scoped to MUSIC ONLY by design: the
    ``userRating`` field on movies/shows is often overwritten by collection tools with
    aggregated platform ratings (TMDB / IMDb averages), so using it as
    "personal opinion" would be misleading. Music ratings come directly
    from the user via PlexAmp and are the real signal.

    Rating scale: Plex stores ratings on a 0-10 float scale where each
    UI star = 2.0 points (5★ = 10.0, 4.5★ = 9.0, … 1★ = 2.0, 0.5★ = 1.0).
    We store the raw Plex value to preserve half-star precision; the
    analysis layer converts to 1-5 stars for thresholds.

    One row per ``(user_id, plex_item_id)`` — upserted on every sync.
    Ratings can sit on tracks (type 10), albums (type 9), or artists
    (type 8); the ``media_type`` column distinguishes. ``artist_name``
    is captured on every row regardless of level so the deletion-scoring
    "max rating across this artist's content" lookup is a single index
    scan instead of a join through Plex's grandparent/parent hierarchy.
    """
    __tablename__ = "plex_ratings"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    user_id       = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    plex_item_id  = Column(String(64), nullable=False, index=True)
    media_type    = Column(String(16), nullable=False)   # "track" | "album" | "artist"
    rating        = Column(Float, nullable=False)         # 0-10 Plex scale (5★ = 10)
    rated_at      = Column(DateTime, nullable=True)       # from Plex ``lastRatedAt``

    # Denormalised artist name for fast "max rating per artist" lookups.
    # Always lowercase-comparable; we store as-typed and use func.lower at
    # query time for case-insensitive matches against Lidarr artistName.
    artist_name   = Column(String(512), nullable=True, index=True)
    # NULL = a Plex star rating; "jellyfin_like" = a Jellyfin like (10),
    # favourite (10) or dislike (2) (media_server/jellyfin_history.sync_ratings).
    source        = Column(String(16), nullable=True)

    created_at    = Column(DateTime, default=datetime.utcnow)
    updated_at    = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "plex_item_id", name="uq_plex_rating_user_item"),
        Index("idx_plex_rating_artist_lookup", "user_id", "artist_name"),
    )


class MusicKeyMove(Base):
    """A music track id the media server gave up, and the id its plays and
    track ratings were moved to (services/music_rekey). ``new_key`` NULL:
    no track matched yet, asked again after a while. Undo: move each
    ``new_key`` back to its ``old_key``."""
    __tablename__ = "music_key_moves"

    old_key    = Column(String(64), primary_key=True)
    new_key    = Column(String(64), nullable=True)
    method     = Column(String(16), nullable=False)   # only | length | album | earliest | no_track | length_differs
    plays      = Column(Integer, nullable=False, default=0)
    ratings    = Column(Integer, nullable=False, default=0)
    checked_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class EnrichmentStatus(Base):
    """Tracks enrichment progress per media item.

    Phase-2 additions (``fetch_tier`` / ``sources_state`` / ``provisional``,
    Pass 99-fu13) record WHICH external sources were consulted for this
    item and whether the result is the canonical "full" enrichment or a
    provisional "fast" pass that the source-upgrade scheduler should
    later promote. All three columns are nullable / default-false on
    legacy rows; readers must treat NULL ``fetch_tier`` as "full" for
    back-compat with pre-fu13 rows.
    """
    __tablename__ = "enrichment_status"

    id = Column(Integer, primary_key=True, autoincrement=True)
    plex_rating_key = Column(String(64), unique=True, nullable=False)
    title = Column(String(512), nullable=False)
    media_category = Column(String(32), nullable=False)
    enriched = Column(Boolean, default=False)
    vector_ready = Column(Boolean, default=False)
    enriched_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)

    # Phase 2 (#37): per-item enrichment-source tracking + fast/full tier.
    # Written by the producer (#38), read by the source-upgrade scheduler
    # (#41) and the breakdown UI (#40). See module docstring above for
    # back-compat semantics on NULL ``fetch_tier``.
    fetch_tier    = Column(String(16), nullable=True)   # "fast" | "full" | NULL(=full, legacy)
    sources_state = Column(Text,       nullable=True)   # JSON: {"tmdb":{"status":"ok","at":"…"},…}
    provisional   = Column(Boolean,    default=False)   # True while a "fast" row is still upgradable

    # Healing: the attempt counter behind the not-found backoff
    # (services/enrichment_state.py — two free tries, then 3/6/12/24 d, capped
    # at 30 d, forever) and the match-quality record. ``next_retry_at`` NULL =
    # due on the next run. ``match_basis`` says which authority resolved the
    # entity (pin | arr_id | identity | title_search); ``match_confidence`` is
    # 1.0 for id-based matches and the title/year similarity otherwise.
    attempt_count    = Column(Integer,   default=0)
    last_attempt_at  = Column(DateTime,  nullable=True)
    next_retry_at    = Column(DateTime,  nullable=True)
    match_basis      = Column(String(16), nullable=True)
    match_confidence = Column(Float,     nullable=True)


class AppState(Base):
    """Persistent app-wide state — replaces reading .env for runtime checks."""
    __tablename__ = "app_state"

    key = Column(String(128), primary_key=True)
    value = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ConversationMessage(Base):
    """Persisted chat history per user for LLM context window.

    ``thread_id`` isolates discussions: free chat lives on ``general`` (or NULL
    for legacy rows that were written before Pass 3.5), each deletion-proposal
    discussion on ``deletion_proposal:{id}``, each proactive-message discussion
    on ``proactive_message:{id}``. ``load_conversation`` filters by thread so
    one topic's history can't bleed into another.
    """
    __tablename__ = "conversation_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    role = Column(String(16), nullable=False)   # user / assistant / system
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    tokens_approx = Column(Integer, default=0)   # rough estimate for window management
    thread_id = Column(String(64), nullable=True, index=True)

    __table_args__ = (
        Index("idx_conv_user_thread", "user_id", "thread_id", "created_at"),
    )


class EpisodicMemory(Base):
    """
    Episodic memory store for the curator LLM.
    Each memory is a meaningful observation, statement, or pattern
    extracted from user interactions and behavior.
    """
    __tablename__ = "episodic_memories"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    memory_type = Column(String(32), nullable=False)    # explicit_statement / feedback / etc
    content = Column(Text, nullable=False)              # human-readable memory
    metadata_json = Column(Text, nullable=True)         # {title, source, ...}
    media_category = Column(String(32), nullable=True)  # music/movie/show/anime or null
    importance = Column(Float, default=0.5)             # 0..1
    embedding_json = Column(Text, nullable=True)        # vector as JSON array
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    last_accessed = Column(DateTime, nullable=True)
    access_count = Column(Integer, default=0)

    __table_args__ = (
        Index("idx_em_user_type", "user_id", "memory_type"),
        Index("idx_em_user_cat", "user_id", "media_category"),
    )


class CachedRecommendation(Base):
    """Pre-generated recommendations, refreshed after each sync/enrichment."""
    __tablename__ = "cached_recommendations"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    user_id     = Column(Integer, ForeignKey("users.id"), nullable=False)
    category    = Column(String(20), nullable=False)
    # Which lane this rec belongs to: "library" (owned but unwatched — watch
    # from your shelf) or "discovery" (not owned, taste-fit — worth acquiring).
    # Old rows predate lanes and were all taste-discovery → default "discovery".
    lane        = Column(String(20), default="discovery")
    title       = Column(String(500), nullable=False)
    reason      = Column(Text)
    confidence  = Column(Float, default=0.7)
    genres      = Column(String(200))
    poster_url  = Column(String(500))
    synopsis    = Column(Text, nullable=True)
    cached_at   = Column(DateTime, default=datetime.utcnow)
    # Resolving ids for the "Curatarr Recommended" Plex playlists + the
    # watched-a-rec follow-up. LIBRARY-lane rows get them from the arr
    # candidate pool + tech-profile resolution at cache time; DISCOVERY-lane
    # rows stay NULL (LLM-suggested titles own nothing yet). plex_rating_key
    # is the REAL Plex ratingKey (movie item / series), unlike the synthetic
    # "radarr:{id}" doc-keys used elsewhere.
    tmdb_id         = Column(Integer, nullable=True)
    tvdb_id         = Column(Integer, nullable=True)
    year            = Column(Integer, nullable=True)
    plex_rating_key = Column(String(64), nullable=True)
    # The signals behind the card's "Why?" (engine.recommendation_score_factors),
    # as JSON. No existing column could carry it; NULL on older rows, which
    # then show no "Why?" rather than a made-up one.
    score_factors   = Column(Text, nullable=True)
    # Moved up by a member's "Loved" (a Swipe answer, a "Loved it" on the
    # landing card - services/rec_lift): when, and the loved title. A lifted
    # pick sorts first in its lane and in the playlist push until the next
    # regeneration rebuilds the rows.
    lifted_at       = Column(DateTime, nullable=True)
    lifted_by       = Column(String(500), nullable=True)
    lift_source     = Column(String(16), nullable=True)    # swipe | verdict: an Undo takes back its own

    __table_args__ = (
        Index("ix_cached_recs_user_cat", "user_id", "category"),
    )


class MediaIdentity(Base):
    """
    Cross-reference table for all known IDs per media item.
    One row per Plex item. Populated during sync from Plex Guid tags.
    Used by enrichment to pick the right API and avoid title-search ambiguity.
    """
    __tablename__ = "media_identities"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    plex_rating_key = Column(String(64), unique=True, nullable=False, index=True)
    media_type      = Column(String(20), nullable=False)   # movie/show/anime/music
    title           = Column(String(500), nullable=False)
    year            = Column(Integer, nullable=True)

    # External IDs — all optional, populated from Plex Guid tags + agent lookups
    tmdb_id         = Column(Integer, nullable=True, index=True)
    tvdb_id         = Column(Integer, nullable=True, index=True)
    imdb_id         = Column(String(20), nullable=True)    # tt1234567
    anidb_id        = Column(Integer, nullable=True, index=True)
    anilist_id      = Column(Integer, nullable=True, index=True)
    mal_id          = Column(Integer, nullable=True)       # MyAnimeList
    musicbrainz_id  = Column(String(50), nullable=True)    # artist MBID

    # Canonical cache key (set once IDs are resolved)
    canonical_cache_key = Column(String(200), nullable=True)

    created_at      = Column(DateTime, default=datetime.utcnow)
    updated_at      = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        Index("ix_media_id_tmdb",    "tmdb_id"),
        Index("ix_media_id_anilist", "anilist_id"),
        Index("ix_media_id_anidb",   "anidb_id"),
    )


class GameProcess(Base):
    """
    User-classified processes: is_game=True → pause LLM during enrichment.
    is_game=False → ignore (never shown again in the classify prompt).
    """
    __tablename__ = "game_processes"

    process_name = Column(String(200), primary_key=True)
    is_game      = Column(Boolean, nullable=False)
    added_at     = Column(DateTime, default=datetime.utcnow)


class ArrEnrichmentStatus(Base):
    """
    Enrichment status for ARR library items (Radarr/Sonarr/Lidarr).
    These may not have a Plex rating key if never watched.
    Keyed by service + arr_id.
    """
    __tablename__ = "arr_enrichment_status"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    service      = Column(String(20), nullable=False)   # radarr / sonarr / lidarr
    arr_id       = Column(Integer, nullable=False)
    category     = Column(String(20), nullable=False)   # movie / show / anime / music
    title        = Column(String(500), nullable=False)
    tmdb_id      = Column(Integer, nullable=True)
    tvdb_id      = Column(Integer, nullable=True)
    enriched     = Column(Boolean, default=False)
    enriched_at  = Column(DateTime, nullable=True)
    error        = Column(Text, nullable=True)

    __table_args__ = (
        Index("ix_arr_enrich_service_id", "service", "arr_id", unique=True),
    )


class MediaTechProfile(Base):
    """Per-item technical profile collected from Plex (Media/Part/Stream):
    resolution, codec, HDR, bitrate, total size + runtime. Drives the
    MB-per-minute size norms + outlier detection so the curator flags genuine
    bloat, not blanket file size. One canonical row per library item; for series
    the episode files are aggregated (size + runtime summed, incl. specials),
    for music the artist's tracks are aggregated."""
    __tablename__ = "media_tech_profiles"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    plex_rating_key = Column(String(64), unique=True, nullable=False, index=True)
    media_type      = Column(String(20), nullable=False)   # movie / show / anime / music
    title           = Column(String(512), nullable=True)
    tmdb_id         = Column(Integer, nullable=True, index=True)  # for ARR-side lookup
    tvdb_id         = Column(Integer, nullable=True, index=True)
    size_mb         = Column(Float, default=0.0)           # total (series = sum of episode files)
    duration_min    = Column(Float, default=0.0)           # total runtime incl. specials
    mb_per_min      = Column(Float, nullable=True)         # size_mb / duration_min — the norm key
    resolution      = Column(String(16), nullable=True)    # 4k / 1080 / 720 / sd
    codec           = Column(String(16), nullable=True)    # hevc / h264 / av1 / …
    hdr             = Column(Boolean, default=False)
    audio_langs     = Column(String(200), nullable=True)   # comma-separated
    sub_langs       = Column(String(200), nullable=True)
    item_count      = Column(Integer, default=1)           # episodes / tracks aggregated
    # Redundant-version (hoarding) signal: how many quality versions of THIS title
    # the library keeps (4K Remux + 1080p Bluray = 2), and the disk those extra
    # copies waste. mb_per_min is computed from the PRIMARY (largest) version so a
    # duplicate doesn't masquerade as bitrate bloat.
    versions        = Column(Integer, default=1)
    redundant_mb    = Column(Float, default=0.0)
    # Remux = untouched disc stream — its bitrate is legitimately several times
    # an encode's, so remuxes form their OWN size class (movie|1080|h264|remux)
    # instead of reading as "3x bloated" against the encode median. Detected
    # from the file path ("remux" in the primary part's name); for series it's
    # majority-of-episodes.
    is_remux        = Column(Boolean, default=False)
    updated_at      = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MediaSubtitleProfile(Base):
    """Execution signals read off a title's subtitle track — the first data in
    this system that touches the WORK rather than metadata about it.

    Deliberately a sibling of MediaTechProfile rather than columns on it: the
    tech sync is a 12h full-library bulk scrape that rewrites every field it
    knows, while these numbers are fetched per candidate, may legitimately be
    absent, and need their own "we looked and found nothing" stamp. Bolting
    them onto that table would leave the next author one omission away from
    silently clobbering them.

    ``checked`` + ``metrics_v`` carry the tri-state the enrichment layer uses
    everywhere: a row with checked=True and no numbers means "definitively no
    usable track" (forced-only, none on file); a transient failure writes no
    row at all so the next pass retries.
    """
    __tablename__ = "media_subtitle_profiles"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    plex_rating_key = Column(String(64), unique=True, nullable=False, index=True)
    media_type      = Column(String(20), nullable=False)
    title           = Column(String(512), nullable=True)
    tmdb_id         = Column(Integer, nullable=True, index=True)
    tvdb_id         = Column(Integer, nullable=True, index=True)
    # Which track was measured, and what kind it was.
    source          = Column(String(24), nullable=True)   # plex_sidecar | opensubtitles
    language        = Column(String(16), nullable=True)   # the track's own tag
    is_sdh          = Column(Boolean, default=False)
    # The numbers themselves.
    words_per_min   = Column(Float, nullable=True)
    silent_min      = Column(Float, nullable=True)
    silent_share    = Column(Float, nullable=True)
    mattr           = Column(Float, nullable=True)        # NOT raw TTR (length-biased)
    total_words     = Column(Integer, nullable=True)
    coverage        = Column(Float, nullable=True)        # cue span / runtime
    # The runtime these figures were computed against. For a series that is ONE
    # episode, never the season total — MediaTechProfile aggregates every
    # episode, and rendering "2 of 115 min without dialogue" from an episode's
    # silence and a season's length reads as nonsense.
    duration_min    = Column(Float, nullable=True)
    checked         = Column(Boolean, default=False)
    metrics_v       = Column(String(16), nullable=True)
    updated_at      = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MediaSizeNorm(Base):
    """Learned MB-per-minute distribution for a media class, recomputed after each
    tech sync. ``class_key`` encodes the grouping granularity with ``*`` wildcards
    (e.g. ``movie|4k|hevc|hdr`` … ``movie|4k|*|*`` … ``movie|*|*|*``) so the outlier
    detector can try the finest class that has enough samples, then fall back."""
    __tablename__ = "media_size_norms"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    class_key    = Column(String(80), unique=True, nullable=False, index=True)
    media_type   = Column(String(20), nullable=False)
    median       = Column(Float, nullable=False)          # mb_per_min p50
    p25          = Column(Float, nullable=True)
    p75          = Column(Float, nullable=True)
    p90          = Column(Float, nullable=True)
    std          = Column(Float, nullable=True)
    sample_count = Column(Integer, default=0)
    computed_at  = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Wrapup(Base):
    """One wrap-up per (user, scope, period): the deterministic facts it was
    built from (services/wrapup_facts) and — once the curator wrote it — the
    validated story (services/wrapup_story).

    ``facts_hash`` is the identity of the numbers. A story written for an
    older hash is still shown, with a "numbers moved" badge, instead of being
    thrown away. A closed period (a past calendar year) never recomputes its
    facts, so its story is final. Replaces the app_state
    ``curation_narrative:{user}:{year}`` key, which a January rewrite
    overwrote in place."""
    __tablename__ = "wrapups"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    user_id      = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    scope        = Column(String(16), nullable=False)    # all / movie / show / anime / music
    period_key   = Column(String(16), nullable=False)    # 30d / 6m / year:2026 / all
    facts_json   = Column(Text, nullable=True)
    facts_hash   = Column(String(40), nullable=True)
    facts_at     = Column(DateTime, nullable=True)
    story_json   = Column(Text, nullable=True)
    story_hash   = Column(String(40), nullable=True)     # the facts_hash the story was written for
    story_at     = Column(DateTime, nullable=True)
    story_model  = Column(String(128), nullable=True)
    story_source = Column(String(16), nullable=True)     # llm / llm_repaired / fallback
    error        = Column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "scope", "period_key", name="uq_wrapup_user_scope_period"),
    )


class LibraryItem(Base):
    """Every title the library has held, by Plex rating key — kept after the
    title leaves (``gone_at``), never deleted. Written by the tech sync's
    whole-library walk (services/library_ledger).

    ``added_at`` is the earliest Plex ``addedAt`` ever seen for the key (a
    series: its first episode) and only ever moves earlier: the arrival date
    behind "hoarded for months before pressing play"."""
    __tablename__ = "library_items"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    plex_rating_key = Column(String(64), unique=True, nullable=False, index=True)
    media_type      = Column(String(20), nullable=False)   # movie / show / anime
    title           = Column(String(512), nullable=True)
    tmdb_id         = Column(Integer, nullable=True, index=True)
    tvdb_id         = Column(Integer, nullable=True, index=True)
    added_at        = Column(DateTime, nullable=True, index=True)
    size_mb         = Column(Float, default=0.0)            # as last seen
    first_seen_at   = Column(DateTime, default=datetime.utcnow)
    last_seen_at    = Column(DateTime, default=datetime.utcnow)
    gone_at         = Column(DateTime, nullable=True)       # a complete walk no longer listed it
    added_from      = Column(String(8), nullable=True)      # "arr": added_at is the first arr import


class LibraryEvent(Base):
    """Append-only record of what entered and left the library, for "GB in
    vs GB out per month" (services/library_ledger).

    kind ``added``: one row per (title, month of arrival) — a series that
    gained episodes over three months has three, each with the size of the
    files that arrived that month. Back-dated from Plex ``addedAt``, so the
    current library's arrivals are known from the first walk on.
    kind ``gone``: a complete walk no longer lists the title (deleted through
    Curatarr or straight in the arrs alike), with its last size.
    kind ``returned``: a gone title is listed again.
    kind ``grew`` / ``shrunk``: a listed title's size moved by more than its
    new arrivals explain — an upgraded file, a deleted season.
    ``source="arr"``: arrivals and upgrades read from the Radarr / Sonarr
    history, one row per history record (``bucket`` = its ref); for the titles
    an arr covers they replace the Plex walk's addedAt arrivals (services/
    arr_ledger). Neutral kinds ``replaced`` / ``replaced_used`` / ``upgrade``
    count neither in nor out."""
    __tablename__ = "library_events"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    at              = Column(DateTime, nullable=False, index=True)
    kind            = Column(String(16), nullable=False)    # added / gone / returned / grew / shrunk
    bucket          = Column(String(32), nullable=False)    # added: YYYY-MM; else the ISO time
    plex_rating_key = Column(String(64), nullable=False, index=True)
    media_type      = Column(String(20), nullable=True)
    title           = Column(String(512), nullable=True)
    size_mb         = Column(Float, default=0.0)
    source          = Column(String(16), default="plex")
    # source "arr" (services/arr_ledger): the movie or episode a history
    # record is about (an upgrade pairs its import with the file it replaced)
    # and when the row was written.
    entity          = Column(String(48), nullable=True, index=True)
    recorded_at     = Column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("plex_rating_key", "kind", "bucket", name="uq_library_event"),
    )


class MediaWork(Base):
    """One title as the credits index knows it, by the id it was fetched
    under (services/credits_index): TMDB for films and shows, AniList (else
    MAL) for anime. Durable — the raw cache it is built from expires, this
    does not. ``fingerprint`` skips a re-index of unchanged data."""
    __tablename__ = "media_works"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    category        = Column(String(16), nullable=False)    # movie / show / anime
    id_source       = Column(String(8), nullable=False)     # tmdb / anilist / mal
    work_id         = Column(String(32), nullable=False)
    title           = Column(String(512), nullable=True)
    year            = Column(Integer, nullable=True)
    collection_id   = Column(Integer, nullable=True)
    collection_name = Column(String(256), nullable=True)
    fingerprint     = Column(String(40), nullable=True)
    indexed_at      = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("category", "id_source", "work_id", name="uq_media_work"),
    )


class MediaCredit(Base):
    """A person on a title: director, writer, creator, author (of the
    source), composer, cast or voice (anime cast). ``person_id`` is TMDB's
    when the fetch carried it (newer fetches), else NULL — ``name_key`` (the
    lowercased, punctuation-free name) is what joins across titles then."""
    __tablename__ = "media_credits"

    id        = Column(Integer, primary_key=True, autoincrement=True)
    work_ref  = Column(Integer, ForeignKey("media_works.id", ondelete="CASCADE"), nullable=False, index=True)
    role      = Column(String(16), nullable=False)
    person_id = Column(Integer, nullable=True, index=True)
    name      = Column(String(256), nullable=False)
    name_key  = Column(String(256), nullable=False, index=True)
    ord       = Column(Integer, default=0)
    character = Column(String(256), nullable=True)


class MediaCompany(Base):
    """A company on a title: a production company or network (TMDB) or an
    animation studio (AniList / Jikan)."""
    __tablename__ = "media_companies"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    work_ref   = Column(Integer, ForeignKey("media_works.id", ondelete="CASCADE"), nullable=False, index=True)
    kind       = Column(String(16), nullable=False)    # production / network / studio
    company_id = Column(Integer, nullable=True, index=True)
    name       = Column(String(256), nullable=False)
    name_key   = Column(String(256), nullable=False, index=True)


class MusicSkip(Base):
    """A Spotify play shorter than the import's 30-second floor: a skip.

    These used to be dropped at import, which is where skips live — so the
    skip rate was a large undercount and "the track you always skip" was
    not knowable. They are kept apart from ``watch_history`` on purpose:
    every play count, taste vector and replay rule reads that table, and a
    skip is not a play."""
    __tablename__ = "music_skips"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    user_id     = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    at          = Column(DateTime, nullable=False, index=True)
    title       = Column(String(512), nullable=False)
    artist      = Column(String(512), nullable=True)
    album       = Column(String(512), nullable=True)
    spotify_uri = Column(String(100), nullable=True)
    ms_played   = Column(Integer, default=0)
    platform    = Column(String(64), nullable=True)
    reason_end  = Column(String(32), nullable=True)
    shuffle     = Column(Boolean, nullable=True)
    source      = Column(String(16), default="spotify")

    __table_args__ = (
        UniqueConstraint("user_id", "spotify_uri", "at", name="uq_music_skip"),
    )


class TasteSnapshot(Base):
    """One user's taste in one category for one calendar month (UTC), as the
    weighted mean of the month's item vectors (services/taste_snapshots).

    ``TasteVectorEntry`` is one row per user, overwritten: there was no
    history of the profile itself, so no "what you were in March" and no
    monthly drift. The mean is stored UNCENTRED — readers centre it on the
    current corpus mean, so months written a year apart stay comparable —
    with the ``embed_model`` it was built in (a model change rebuilds)."""
    __tablename__ = "taste_snapshots"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    user_id      = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    month        = Column(String(7), nullable=False)      # YYYY-MM
    category     = Column(String(16), nullable=False)     # movie / show / anime / music
    plays        = Column(Integer, default=0)
    hours        = Column(Float, default=0.0)
    titles       = Column(Integer, default=0)             # distinct titles of the month
    vectors      = Column(Integer, default=0)             # of them with an index vector
    mean_json    = Column(Text, nullable=True)            # NULL under the minimum
    top_titles   = Column(Text, nullable=True)            # JSON list, by played time
    embed_model  = Column(String(128), nullable=True)
    computed_at  = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "month", "category", name="uq_taste_snapshot"),
    )


class JudgeVerdict(Base):
    """The judge's verdicts on one title, kept (services/judge_record).

    Verdicts lived only in the 30-day ``verdict:`` cache, so older
    ones were gone. A row is written when a title's verdict first comes
    or changes; the same verdict at the next scan only moves ``last_at`` and
    counts ``scans``. ``item_key`` is the protection identifier: the TMDB id,
    else the title."""
    __tablename__ = "judge_verdicts"

    id                = Column(Integer, primary_key=True, autoincrement=True)
    user_id           = Column(Integer, ForeignKey("users.id"), nullable=False)
    category          = Column(String(32), nullable=False)
    item_key          = Column(String(255), nullable=False)
    title             = Column(String(512), nullable=True)
    verdict           = Column(String(20), nullable=False)   # after Python's guards
    model_verdict     = Column(String(20), nullable=True)    # what the model said
    guard             = Column(String(32), nullable=True)    # e.g. household_floor
    protecting_pillar = Column(String(16), nullable=True)
    score             = Column(Float, nullable=True)         # the deletion score that shortlisted it
    size_mb           = Column(Float, nullable=True)
    pillars_json      = Column(Text, nullable=True)          # the four findings + bitrate note
    model             = Column(String(128), nullable=True)
    verdict_key       = Column(String(64), nullable=True)    # verdict_cache.key: same inputs, same verdict
    first_at          = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_at           = Column(DateTime, default=datetime.utcnow, nullable=False)
    scans             = Column(Integer, default=1, nullable=False)

    __table_args__ = (
        Index("idx_judge_verdict_item", "user_id", "category", "item_key"),
        Index("idx_judge_verdict_first", "user_id", "first_at"),
    )


class MusicTag(Base):
    """Plex's own moods and styles on artists, albums and tracks
    (services/music_tags). Track genres were a comma string and nothing else
    said how music feels, so a "morning intensity, late-night wind-down"
    story had nothing to read. One row per item, kind and tag; a complete
    walk of a section replaces that section's rows."""
    __tablename__ = "music_tags"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    section_key = Column(String(64), nullable=False)
    level       = Column(String(8), nullable=False)      # artist | album | track
    item_key    = Column(String(64), nullable=False)     # the server item key
    kind        = Column(String(8), nullable=False)      # mood | style
    tag         = Column(String(128), nullable=False)
    seen_at     = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("level", "item_key", "kind", "tag", name="uq_music_tag"),
        Index("idx_music_tag_item", "item_key"),
        Index("idx_music_tag_section", "section_key"),
    )


class ProtectionHistory(Base):
    """What a protection was before it was lifted or changed
    (services/judge_record).

    Lifting deleted the ``ProtectedMedia`` row and re-judging overwrote its
    verdict, so "you deleted what the judge kept" had nothing to stand on.
    The live table stays as every reader expects it; its old states land
    here. ``kind``: lifted | changed | downscaled."""
    __tablename__ = "protection_history"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    protection_id = Column(Integer, nullable=True)           # the ProtectedMedia row's id
    user_id       = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    identifier    = Column(String(255), nullable=False)
    category      = Column(String(32), nullable=True)
    title         = Column(String(512), nullable=True)
    source        = Column(String(16), nullable=True)        # manual | judge
    verdict       = Column(String(20), nullable=True)        # the verdict it held
    new_verdict   = Column(String(20), nullable=True)        # changed / downscaled: what it became
    reason        = Column(Text, nullable=True)
    granted_at    = Column(DateTime, nullable=True)          # the row's created_at
    kind          = Column(String(16), nullable=False)
    by_user_id    = Column(Integer, nullable=True)           # who lifted it; NULL = the judge
    at            = Column(DateTime, default=datetime.utcnow, nullable=False)


class Nanogenre(Base):
    """A nanogenre: titles whose themes sit together ("coming-of-age teen
    comedies", "synthwave instrumentals"), found by clustering each title's facet
    phrases (services/nanogenres) and named once by the summarizer.

    ``grp`` keeps video and music apart; ``centroid`` (float32, unit length)
    is what a new title is assigned by, so the clusters and their names stay
    put between rebuilds. A rebuild comes only with a new ``version`` or
    embedding model."""
    __tablename__ = "nanogenres"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    grp         = Column(String(8), nullable=False)            # video / music
    idx         = Column(Integer, nullable=False)              # the cluster's number in its build
    name        = Column(String(96), nullable=True)            # NULL until the summarizer named it
    size        = Column(Integer, default=0)
    top_phrases = Column(Text, nullable=True)                  # JSON: the commonest phrases
    top_titles  = Column(Text, nullable=True)                  # JSON: the titles nearest the centre
    top_genres  = Column(Text, nullable=True)                  # JSON: the members' commonest genres
    centroid    = Column(LargeBinary, nullable=False)
    embed_model = Column(String(96), nullable=True)
    version     = Column(Integer, nullable=False)
    built_at    = Column(DateTime, default=datetime.utcnow, nullable=False)
    named_at    = Column(DateTime, nullable=True)


class TitleNanogenre(Base):
    """One title's nanogenre (services/nanogenres): the facet index's parent
    doc, its title and domain (how the Wrap-Up joins watch history)."""
    __tablename__ = "title_nanogenres"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    parent       = Column(String(128), nullable=False, unique=True)
    title        = Column(String(512), nullable=True)
    domain       = Column(String(16), nullable=True)
    nanogenre_id = Column(Integer, ForeignKey("nanogenres.id"), nullable=False, index=True)
    sim          = Column(Float, nullable=True)                # cosine to the centre
    assigned_at  = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (Index("idx_title_nanogenre_title", "title", "domain"),)


class ServerIdMap(Base):
    """The id memory a rebind runs on (services/media_server/id_map,
    docs/JELLYFIN_DESIGN.md §8.2): every title, user and library under a
    server-independent ``canonical_key`` ("tmdb:1001", "tvdb:2002/s01e02",
    "file:<relative path>|<size>#s01e02", "user:3"), with the id each server
    knows it by. The active server's column is refreshed by every library
    walk; a rebind fills the other one and never deletes a row.

    The server-id columns are indexed, not unique: Jellyfin files a double
    episode as one item that Plex lists as two, so one Jellyfin id can stand
    for two canonical keys."""
    __tablename__ = "server_id_map"

    id               = Column(Integer, primary_key=True, autoincrement=True)
    entity_type      = Column(String(16), nullable=False)   # movie series season episode artist album track library user
    canonical_key    = Column(String(512), nullable=False)
    plex_id          = Column(String(64), nullable=True)
    jellyfin_id      = Column(String(64), nullable=True)
    match_method     = Column(String(16), nullable=False)   # external_id | file | name | server | user_flag | manual
    last_verified_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("entity_type", "canonical_key", name="uq_server_id_map_key"),
        Index("idx_server_id_map_plex", "entity_type", "plex_id"),
        Index("idx_server_id_map_jellyfin", "entity_type", "jellyfin_id"),
    )


class ServerPlayState(Base):
    """What a media server said about one user's item at the last poll
    (history tier C, services/media_server/jellyfin_history): play count and
    last-played date. Jellyfin keeps only the CURRENT state of an item, so a
    new play is the difference between two polls. One row per user and item."""
    __tablename__ = "server_play_state"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    user_id        = Column(Integer, ForeignKey("users.id"), nullable=False)
    item_key       = Column(String(64), nullable=False)
    play_count     = Column(Integer, nullable=False, default=0)
    last_played_at = Column(DateTime, nullable=True)
    seen_at        = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("user_id", "item_key", name="uq_server_play_state"),
    )


class SessionPoll(Base):
    """One read of Plex's /status/sessions by the session watcher
    (services/plex_sessions): when, and what played at which position. A
    history event says only that Plex counted a play; these reads say how
    long it really ran, so a jump to the end to check a transcode is no
    viewing (services/seek_checks). Kept for ``seek_checks.KEEP_DAYS``."""
    __tablename__ = "session_polls"

    id        = Column(Integer, primary_key=True, autoincrement=True)
    polled_at = Column(DateTime, nullable=False, index=True)
    # JSON list of [item key, position ms, paused] - [] when nothing played
    items     = Column(Text, nullable=False, default="[]")
