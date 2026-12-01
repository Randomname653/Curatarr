"""
Curatarr — Music Matcher & Last.fm Genre Enricher

Two-phase pipeline for Spotify-imported watch_history entries:

  Phase 1 — Plex Match
    Loads every track from configured Plex music library sections (type=10).
    Fuzzy-matches by normalised (artist, title) against Spotify plays that
    still have source="spotify" and plex_item_id starting with "spotify:".
    On a match: updates plex_item_id to Plex ratingKey and copies genres.

  Phase 2 — Last.fm Genre Enrichment
    For every music play still missing genres, calls Last.fm track.getInfo.
    Grouped by (artist, title) to minimise API calls (one call per unique track,
    not per play).  Writes the top-5 tags as comma-separated genres.

Both phases check the AppState flag "music_pipeline_stop_requested" between
batches so the pipeline can be interrupted cleanly via the GUI.

Rate limits:
  Last.fm free tier: ~5 req/s sustained. We default to 4 req/s (250ms sleep).
"""

import asyncio
import logging
import re
import sys
import unicodedata

import httpx

from src.config import settings
from sqlalchemy import update

from src.database.connection import get_db_session, write_session
from src.database.models import LibraryConfig, WatchHistoryEntry
from src.database.runner import run_read, run_write
from src.services.enrichment_state import TRANSIENT, log_topup_failure
from src.services.http_client import tls_context

logger = logging.getLogger(__name__)

# ── Normalisation ─────────────────────────────────────────────────────────────

_FEAT_RE    = re.compile(r'\s*[\(\[](feat\.?|ft\.?|with|x)\s+[^\)\]]+[\)\]]', re.I)
_EDITION_RE = re.compile(
    r'\s*[-–]\s*(radio edit|single (edit|version)|remaster(ed)?|'
    r'live( at .+)?|acoustic|remix|instrumental|extended|deluxe|'
    r'anniversary edition|\d{4} remaster)',
    re.I,
)
_PUNCT_RE   = re.compile(r"[^\w\s]")


def _normalize(s: str) -> str:
    """Lowercase, strip feat/edition suffixes, remove punctuation, normalize unicode."""
    if not s:
        return ""
    s = _FEAT_RE.sub("", s)
    s = _EDITION_RE.sub("", s)
    s = unicodedata.normalize("NFKD", s)
    s = _PUNCT_RE.sub("", s)
    return " ".join(s.lower().split())


def _index_tracks(resp, sec_key, plex_index: dict) -> int:
    """Parse one page of a section's track listing into ``plex_index``;
    returns the page's item count. Runs in a worker thread (parse plus
    normalising froze the loop), and page by page: the unpaginated listing
    was one 64 MB body per 50k tracks, parsed whole. The caller awaits it,
    so nothing else touches the dict meanwhile."""
    items = resp.json().get("MediaContainer", {}).get("Metadata", []) or []
    for item in items:
        # originalTitle = track artist (differs from album artist for features)
        artist = item.get("originalTitle") or item.get("grandparentTitle", "")
        title  = item.get("title", "")
        key    = (_normalize(artist), _normalize(title))
        if key[0] and key[1]:
            # a few hundred genre names behind tens of thousands of tracks
            genres = [sys.intern(g["tag"]) for g in (item.get("Genre") or [])]
            plex_index[key] = {
                "rating_key": str(item["ratingKey"]),
                "genres":     genres,
            }
    return len(items)


def _index_identities(rows: list) -> dict:
    """The same index from the music index's (key, artist, title) rows - the
    Jellyfin install's tracks (services/lyrics.py, filled by the daily walk
    from Jellyfin). Worker thread, like _index_tracks."""
    out: dict = {}
    for key, artist, title in rows:
        k = (_normalize(artist or ""), _normalize(title or ""))
        if k[0] and k[1]:
            out.setdefault(k, {"rating_key": str(key), "genres": []})
    return out


def _stop_requested() -> bool:
    """Return True when the GUI/API has requested a pipeline stop. An
    unreadable flag counts as a stop: reading it as "keep going" ignored the
    user's Stop for the rest of the run."""
    try:
        from src.services.app_state import get_state
        return get_state("music_pipeline_stop_requested") == "1"
    except Exception as e:
        logger.warning("[music_matcher] stop flag unreadable - stopping: %s", e)
        return True


def _load_unmatched_plays(user_id: int, since_id: int) -> list[tuple]:
    """(id, artist, title, genres) of every Spotify play still to match, as
    plain tuples — nothing the caller holds keeps a session open."""
    W = WatchHistoryEntry
    with get_db_session() as db:
        return [tuple(r) for r in db.query(W.id, W.series_title, W.title, W.genres)
                .filter(
                    W.user_id    == user_id,
                    W.source     == "spotify",
                    W.media_type == "music",
                    # Unmatched plays still have the truncated spotify URI here
                    W.plex_item_id.like("spotify%"),
                    # Incremental: one match attempt per play, ever (see docstring)
                    W.id > since_id,
                )
                .order_by(W.id.asc())
                .all()]


def _apply_matches(rows: list[dict]) -> None:
    """One chunk of matches in one short write transaction (ORM bulk UPDATE
    by primary key). Runs on the DB writer thread."""
    if rows:
        with write_session() as db:
            db.execute(update(WatchHistoryEntry), rows)


# ── Phase 1: Plex match ───────────────────────────────────────────────────────

# Flush matched plays to DB every N items (keeps memory low, allows partial saves)
_MATCH_FLUSH = 500
_PAGE = 1000           # tracks per Plex listing request


async def match_spotify_to_plex(user_id: int) -> dict:
    """
    Match Spotify-sourced plays to actual Plex tracks.

    Returns {"matched": N, "unmatched": M, "skipped": K}
    skipped = Spotify plays that already have a Plex ratingKey (re-run safe).

    INCREMENTAL: each play gets exactly ONE match attempt. The per-user cursor
    (app_state ``music_match_cursor:<uid>``) marks how far we got; only plays
    NEWER than it are attempted, and with zero new plays the function returns
    before even fetching the Plex index. Without this, every nightly pipeline
    re-scanned the full ~200k historic Spotify plays that will never exist in
    Plex (matched=0 forever) — ~60 s of pure event-loop starvation that froze
    the entire app. Newly added Plex music does NOT retro-match old plays;
    delete the cursor row to force a one-off full re-match.
    """
    plex_url   = settings.effective_plex_url
    plex_token = settings.effective_plex_token
    from src.services.media_server import active_kind
    # On Jellyfin the tracks come from the music index, never from a Plex
    # still named in .env (a rebind needs both): its keys are not this
    # install's.
    on_jellyfin = active_kind() == "jellyfin"

    if not on_jellyfin and (not plex_url or not plex_token):
        return {"error": "Plex not configured"}

    from src.services.app_state import get_state, set_state
    cursor_key = f"music_match_cursor:{user_id}"
    try:
        since_id = int(await run_read(get_state, cursor_key) or 0)
    except (TypeError, ValueError):
        since_id = 0

    # ── 1. Find configured music library sections ─────────────────────────────
    def _load_sections():
        with get_db_session() as db:
            music_sections = [
                c.plex_section_key
                for c in db.query(LibraryConfig)
                .filter(LibraryConfig.media_category == "music")
                .all()
            ]

            # Early-out BEFORE the Plex fetch: nothing new since the cursor means
            # no work — skip the section download + index build entirely.
            from sqlalchemy import func
            new_plays = (
                db.query(func.count(WatchHistoryEntry.id))
                .filter(
                    WatchHistoryEntry.user_id    == user_id,
                    WatchHistoryEntry.source     == "spotify",
                    WatchHistoryEntry.media_type == "music",
                    WatchHistoryEntry.plex_item_id.like("spotify%"),
                    WatchHistoryEntry.id > since_id,
                )
                .scalar()
            )
        return music_sections, new_plays

    music_sections, new_plays = await run_read(_load_sections)
    if new_plays == 0:
        logger.info("[music_matcher] No new Spotify plays since cursor %d — "
                    "match phase up to date", since_id)
        return {"matched": 0, "unmatched": 0, "skipped": 0, "up_to_date": True}

    if on_jellyfin:
        from src.services.lyrics import track_identities
        rows = await asyncio.to_thread(track_identities)
        plex_index = await asyncio.to_thread(_index_identities, rows)
    else:
        if not music_sections:
            logger.warning("[music_matcher] No music library sections configured")
            return {"matched": 0, "unmatched": 0, "skipped": 0,
                    "warning": "No music library configured"}

        headers = {
            "Accept": "application/json",
            "X-Plex-Token": plex_token,
            "X-Plex-Client-Identifier": settings.PLEX_CLIENT_ID,
        }

        # ── 2. Build Plex track index ─────────────────────────────────────────────
        # Key: (norm_artist, norm_title) → {"rating_key": str, "genres": list[str]}
        plex_index: dict[tuple, dict] = {}

        async with httpx.AsyncClient(verify=tls_context(), timeout=120) as client:
            for sec_key in music_sections:
                if await run_read(_stop_requested):
                    break
                try:
                    start = n_tracks = 0
                    while True:
                        resp = await client.get(
                            f"{plex_url}/library/sections/{sec_key}/all",
                            headers={**headers, "X-Plex-Container-Start": str(start),
                                     "X-Plex-Container-Size": str(_PAGE)},
                            params={"type": "10"},   # type 10 = track
                        )
                        if resp.status_code != 200:
                            logger.warning("[music_matcher] Section %s returned HTTP %s",
                                           sec_key, resp.status_code)
                            break
                        n = await asyncio.to_thread(_index_tracks, resp, sec_key, plex_index)
                        del resp
                        n_tracks += n
                        # != not <: a server that ignored the paging headers
                        # answered everything at once - never ask again
                        if n != _PAGE or start > 2_000_000:
                            break
                        start += n
                    logger.info("[music_matcher] Section %s: %d tracks", sec_key, n_tracks)
                except Exception as exc:
                    logger.error("[music_matcher] Failed to fetch section %s: %s", sec_key, exc)

    if not plex_index:
        server = "Jellyfin" if on_jellyfin else "Plex"
        logger.warning("[music_matcher] No tracks found in %s music libraries", server)
        return {"matched": 0, "unmatched": 0, "skipped": 0,
                "warning": f"No tracks found in {server}"}

    logger.info("[music_matcher] %s index: %d unique (artist, title) pairs",
                "Jellyfin" if on_jellyfin else "Plex", len(plex_index))

    # ── 3. Match Spotify plays ────────────────────────────────────────────────
    # Read the work list in one short session, match in memory, and commit
    # each chunk in its own short transaction on the DB writer thread. The old
    # loop flushed every chunk into ONE long session and then yielded with
    # ``await asyncio.sleep(0)``: the flush had opened a transaction, so the
    # SQLite write lock was held across the await. Any coroutine that wrote
    # synchronously meanwhile (the 30 s game watcher's set_state) busy-waited
    # on the event-loop thread this coroutine needed to resume and commit — a
    # whole-app freeze for the 60 s busy_timeout, then "database is locked".
    # Committed chunks also make the progress real: a crash keeps them, and
    # matched plays no longer pass the filter, so a re-run skips them.
    matched   = 0
    unmatched = 0
    skipped   = 0

    plays = await run_read(_load_unmatched_plays, user_id, since_id)
    total_plays = len(plays)
    logger.info("[music_matcher] %d Spotify plays to match (cursor %d)",
                total_plays, since_id)

    completed = False
    for start in range(0, total_plays, _MATCH_FLUSH):
        # One flag read per chunk (it used to be one DB session per play).
        if await run_read(_stop_requested):
            logger.info("[music_matcher] Stop requested — %d/%d plays processed",
                        start, total_plays)
            break
        rows = []
        for play_id, artist, title, genres in plays[start:start + _MATCH_FLUSH]:
            hit = plex_index.get((_normalize(artist or ""), _normalize(title or "")))
            if not hit:
                unmatched += 1
                continue
            matched += 1
            rows.append({
                "id": play_id,
                "plex_item_id": hit["rating_key"],
                # existing genres win; else Plex's; else leave as it was
                "genres": genres or ",".join(hit["genres"]) or genres,
            })
        await run_write(_apply_matches, rows)
        logger.info("[music_matcher] … %d/%d plays processed (matched=%d)",
                    min(start + _MATCH_FLUSH, total_plays), total_plays, matched)
    else:
        completed = True

    # Advance the cursor only after a COMPLETE, un-interrupted pass — a
    # stop-requested break re-tries the same window next run.
    if completed and plays:
        await run_write(set_state, cursor_key, str(plays[-1][0]))
        logger.info("[music_matcher] cursor advanced to %d", plays[-1][0])

    logger.info("[music_matcher] Match complete — matched=%d unmatched=%d skipped=%d",
                matched, unmatched, skipped)
    return {"matched": matched, "unmatched": unmatched, "skipped": skipped}


# ── Phase 1.4: MusicBrainz artist-MBID pre-resolve (Pass 16f) ────────────────

# An artist played once waits: on the owner's install 881 of the 1,676 names
# MusicBrainz could not place had one play to their name (2026-11-02), and the
# 1 request/s budget is better spent on the ones that shape a taste. A second
# play brings the name back.
MIN_PLAYS = 2
# The misses written down by the old name search get one fresh look with the
# new one (music_metadata._MB_QUERY_VERSION), once.
_REOPEN_KEY = "music_misses_reopened_for_query"


def _mb_genres(profile: dict | None) -> str:
    """MusicBrainz's genres (else its tags) as the plays store them: up to
    five, comma-joined, "" when it has none."""
    p = profile or {}
    names = [g for g in (p.get("genres") or p.get("tags") or []) if g]
    return ",".join(names[:5])

async def resolve_artist_mbids(user_id: int, batch: int = 200) -> dict:
    """
    For every Spotify-source play missing ``artist_mbid``, look up the
    MusicBrainz artist ID and write it back to all plays for that artist.

    Pre-resolves the MBID needed by the Spotify-Backlog → Lidarr-add flow
    (Pass 16g) so the user gets an instant "Add to Lidarr" button instead
    of waiting on a live MusicBrainz lookup at click time.

    Rate-limit: MusicBrainz public API caps at ~1 req/s; we go through
    ``fetch_musicbrainz_artist`` which already implements polite delays
    + caches results in api_cache so re-runs are cheap.

    ``batch`` caps unique artist names per run to avoid hammering MB on
    a fresh import. With 200 unique artists at 1 req/s this run takes
    ~3.5 minutes; the rest carries over to the next pipeline iteration.

    A name MusicBrainz does not know is written down as a miss and skipped
    until its wait is over (14, then 30, then 90 days — services/
    music_misses.py). Before that, the selection was "artist_mbid IS NULL"
    and a miss wrote nothing, so the owner's 1,696 unresolvable artists were
    re-queried every single night, seventeen minutes of rate-limited traffic
    for a yield near zero.

    Returns {resolved, failed, queried, total_unique, remaining, parked}
    """
    from src.services.music_metadata import fetch_musicbrainz_artist, mbid_fits
    from src.services import music_misses

    # Find unresolved unique artist names (one row per name; we update ALL
    # plays for that name once we have the MBID).
    # Most played first, so the batch cap spends MusicBrainz's budget where
    # it counts; one-play names wait (MIN_PLAYS).
    def _load_unresolved():
        from sqlalchemy import func
        with get_db_session() as db:
            rows = (
                db.query(WatchHistoryEntry.series_title, func.count(WatchHistoryEntry.id))
                .filter(
                    WatchHistoryEntry.user_id    == user_id,
                    WatchHistoryEntry.media_type == "music",
                    WatchHistoryEntry.source     == "spotify",
                    WatchHistoryEntry.artist_mbid.is_(None),
                    WatchHistoryEntry.series_title.isnot(None),
                )
                .group_by(WatchHistoryEntry.series_title)
                .having(func.count(WatchHistoryEntry.id) >= MIN_PLAYS)
                .order_by(func.count(WatchHistoryEntry.id).desc())
                .all()
            )
        return [r[0] for r in rows if r[0]]

    def _reopen_once():
        from src.services.app_state import get_state, set_state
        from src.services.music_metadata import _MB_QUERY_VERSION
        if get_state(_REOPEN_KEY) == str(_MB_QUERY_VERSION):
            return 0
        n = music_misses.reopen("musicbrainz: no match")
        set_state(_REOPEN_KEY, str(_MB_QUERY_VERSION))
        return n

    reopened = await run_write(_reopen_once)
    if reopened:
        logger.info("[music_matcher] Phase 1.4: %d earlier misses get a look with the "
                    "new name search", reopened)
    unresolved = await run_read(_load_unresolved)
    artist_names = await run_read(lambda: music_misses.due_filter(unresolved))
    parked = len(unresolved) - len(artist_names)
    total_unique = len(artist_names)

    if not artist_names:
        return {"resolved": 0, "failed": 0, "queried": 0,
                "total_unique": 0, "remaining": 0, "parked": parked}

    # Apply batch cap
    if batch and batch > 0 and total_unique > batch:
        names = artist_names[:batch]
        logger.info(
            "[music_matcher] Phase 1.4: %d/%d unique artists (batch=%d, "
            "%d remain for next run)",
            len(names), total_unique, batch, total_unique - batch,
        )
    else:
        names = artist_names
        logger.info("[music_matcher] Phase 1.4: %d unique artists to resolve via MusicBrainz",
                    len(names))

    resolved = 0
    failed   = 0
    queried  = 0
    # The library's own id first (Plex's mbid:// guid, Jellyfin's
    # MusicBrainzArtist), when MusicBrainz knows it by this name: a name
    # search cannot tell namesakes apart (services/artist_ids).
    try:
        from src.services.artist_ids import library_mbids
        lib = await asyncio.to_thread(library_mbids, names)
    except Exception as e:  # noqa: BLE001 - no music index yet: the name search alone
        logger.debug("[music_matcher] Phase 1.4: no library ids: %s", e)
        lib = {}

    # Pass 16l: Phase 1.4 was previously silent in the UI for ~3.5 min on
    # the first run with 200+ unique artists. Match the progress shape
    # that Phase 1.5 / Phase 2 use so the music-pipeline status panel
    # actually animates instead of jumping from "phase 1" straight to
    # "phase 1.5". Emit every _STOP_CHECK iterations + once at the end.
    def _emit_progress(phase_label: str = "mbid_resolve"):
        try:
            import json as _json
            from src.services.app_state import set_state as _set_state
            _set_state("music_pipeline_progress", _json.dumps({
                "phase":         phase_label,
                "queried":       queried,
                "resolved":      resolved,
                "failed":        failed,
                "total_unique":  total_unique,
                "batch_size":    len(names),
                "pct":           round(100 * queried / max(len(names), 1)),
            }))
        except Exception:  # noqa: BLE001 - progress panel only; the work itself is unaffected
            pass

    await run_write(_emit_progress)  # initial — mark Phase 1.4 as live in the UI

    for i, name in enumerate(names):
        # Stop check + progress emit every _STOP_CHECK iterations
        if i % _STOP_CHECK == 0:
            await run_write(_emit_progress)
            if await run_read(_stop_requested):
                logger.info("[music_matcher] Phase 1.4: stop requested after %d artists", queried)
                break

        try:
            own = lib.get(name)
            if own and await mbid_fits(name, own):
                profile = await fetch_musicbrainz_artist(name, mbid=own)
            else:
                profile = await fetch_musicbrainz_artist(name)
            queried += 1
        except Exception as exc:
            log_topup_failure(logger, "[music_matcher] MB lookup", name, exc)
            failed += 1
            # Counted, and parked after a few in a row: a name whose lookup
            # always raises held a batch slot every night.
            await run_write(lambda: music_misses.record_error(
                name, error=type(exc).__name__))
            continue

        if profile is TRANSIENT:
            # Throttled / down is not "no match": recording a miss here parked
            # every artist of an outage batch for 14-90 days.
            failed += 1
            continue
        mbid = (profile or {}).get("mbid")
        if not mbid:
            failed += 1
            # Write the miss down, or this name is back tomorrow night.
            await run_write(lambda: music_misses.record_miss(name, reason="musicbrainz: no match"))
            continue

        # Write MBID back to ALL plays for this artist, and MusicBrainz's
        # genres to the ones Last.fm had none for (genres "").
        genres = _mb_genres(profile)

        def _write_mbid():
            with get_db_session() as db:
                count = (
                    db.query(WatchHistoryEntry)
                    .filter(
                        WatchHistoryEntry.user_id    == user_id,
                        WatchHistoryEntry.media_type == "music",
                        WatchHistoryEntry.series_title == name,
                        WatchHistoryEntry.artist_mbid.is_(None),
                    )
                    .update({"artist_mbid": mbid}, synchronize_session=False)
                )
                if genres:
                    (db.query(WatchHistoryEntry)
                     .filter(WatchHistoryEntry.user_id == user_id,
                             WatchHistoryEntry.media_type == "music",
                             WatchHistoryEntry.series_title == name,
                             WatchHistoryEntry.genres == "")
                     .update({"genres": genres}, synchronize_session=False))
                db.commit()
            return count

        try:
            count = await run_write(_write_mbid)
            resolved += 1
            await run_write(lambda: music_misses.clear_miss(name))
            if count > 1:
                logger.debug("[music_matcher] MBID %s -> %d plays for %r",
                             mbid, count, name)
        except Exception as exc:
            logger.warning("[music_matcher] MBID writeback failed for %r: %s", name, exc)
            failed += 1

    await run_write(_emit_progress, "mbid_resolve_done")  # final — caller advances to Phase 1.5 next

    logger.info(
        "[music_matcher] Phase 1.4 done — resolved=%d failed=%d queried=%d "
        "(total_unique=%d, %d remain)",
        resolved, failed, queried, total_unique, max(0, total_unique - len(names)),
    )

    return {
        "resolved":     resolved,
        "failed":       failed,
        "queried":      queried,
        "total_unique": total_unique,
        "remaining":    max(0, total_unique - len(names)),
        "parked":       parked,
    }


# ── Phase 1.5: Spotify genre enrichment ──────────────────────────────────────

async def enrich_music_genres_spotify(user_id: int, batch: int = 200) -> dict:
    """
    Enrich genres for Spotify plays using the Client Credentials flow.

    For every play that still has a 'spotify:track:' plex_item_id AND is missing
    genres, we extract the Spotify track ID, batch-fetch artist genres via
    /v1/tracks + /v1/artists (no user token needed), and write them back.

    This runs after Plex matching and before Last.fm so Last.fm only picks up
    tracks that Spotify also doesn't know.

    ``batch`` caps how many UNIQUE Spotify track IDs are queried per run. The
    previous behaviour pulled every unresolved track in one go, ignoring the
    UI's batch input — for libraries with hundreds of thousands of plays this
    meant the Spotify API got hammered for minutes per run. The cap is per
    unique track, but each track update writes back to all of its plays, so
    a batch of 200 typically covers far more than 200 rows.

    Resume is implicit: rows where ``genres`` was successfully written drop
    out of the next run's selection set (``genres IS NULL`` filter). Tracks
    Spotify could not resolve stay NULL and either get retried next run OR
    get picked up by Phase 2 (Last.fm), whichever runs first.

    Returns {"enriched_plays": N, "tracks_queried": M, "skipped": K,
             "tracks_remaining": ..., "tracks_total_unique": ...}
    """
    from src.services.spotify_client import resolve_track_genres

    client_id     = getattr(settings, "SPOTIFY_CLIENT_ID", None)
    client_secret = getattr(settings, "SPOTIFY_CLIENT_SECRET", None)

    if not client_id or not client_secret:
        return {"skipped": 0, "enriched_plays": 0, "tracks_queried": 0,
                "note": "Spotify credentials not configured"}

    # ── Collect plays with a spotify:track: URI and no genres ─────────────────
    def _load_rows():
        with get_db_session() as db:
            return [tuple(r) for r in (
                db.query(
                    WatchHistoryEntry.id,
                    WatchHistoryEntry.plex_item_id,
                    WatchHistoryEntry.series_title,
                    WatchHistoryEntry.title,
                )
                .filter(
                    WatchHistoryEntry.user_id    == user_id,
                    WatchHistoryEntry.media_type == "music",
                    WatchHistoryEntry.genres.is_(None),
                    WatchHistoryEntry.plex_item_id.like("spotify:track:%"),
                )
                .all()
            )]

    rows = await run_read(_load_rows)

    if not rows:
        return {"skipped": 0, "enriched_plays": 0, "tracks_queried": 0,
                "tracks_remaining": 0, "tracks_total_unique": 0}

    # Map: track_id → list of play IDs
    track_plays: dict[str, list[int]] = {}
    for play_id, plex_item_id, _artist, _title in rows:
        # plex_item_id format: "spotify:track:4uLU6hMCjMI75M1A2tKUQC"
        parts = (plex_item_id or "").split(":")
        if len(parts) == 3 and parts[1] == "track" and parts[2]:
            track_plays.setdefault(parts[2], []).append(play_id)

    all_unique_ids = list(track_plays.keys())
    total_unique   = len(all_unique_ids)
    if not all_unique_ids:
        return {"skipped": len(rows), "enriched_plays": 0, "tracks_queried": 0,
                "tracks_remaining": 0, "tracks_total_unique": 0}

    # Cap to batch — the per-run limit set by the user (or the scheduler default).
    if batch and batch > 0 and total_unique > batch:
        unique_track_ids = all_unique_ids[:batch]
        logger.info(
            "[music_matcher] Spotify enrichment: %d/%d unique tracks (batch=%d, "
            "%d remain for the next run)",
            len(unique_track_ids), total_unique, batch, total_unique - batch,
        )
    else:
        unique_track_ids = all_unique_ids
        logger.info(
            "[music_matcher] Spotify enrichment: %d unique track IDs (%d plays)",
            len(unique_track_ids), len(rows),
        )

    # ── Resolve genres ────────────────────────────────────────────────────────
    genre_map, rate_limited = await resolve_track_genres(
        unique_track_ids, client_id, client_secret
    )

    # ── Write back to DB ──────────────────────────────────────────────────────
    # Pass 16m: defensive .get() — the resolver should now key by the
    # original (linked_from) ID we asked about, but if Spotify ever
    # ships a quirk that hands us a track ID we never queried, we'd
    # rather skip it than crash the whole pipeline.
    #
    # Pass 89: chunked commits. The pre-89 version wrapped ALL writes in
    # a single ``with get_db_session(): … db.commit()`` block — fine
    # for the daily batch=300 path, but the standalone runner
    # (``music_enricher.py --only-spotify --spotify-batch 50000``)
    # bombed the write-lock for minutes per call. Concurrent writers
    # (in-app enrichment consumer, scheduler heartbeats, /api routes)
    # then hit the 60 s ``busy_timeout`` and cascaded into the
    # ``database is locked`` error chain reported in production.
    # Committing every ``_DB_COMMIT_CHUNK`` tracks releases the
    # write-lock between chunks; other writers get their turn instead
    # of being starved for the whole duration of the resolve.
    enriched_plays = 0
    unknown_ids   = 0
    _DB_COMMIT_CHUNK = 100   # tracks per commit — tuned for ~50ms write windows
    items = list(genre_map.items())

    def _write_chunk(chunk) -> tuple[int, int]:
        enriched = unknown = 0
        with get_db_session() as db:
            for track_id, genres in chunk:
                play_ids = track_plays.get(track_id)
                if not play_ids:
                    unknown += 1
                    continue
                genres_str = ",".join(genres)
                count = (
                    db.query(WatchHistoryEntry)
                    .filter(WatchHistoryEntry.id.in_(play_ids))
                    .update({"genres": genres_str}, synchronize_session=False)
                )
                enriched += count
            # ``get_db_session`` context manager commits on exit; explicit
            # ``db.commit()`` would be redundant.
        return enriched, unknown

    for chunk_start in range(0, len(items), _DB_COMMIT_CHUNK):
        chunk = items[chunk_start:chunk_start + _DB_COMMIT_CHUNK]
        enriched, unknown = await run_write(_write_chunk, chunk)
        enriched_plays += enriched
        unknown_ids += unknown
    if unknown_ids:
        logger.warning(
            "[music_matcher] Spotify resolver returned %d track IDs we didn't ask about — skipped",
            unknown_ids,
        )

    logger.info(
        "[music_matcher] Spotify enrichment done — tracks_queried=%d enriched_plays=%d%s",
        len(unique_track_ids), enriched_plays,
        " (rate-limited — handing remainder to Last.fm)" if rate_limited else "",
    )

    return {
        "enriched_plays":         enriched_plays,
        "tracks_queried":         len(unique_track_ids),
        "tracks_resolved":        len(genre_map),
        "skipped":                0,
        "tracks_total_unique":    total_unique,
        "tracks_remaining":       max(0, total_unique - len(unique_track_ids)),
        "spotify_rate_limited":   rate_limited,
    }


# ── Phase 2: Last.fm genre enrichment ────────────────────────────────────────

_LASTFM_BASE  = "https://ws.audioscrobbler.com/2.0/"
_LASTFM_DELAY = 0.25   # 250ms between requests ≈ 4 req/s (well within free-tier limits)

# Five unanswered calls in a row is an outage, not five obscure tracks.
_LASTFM_OUTAGE_STREAK = 5


class _LastfmTransient(Exception):
    """Last.fm did not answer the question (timeout, 5xx, rate limit, key)."""


def _lastfm_json(resp) -> dict:
    """The answer as a dict, or _LastfmTransient when there is none.

    Last.fm reports most failures as JSON with an ``error`` code, often under
    HTTP 200: 6 is "not found" (a real answer: no tags), everything else -
    29 rate limit, 10/26 key, 11/16 service down, 8 operation failed - says
    nothing about the track."""
    try:
        data = resp.json()
    except ValueError:
        raise _LastfmTransient(f"HTTP {resp.status_code}, not JSON")
    if not isinstance(data, dict):
        raise _LastfmTransient("unexpected answer shape")
    err = data.get("error")
    if err is not None and err != 6:
        raise _LastfmTransient(f"Last.fm error {err}: {data.get('message', '')}")
    if err is None and resp.status_code >= 400:
        raise _LastfmTransient(f"HTTP {resp.status_code}")
    return data
_STOP_CHECK   = 20     # check stop flag every N Last.fm calls

# Generic tags that add no meaningful genre signal
_SKIP_TAGS = frozenset({
    "seen live", "favourites", "favorite", "love", "awesome", "cool",
    "beautiful", "chill", "good", "great", "amazing", "perfect",
    "my favorite", "best", "classic", "under 2000 listeners",
})


async def enrich_music_genres_lastfm(
    user_id: int,
    batch: int = 300,
) -> dict:
    """
    Fetch genres from Last.fm for **Spotify-source** music plays that are still
    missing genres after Phase 1.5.

    Scope is intentionally narrow: only ``source='spotify'`` rows where Phase 1.5
    couldn't write a genre (Spotify rate-limited, Spotify had no metadata, or the
    batch cap blocked them). Plex-rip-only tracks are NOT touched here — they
    get their genres from Plex itself in Phase 1, and from the regular metadata
    enrichment pipeline later. Last.fm is positioned as the safety net for the
    Spotify cascade, not a catch-all.

    One API call per unique (artist, title) pair — results are written back to
    ALL plays for that track so a 300-track batch covers far more than 300 plays.

    Returns {"enriched_plays": N, "tracks_queried": M, "failed": K}
    """
    api_key = settings.LASTFM_API_KEY
    if not api_key:
        return {"error": "LASTFM_API_KEY not configured"}

    # ── Collect Spotify-source rows missing genres ───────────────────────────
    # Query only the columns we need as plain tuples — avoids DetachedInstanceError
    # when accessing attributes outside the session context.
    def _load_groups():
        with get_db_session() as db:
            rows = [tuple(r) for r in (
                db.query(
                    WatchHistoryEntry.id,
                    WatchHistoryEntry.series_title,
                    WatchHistoryEntry.title,
                )
                .filter(
                    WatchHistoryEntry.user_id    == user_id,
                    WatchHistoryEntry.media_type == "music",
                    WatchHistoryEntry.source     == "spotify",
                    WatchHistoryEntry.genres.is_(None),
                )
                .all()
            )]
        # Group by normalised (artist, title) — store original strings for API call
        # groups: norm_key → (original_artist, original_title, [play_id, ...])
        # Here, on the read worker: a history of 200k plays without genres
        # took ~3 s of normalising, and on the loop that froze every request.
        groups: dict[tuple, tuple] = {}
        for play_id, series_title, title in rows:
            norm_key = (_normalize(series_title or ""), _normalize(title or ""))
            if norm_key not in groups:
                groups[norm_key] = (series_title or "", title or "", [])
            groups[norm_key][2].append(play_id)
        return groups, len(rows)

    groups, n_plays = await run_read(_load_groups)

    if not n_plays:
        return {"enriched_plays": 0, "tracks_queried": 0, "failed": 0}

    logger.info(
        "[music_matcher] Phase 2 starting: %d unique Spotify-source tracks to enrich "
        "via Last.fm (%d plays), batch=%d",
        len(groups), n_plays, batch,
    )

    # Limit to `batch` unique tracks per run
    unique_tracks = list(groups.items())[:batch]

    # ── Query Last.fm ─────────────────────────────────────────────────────────
    # genre_map: norm_key → "tag1,tag2,..."  (tracks with usable genres)
    # no_data_keys: norm_keys where both track-level AND artist-level queries
    #               returned nothing — written back as genres="" so these tracks
    #               leave the genres-IS-NULL retry pool and don't burn API quota
    #               on every nightly run.
    genre_map:    dict[tuple, str]  = {}
    no_data_keys: set[tuple]        = set()
    failed          = 0
    queried         = 0
    artist_fallback = 0   # tracks resolved via artist.getTopTags instead of track.getInfo

    # Pre-load matching stats once so the progress block can include them
    _total_unmatched = 0

    def _count_unmatched():
        from sqlalchemy import func
        with get_db_session() as _db:
            return _db.query(func.count(WatchHistoryEntry.id)).filter(
                WatchHistoryEntry.source == "spotify",
                WatchHistoryEntry.plex_item_id.like("spotify%"),
            ).scalar()

    try:
        _total_unmatched = await run_read(_count_unmatched)
    except Exception:  # noqa: BLE001 - progress-panel stat only; matching is unaffected
        pass

    iterations_done = 0
    transient_streak = 0
    async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
        for i, (norm_key, (artist, title, _ids)) in enumerate(unique_tracks):
            # An outage is not "Last.fm has no tags": tracks it could not
            # answer for stay NULL (retried), and five in a row end the batch.
            if transient_streak >= _LASTFM_OUTAGE_STREAK:
                logger.warning("[music_matcher] Last.fm unavailable (%d failures in a "
                               "row) — stopping this batch; the rest stays queued",
                               transient_streak)
                break
            iterations_done = i + 1
            if not artist or not title:
                failed += 1
                continue

            # Every _STOP_CHECK tracks: update AppState progress + check stop flag
            if i % _STOP_CHECK == 0:
                try:
                    import json as _json
                    from src.services.app_state import set_state as _set_state
                    await run_write(_set_state, "music_pipeline_progress", _json.dumps({
                        "phase":           "lastfm_enrich",
                        "tracks_queried":  queried,
                        "total_unique":    len(unique_tracks),
                        "unmatched":       _total_unmatched,
                        "enriched_plays":  0,   # written to DB at end of batch
                        "artist_fallback": artist_fallback,
                        "pct":            round(100 * queried / max(len(unique_tracks), 1)),
                    }))
                except Exception:  # noqa: BLE001 - progress panel only; the work itself is unaffected
                    pass
                if await run_read(_stop_requested):
                    logger.info("[music_matcher] Stop requested after %d Last.fm calls", queried)
                    break

            # ── Phase A: track.getInfo ────────────────────────────────────────
            good_tags: list[str] = []
            try:
                resp = await client.get(
                    _LASTFM_BASE,
                    params={
                        "method":      "track.getInfo",
                        "artist":      artist,
                        "track":       title,
                        "api_key":     api_key,
                        "format":      "json",
                        "autocorrect": 1,
                    },
                )
                data = _lastfm_json(resp)
                tags = data.get("track", {}).get("toptags", {}).get("tag", [])
                # Last.fm returns a single tag as a bare dict instead of [dict].
                if isinstance(tags, dict):
                    tags = [tags]
                queried += 1
                transient_streak = 0

                good_tags = [
                    t["name"] for t in tags
                    if isinstance(t, dict) and t.get("name") and t["name"].lower() not in _SKIP_TAGS
                ][:5]

            except (_LastfmTransient, httpx.HTTPError) as exc:
                logger.debug("[music_matcher] track.getInfo transient for %r / %r: %s",
                             artist, title, exc)
                failed += 1
                transient_streak += 1
                await asyncio.sleep(_LASTFM_DELAY)
                continue
            except Exception as exc:
                logger.warning("[music_matcher] track.getInfo failed for %r / %r: %s",
                               artist, title, exc)
                failed += 1

            await asyncio.sleep(_LASTFM_DELAY)

            if good_tags:
                genre_map[norm_key] = ",".join(good_tags)
                continue   # ✓ done — no need for artist fallback

            # ── Phase B: artist.getTopTags fallback ──────────────────────────
            # Many tracks aren't individually indexed on Last.fm (Spotify
            # exclusives, niche artists, title spelling differences).
            # Artist-level tags are coarser but far more available and still
            # carry genre signal (e.g. "indie rock", "electronic", "jazz").
            try:
                resp2 = await client.get(
                    _LASTFM_BASE,
                    params={
                        "method":      "artist.getTopTags",
                        "artist":      artist,
                        "api_key":     api_key,
                        "format":      "json",
                        "autocorrect": 1,
                    },
                )
                data2      = _lastfm_json(resp2)
                artist_tags = data2.get("toptags", {}).get("tag", [])
                if isinstance(artist_tags, dict):
                    artist_tags = [artist_tags]
                queried    += 1

                good_tags = [
                    t["name"] for t in artist_tags
                    if isinstance(t, dict) and t.get("name") and t["name"].lower() not in _SKIP_TAGS
                ][:5]

                transient_streak = 0
                if good_tags:
                    genre_map[norm_key] = ",".join(good_tags)
                    artist_fallback += 1
                else:
                    # Both queries ANSWERED with nothing useful — negative cache
                    no_data_keys.add(norm_key)

            except (_LastfmTransient, httpx.HTTPError) as exc:
                # Timeout, 5xx, a rate-limit or bad-key answer: leave genres
                # NULL so the track is retried. Writing "" here took a whole
                # outage batch out of the retry pool for good.
                logger.debug("[music_matcher] artist.getTopTags transient for %r: %s",
                             artist, exc)
                failed += 1
                transient_streak += 1
            except Exception as exc:
                logger.warning("[music_matcher] artist.getTopTags failed for %r: %s",
                               artist, exc)
                failed += 1

            await asyncio.sleep(_LASTFM_DELAY)

    stopped_early = iterations_done < len(unique_tracks)
    logger.info(
        "[music_matcher] Phase 2 finished: %d/%d planned tracks processed, "
        "track_hit=%d artist_fallback=%d no_data=%d failed=%d queried=%d, stopped_early=%s",
        iterations_done, len(unique_tracks),
        len(genre_map) - artist_fallback, artist_fallback,
        len(no_data_keys), failed, queried,
        stopped_early,
    )

    # ── Write genres back (batched) ───────────────────────────────────────────
    def _write_genres() -> int:
        enriched = 0
        with get_db_session() as db:
            # Tracks with usable genres
            for norm_key, genres_str in genre_map.items():
                play_ids = groups[norm_key][2]
                count = (
                    db.query(WatchHistoryEntry)
                    .filter(WatchHistoryEntry.id.in_(play_ids))
                    .update({"genres": genres_str}, synchronize_session=False)
                )
                enriched += count

            # Tracks with NO usable genres from either source: write empty string so
            # they leave the genres-IS-NULL retry pool.  The empty string is filtered
            # out in genre display code (split(",") → [""] → no tags shown).
            # Re-tries would only waste Last.fm quota since these artists/tracks are
            # consistently absent from Last.fm's database.
            if no_data_keys:
                no_data_ids = [
                    pid
                    for nk in no_data_keys
                    for pid in groups[nk][2]
                ]
                db.query(WatchHistoryEntry).filter(
                    WatchHistoryEntry.id.in_(no_data_ids),
                    WatchHistoryEntry.genres.is_(None),  # don't overwrite real genres
                ).update({"genres": ""}, synchronize_session=False)
                logger.info("[music_matcher] Wrote no-data sentinel to %d plays (%d tracks)",
                            len(no_data_ids), len(no_data_keys))

            db.commit()
        return enriched

    enriched_plays = await run_write(_write_genres)

    logger.info("[music_matcher] Last.fm enrichment complete — "
                "plays enriched=%d artist_fallback=%d tracks_queried=%d failed=%d",
                enriched_plays, artist_fallback, queried, failed)

    # Final progress update so the frontend sees the completed state
    try:
        import json as _json
        from src.services.app_state import set_state as _set_state
        await run_write(_set_state, "music_pipeline_progress", _json.dumps({
            "phase":           "lastfm_batch_done",
            "tracks_queried":  queried,
            "total_unique":    len(unique_tracks),
            "enriched_plays":  enriched_plays,
            "artist_fallback": artist_fallback,
            "no_data":         len(no_data_keys),
            "failed":          failed,
            "pct":             100,
        }))
    except Exception:  # noqa: BLE001 - progress panel only; the work itself is unaffected
        pass

    return {
        "enriched_plays":  enriched_plays,
        "tracks_queried":  queried,
        "artist_fallback": artist_fallback,
        "no_data":         len(no_data_keys),
        "failed":          failed,
    }


# ── Phase 2.5: MusicBrainz genres where Last.fm had none ─────────────────────

async def fill_genres_from_musicbrainz(user_id: int, batch: int = 100) -> dict:
    """Plays Last.fm answered with nothing (genres "", for the track and the
    artist) but whose artist has an MBID get MusicBrainz's genres or tags.
    11,609 plays of 2,699 artists sat at "" on the owner's install
    (2026-11-02), 7,555 of them with an MBID already. One lookup per artist,
    most played first; MusicBrainz's 60-day cache keeps a repeat cheap, and
    an artist whose profile has no genre either waits like a miss
    (music_misses.ARTIST_GENRES). Returns {"artists", "filled_plays",
    "no_genres", "failed"}."""
    from src.services import music_misses
    from src.services.music_metadata import fetch_musicbrainz_artist

    def _load():
        from sqlalchemy import func
        with get_db_session() as db:
            return [tuple(r) for r in (
                db.query(WatchHistoryEntry.artist_mbid,
                         func.max(WatchHistoryEntry.series_title),
                         func.count(WatchHistoryEntry.id))
                .filter(WatchHistoryEntry.user_id == user_id,
                        WatchHistoryEntry.media_type == "music",
                        WatchHistoryEntry.genres == "",
                        WatchHistoryEntry.artist_mbid.isnot(None))
                .group_by(WatchHistoryEntry.artist_mbid)
                .order_by(func.count(WatchHistoryEntry.id).desc())
                .all())]

    rows = await run_read(_load)
    due = set(await run_read(lambda: music_misses.due_filter(
        [m for m, _n, _c in rows], kind=music_misses.ARTIST_GENRES)))
    todo = [(m, n) for m, n, _c in rows if m in due][:batch]
    filled = no_genres = failed = 0
    for i, (mbid, name) in enumerate(todo):
        if i % _STOP_CHECK == 0 and await run_read(_stop_requested):
            break
        try:
            profile = await fetch_musicbrainz_artist(name or "", mbid=mbid)
        except Exception as exc:  # noqa: BLE001 - one artist; the next run asks again
            log_topup_failure(logger, "[music_matcher] MB genres", name, exc)
            failed += 1
            continue
        if profile is TRANSIENT:
            failed += 1
            continue
        genres = _mb_genres(profile)
        if not genres:
            no_genres += 1
            await run_write(lambda: music_misses.record_miss(
                mbid, kind=music_misses.ARTIST_GENRES, reason="musicbrainz: no genres"))
            continue

        def _write():
            with get_db_session() as db:
                n = (db.query(WatchHistoryEntry)
                     .filter(WatchHistoryEntry.user_id == user_id,
                             WatchHistoryEntry.artist_mbid == mbid,
                             WatchHistoryEntry.genres == "")
                     .update({"genres": genres}, synchronize_session=False))
                db.commit()
            return n
        filled += await run_write(_write)
    logger.info("[music_matcher] Phase 2.5 (MusicBrainz genres): %d artists asked, %d plays "
                "filled, %d without genres there, %d failed (%d artists waiting)",
                len(todo), filled, no_genres, failed, len(rows) - len(todo))
    return {"artists": len(todo), "filled_plays": filled, "no_genres": no_genres,
            "failed": failed}


# ── Combined pipeline (used by scheduler) ────────────────────────────────────

async def run_music_pipeline(user_id: int, batch: int = 300, task=None) -> dict:
    """Run Phase 1 (Plex match) → 1.4 (MBID resolve) → 1.5 (Spotify genres) →
    Phase 2 (Last.fm genres) → 2.5 (MusicBrainz genres where Last.fm had none).

    ``batch`` caps unique items per *enrichment* phase per run. Phase 1
    (Plex match) is unaffected — it always processes every unmatched
    Spotify play because the match itself is cheap (string normalisation,
    no API calls). Phases 1.4 / 1.5 / 2 each respect the cap independently.

    Phase 1.4 (Pass 16f) pre-resolves MusicBrainz artist IDs for every
    Spotify-source play so the Spotify-Backlog → Lidarr-add flow is
    instant later. MusicBrainz is rate-limited to ~1 req/s; 200 unique
    artists per run = ~3.5 minutes. The rest carries over to the next
    pipeline iteration.
    """
    logger.info("[music_matcher] Starting full music pipeline for user %d (batch=%d)",
                user_id, batch)

    def _prog(message, done):
        # Activity-card phase progress for the custodian path (the manual
        # router run cards the phases itself). MBID alone is ~1 req/s —
        # minutes at 0% without this.
        if task is None:
            return
        try:
            from src.services.task_monitor import task_monitor
            task_monitor.update(task, message=message, processed=done, total=5)
        except Exception:  # noqa: BLE001 - progress card only; the work itself is unaffected
            pass

    _prog("Phase 1: matching Spotify plays to Plex tracks…", 0)
    phase1 = await match_spotify_to_plex(user_id)
    if "error" in phase1:
        logger.warning("[music_matcher] Phase 1 aborted: %s", phase1["error"])
    # Phase 1b: the other direction. Phase 1 gives each play one attempt ever,
    # so music that arrives later never found the history waiting for it —
    # with a library that grows by trickle that number could only stand still.
    # This asks the newly arrived tracks instead, off the local Plex index the
    # lyrics collector keeps, and costs a second (measured 2026-09-21 over
    # 203,365 unmatched plays; the minute the cursor was built to avoid came
    # from materialising them as ORM rows).
    try:
        from src.services.music_rematch import rematch_arrivals
        phase1b = await run_write(rematch_arrivals, user_id)
    except Exception as e:
        logger.warning("[music_matcher] Phase 1b (arrivals) failed: %s", e)
        phase1b = {"error": str(e)}
    # Phase 1.3: ids on the plays that are another artist's - the library's
    # own id where it fits the name, else none (services/artist_ids).
    _prog("Phase 1.3: checking artist ids against the library…", 1)
    try:
        from src.services.artist_ids import repair
        phase1_3 = await repair(user_id)
    except Exception as e:
        logger.warning("[music_matcher] Phase 1.3 (artist ids) failed: %s", e)
        phase1_3 = {"error": str(e)}
    _prog(f"Phase 1.4: resolving artist MBIDs (~1/s, batch {batch})…", 1)
    phase_mbid = await resolve_artist_mbids(user_id, batch=batch)
    _prog(f"Phase 1.5: Spotify genres ({(phase_mbid or {}).get('resolved', 0)} MBIDs resolved)…", 2)
    phase_sp   = await enrich_music_genres_spotify(user_id, batch=batch)
    _prog(f"Phase 2: Last.fm genres ({(phase_sp or {}).get('enriched_plays', 0)} plays enriched)…", 3)
    phase2     = await enrich_music_genres_lastfm(user_id, batch=batch)
    if "error" in phase2:
        logger.warning("[music_matcher] Phase 2 aborted: %s", phase2["error"])
    _prog("Phase 2.5: MusicBrainz genres where Last.fm had none…", 4)
    try:
        phase2_5 = await fill_genres_from_musicbrainz(user_id, batch=min(batch, 100))
    except Exception as e:
        logger.warning("[music_matcher] Phase 2.5 (MusicBrainz genres) failed: %s", e)
        phase2_5 = {"error": str(e)}
    _prog(f"Done: {(phase2 or {}).get('tracks_queried', 0)} tracks queried on Last.fm", 5)
    return {
        "phase1_plex_match":    phase1,
        "phase1b_arrivals":     phase1b,
        "phase1_3_artist_ids":  phase1_3,
        "phase1_4_mbid":        phase_mbid,
        "phase1_5_spotify":     phase_sp,
        "phase2_lastfm_genres": phase2,
        "phase2_5_mb_genres":   phase2_5,
    }
