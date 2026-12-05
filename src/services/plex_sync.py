"""
ARR Suite LLM - Plex Watch History Sync + Taste Vector Builder

Pulls full playback history from Plex for every known user,
stores it in watch_history table, then computes taste vectors
and a plain-text LLM summary for each user.
"""

import asyncio
import calendar
import json
import logging
from datetime import datetime, timedelta
from typing import Optional

import httpx

from src.config import settings
from src.services.media_server.plex_http import page_listing, plex_headers
from src.services.ollama_hosts import ollama_for
from src.services.pc_guard import ollama_client
from src.database import orphaned
from src.database.connection import get_db_session
from src.database.runner import run_read, run_write
from src.services.app_state import (get_datetime, set_datetime, get_state, set_state,
                                    acquire_state_lock, release_state_lock)
from src.database.models import (
    User, WatchHistoryEntry, TasteVectorEntry, PlexRating,
)

logger = logging.getLogger(__name__)

# How far back a finished view may reach to claim an earlier unfinished row as
# its own beginning. Long enough to cover "started it, finished it next
# weekend"; short enough that an abandonment from months ago stays its own
# piece of history instead of being rewritten as today's viewing.
RESUME_WINDOW_DAYS = 30

# New history rows per commit in a sync.
_WRITE_BATCH = 2000

from src.services.task_monitor import task_monitor, TaskStatus
from src.services.episodic_memory import retrieve_memories, format_memories_for_context
from src.services.llm_utils import (
    strip_think_tags, detect_user_language, language_directive,
)
from src.services.http_client import tls_context
from src.services.library_ledger import note_arrival, persist_ledger
from src.services.media_server.base import key_namespace


# ─────────────────────────────────────────────────────────────────────────────
# PLEX MUSIC RATING SYNC (Pass 82b)
# ─────────────────────────────────────────────────────────────────────────────

# Plex content-type numbers we sweep for ratings. Music ONLY — Kometa
# overwrites userRating on movies/shows with aggregated platform ratings,
# so using those as "personal opinion" would be misleading.
# Order matters for the artist_name extraction below: each level's metadata
# uses a different field name for the artist (see ``_artist_name_for_level``).
_RATING_LEVELS = (
    ("10", "track"),   # tracks — most common PlexAmp rating target
    ("9",  "album"),   # albums
    ("8",  "artist"),  # artists themselves
)


def _artist_name_for_level(item: dict, level: str) -> str:
    """Extract the artist's display name from a Plex metadata item.

    Plex's music hierarchy uses different field names per level:
      - track  (type 10): grandparentTitle = artist
      - album  (type 9):  parentTitle      = artist
      - artist (type 8):  title            = artist itself
    """
    if level == "track":
        return (item.get("grandparentTitle") or "").strip()
    if level == "album":
        return (item.get("parentTitle") or "").strip()
    if level == "artist":
        return (item.get("title") or "").strip()
    return ""


async def _sync_music_ratings(
    plex_url: str,
    headers: dict,
    lib_configs: dict,
    owner_user_id: int,
) -> int:
    """Pull user-set ratings from every music library section and upsert them
    into the ``plex_ratings`` table.

    For each music section we make three filtered fetches (track / album /
    artist) using Plex's ``userRating>>=1`` filter so only items the user
    has actually rated come back — keeps the response payload tiny even
    on large libraries. ``userRating>>`` with value ``"0"`` matches any
    rating strictly greater than zero, i.e. ≥ 0.5 stars on the UI scale.

    Attribution: ratings are credited to ``owner_user_id`` — the Plex token
    in settings is single-admin and Plex's section-fetch only returns the
    token-holder's userRating. Multi-user rating capture would need per-user
    Plex tokens, deferred until anyone asks.

    Returns the number of rows upserted (insert + update combined).
    """
    music_keys = [
        (sec_key, sec_title)
        for sec_key, (category, _sec_type, sec_title) in lib_configs.items()
        if category == "music"
    ]
    if not music_keys:
        return 0

    upserted = 0
    skipped_no_key = 0

    async with httpx.AsyncClient(verify=tls_context(), timeout=60) as client:
        for sec_key, sec_title in music_keys:
            for type_num, level in _RATING_LEVELS:
                try:
                    resp = await page_listing(
                        client, f"{plex_url}/library/sections/{sec_key}/all",
                        headers=headers,
                        # ``userRating>>`` with value ``"0"`` = strictly
                        # greater than zero. Plex's filter operator
                        # convention matches ``viewCount>>=0`` already used
                        # elsewhere in this file.
                        params={"type": type_num, "userRating>>": "0"},
                    )
                except Exception as e:
                    logger.warning("[ratings] %s %s fetch failed: %s",
                                   sec_title, level, e)
                    continue
                if resp.status_code != 200:
                    # 404 typically means the section was removed mid-sync;
                    # the main sync loop already handles that case + cleans
                    # up the LibraryConfig row. Anything else is logged so
                    # a transient Plex outage is visible.
                    if resp.status_code != 404:
                        logger.warning("[ratings] %s %s returned HTTP %s",
                                       sec_title, level, resp.status_code)
                    continue

                items = resp.items
                if not items:
                    continue
                logger.info("[ratings] %r: %d rated %s(s)", sec_title, len(items), level)

                def _upsert() -> None:
                    nonlocal upserted, skipped_no_key
                    with get_db_session() as db:
                        for item in items:
                            rating_key = item.get("ratingKey")
                            user_rating = item.get("userRating")
                            if not rating_key:
                                skipped_no_key += 1
                                continue
                            if user_rating is None:
                                # Shouldn't happen given the filter, but defend
                                # against a Plex API behaviour change.
                                continue
                            try:
                                rating_val = float(user_rating)
                            except (TypeError, ValueError):
                                continue
                            if rating_val <= 0:
                                continue

                            artist_name = _artist_name_for_level(item, level)
                            rated_at = None
                            last_rated_ts = item.get("lastRatedAt")
                            if last_rated_ts:
                                try:
                                    rated_at = datetime.utcfromtimestamp(int(last_rated_ts))
                                except (TypeError, ValueError):
                                    rated_at = None

                            existing = db.query(PlexRating).filter(
                                PlexRating.user_id == owner_user_id,
                                PlexRating.plex_item_id == str(rating_key),
                            ).first()
                            if existing:
                                existing.rating = rating_val
                                existing.rated_at = rated_at
                                existing.artist_name = artist_name or existing.artist_name
                                existing.media_type = level
                            else:
                                db.add(PlexRating(
                                    user_id=owner_user_id,
                                    plex_item_id=str(rating_key),
                                    media_type=level,
                                    rating=rating_val,
                                    rated_at=rated_at,
                                    artist_name=artist_name or None,
                                ))
                            upserted += 1
                        db.commit()

                await run_write(_upsert)

    if skipped_no_key:
        logger.debug("[ratings] skipped %d items lacking ratingKey", skipped_no_key)
    if upserted:
        logger.info("[ratings] upserted %d total rating row(s) for user_id=%d",
                    upserted, owner_user_id)
    return upserted


# ─────────────────────────────────────────────────────────────────────────────
# PLEX SYNC
# ─────────────────────────────────────────────────────────────────────────────

# A section's 404 removes its LibraryConfig only after Plex's own section
# list, answering normally, has left the key out this many syncs in a row.
SECTION_MISS_LIMIT = 3


def _section_miss_key(sec_key) -> str:
    return f"plex_section_missing:{sec_key}"


def section_listing_lacks(payload, sec_key) -> bool:
    """True only when ``payload`` is a usable /library/sections answer that
    does not list ``sec_key``. An empty or malformed listing says nothing —
    a Plex that is still starting lists no libraries at all."""
    try:
        dirs = (payload or {}).get("MediaContainer", {}).get("Directory") or []
    except AttributeError:
        return False
    if not dirs:
        return False
    return all(str(d.get("key")) != str(sec_key) for d in dirs)


def _bump_section_miss(sec_key) -> int:
    """One more miss on the section's streak; returns the new count. Read
    and write in one call, so it runs as one step on the writer thread."""
    try:
        misses = int(get_state(_section_miss_key(sec_key)) or 0) + 1
    except ValueError:
        misses = 1
    set_state(_section_miss_key(sec_key), str(misses))
    return misses


def _reset_section_miss(sec_key) -> None:
    if get_state(_section_miss_key(sec_key)) not in (None, "", "0"):
        set_state(_section_miss_key(sec_key), "0")


async def _section_confirmed_gone(client, plex_url: str, headers: dict, sec_key) -> bool:
    """After a 404 on one section: ask Plex which sections exist. Counts a
    miss only when that list answered and lacks the key; True once the
    streak reaches SECTION_MISS_LIMIT. Any doubt (error, empty list, the key
    listed after all) is False and leaves the config alone."""
    try:
        r = await client.get(f"{plex_url}/library/sections", headers=headers)
        if r.status_code != 200 or not section_listing_lacks(r.json(), sec_key):
            return False
    except Exception as e:  # noqa: BLE001 - doubt keeps the library
        logger.debug("Section list check failed: %s", e)
        return False
    return await run_write(_bump_section_miss, sec_key) >= SECTION_MISS_LIMIT


# Where the running sync is, for the onboarding's bar (GET /api/history/
# sync-state). The plays land in the database in one go at the end, so a
# row count jumped 0 -> 2,000 -> 8,000 and said nothing in between
# (fresh-install test 2026-11-14). Plex names its total on the first page.
SYNC_PROGRESS: dict = {}


def _progress(phase: str, done: int = 0, total: int = 0, label: str = "") -> None:
    SYNC_PROGRESS.clear()
    SYNC_PROGRESS.update(phase=phase, done=done, total=total, label=label)


async def sync_plex_history(job_id: Optional[int] = None, force: bool = False,
                            recompute_taste: bool = True) -> dict:
    """Single-flight wrapper: one Plex sync at a time, server-wide.

    The hourly cooldown below is read from ``last_sync_at``, which is only
    written when a sync FINISHES — so several triggers landing inside one
    window each passed the check and ran full syncs side by side. The
    state lock is the same mutex the enrichment and music runs use; the
    lifespan clears a stale one at boot."""
    if not await run_write(acquire_state_lock, "plex_sync_running"):
        # ``busy`` tells the scheduler this run did nothing — unlike the
        # cooldown skip below, which means history is already fresh.
        return {"skipped": True, "busy": True, "reason": "A sync is already running"}
    try:
        _progress("start")
        return await _sync_plex_history_impl(job_id, force, recompute_taste)
    finally:
        SYNC_PROGRESS.clear()
        await run_write(release_state_lock, "plex_sync_running")


async def _sync_plex_history_impl(job_id: Optional[int] = None, force: bool = False,
                                  recompute_taste: bool = True) -> dict:
    """
    Incremental sync: fetch watched items per Plex library.
    Rate-limited to once per hour unless force=True.
    """
    plex_url = settings.effective_plex_url
    plex_token = settings.effective_plex_token

    if not plex_url or not plex_token:
        return {"error": "PLEX_URL / PLEX_TOKEN not configured"}

    # Rate-limit: skip if synced < 60 min ago and not forced
    last_sync = await run_read(get_datetime, "last_sync_at")
    if not force and last_sync:
        age_min = (datetime.utcnow() - last_sync).total_seconds() / 60
        if age_min < 60:
            return {"skipped": True, "reason": f"Synced {age_min:.0f}m ago", "last_sync": last_sync.isoformat()}

    # Load library config from DB — before the Activity card exists, so a
    # not-yet-configured install doesn't leave a card behind on every trigger.
    from src.database.models import LibraryConfig

    def _load_configs() -> dict:
        with get_db_session() as db:
            return {
                c.plex_section_key: (c.media_category, c.plex_section_type, c.plex_section_title)
                for c in db.query(LibraryConfig).all()
            }

    lib_configs = await run_read(_load_configs)

    if not lib_configs:
        return {"error": "No library config. Configure libraries first via the setup wizard."}

    is_initial = last_sync is None
    logger.info("Starting %s Plex sync", "initial" if is_initial else "incremental")
    _sync_task = task_monitor.create(
        name=f"{'Initial' if is_initial else 'Incremental'} Plex sync",
        category="sync"
    )
    task_monitor.start(_sync_task)
    # Every exit must close the card: an early return or an unguarded Plex
    # call raising used to leave it RUNNING forever — and create() then
    # handed that same stuck card to every later sync of the same name.
    try:
        return await _run_plex_sync(_sync_task, plex_url, plex_token,
                                    last_sync, lib_configs, recompute_taste)
    except Exception as e:
        task_monitor.error(_sync_task, f"Plex sync failed: {type(e).__name__}: {e}")
        raise
    finally:
        if _sync_task.status == TaskStatus.RUNNING:   # cancelled mid-run
            task_monitor.error(_sync_task, "Plex sync ended without finishing")


async def _run_plex_sync(_sync_task, plex_url: str, plex_token: str,
                         last_sync: Optional[datetime], lib_configs: dict,
                         recompute_taste: bool = True) -> dict:
    """The sync proper; ``_sync_plex_history_impl`` owns the Activity card
    and closes it on whatever path this takes out."""
    is_initial = last_sync is None
    headers = plex_headers(plex_token)

    # /library/sections/{key}/all?viewCount>>=0 returns ALL ever-watched items.
    # For incremental syncs we add lastViewedAt>>=<last_sync_ts> so Plex
    # only returns items that were watched since our last sync.
    PLEX_TYPE_NUM = {"movie": "1", "show": "4", "anime": "4", "music": "10"}

    # Build the timestamp filter for incremental syncs.
    # last_sync is a naive UTC datetime; .timestamp() would reinterpret it as
    # local — use calendar.timegm to convert deterministically.
    last_sync_ts = None
    if not is_initial and last_sync:
        last_sync_ts = calendar.timegm(last_sync.utctimetuple())
        logger.info("Incremental sync — filtering items with lastViewedAt >= %d (%s UTC)",
                    last_sync_ts, last_sync.isoformat())

    all_entries: list = []

    # The watermark for the NEXT sync is taken now, before Plex is asked —
    # not when this sync finishes. Stamping the end time skipped every play
    # that landed between these fetches and the stamp (minutes on a large
    # library): the next lastViewedAt filter started after them, so they
    # never entered watch history and the recently-watched deletion veto
    # never saw them.
    sync_started = datetime.utcnow()
    # Libraries whose fetch answered with an error: their plays were not
    # seen, so the watermark must not move past them (below) — the next sync
    # asks for them again from the old point.
    failed_sections: list = []

    _sections = [k for k, v in lib_configs.items() if v[0] != "ignore"]
    read_whole = await run_read(_new_sections)
    read_whole_done: list = []
    async with httpx.AsyncClient(verify=tls_context(), timeout=60) as client:
        for sec_key, (category, plex_sec_type, sec_title) in lib_configs.items():
            if category == "ignore":
                continue
            _progress("library", _sections.index(sec_key), len(_sections), sec_title)
            type_num = PLEX_TYPE_NUM.get(category)
            if not type_num:
                continue

            params = {"type": type_num, "viewCount>>": "0", "includeGuids": "1"}
            whole = str(sec_key) in read_whole
            if whole:
                logger.info("Library %r was mapped since the last sync: reading its whole history",
                            sec_title)
            elif last_sync_ts:
                # Only items whose lastViewedAt is >= our last sync timestamp
                params["lastViewedAt>>"] = str(last_sync_ts - 60)  # 60s overlap for safety

            resp = await page_listing(
                client, f"{plex_url}/library/sections/{sec_key}/all",
                headers=headers,
                params=params,
            )
            if resp.status_code == 404:
                # A 404 is not proof the library is gone: a misrouting proxy,
                # a Plex still starting or a wrong PLEX_URL answer the same.
                # Deleting the config on one 404 dropped the library for good
                # (and the orphan cleanup then read its history as orphaned).
                if await _section_confirmed_gone(client, plex_url, headers, sec_key):
                    logger.warning("Library %r (key=%s) absent from Plex's section list for %d "
                                   "syncs in a row — removing from config",
                                   sec_title, sec_key, SECTION_MISS_LIMIT)
                    try:
                        from src.database.models import LibraryConfig as LC

                        def _drop_dead() -> None:
                            with get_db_session() as _db:
                                dead = _db.query(LC).filter(LC.plex_section_key == sec_key).first()
                                if dead:
                                    _db.delete(dead)
                                    _db.commit()
                            set_state(_section_miss_key(sec_key), "0")

                        await run_write(_drop_dead)
                    except Exception as _e:
                        # kept: the next sync retries the removal
                        logger.warning("Could not remove dead library config: %s", _e)
                    continue
                logger.warning("Library %r (key=%s) returned 404 — kept; treated as not fetched",
                               sec_title, sec_key)
                failed_sections.append(sec_title)
                continue
            if resp.status_code != 200:
                logger.warning("Library fetch failed for %r: HTTP %s", sec_title, resp.status_code)
                if resp.status_code == 401:   # the token, not the library: the bell says so
                    from src.services import key_health
                    await key_health.server_token("plex", plex_token, 401)
                failed_sections.append(sec_title)
                continue
            try:   # it answered: any 404 streak ends (best-effort, never fails the sync)
                await run_write(_reset_section_miss, sec_key)
            except Exception as _e:  # noqa: BLE001 - only a 404-streak counter; the next sync resets it
                logger.debug("Section miss streak reset failed: %s", _e)

            items = resp.items
            logger.info("Library %r (cat=%s): %d %s items",
                        sec_title, category, len(items),
                        "new/updated" if last_sync_ts else "watched")
            task_monitor.log(_sync_task, f"{sec_title}: {len(items)} items")

            for item in items:
                item["_category"] = category
                item["_library_title"] = sec_title
                for guid in (item.get("Guid") or []):
                    gid = guid.get("id", "")
                    if gid.startswith("tmdb://"):
                        item["_tmdb_id"] = gid[7:]
                    elif gid.startswith("tvdb://"):
                        item["_tvdb_id"] = gid[7:]
                    elif gid.startswith("imdb://"):
                        item["_imdb_id"] = gid[7:]
                    elif gid.startswith("hama://anidb-"):
                        item["_anidb_id"] = gid[13:]
                    elif gid.startswith("anilist://"):
                        item["_anilist_id"] = gid[10:]
                    elif gid.startswith("mal://"):
                        item["_mal_id"] = gid[6:]
            if category == "music":
                copies = drop_music_copies(items)
                if copies:
                    logger.info("Library %r: %d copies of songs played once (same song, same "
                                "second) left out", sec_title, copies)
            marked = mark_bulk_marked(items)
            if marked:
                logger.info("Library %r: %d item(s) marked as played in Plex (one second "
                            "shared by several), not viewings", sec_title, marked)

            all_entries.extend(items)
            if whole:
                read_whole_done.append(str(sec_key))

    logger.info("Total %s items: %d",
                "new/updated" if last_sync_ts else "watched",
                len(all_entries))

    # Also fetch in-progress items (viewOffset>0, viewCount=0)
    # These give us real completion data and act as negative/ambiguous signals
    PLEX_TYPE_INPROGRESS = {"movie": "1", "show": "4", "anime": "4"}
    in_progress_entries = []

    async with httpx.AsyncClient(verify=tls_context(), timeout=60) as client:
        for sec_key, (category, plex_sec_type, sec_title) in lib_configs.items():
            if category not in PLEX_TYPE_INPROGRESS or category == "ignore":
                continue
            type_num = PLEX_TYPE_INPROGRESS[category]

            resp = await page_listing(
                client, f"{plex_url}/library/sections/{sec_key}/all",
                headers=headers,
                params={"type": type_num, "viewOffset>>": "1",
                        "viewCount": "0", "includeGuids": "1"},
            )
            if resp.status_code != 200:
                continue
            items = resp.items
            logger.info("Library %r in-progress: %d items", sec_title, len(items))

            for item in items:
                item["_category"] = category
                item["_library_title"] = sec_title
                item["_in_progress"] = True
                for guid in (item.get("Guid") or []):
                    gid = guid.get("id", "")
                    if gid.startswith("tmdb://"):
                        item["_tmdb_id"] = gid[7:]

            in_progress_entries.extend(items)

    logger.info("In-progress items: %d", len(in_progress_entries))
    all_entries.extend(in_progress_entries)

    # Household members' plays never show in the admin-token listings above.
    member_backfill = False
    try:
        _member_entries, member_backfill = await _member_history_entries(
            plex_url, headers, lib_configs, last_sync_ts, all_entries)
        all_entries.extend(_member_entries)
    except Exception as e:
        member_backfill = False
        # Counted as a failed section: the members' walk asks from the
        # watermark, so moving it past a failed fetch lost those plays for good.
        failed_sections.append("household members")
        logger.warning("Plex sync: household members' plays not fetched (%s) - "
                       "retried next sync", e)


    # Until the owner's history was recovered once, an empty listing is no
    # reason to stop: the history walk below still has that history to bring.
    owner_backfill = (await run_read(get_state, OWNER_BACKFILL_KEY)) != "1"
    if not all_entries and not owner_backfill:
        msg = "No new watched items"
        if failed_sections:
            msg += f" — {', '.join(failed_sections)} not fetched, retried next sync"
            logger.warning("Plex sync: %s answered with an error — their plays are fetched next time",
                           ", ".join(failed_sections))
        task_monitor.done(_sync_task, msg)
        return {"synced": 0, "message": "No watched items found. Have you watched anything on Plex?",
                "skipped_sections": failed_sections}

    # Genres come inline from /library/sections/all — no separate metadata fetch needed.
    # We keep a small fallback cache for items missing Genre tags.
    unique_rating_keys = list({e.get("ratingKey") for e in all_entries
                               if e.get("ratingKey") and not e.get("Genre")})
    metadata_cache: dict = {}
    cap = min(200, len(unique_rating_keys))
    if cap > 0:
        logger.info("Fetching genres for %d items missing inline Genre tags (capped at %d)", len(unique_rating_keys), cap)

    import xml.etree.ElementTree as ET

    async def fetch_one_meta(client, rk):
        try:
            r = await client.get(
                f"{plex_url}/library/metadata/{rk}",
                headers={**headers, "Accept": "application/xml"},
            )
            if r.status_code == 200:
                root = ET.fromstring(r.text)  # nosec B314 - XML from our own Plex server on the LAN
                item = root.find(".//Video") or root.find(".//Track") or root.find(".//Directory")
                if item is not None:
                    genres = [g.get("tag", "") for g in item.findall("Genre")]
                    return rk, {"genres": genres, "tmdb_id": None}
        except (httpx.HTTPError, ET.ParseError) as e:
            logger.debug("Genre fetch for %s failed: %s", rk, e)
        except Exception as e:
            from src.services.enrichment_state import log_topup_failure
            log_topup_failure(logger, "[plex-sync] genre fetch", rk, e)
        return rk, None

    sem = asyncio.Semaphore(20)  # 20 parallel requests

    async def fetch_with_sem(client, rk):
        async with sem:
            return await fetch_one_meta(client, rk)

    async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
        tasks = [fetch_with_sem(client, rk) for rk in unique_rating_keys[:cap]]
        results = await asyncio.gather(*tasks)
        for rk, meta in results:
            if meta:
                metadata_cache[rk] = meta

    logger.info("Metadata cache built: %d/%d items enriched with genres", len(metadata_cache), cap)

    # Build local accountID -> DB user map BEFORE opening DB session
    # Fetch /accounts outside of sync context to avoid async-in-sync issues
    local_account_map: dict = {}
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            acc_resp = await client.get(
                f"{plex_url}/accounts",
                headers={**headers, "Accept": "application/json"},
            )
        if acc_resp.status_code == 200:
            acc_data = acc_resp.json()
            accounts = (
                acc_data.get("MediaContainer", {}).get("Account")
                or acc_data.get("MediaContainer", {}).get("Accounts")
                or []
            )
            if isinstance(accounts, dict):
                accounts = [accounts]
            # Build a name->local_id lookup first
            for acc in accounts:
                local_id = str(acc.get("id", ""))
                name = (acc.get("name") or acc.get("title") or "").strip()
                local_account_map[local_id] = name  # store name for now, resolve to User below
            # The names stay out of INFO: a server with shared libraries lists
            # every account it ever saw (249 on the owner's), and the log is
            # what people attach to a bug report.
            logger.info("Plex /accounts returned %d entries", len(local_account_map))
            logger.debug("Plex /accounts: %s", local_account_map)
    except Exception as e:
        logger.warning("Could not fetch /accounts: %s", e)

    # ── Per-event accountID lookup ─────────────────────────────────────────────
    # /library/sections/all has no per-account fields — `lastViewedAt` is the
    # max timestamp across ALL accounts on the server. To attribute each play
    # to the user who actually watched it, we cross-reference against
    # /status/sessions/history/all, which lists individual play events with
    # `accountID` per row. The shared helper below paginates the full history
    # so libraries with hundreds of thousands of plays don't run dry on the
    # first page (the cause of the 99% unattributable rate seen earlier).
    # The same walk yields the owner's own play events (see _owner_history_entries).
    # Until the owner's history was recovered once, it walks from the start.
    capture: dict = {"events": [], "complete": False}
    try:
        history_account_lookup, history_by_rating_key = await _fetch_plex_history_lookup(
            plex_url, headers, since_ts=None if owner_backfill else last_sync_ts,
            capture=capture,
        )
        _progress("saving")
    except Exception as e:
        logger.warning(
            "Plex history fetch failed: %s — falling back to admin attribution", e,
        )
        history_account_lookup = {}
        history_by_rating_key = {}
        capture["complete"] = False
    owner_extra = _owner_history_entries(
        capture["events"], lib_configs, all_entries,
        backfill_before=(last_sync_ts - 60) if last_sync_ts else None)
    # Resume points are only read against a history that covers the window:
    # a walk cut short would turn finished views into partial ones.
    partial_rewatches = (_mark_partial_rewatches(all_entries, history_by_rating_key)
                         if capture["complete"] else 0)
    # On an incremental sync the history covers the listing's window; on a
    # first full one an item can be older than what the history kept.
    single_marks = (mark_unwitnessed(all_entries, history_by_rating_key)
                    if capture["complete"] and last_sync_ts else 0)
    if single_marks:
        logger.info("Plex sync: %d item(s) marked as played one at a time (no play event), "
                    "not viewings", single_marks)
    # A film Plex counted after a jump to its end (a transcode check): the
    # session watcher's reads show how long it really ran (services/seek_checks).
    from src.services import seek_checks
    _poll_s = int(getattr(settings, "PLEX_SESSION_POLL_S", 0) or 0)
    _span = seek_checks.window(all_entries + owner_extra) if _poll_s > 0 else None
    if _span:
        _checks = seek_checks.mark_seek_checks(
            all_entries + owner_extra, await run_read(seek_checks.load, *_span, get_db_session),
            _poll_s)
        if _checks:
            logger.info("Plex sync: %d film play(s) ran too briefly to be viewings "
                        "(checked, stored as seen)", _checks)
    if owner_extra or partial_rewatches:
        logger.info("Plex sync: %d play(s) of the owner from the history the listing "
                    "does not carry%s, %d rewatch(es) in progress",
                    len(owner_extra), " (history backfill)" if owner_backfill else "",
                    partial_rewatches)
    all_entries.extend(owner_extra)
    switch_marks = drop_switch_marks(all_entries, await run_read(get_state, "switch_plex_marks"))
    if switch_marks:
        logger.info("Plex sync: %d played mark(s) the move back from Jellyfin set, not viewings",
                    switch_marks)
    players = await fetch_players(plex_url, headers)
    play_devices = capture.get("devices") or {}

    def _resolve_account_for_event(rk: str, vts: int) -> Optional[int]:
        """Find the Plex accountID that watched ratingKey=rk at viewedAt=vts.

        Tries an exact (rk, vts) hit first; else picks the play event with the
        closest viewedAt within ±90 s (Plex sometimes truncates seconds
        between the section endpoint and the history endpoint).
        """
        exact = history_account_lookup.get((rk, vts))
        if exact is not None:
            return exact
        candidates = history_by_rating_key.get(rk)
        if not candidates:
            return None
        best = min(candidates, key=lambda c: abs(c[0] - vts))
        if abs(best[0] - vts) <= 90:
            return best[1]
        return None

    # Write to DB — in a worker thread. This loop is pure SQLAlchemy (no
    # Plex calls) over every fetched entry with several queries per entry;
    # run inline it held the event loop for the whole walk, freezing every
    # request and the Activity stream on a large initial sync. The session
    # is opened and closed inside the thread, never shared with the loop.
    # Deliberately NOT run_write: a backlog walk is minutes long and commits
    # per chunk, so on the single writer every other write in the app would
    # queue behind it; SQLite's lock serialises the chunk commits anyway.
    synced = 0
    skipped = 0
    resumed = 0   # unfinished rows promoted to the finished view
    unattributed = 0  # play events whose accountID couldn't be resolved → fell back to admin
    new_play_hits: list[dict] = []   # inserted rows, for the rec-watch matcher below

    def _write_entries() -> None:
        nonlocal synced, skipped, resumed, unattributed
        from sqlalchemy import func
        with get_db_session() as db:
            # A hidden play of a gone item is still a stored play: the
            # duplicate check below must see it (database/orphaned).
            orphaned.include(db)
            users = db.query(User).all()

            # Primary map: plex.tv global ID -> local user (set on OAuth login)
            plex_id_to_user = {u.plex_user_id: u for u in users}

            # Resolve name strings in local_account_map to actual User objects
            # accountID=1 is always the local server owner → map to admin
            admin_user = next((u for u in users if u.is_admin), users[0] if users else None)
            resolved_account_map: dict = {}
            for local_id, name in local_account_map.items():
                if local_id == "1":
                    # accountID=1 is always the Plex server owner
                    resolved_account_map[local_id] = admin_user
                elif name:
                    matched = next(
                        (u for u in users if u.plex_username.lower() == name.lower()),
                        None
                    )
                    if matched:
                        resolved_account_map[local_id] = matched
                # High numeric IDs (like 216511115) are plex.tv managed users
                # — they'll be caught by plex_id_to_user instead

            logger.info("Resolved account map: %d of %d server accounts are members here",
                        len(resolved_account_map), len(local_account_map))
            logger.debug("Resolved account map: %s",
                         {k: v.plex_username for k, v in resolved_account_map.items()})
            logger.debug("DB users: %s", [(u.id, u.plex_user_id, u.plex_username) for u in users])
            logger.debug("local_account_map (raw names): %s", local_account_map)

            # Get existing entries to deduplicate. ``near`` holds their unix
            # times per (user, item): a history event whose seconds differ from
            # the listing's lastViewedAt is still the same play.
            # Only the items this listing carries: every lookup below is keyed
            # by one of its rating keys. Loading the whole table held ~384k
            # rows (mostly Spotify plays no Plex key can match) as a set plus
            # lists, +180 MB per sync (measured 2026-11-14).
            existing = set()
            near: dict = {}
            listed = sorted({str(e.get("ratingKey", "")) for e in all_entries} - {""})
            for i in range(0, len(listed), 500):
                for row in db.query(
                    WatchHistoryEntry.user_id,
                    WatchHistoryEntry.plex_item_id,
                    WatchHistoryEntry.viewed_at,
                ).filter(   # user_id first: idx_wh_user_item leads with it
                    WatchHistoryEntry.user_id.in_([u.id for u in users]),
                    WatchHistoryEntry.plex_item_id.in_(listed[i:i + 500]),
                ):
                    existing.add((row.user_id, row.plex_item_id, row.viewed_at))
                    if row.viewed_at is not None:
                        near.setdefault((row.user_id, row.plex_item_id), []).append(
                            calendar.timegm(row.viewed_at.utctimetuple()))
            templates: dict = {}

            def _template(rk: str):
                """The newest stored play of an item: the metadata a history
                event the listing did not carry lacks."""
                if rk not in templates:
                    templates[rk] = (db.query(WatchHistoryEntry.duration_ms, WatchHistoryEntry.genres,
                                              WatchHistoryEntry.tmdb_id)
                                     .filter(WatchHistoryEntry.plex_item_id == rk)
                                     .order_by(WatchHistoryEntry.viewed_at.desc()).first())
                return templates[rk]

            # Local cache to avoid duplicate MediaIdentity queries within same sync
            local_mi_cache = {}

            for entry in all_entries:
                rating_key = str(entry.get("ratingKey", ""))
                if not rating_key:
                    continue

                # /library/sections/all uses lastViewedAt (unix ts), not viewedAt
                viewed_at_ts = entry.get("lastViewedAt") or entry.get("viewedAt")
                if not viewed_at_ts:
                    continue

                viewed_at = datetime.utcfromtimestamp(int(viewed_at_ts))

                # ── Per-event user attribution ────────────────────────────────────
                # Cross-reference with the history endpoint to find the accountID
                # that actually watched this play. In-progress entries have no
                # corresponding history row yet, so they always fall back to the
                # admin (current Plex API limitation — fixed once the play
                # completes and shows up in /status/sessions/history/all).
                is_in_progress = entry.get("_in_progress", False)
                account_id = entry.get("_account_id")
                if account_id is None and not is_in_progress:
                    account_id = _resolve_account_for_event(rating_key, int(viewed_at_ts))

                user = None
                if account_id is not None:
                    user = (resolved_account_map.get(str(account_id))
                            or plex_id_to_user.get(str(account_id)))
                if user is None and entry.get("_account_id") is not None:
                    # A member's own history row whose account is no Curatarr
                    # user: never parked on the admin.
                    skipped += 1
                    continue
                if user is None:
                    # Either no history row matched (in-progress / cleared history)
                    # or the accountID resolves to a Plex user who hasn't logged
                    # into Curatarr yet. Park the row on admin and remember the
                    # actual Plex accountID so a later re-attribution pass (Pass
                    # 4b admin tool) can fix it.
                    user = admin_user
                    if account_id is not None:
                        unattributed += 1
                if not user:
                    continue

                if entry.get("_seek_check") and near.get((user.id, rating_key)):
                    # a check finishes nothing: an earlier play stands for the film
                    skipped += 1
                    continue
                if entry.get("_marked") and near.get((user.id, rating_key)):
                    # Marked as played again: the viewing it stands for is stored.
                    # Started, then marked: that unfinished row is the viewing.
                    # It is finished now and keeps its own evening and the
                    # minutes really watched; only "finished" comes from the mark.
                    _open = db.query(WatchHistoryEntry).filter(
                        WatchHistoryEntry.user_id == user.id,
                        WatchHistoryEntry.plex_item_id == rating_key,
                        WatchHistoryEntry.completed == False,  # noqa: E712
                        func.coalesce(WatchHistoryEntry.source, "") != "netflix",
                        WatchHistoryEntry.viewed_at <= viewed_at,
                        WatchHistoryEntry.viewed_at >= viewed_at - timedelta(days=RESUME_WINDOW_DAYS),
                    ).order_by(WatchHistoryEntry.viewed_at.desc()).first()
                    if _open is not None:
                        _open.completed = True
                        resumed += 1
                        continue
                    skipped += 1
                    continue

                if entry.get("_history_extra"):
                    vts = int(viewed_at_ts)
                    if any(abs(t - vts) <= _same_play_s(entry) for t in near.get((user.id, rating_key), ())):
                        skipped += 1
                        continue
                    if not entry.get("duration") or not entry.get("Genre"):
                        tpl = _template(rating_key)
                        if tpl is not None:
                            entry["duration"] = entry.get("duration") or tpl.duration_ms
                            if not entry.get("Genre") and tpl.genres:
                                entry["Genre"] = [{"tag": g} for g in tpl.genres.split(",") if g]
                            if tpl.tmdb_id and not entry.get("_tmdb_id"):
                                entry["_tmdb_id"] = str(tpl.tmdb_id)

                # The Plex accountID lives on plex_user_id so re-attribution can
                # find the row even if the Curatarr user_id was a fallback.
                entry_plex_account = str(account_id) if account_id is not None else str(user.plex_user_id or "")
                player, platform = player_of(entry.get("_device_id"), rating_key, int(viewed_at_ts),
                                             play_devices, players)

                duration_ms = entry.get("duration")
                view_offset_ms = entry.get("viewOffset", 0) if is_in_progress else duration_ms

                # Completion rate
                if is_in_progress and duration_ms and duration_ms > 0:
                    completion_pct = min(1.0, (view_offset_ms or 0) / duration_ms)
                    completed = completion_pct >= 0.9
                else:
                    completion_pct = 1.0
                    completed = True

                dedup_key = (user.id, rating_key, viewed_at)
                if dedup_key in existing:
                    # Update completion if this is in-progress and we have better data.
                    # Filter on the FULL dedup key (incl. viewed_at) so we don't
                    # clobber prior plays of the same item.
                    if is_in_progress and view_offset_ms:
                        row = db.query(WatchHistoryEntry).filter(
                            WatchHistoryEntry.user_id == user.id,
                            WatchHistoryEntry.plex_item_id == rating_key,
                            WatchHistoryEntry.viewed_at == viewed_at,
                        ).first()
                        if row:
                            row.view_offset_ms = int(view_offset_ms)
                            row.completed = completed
                    skipped += 1
                    continue

                # audit 11d: Plex moves lastViewedAt on every sync for IN-
                # PROGRESS items — the (user, key, viewed_at) dedup then turned
                # each evening of the same unfinished film into a NEW row
                # (playcount inflation). Advance the unfinished row instead.
                if is_in_progress:
                    _prev = db.query(WatchHistoryEntry).filter(
                        WatchHistoryEntry.user_id == user.id,
                        WatchHistoryEntry.plex_item_id == rating_key,
                        WatchHistoryEntry.completed == False,  # noqa: E712
                        # a Netflix play of the same film is its own viewing
                        func.coalesce(WatchHistoryEntry.source, "") != "netflix",
                    ).order_by(WatchHistoryEntry.viewed_at.desc()).first()
                    if _prev is not None and _prev.viewed_at != viewed_at:
                        existing.discard((user.id, rating_key, _prev.viewed_at))
                        _prev.viewed_at = viewed_at
                        _prev.view_offset_ms = int(view_offset_ms or 0)
                        _prev.completed = completed
                        existing.add(dedup_key)
                        skipped += 1
                        continue
                else:
                    # The mirror of the case above, which was missing: an item
                    # finished LATER arrives through the separate completed-items
                    # query, where none of the in-progress merge logic runs. The
                    # partial row stayed behind and the finished view was inserted
                    # next to it, so ONE viewing became TWO rows — read downstream
                    # as a replay ("Four replays already?" for a series with none).
                    # Promote the unfinished row instead of inserting beside it.
                    # Bounded: an abandonment from months ago is real history, not
                    # the first half of today's viewing.
                    _stale = db.query(WatchHistoryEntry).filter(
                        WatchHistoryEntry.user_id == user.id,
                        WatchHistoryEntry.plex_item_id == rating_key,
                        WatchHistoryEntry.completed == False,  # noqa: E712
                        func.coalesce(WatchHistoryEntry.source, "") != "netflix",
                        WatchHistoryEntry.viewed_at <= viewed_at,
                        WatchHistoryEntry.viewed_at >= viewed_at - timedelta(days=RESUME_WINDOW_DAYS),
                    ).order_by(WatchHistoryEntry.viewed_at.desc()).first()
                    if _stale is not None:
                        existing.discard((user.id, rating_key, _stale.viewed_at))
                        _stale.viewed_at = viewed_at
                        _stale.view_offset_ms = int(view_offset_ms) if view_offset_ms else None
                        _stale.completed = True
                        existing.add(dedup_key)
                        resumed += 1
                        continue

                if entry.get("_history_extra") and _refiled_elsewhere(db, user.id, viewed_at, entry):
                    # the reused-key pass moved this play to its own show
                    skipped += 1
                    continue

                genres_list = [g.get("tag", "") for g in (entry.get("Genre") or [])]
                genres_str = ",".join(g for g in genres_list if g)
                if not genres_str:
                    meta = metadata_cache.get(rating_key, {})
                    genres_str = ",".join(meta.get("genres", []))

                media_type = entry.get("_category", "other")
                series_title = entry.get("grandparentTitle")
                season = entry.get("parentIndex")
                episode_num = entry.get("index")
                # For episodes: use grandparentRatingKey to get Series-level IDs
                # Episode-level TMDB IDs are episode-specific and not usable for enrichment
                grandparent_key = entry.get("grandparentRatingKey")
                is_episode = media_type in ("show", "anime") and grandparent_key

                # For series/anime: prefer grandparent (series) IDs over episode IDs
                # Episode TMDB IDs like 4096836 are episode-specific, not series IDs
                if is_episode:
                    # Use cached series IDs if already resolved
                    from src.database.models import MediaIdentity as _MI
                    _series_mi = db.query(_MI).filter(
                        _MI.plex_rating_key == str(grandparent_key)
                    ).first()
                    if _series_mi:
                        tmdb_id    = _series_mi.tmdb_id
                        tvdb_id    = _series_mi.tvdb_id
                        anilist_id = _series_mi.anilist_id
                        anidb_id   = _series_mi.anidb_id
                        imdb_id    = _series_mi.imdb_id
                        mal_id     = _series_mi.mal_id
                    else:
                        # Series not yet resolved — store episode IDs, mark for resolution
                        tmdb_id    = None  # Don't store episode TMDB ID as series TMDB ID
                        tvdb_id    = entry.get("_tvdb_id")
                        imdb_id    = entry.get("_imdb_id")
                        anidb_id   = entry.get("_anidb_id")
                        anilist_id = entry.get("_anilist_id")
                        mal_id     = entry.get("_mal_id")
                else:
                    tmdb_id    = entry.get("_tmdb_id")
                    tvdb_id    = entry.get("_tvdb_id")
                    imdb_id    = entry.get("_imdb_id")
                    anidb_id   = entry.get("_anidb_id")
                    anilist_id = entry.get("_anilist_id")
                    mal_id     = entry.get("_mal_id")

                # Upsert MediaIdentity — store series key for episodes
                from src.database.models import MediaIdentity as _MI
                identity_key = str(grandparent_key) if is_episode else rating_key

                # Check local cache first to avoid repeated DB queries for same series
                _mi = local_mi_cache.get(identity_key)
                if not _mi:
                    _mi = db.query(_MI).filter(_MI.plex_rating_key == identity_key).first()
                    if not _mi:
                        _mi = _MI(
                            plex_rating_key=identity_key,
                            media_type=media_type,
                            title=series_title or entry.get("title") or "",
                            year=entry.get("year"),
                        )
                        db.add(_mi)
                    local_mi_cache[identity_key] = _mi
                if tmdb_id and str(tmdb_id).isdigit():       _mi.tmdb_id    = int(tmdb_id)
                if tvdb_id and str(tvdb_id).isdigit():       _mi.tvdb_id    = int(tvdb_id)
                if imdb_id:                                  _mi.imdb_id    = str(imdb_id)
                if anidb_id and str(anidb_id).isdigit():     _mi.anidb_id   = int(anidb_id)
                if anilist_id and str(anilist_id).isdigit(): _mi.anilist_id = int(anilist_id)
                if mal_id and str(mal_id).isdigit():         _mi.mal_id     = int(mal_id)

                db.add(WatchHistoryEntry(
                    user_id=user.id,
                    plex_user_id=entry_plex_account or str(user.plex_user_id),
                    plex_item_id=rating_key,
                    title=entry.get("title") or "",
                    media_type=media_type,
                    series_title=series_title,
                    season=int(season) if season else None,
                    episode=int(episode_num) if episode_num else None,
                    viewed_at=viewed_at,
                    duration_ms=int(duration_ms) if duration_ms else None,
                    view_offset_ms=int(view_offset_ms) if view_offset_ms else None,
                    completed=completed,
                    genres=genres_str,
                    tmdb_id=int(tmdb_id) if tmdb_id and str(tmdb_id).isdigit() else None,
                    # a track's album (Plex: the parent); NULL for video
                    album=((entry.get("parentTitle") or "")[:512] or None)
                    if media_type == "music" else None,
                    # Seen, but not when or for how long (wrapup_facts.a_play).
                    source="marked" if entry.get("_marked") else None,
                    player=player, platform=platform,
                ))
                near.setdefault((user.id, rating_key), []).append(int(viewed_at_ts))
                # Collect the hit for the watched-a-recommendation follow-up:
                # identity_key is already the SERIES-level ratingKey for episodes
                # — exactly what CachedRecommendation.plex_rating_key stores.
                # A play recovered from old history is not news to follow up.
                if not entry.get("_backfill") and not entry.get("_marked"):
                    new_play_hits.append({
                        "user_id": user.id,
                        "identity_key": identity_key,
                        "title": entry.get("title", ""),
                        "series_title": series_title,
                        "media_type": media_type,
                        "tmdb_id": int(tmdb_id) if tmdb_id and str(tmdb_id).isdigit() else None,
                        "viewed_at": viewed_at.isoformat() if viewed_at else None,
                    })
                existing.add(dedup_key)
                synced += 1
                # A first or backlog sync is 10^4-10^5 rows: one commit at the
                # end held SQLite's write lock for the whole flush, stalling
                # every other writer (2026-10-11 concurrency audit). Chunked
                # commits are safe to re-run: dedup reads the table, and the
                # watermark only moves after a complete sync.
                if synced % _WRITE_BATCH == 0:
                    db.commit()

            db.commit()

    await asyncio.to_thread(_write_entries)
    if member_backfill:
        await run_write(set_state, MEMBER_BACKFILL_KEY, "1")
    if owner_backfill and capture["complete"]:
        # Only a walk that reached the last page recovered the whole history;
        # a cut-short one is walked from the start again next sync.
        await run_write(set_state, OWNER_BACKFILL_KEY, "1")

    logger.info(
        "Plex sync done: %d new entries, %d skipped, %d resumed-view merges, "
        "%d events parked on admin (unattributed Plex accounts)",
        synced, skipped, resumed, unattributed,
    )

    if read_whole_done:
        import json as _json
        left = sorted(set(read_whole) - set(read_whole_done))
        await run_write(set_state, NEW_SECTIONS_KEY, _json.dumps(left))

    # Pass 82b: music-rating sweep. Runs after the play-history commit so the
    # rating sync is decoupled — a Plex hiccup during the rating fetch
    # doesn't lose any of the play data already persisted above. Best-effort:
    # logs failures, doesn't raise.
    try:
        def _admin_id_of() -> Optional[int]:
            with get_db_session() as _db:
                _admin = _db.query(User).filter(User.is_admin == True).first()  # noqa: E712
                return _admin.id if _admin else None

        _admin_id = await run_read(_admin_id_of)
        if _admin_id is not None:
            await _sync_music_ratings(plex_url, headers, lib_configs, _admin_id)
        else:
            logger.debug("[ratings] no admin user yet — skipping rating sweep")
    except Exception as e:
        logger.warning("[ratings] sweep failed: %s", e)

    # Plays filed under a key Plex has since given to another show. Best
    # effort, like the rating sweep (it logs and refiles nothing when Plex
    # cannot answer): the plays above are committed.
    from src.services.reused_keys import repair_reused_keys
    _refiled = await repair_reused_keys(plex_url, headers, session=get_db_session,
                                        client_cls=httpx.AsyncClient)
    if _refiled["moved"] or _refiled["unfiled"] or _refiled.get("dropped"):
        await run_write(set_datetime, "recs_invalidate_at", datetime.utcnow())

    _done_msg =f"Done: {synced} new entries, {skipped} skipped"
    if failed_sections:
        # Their plays were never fetched: keep the old watermark so the next
        # sync (the hourly cooldown reads the same stamp) asks for them again.
        if last_sync is not None:
            await run_write(set_datetime, "last_sync_at", last_sync)
        logger.warning("Plex sync: %s answered with an error — watermark kept at %s, "
                       "those plays are fetched next time",
                       ", ".join(failed_sections), last_sync)
        _done_msg += f" — {', '.join(failed_sections)} not fetched, retried next sync"
    else:
        await run_write(set_datetime, "last_sync_at", sync_started)
    if unattributed:
        _done_msg += f" ({unattributed} parked on admin — run Re-Attribution after the user logs in)"
    # No new play is an empty run for the History ("Done: 0 new entries,
    # 240 skipped"); a section that failed keeps it visible.
    task_monitor.done(_sync_task, _done_msg, noop=synced == 0 and not failed_sections)

    # Delegate taste vector recompute to taste_engine (canonical implementation)
    if synced > 0:
        # New watch data → invalidate downstream recommendation caches.
        await run_write(set_datetime, "recs_invalidate_at", datetime.utcnow())
        # Watched-a-recommendation detection: match the fresh rows against
        # each user's library-lane recs (feeds the follow-up trigger and the
        # all-sampled early refresh). Best-effort — never blocks the sync.
        try:
            await run_write(_process_rec_watch_hits, new_play_hits)
        except Exception as e:
            logger.warning("[rec-hits] processing failed: %s", e)
        if recompute_taste:
            from src.services.taste_engine import compute_all_taste_vectors

            def _active_ids() -> list:
                with get_db_session() as db:
                    active_users = db.query(User).filter(User.is_active == True).all()
                    return [u.id for u in active_users]

            user_ids = await run_read(_active_ids)
            for uid in user_ids:
                await compute_all_taste_vectors(uid)
        else:
            # The custodian's model queue does it (plex_followup): the taste
            # summary is a curator call, and the sync must not wait for the card.
            logger.info("Taste recompute handed to the custodian's model queue")
    else:
        logger.info("No new entries — skipping taste vector recompute")

    return {
        "synced": synced,
        "skipped": skipped,
        "resumed": resumed,
        "unattributed": unattributed,
        "total_fetched": len(all_entries),
        "skipped_sections": failed_sections,
    }


def _match_hits_to_recs(hits: list[dict], recs: list[dict]) -> list[dict]:
    """Pure matching core (testable without a DB): which of the fresh watch
    rows land on an active library-lane recommendation? Strongest key first:
    real Plex ratingKey (episode rows carry the SERIES key) → tmdb id →
    normalized title. "Watched into it" counts — completion is irrelevant."""
    from src.services.library_memory import normalize_title
    matched = []
    for hit in hits:
        for rec in recs:
            if rec.get("user_id") != hit.get("user_id"):
                continue
            if rec.get("plex_rating_key") and hit.get("identity_key") and \
                    str(rec["plex_rating_key"]) == str(hit["identity_key"]):
                pass
            elif rec.get("tmdb_id") and hit.get("tmdb_id") and \
                    rec["tmdb_id"] == hit["tmdb_id"]:
                pass
            elif normalize_title(rec.get("title") or "") and \
                    normalize_title(rec.get("title") or "") in (
                        normalize_title(hit.get("series_title") or ""),
                        normalize_title(hit.get("title") or "")):
                pass
            else:
                continue
            matched.append({"rec_id": rec.get("id"), "user_id": hit["user_id"],
                            "title": rec.get("title"),
                            "category": rec.get("category"),
                            "watched_at": hit.get("viewed_at")})
            break
    return matched


def _process_rec_watch_hits(hits: list[dict]) -> None:
    """Persist rec-watch matches for the follow-up trigger and fire the
    all-sampled early refresh. Title+category are COPIED into each stored hit
    so the follow-up survives the weekly cache regeneration deleting rows."""
    if not hits:
        return
    import json as _json
    from src.database.connection import get_db_session
    from src.database.models import CachedRecommendation
    from src.services.app_state import get_state, set_state
    from src.services.library_memory import seen_index, normalize_title

    user_ids = {h["user_id"] for h in hits}
    with get_db_session() as db:
        rec_rows = [{
            "id": r.id, "user_id": r.user_id, "title": r.title,
            "category": r.category, "tmdb_id": r.tmdb_id,
            "plex_rating_key": r.plex_rating_key,
        } for r in db.query(CachedRecommendation).filter(
            CachedRecommendation.user_id.in_(user_ids),
            CachedRecommendation.lane == "library").all()]
    if not rec_rows:
        return

    matches = _match_hits_to_recs(hits, rec_rows)
    if not matches:
        return

    from datetime import datetime as _dt, timedelta as _td
    cutoff = (_dt.utcnow() - _td(days=30)).isoformat()
    for uid in {m["user_id"] for m in matches}:
        key = f"rec_watch_hits:user_id={uid}"
        try:
            queue = _json.loads(get_state(key) or "[]")
            if not isinstance(queue, list):
                raise ValueError(f"not a list: {type(queue).__name__}")
        except Exception as e:
            # Rewriting from [] would drop up to 50 queued follow-ups; this
            # pass's hits are the smaller loss.
            logger.warning("[rec-hits] %s unreadable, left as is - %d new hit(s) "
                           "for user %d not queued: %s", key,
                           sum(1 for m in matches if m["user_id"] == uid), uid, e)
            continue
        known = {(q.get("title"), q.get("category")) for q in queue}
        for m in matches:
            if m["user_id"] == uid and (m["title"], m["category"]) not in known:
                queue.append({k: m[k] for k in
                              ("rec_id", "title", "category", "watched_at")})
        # prune: 30 days / 50 entries
        queue = [q for q in queue
                 if not q.get("watched_at") or q["watched_at"] >= cutoff][-50:]
        set_state(key, _json.dumps(queue))
        logger.info("[rec-hits] user %d: %d recommendation watch hit(s) queued",
                    uid, len([m for m in matches if m["user_id"] == uid]))

        # All-sampled check per category: every library-lane rec of this user
        # + category has now been watched into → clear both custodian stamps
        # so the next 30-min tick regenerates JUST this user (144h guard
        # shields the others) and re-pushes their playlist.
        for cat in {m["category"] for m in matches if m["user_id"] == uid}:
            cat_titles = {normalize_title(r["title"]) for r in rec_rows
                          if r["user_id"] == uid and r["category"] == cat}
            if not cat_titles:
                continue
            seen = seen_index(uid, cat)
            seen_titles = {normalize_title(t) for t in seen.get("titles", set())}
            hit_titles = {normalize_title(q["title"]) for q in queue
                          if q.get("category") == cat}
            if cat_titles <= (seen_titles | hit_titles):
                flags = get_state(f"recs_all_sampled:user_id={uid}") or ""
                if cat not in flags:
                    set_state(f"recs_all_sampled:user_id={uid}",
                              (flags + "," + cat).strip(","))
                set_state("job_last_run:custodian_recs", "")
                set_state("job_last_run:plex_rec_playlist", "")
                logger.info("[rec-hits] user %d sampled ALL %s recs — early "
                            "refresh scheduled (next custodian tick)", uid, cat)


# ─────────────────────────────────────────────────────────────────────────────
# ADMIN ACTIONS — re-attribute existing watch history + drop orphan rows
# ─────────────────────────────────────────────────────────────────────────────

# ── Household members' plays ─────────────────────────────────────────────────
#
# /library/sections/{key}/all?viewCount>>0 answers for the TOKEN's account: the
# admin's. A title only a household member watched never shows up there, so
# none of their plays reached watch_history (2026-10-21: 27 plays of one member
# since January, 14 of them "Free Rein", which the judge then proposed to CUT
# as unwatched - the household floor had nothing to go on). Their plays come
# from /status/sessions/history/all, filtered per account, instead.
MEMBER_BACKFILL_KEY = "member_history_backfilled"


# ── The owner's own plays ────────────────────────────────────────────────────
#
# The section listing carries ONE timestamp per item, lastViewedAt. Two plays
# of a film between two syncs became one row, and the owner's history from
# before the first sync was one row per item ever watched — rewatches, comfort
# titles, streaks and every "same span before" baseline were measured on that.
# Each finished view is its own event in /status/sessions/history/all
# (accountID 1 is the server owner). The sync already walks it to attribute
# plays; it now also keeps the owner's events the listing does not carry. The
# first sync after this change walks the whole history once.
OWNER_BACKFILL_KEY = "owner_history_backfilled"
# Libraries mapped after the first sync (Settings -> Plex libraries): the
# incremental sync asked them only for plays since its last run, so a
# library followed later never got its past (2026-11-14: Music was never
# mapped on the owner's install, and mapping it now would have brought only
# tonight's plays). Their keys wait here until one sync has read them whole;
# the history walks start from the beginning again with them (follow_libraries).
NEW_SECTIONS_KEY = "plex_sections_to_read_whole"


def _new_sections() -> set:
    import json
    try:
        return set(json.loads(get_state(NEW_SECTIONS_KEY) or "[]"))
    except (TypeError, ValueError):
        return set()


def follow_libraries(section_keys: list) -> None:
    """Libraries just mapped to a category: the next sync reads their whole
    listing, and the owner's and members' history walks start from the
    beginning once more, so their past plays arrive. The plays already
    stored are matched and skipped, nothing is stored twice."""
    import json
    if not section_keys:
        return
    pending = _new_sections() | {str(k) for k in section_keys}
    set_state(NEW_SECTIONS_KEY, json.dumps(sorted(pending)))
    set_state(OWNER_BACKFILL_KEY, "0")
    set_state(MEMBER_BACKFILL_KEY, "0")
    logger.info("[sync] newly followed libraries %s: the next sync reads their whole history",
                sorted(section_keys))
# "Mark as played" in Plex sets lastViewedAt (and viewCount) for every item it
# touches to the same second and writes no history event. Nobody finishes
# three episodes in one second: on the real server whole seasons sat on one
# second (12 anime episodes on 2026-10-23 22:49:45, 86 show episodes on
# 2024-12-10), and each was read as a fresh viewing, a rewatch where the real
# plays were stored months before.
_MARKED_MIN = 3


def _song_key(artist, title) -> tuple:
    return ((artist or "").strip().lower(), (title or "").strip().lower())


def drop_music_copies(items: list) -> int:
    """One song played, every copy of it marked: Plex gives each copy of a
    track in the library (the album, the remaster, a compilation) the same
    lastViewedAt second, while its history holds one play. The owner's
    first music read stored 962 such copies (2026-11-15: "Lovely Day" three
    times at 00:46:51). Keep one per song and second - the one Plex knows
    a genre for - and drop the others from ``items``; returns how many."""
    groups: dict = {}
    for it in items:
        ts = it.get("lastViewedAt")
        if ts and not it.get("_in_progress"):
            key = (*_song_key(it.get("grandparentTitle"), it.get("title")), int(ts))
            groups.setdefault(key, []).append(it)
    drop = set()
    for group in groups.values():
        if len(group) > 1:
            keep = next((it for it in group if it.get("Genre")), group[0])
            drop.update(id(it) for it in group if it is not keep)
    if drop:
        items[:] = [it for it in items if id(it) not in drop]
    return len(drop)


def _same_play_s(entry: dict) -> int:
    """How far apart the listing's and the history's stamp of ONE play may
    lie. Plex truncates seconds for video; for a song the two stamps are the
    start and the end of it (147 s apart for a 4-minute track, measured on
    the owner's server), so the window is the song's length."""
    if entry.get("type") == "track" or entry.get("_category") == "music":
        # a history event carries no length: a song's typical one
        return max(_SAME_PLAY_S, int(entry.get("duration") or 360_000) // 1000)
    return _SAME_PLAY_S


def mark_bulk_marked(items: list) -> int:
    """Flag the listed items whose lastViewedAt they share with at least
    ``_MARKED_MIN - 1`` others of the same library (``_marked``)."""
    seconds: dict = {}
    for it in items:
        ts = it.get("lastViewedAt")
        if ts and not it.get("_in_progress"):
            seconds.setdefault(int(ts), []).append(it)
    n = 0
    for group in seconds.values():
        if len(group) >= _MARKED_MIN:
            for it in group:
                it["_marked"] = True
            n += len(group)
    return n
_HISTORY_EVENT_KEYS = ("ratingKey", "viewedAt", "type", "title", "grandparentTitle",
                       "grandparentKey", "parentIndex", "index", "librarySectionID",
                       "parentTitle", "deviceID")
# Plex sometimes truncates seconds between the section listing and the history.
_SAME_PLAY_S = 90
async def fetch_players(plex_url: str, headers: dict) -> dict:
    """{device id: (name, platform)} from Plex's /devices: "iPhone" / "iOS",
    "Chromecast Google TV" / "Android". {} when Plex does not answer."""
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=30) as client:
            r = await client.get(f"{plex_url}/devices", headers={**headers, "Accept": "application/json"})
        if r.status_code != 200:
            return {}
        devs = (r.json().get("MediaContainer") or {}).get("Device") or []
        return {int(d["id"]): ((d.get("name") or "")[:64] or None, (d.get("platform") or "")[:64] or None)
                for d in devs if str(d.get("id", "")).isdigit()}
    except Exception as e:  # noqa: BLE001 - a play without its player is still a play
        logger.debug("Plex devices not read: %s", e)
        return {}


def player_of(device_id, rating_key: str, ts: int, play_devices: dict, players: dict) -> tuple:
    """(player name, platform) of one play: its own history event's device,
    else the event of the same item within 90 s (a listed play)."""
    if device_id is None:
        near = [(abs(t - ts), d) for t, d in play_devices.get(str(rating_key), ()) if abs(t - ts) <= _SAME_PLAY_S]
        device_id = min(near)[1] if near else None
    try:
        return players.get(int(device_id), (None, None)) if device_id is not None else (None, None)
    except (TypeError, ValueError):
        return None, None


_LISTING_ONLY_KEYS = ("_in_progress", "viewOffset", "lastViewedAt", "viewedAt", "_account_id", "_marked")


def _same_item(event: dict, listed: dict) -> bool:
    """False when a play event's own title names another item than the one
    the listing has under its key; a missing or placeholder title is no
    evidence either way."""
    from src.services.reused_keys import real_title
    mine, now = real_title(event.get("title")), real_title(listed.get("title"))
    return not mine or not now or mine == now


def _refiled_elsewhere(db, user_id: int, viewed_at: datetime, entry: dict) -> bool:
    """True when this episode play is stored under another key already: the
    reused-key pass (services/reused_keys) moved it off the key its history
    event still names. Inserting it again stacked one copy per sync on the
    show it was moved to. Same user, same moment, same season, episode and
    real title is the same play."""
    if entry.get("_category") not in ("show", "anime") or entry.get("index") is None:
        return False
    from src.services.reused_keys import real_title
    want = real_title(entry.get("title"))
    if not want:
        return False
    season = int(entry["parentIndex"]) if entry.get("parentIndex") else None
    rows = db.query(WatchHistoryEntry.title, WatchHistoryEntry.season).filter(
        WatchHistoryEntry.user_id == user_id,
        WatchHistoryEntry.viewed_at == viewed_at,
        WatchHistoryEntry.episode == int(entry["index"]),
        WatchHistoryEntry.media_type.in_(("show", "anime")),
    ).execution_options(include_orphaned=True).all()
    return any(real_title(t) == want and (s or 1) == (season or 1) for t, s in rows)


def _owner_history_entries(events: list, lib_configs: dict, listing: list,
                           backfill_before: Optional[int] = None) -> list:
    """The owner's play events (tuples in ``_HISTORY_EVENT_KEYS`` order) as
    sync entries, minus those the listing already carries (same ratingKey
    within 90 s). An event of an item the listing has borrows that entry's
    metadata — genres, duration, ids — which the history does not hold.
    Events older than ``backfill_before`` are marked ``_backfill``:
    recovered history, not news."""
    listed: dict = {}
    songs: dict = {}
    for e in listing:
        ts = e.get("lastViewedAt") or e.get("viewedAt")
        if e.get("ratingKey") and ts:
            listed.setdefault(str(e["ratingKey"]), []).append((int(ts), e))
            if e.get("_category") == "music":
                songs.setdefault(_song_key(e.get("grandparentTitle"), e.get("title")), []).append((int(ts), e))
    out: list = []
    for ev in events:
        base = _member_entry(dict(zip(_HISTORY_EVENT_KEYS, ev)), lib_configs, 1)
        if base is None:
            continue
        vts = base["viewedAt"]
        same = listed.get(base["ratingKey"], ())
        if any(abs(t - vts) <= _same_play_s(e) for t, e in same):
            continue
        if base["_category"] == "music" and any(
                abs(t - vts) <= _same_play_s(e)
                for t, e in songs.get(_song_key(base.get("grandparentTitle"), base.get("title")), ())):
            continue        # the play of another copy of this song, already listed
        # The listing describes what the key holds TODAY. Plex hands a deleted
        # item's key to the next one added (services/reused_keys): an event
        # whose own title is another episode's was not a play of this item.
        if same and _same_item(base, same[0][1]):
            entry = {k: v for k, v in same[0][1].items() if k not in _LISTING_ONLY_KEYS}
            entry.update(lastViewedAt=vts, viewedAt=vts)
        else:
            entry = {k: v for k, v in base.items() if k != "_account_id"}
            if same:
                # its show name is the key's new owner's, never its own
                entry["grandparentTitle"] = None
        entry["_history_extra"] = True
        if backfill_before is not None and vts < backfill_before:
            entry["_backfill"] = True
        out.append(entry)
    return out


def _mark_partial_rewatches(entries: list, history_by_rk: dict) -> int:
    """A watched item the listing returns with a resume point, and with no
    finished view in the history at its lastViewedAt, is a rewatch in
    progress — not one more completion. It takes the in-progress path: real
    offset, the unfinished row advanced, promoted once it is finished. Only
    meaningful when the history walk covered the window (the caller checks)."""
    n = 0
    for e in entries:
        if e.get("_in_progress") or not e.get("viewOffset"):
            continue
        rk, ts = str(e.get("ratingKey") or ""), e.get("lastViewedAt")
        if not rk or not ts:
            continue
        if any(abs(v - int(ts)) <= _SAME_PLAY_S for v, _ in history_by_rk.get(rk, ())):
            continue
        e["_in_progress"] = True
        n += 1
    return n


def drop_switch_marks(entries: list, raw: Optional[str]) -> int:
    """Remove the played marks the media server switch set on the way back
    from Jellyfin (rebind._sync_to_plex): each one moves the item's
    lastViewedAt to the moment of the switch, which read as a new viewing
    next to the Jellyfin play the switch carried over. ``raw`` is the
    switch's note: its keys and when it marked them."""
    try:
        note = json.loads(raw) if raw else None
        keys, lo, hi = set(note["keys"]), float(note["from"]) - 60, float(note["to"]) + 60
    except (ValueError, TypeError, KeyError):
        return 0
    keep = [e for e in entries if not (str(e.get("ratingKey") or "") in keys
                                       and lo <= float(e.get("lastViewedAt") or 0) <= hi)]
    n = len(entries) - len(keep)
    entries[:] = keep
    return n


def mark_unwitnessed(entries: list, history_by_rk: dict) -> int:
    """A finished video item whose lastViewedAt matches no play event in the
    history was marked as played in Plex, not watched to the end: a viewing
    writes an event, a mark does not. Marks made one after another land
    seconds apart and slip past mark_bulk_marked's one-second rule (2026-10-30:
    53 such plays on the owner's server, runs of them read as binges). They
    are flagged ``_marked`` like a bulk mark. Only meaningful when the history
    walk covered the window (the caller checks)."""
    n = 0
    for e in entries:
        if (e.get("_marked") or e.get("_in_progress") or e.get("_history_extra")
                or e.get("_category") not in ("movie", "show", "anime")):
            continue
        rk, ts = str(e.get("ratingKey") or ""), e.get("lastViewedAt")
        if not rk or not ts:
            continue
        if any(abs(v - int(ts)) <= _SAME_PLAY_S for v, _ in history_by_rk.get(rk, ())):
            continue
        e["_marked"] = True
        n += 1
    return n


def _member_entry(ev: dict, lib_configs: dict, account_id: int) -> Optional[dict]:
    """One history event as a sync entry (the shape the section listing
    yields), or None for a library Curatarr does not follow."""
    rk, vts = ev.get("ratingKey"), ev.get("viewedAt")
    if not rk or vts is None:
        return None
    sec = lib_configs.get(str(ev.get("librarySectionID", "")))
    if not sec or sec[0] == "ignore":
        return None
    gp = str(ev.get("grandparentKey") or "")
    return {
        "ratingKey": str(rk),
        "lastViewedAt": int(vts),
        "viewedAt": int(vts),
        # Plex sends "title": null for a play whose item is gone.
        "title": ev.get("title") or "",
        "grandparentTitle": ev.get("grandparentTitle"),
        "parentTitle": ev.get("parentTitle"),
        "parentIndex": ev.get("parentIndex"),
        "index": ev.get("index"),
        "grandparentRatingKey": gp.rsplit("/", 1)[-1] if gp else None,
        "type": ev.get("type"),
        "_category": sec[0],
        "_library_title": sec[2],
        "_account_id": int(account_id),
        "_device_id": ev.get("deviceID"),
    }


async def _member_history_entries(plex_url: str, headers: dict, lib_configs: dict,
                                  last_sync_ts: Optional[int],
                                  section_entries: list) -> tuple[list, bool]:
    """(entries, backfilled): the plays of every non-admin Curatarr user's Plex
    account since the last sync, or their whole history on the first run
    (``backfilled`` True then, so the caller records it). A play the section
    listing already carries (same ratingKey within 90 s) is left to it."""
    def _members() -> list:
        with get_db_session() as db:
            return [(str(u.plex_user_id or ""), (u.plex_username or "").lower())
                    for u in db.query(User).filter(User.is_admin == False).all()]  # noqa: E712

    members = await run_read(_members)
    if not members:
        return [], False
    backfill = (await run_read(get_state, MEMBER_BACKFILL_KEY)) != "1"
    since = None if backfill else last_sync_ts

    jheaders = {**headers, "Accept": "application/json"}
    account_ids: set = {pid for pid, _ in members if pid.isdigit() and pid != "1"}
    names = {name for _, name in members if name}
    async with httpx.AsyncClient(verify=tls_context(), timeout=30) as client:
        r = await client.get(f"{plex_url}/accounts", headers=jheaders)
        if r.status_code == 200:
            accs = (r.json().get("MediaContainer", {}) or {}).get("Account") or []
            for a in accs if isinstance(accs, list) else [accs]:
                aid = str(a.get("id", ""))
                if aid != "1" and (a.get("name") or "").strip().lower() in names:
                    account_ids.add(aid)

        listed: dict = {}
        for e in section_entries:
            ts = e.get("lastViewedAt") or e.get("viewedAt")
            if e.get("ratingKey") and ts:
                listed.setdefault(str(e["ratingKey"]), []).append(int(ts))

        out: list = []
        for aid in sorted(account_ids):
            start = 0
            while True:
                params = {"accountID": aid, "sort": "viewedAt:desc"}
                if since:
                    params["viewedAt>>"] = str(since - 60)
                r = await client.get(
                    f"{plex_url}/status/sessions/history/all",
                    headers={**jheaders, "X-Plex-Container-Start": str(start),
                             "X-Plex-Container-Size": "500"},
                    params=params)
                if r.status_code != 200:
                    raise RuntimeError(f"history of account {aid}: HTTP {r.status_code}")
                items = (r.json().get("MediaContainer", {}) or {}).get("Metadata") or []
                for ev in items:
                    if str(ev.get("accountID", aid)) != aid:
                        continue        # a server that ignores the filter
                    entry = _member_entry(ev, lib_configs, int(aid))
                    if entry is None:
                        continue
                    if any(abs(t - entry["viewedAt"]) <= 90
                           for t in listed.get(entry["ratingKey"], ())):
                        continue
                    out.append(entry)
                if len(items) < 500:
                    break
                start += 500
    logger.info("Plex sync: %d household-member play(s) from %d account(s)%s",
                len(out), len(account_ids), " (first full backfill)" if backfill else "")
    return out, backfill


async def _fetch_plex_history_lookup(
    plex_url: str,
    headers: dict,
    since_ts: Optional[int] = None,
    capture: Optional[dict] = None,
) -> tuple[dict, dict]:
    """Fetch /status/sessions/history/all and build accountID lookups.

    Returns ``(exact_lookup, by_rating_key)`` where:
      - ``exact_lookup[(rating_key, viewedAt_seconds)] = accountID``
      - ``by_rating_key[rating_key] = [(viewedAt, accountID), ...]``  (for
        fuzzy fallback within ±90s).
    Paginated: walks the full history via ``X-Plex-Container-Start`` /
    ``X-Plex-Container-Size`` headers. Without this, Plex returns only
    a default-size container (~100 events) which is useless for libraries
    with hundreds of thousands of plays.

    ``since_ts`` (Unix seconds, optional): pass to limit the walk to events
    on or after that timestamp via the ``viewedAt>>`` query param. Used by
    incremental sync; re-attribution passes None to walk the full history.

    ``capture`` (optional dict): the owner's own play events (accountID 1)
    are appended to ``capture["events"]``, and ``capture["complete"]`` is
    set once the walk reached the last page — a walk cut short by an HTTP
    error or the safety cap leaves it False.
    """
    exact: dict[tuple[str, int], int] = {}
    by_rk: dict[str, list[tuple[int, int]]] = {}
    PAGE_SIZE = 1000
    SAFETY_CAP = 5_000_000  # absolute hard limit so we can't infinite-loop
    start = 0
    total_seen = 0
    pages = 0
    async with httpx.AsyncClient(verify=tls_context(), timeout=60) as client:
        while True:
            page_headers = {
                **headers,
                "Accept": "application/json",
                "X-Plex-Container-Start": str(start),
                "X-Plex-Container-Size": str(PAGE_SIZE),
            }
            params = {"sort": "viewedAt:desc"}
            if since_ts:
                params["viewedAt>>"] = str(since_ts - 60)
            r = await client.get(
                f"{plex_url}/status/sessions/history/all",
                headers=page_headers,
                params=params,
            )
            if r.status_code != 200:
                logger.warning(
                    "Plex history fetch: HTTP %s at start=%d (after %d events)",
                    r.status_code, start, total_seen,
                )
                break
            mc = r.json().get("MediaContainer", {}) or {}
            items = mc.get("Metadata", []) or []
            if capture is not None:   # the sync's own walk: the onboarding shows it
                _progress("history", total_seen + len(items), int(mc.get("totalSize") or 0))
            if not items:
                if capture is not None:
                    capture["complete"] = True
                break
            for h in items:
                rk = str(h.get("ratingKey", ""))
                vts = h.get("viewedAt")
                acc_id = h.get("accountID")
                if not rk or vts is None or acc_id is None:
                    continue
                vts = int(vts)
                acc_id = int(acc_id)
                exact[(rk, vts)] = acc_id
                by_rk.setdefault(rk, []).append((vts, acc_id))
                if capture is not None and h.get("deviceID") is not None:
                    # The player of every play, any account: the listing has none.
                    capture.setdefault("devices", {}).setdefault(rk, []).append((vts, h["deviceID"]))
                if capture is not None and acc_id == 1:
                    # A tuple, not a dict: a first walk can hold 10^5 events.
                    capture.setdefault("events", []).append(
                        tuple(h.get(k) for k in _HISTORY_EVENT_KEYS))
            page_count = len(items)
            total_seen += page_count
            pages += 1
            # Last page reached: server returned fewer than we asked for.
            if page_count < PAGE_SIZE:
                if capture is not None:
                    capture["complete"] = True
                break
            if total_seen >= SAFETY_CAP:
                logger.warning(
                    "Plex history fetch: safety cap %d reached, stopping pagination",
                    SAFETY_CAP,
                )
                break
            start += page_count
    logger.info(
        "Plex history fetch: %d play events across %d pages → %d unique (rk, viewedAt) buckets",
        total_seen, pages, len(exact),
    )
    return exact, by_rk


async def _fetch_account_to_user_map(plex_url: str, headers: dict, users: list) -> dict:
    """Fetch /accounts and resolve to local DB User objects keyed by accountID-as-str.

    accountID="1" always maps to the admin (server owner). Other rows match
    by case-insensitive Plex username.
    """
    admin_user = next((u for u in users if u.is_admin), users[0] if users else None)
    out: dict[str, "User"] = {}
    if not admin_user:
        return out
    out["1"] = admin_user
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=10) as client:
            r = await client.get(
                f"{plex_url}/accounts",
                headers={**headers, "Accept": "application/json"},
            )
        if r.status_code != 200:
            return out
        accounts = (
            r.json().get("MediaContainer", {}).get("Account")
            or r.json().get("MediaContainer", {}).get("Accounts")
            or []
        )
        if isinstance(accounts, dict):
            accounts = [accounts]
        for acc in accounts:
            local_id = str(acc.get("id", ""))
            name = (acc.get("name") or acc.get("title") or "").strip()
            if not local_id or local_id == "1" or not name:
                continue
            matched = next(
                (u for u in users if (u.plex_username or "").lower() == name.lower()),
                None,
            )
            if matched:
                out[local_id] = matched
    except Exception as e:
        logger.warning("Re-attribution: /accounts fetch failed: %s", e)
    return out


async def import_plex_history_for_user(user_id: int) -> dict:
    """Pull a user's OWN Plex watch history (by their Plex account) into
    local watch_history rows.

    Unlike ``sync_plex_history`` (which walks the whole server keyed on the
    current library) and ``reattribute_watch_history`` (which only re-labels
    rows that already exist locally), this targets ONE user and is built for
    auto-onboarding a freshly-arrived second account:

      1. Resolve the user's Plex accountID by matching their ``plex_username``
         against ``/accounts``.
      2. Pull their play events from ``/status/sessions/history/all?accountID=``
         (paginated). These events carry the title/series/season/episode but —
         for plays in an old, since-removed library section — NO ``ratingKey``.
      3. Resolve each title against the shared ``enrichment_status`` knowledge
         base to get a canonical key + category. This works even for titles the
         admin never watched (ARR-library items enriched as ``sonarr:``/
         ``radarr:`` keys), and the key matches what the taste engine looks the
         enrichment up under, so a taste vector can actually be built.
      4. Insert one row per play event (real ``viewedAt``) so the taste
         engine's per-category play-count weighting is preserved.

    Idempotent: re-running skips rows it already inserted (by key + viewed_at).
    Best-effort; returns a summary dict.
    """
    from collections import defaultdict
    from src.database.models import WatchHistoryEntry, EnrichmentStatus, User

    plex_url = settings.effective_plex_url
    plex_token = settings.effective_plex_token
    if not plex_url or not plex_token:
        return {"error": "Plex not configured"}
    headers = plex_headers(plex_token)

    def _load_user() -> Optional[tuple]:
        with get_db_session() as db:
            user = db.query(User).filter(User.id == user_id).first()
            if not user:
                return None
            return (user.plex_username or "").strip(), bool(user.is_admin)

    found = await run_read(_load_user)
    if found is None:
        return {"error": "user not found"}
    username, is_admin = found
    # The admin (server owner) is the data source; their plays are synced the
    # normal way. Don't import "their" account history on top of it.
    if is_admin or not username:
        return {"imported": 0, "reason": "admin or no username"}

    # 1. Resolve accountID from /accounts by username (case-insensitive).
    account_id = None
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            r = await client.get(f"{plex_url}/accounts", headers=headers)
        accounts = r.json().get("MediaContainer", {}).get("Account") or []
        if isinstance(accounts, dict):
            accounts = [accounts]
        for a in accounts:
            nm = (a.get("name") or a.get("title") or "").strip()
            if nm and nm.lower() == username.lower():
                account_id = str(a.get("id"))
                break
    except Exception as e:
        logger.warning("[history-import] /accounts failed for user %s: %s", user_id, e)
        return {"error": "accounts fetch failed"}
    if not account_id:
        logger.info("[history-import] no Plex account matches %r — nothing to import", username)
        return {"imported": 0, "reason": "no matching plex account"}

    # 2. Pull the user's play events (paginated, filtered to their account).
    events: list = []
    start = 0
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=30) as client:
            while True:
                ph = {**headers, "X-Plex-Container-Start": str(start),
                      "X-Plex-Container-Size": "1000"}
                r = await client.get(
                    f"{plex_url}/status/sessions/history/all",
                    headers=ph, params={"accountID": account_id},
                )
                items = r.json().get("MediaContainer", {}).get("Metadata") or []
                if not items:
                    break
                events.extend(items)
                if len(items) < 1000:
                    break
                start += 1000
                if start > 200_000:
                    break
    except Exception as e:
        logger.warning("[history-import] history fetch failed for user %s: %s", user_id, e)
        return {"error": "history fetch failed"}
    if not events:
        return {"imported": 0, "reason": "no plex history events", "account_id": account_id}

    def _canon(m: dict) -> tuple:
        is_ep = m.get("type") == "episode"
        t = ((m.get("grandparentTitle") if is_ep else m.get("title")) or "").strip()
        return t, is_ep

    # 3. Resolve each distinct title -> (key, category) via enrichment_status.
    #    Prefer a row that already has a vector and whose category matches the
    #    play kind (episode -> anime/show, movie -> movie).
    resolved: dict = {}
    unresolved: list = []

    def _resolve() -> None:
        with get_db_session() as db:
            titles = {}
            for m in events:
                t, is_ep = _canon(m)
                if t:
                    titles[t] = is_ep
            for t, is_ep in titles.items():
                rows = db.query(EnrichmentStatus).filter(EnrichmentStatus.title == t).all()
                cands = [r for r in rows if (r.vector_ready or r.enriched) and r.plex_rating_key]
                if not cands:
                    unresolved.append(t)
                    continue
                want = ("anime", "show") if is_ep else ("movie",)
                pick = next((r for r in cands if r.media_category in want), cands[0])
                resolved[t] = (pick.plex_rating_key, pick.media_category)

    await run_read(_resolve)

    # 4. Insert one row per play event (real viewedAt). Dedupe on re-run.
    imported = 0
    by_cat: dict = defaultdict(int)

    def _insert() -> None:
        nonlocal imported
        with get_db_session() as db:
            existing = {
                (w.plex_item_id, w.viewed_at)
                for w in db.query(WatchHistoryEntry.plex_item_id, WatchHistoryEntry.viewed_at)
                           .filter(WatchHistoryEntry.user_id == user_id).all()
            }
            for m in events:
                t, is_ep = _canon(m)
                if t not in resolved:
                    continue
                key, cat = resolved[t]
                va = m.get("viewedAt")
                vt = datetime.utcfromtimestamp(int(va)) if va else None
                if (key, vt) in existing:
                    continue
                db.add(WatchHistoryEntry(
                    user_id=user_id,
                    plex_user_id=account_id,
                    plex_item_id=key,
                    title=(m.get("title") or t),
                    media_type=cat,
                    series_title=t if is_ep else None,
                    season=m.get("parentIndex"),
                    episode=m.get("index"),
                    viewed_at=vt,
                    completed=1,
                    source=None,
                ))
                existing.add((key, vt))
                imported += 1
                by_cat[cat] += 1
            db.commit()

    await run_write(_insert)

    logger.info("[history-import] user %s (acct %s): imported %d rows %s, %d titles unresolved",
                user_id, account_id, imported, dict(by_cat), len(unresolved))
    return {
        "imported": imported,
        "by_category": dict(by_cat),
        "unresolved": unresolved,
        "account_id": account_id,
    }


# Rows per write transaction in re-attribution: short enough that a loop-side
# writer never waits on it for long, large enough to stay a handful of commits.
_REATTRIBUTE_CHUNK = 2000


async def reattribute_watch_history() -> dict:
    """Admin action: re-pull Plex history and fix user attribution on existing rows.

    For every WatchHistoryEntry whose plex_item_id is a numeric Plex
    ratingKey, look up the play in /status/sessions/history/all by
    (ratingKey, viewedAt±90s) and read the real accountID. If that
    accountID resolves to a User who has logged in via Plex OAuth,
    update the row's ``user_id`` and ``plex_user_id``. Spotify entries
    (``plex_item_id`` starts with ``spotify:``) are skipped — they have
    no Plex history row.

    Idempotent. Safe to run repeatedly.
    """
    from src.services.media_server import active_kind
    if active_kind() == "jellyfin":
        # Jellyfin plays are filed under their own user from the start (the
        # session's and the poll's UserId): nothing waits on the admin.
        return {"skipped": True, "updated": 0, "unchanged": 0, "unattributable": 0,
                "total_examined": 0,
                "reason": "Jellyfin files every play under its own user - nothing to re-attribute"}
    plex_url = settings.effective_plex_url
    plex_token = settings.effective_plex_token
    if not plex_url or not plex_token:
        return {"error": "Plex not configured"}

    headers = plex_headers(plex_token)

    exact, by_rk = await _fetch_plex_history_lookup(plex_url, headers)

    # Diagnostics: total Plex play events seen + how many distinct ratingKeys
    # they cover. Surfaced in the response so the UI can show the user
    # exactly what Plex returned.
    plex_events_total = sum(len(v) for v in by_rk.values())
    plex_unique_rks = len(by_rk)

    # Sample a few unattributable rows for the response (helps diagnose
    # whether watch_history was imported from outside Plex).
    unattributable_samples: list[dict] = []

    # No session across the network call, and no ORM walk on the loop. The
    # session used to stay open across the /accounts fetch, then load EVERY
    # non-Spotify WatchHistoryEntry as an ORM object and mutate them all in
    # one transaction on the event loop (2026-10-11 concurrency audit, Med).
    # Now: a user snapshot, the account map, then a column-only scan and
    # PK-bulk updates in short write transactions on worker threads.
    from types import SimpleNamespace
    from sqlalchemy import or_, update as _update
    from src.database.connection import write_session
    from src.database.runner import run_read, run_write

    def _snapshot_users() -> list:
        with get_db_session() as db:
            return [SimpleNamespace(id=u.id, is_admin=u.is_admin,
                                    plex_username=u.plex_username)
                    for u in db.query(User).all()]

    users = await run_read(_snapshot_users)
    if not users:
        return {"error": "No users in DB"}
    account_to_user = await _fetch_account_to_user_map(plex_url, headers, users)

    def _scan() -> list:
        # Filter out anything that originated from Spotify, even if
        # music_matcher later linked it to a Plex music ratingKey: those
        # plays happened on Spotify, not Plex, so they have no entry in
        # /status/sessions/history/all and their per-track viewed_at can't
        # be cross-referenced. Excluding spotify-prefixed pids alone misses
        # ~150k matched-into-Plex rows.
        W = WatchHistoryEntry
        with get_db_session() as db:
            return db.query(W.id, W.plex_item_id, W.viewed_at, W.user_id,
                            W.plex_user_id, W.title).filter(
                # Netflix plays (netflix_import) were never Plex events either
                or_(W.source.is_(None), W.source.notin_(("spotify", "netflix"))),
                ~W.plex_item_id.like("spotify:%"),
            ).all()

    rows = await run_read(_scan)

    updated = 0
    unchanged = 0
    unattributable = 0
    changes: list[dict] = []

    # How many of our local watch_history ratingKeys does Plex even know about?
    local_rks = {r.plex_item_id for r in rows if r.plex_item_id}
    rks_in_plex_history = len(local_rks & by_rk.keys())
    rks_missing_from_plex = len(local_rks - by_rk.keys())

    for row in rows:
        rk = row.plex_item_id
        if not rk:
            continue
        vts = calendar.timegm(row.viewed_at.utctimetuple()) if row.viewed_at else None

        # Find accountID — exact match preferred, fuzzy ±90s as fallback
        acc_id = None
        if vts is not None:
            acc_id = exact.get((rk, vts))
            if acc_id is None:
                candidates = by_rk.get(rk) or []
                if candidates:
                    best = min(candidates, key=lambda c: abs(c[0] - vts))
                    if abs(best[0] - vts) <= 90:
                        acc_id = best[1]

        if acc_id is None:
            unattributable += 1
            if len(unattributable_samples) < 5:
                unattributable_samples.append({
                    "plex_item_id": rk,
                    "viewed_at": row.viewed_at.isoformat() if row.viewed_at else None,
                    "title": (row.title or "")[:80],
                    "rk_in_plex_history": rk in by_rk,
                })
            continue

        target_user = account_to_user.get(str(acc_id))
        # Account exists on the Plex server but no Curatarr user has logged
        # in for it yet: update plex_user_id so we can find the row again
        # later, but leave user_id parked on whoever owns it now.
        new_uid = target_user.id if target_user is not None else row.user_id
        if row.user_id != new_uid or row.plex_user_id != str(acc_id):
            # Both columns in every dict: one statement shape for the batch.
            changes.append({"id": row.id, "user_id": new_uid,
                            "plex_user_id": str(acc_id)})
            updated += 1
        else:
            unchanged += 1

    def _apply(chunk: list) -> None:
        with write_session() as db:              # lock held for one chunk
            db.execute(_update(WatchHistoryEntry), chunk)

    for i in range(0, len(changes), _REATTRIBUTE_CHUNK):
        await run_write(_apply, changes[i:i + _REATTRIBUTE_CHUNK])

    # Re-attribution shifts which user owns which entries → invalidate cached
    # recommendations across the board so the next read regenerates against
    # the corrected taste data.
    await run_write(set_datetime, "recs_invalidate_at", datetime.utcnow())

    logger.info(
        "Re-attribution done: %d updated, %d unchanged, %d unattributable | "
        "Plex returned %d events across %d ratingKeys; "
        "%d local rks present in Plex history, %d missing",
        updated, unchanged, unattributable,
        plex_events_total, plex_unique_rks,
        rks_in_plex_history, rks_missing_from_plex,
    )
    return {
        "updated": updated,
        "unchanged": unchanged,
        "unattributable": unattributable,
        "total_examined": updated + unchanged + unattributable,
        # Diagnostics
        "plex_history_events": plex_events_total,
        "plex_history_rating_keys": plex_unique_rks,
        "local_rks_in_plex_history": rks_in_plex_history,
        "local_rks_missing_from_plex_history": rks_missing_from_plex,
        "unattributable_samples": unattributable_samples,
    }


# The item type watch history stores per library: episodes for shows, tracks
# for music. A bare /all lists the TOP level (shows, artists), whose keys never
# match a history row — read that way every TV/anime/music play is "orphaned".
_HISTORY_TYPE_BY_SECTION = {"movie": "1", "show": "4", "artist": "10"}
_HISTORY_TYPE_BY_CATEGORY = {"movie": "1", "show": "4", "anime": "4", "music": "10"}
# Orphan cleanup refuses when it would delete more than this share of the
# examined rows: mass "orphaning" is a reading failure far more often than a
# library that really lost a fifth of what was ever watched. ``force`` skips it.
ORPHAN_MAX_SHARE = 0.2
_ORPHAN_PAGE = 2000


def _history_type_for(section_type: Optional[str], category: Optional[str]) -> Optional[str]:
    return (_HISTORY_TYPE_BY_SECTION.get((section_type or "").lower())
            or _HISTORY_TYPE_BY_CATEGORY.get((category or "").lower()))


async def _section_rating_keys(client, plex_url: str, headers: dict, sec_key: str,
                               type_num: str) -> set:
    """Every ratingKey of ``type_num`` in one section, page by page. Raises on
    any answer but 200 — a partial key set must never reach the delete."""
    keys: set = set()
    start = 0
    while True:
        r = await client.get(
            f"{plex_url}/library/sections/{sec_key}/all",
            headers={**headers, "X-Plex-Container-Start": str(start),
                     "X-Plex-Container-Size": str(_ORPHAN_PAGE)},
            params={"type": type_num, "includeGuids": "0"},
        )
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        mc = r.json().get("MediaContainer", {}) or {}
        page = mc.get("Metadata") or []
        keys.update(str(it["ratingKey"]) for it in page if it.get("ratingKey"))
        start += len(page)
        try:
            total = int(mc.get("totalSize", start))
        except (TypeError, ValueError):
            total = start
        if not page or len(page) < _ORPHAN_PAGE or start >= total:
            return keys


async def cleanup_orphan_watch_history(force: bool = False) -> dict:
    """Admin action: hide watch_history rows pointing at media no longer in Plex.

    Walks every configured library for the item type history stores there
    (movies, episodes, tracks), collects their ratingKeys, then marks
    WatchHistoryEntry rows whose ``plex_item_id`` is a numeric Plex ratingKey
    not in that set with ``orphaned_at``. The plays happened: they leave the
    live app (database/orphaned) and stay for the Wrap-Up. A marked row whose
    item is back in a library is unmarked. Spotify entries are never marked —
    they aren't part of Plex's library universe.

    Refuses — deleting nothing — when any section can't be read in full, when
    a section answers with no items at all (an unmounted share looks exactly
    like that), or when more than ORPHAN_MAX_SHARE of the examined rows would
    go (``force=True`` lifts only that last guard).
    """
    from src.services.media_server import active_kind
    if active_kind() == "jellyfin":
        # Jellyfin's items, never a Plex still named in .env: compared with
        # Plex's keys, every Jellyfin play would read as orphaned.
        from src.services.media_server.jellyfin_history import live_item_keys
        live = await live_item_keys()
        if live.get("error"):
            return {"error": live["error"], "archived": 0}
        return await _mark_orphans(live["keys"], force, "Jellyfin")

    plex_url = settings.effective_plex_url
    plex_token = settings.effective_plex_token
    if not plex_url or not plex_token:
        return {"error": "Plex not configured"}

    headers = plex_headers(plex_token)

    from src.database.models import LibraryConfig

    def _load_sections() -> list:
        with get_db_session() as db:
            return [(s.plex_section_key, s.plex_section_type, s.media_category)
                    for s in db.query(LibraryConfig).all()]

    sections = await run_read(_load_sections)

    live_keys: set[str] = set()
    empty_sections: list = []
    async with httpx.AsyncClient(verify=tls_context(), timeout=httpx.Timeout(120, connect=10)) as client:
        for sec_key, sec_type, category in sections:
            type_num = _history_type_for(sec_type, category)
            if not type_num:
                return {"error": f"Library section {sec_key} has an unknown type "
                                 f"({sec_type}/{category}) — refusing to hide history",
                        "archived": 0}
            try:
                keys = await _section_rating_keys(client, plex_url, headers, sec_key, type_num)
            except Exception as e:  # noqa: BLE001
                logger.warning("Orphan-cleanup: section %s unreadable: %s", sec_key, e)
                # Any unread section aborts: its history would read as orphaned.
                return {"error": f"Could not read library section {sec_key}: {e}",
                        "archived": 0}
            if not keys:
                empty_sections.append(sec_key)
            live_keys |= keys

    if empty_sections:
        return {"error": f"Library section(s) {', '.join(empty_sections)} returned no items "
                         "(unmounted share or Plex still scanning?) — refusing to hide history",
                "archived": 0}
    if not live_keys:
        return {"error": "No live ratingKeys collected — refusing to hide history",
                "archived": 0}

    logger.info("Orphan-cleanup: %d live ratingKeys collected from Plex", len(live_keys))
    return await _mark_orphans(live_keys, force, "Plex")


async def _mark_orphans(live_keys: set, force: bool, server: str) -> dict:
    """Mark the rows whose server key is not in ``live_keys`` (and unmark
    the ones back), under the share guard. ``live_keys`` is a COMPLETE read of
    every configured library; the caller refuses before an incomplete one."""
    def _purge():
        """Scan, decide and mark in one write call: the refusal guard and
        the marking must judge the same rows. Returns (examined, ids,
        refused, returned)."""
        with get_db_session() as db:
            # Same filter as re-attribution: keep ALL Spotify-sourced rows even
            # if music_matcher gave them a numeric Plex ratingKey, because the
            # play happened on Spotify and the underlying Plex music track may
            # legitimately not be in any configured library section.
            from sqlalchemy import or_
            rows = db.query(
                WatchHistoryEntry.id,
                WatchHistoryEntry.plex_item_id
            ).filter(
                or_(
                    WatchHistoryEntry.source.is_(None),
                    # a Netflix play stays when the title leaves Plex: it
                    # was not watched there (netflix_import)
                    WatchHistoryEntry.source.notin_(("spotify", "netflix")),
                ),
                ~WatchHistoryEntry.plex_item_id.like("spotify:%"),
            ).all()
            to_delete_ids = []
            for row in rows:
                rk = row.plex_item_id
                if not rk:
                    continue
                if rk in live_keys:
                    continue
                # Only server keys: Spotify / Netflix placeholders and *arr
                # forms are not library items (a GUID is, on Jellyfin).
                if key_namespace(rk) != "server":
                    continue
                to_delete_ids.append(row.id)

            if (not force and rows
                    and len(to_delete_ids) > ORPHAN_MAX_SHARE * len(rows)):
                return len(rows), to_delete_ids, True, 0

            if to_delete_ids:
                db.query(WatchHistoryEntry).filter(
                    WatchHistoryEntry.id.in_(to_delete_ids)
                ).update({"orphaned_at": datetime.utcnow()}, synchronize_session=False)
            # An item back in a library under its old ratingKey gets its
            # plays back.
            back = [i for i, rk in db.query(WatchHistoryEntry.id, WatchHistoryEntry.plex_item_id)
                    .filter(WatchHistoryEntry.orphaned_at.isnot(None))
                    .execution_options(include_orphaned=True) if rk in live_keys]
            if back:
                db.query(WatchHistoryEntry).filter(
                    WatchHistoryEntry.id.in_(back)
                ).update({"orphaned_at": None}, synchronize_session=False)
            db.commit()
            return len(rows), to_delete_ids, False, len(back)

    examined, to_delete_ids, refused, returned = await run_write(_purge)
    if refused:
        logger.warning("Orphan-cleanup: would hide %d of %d rows — refused",
                       len(to_delete_ids), examined)
        return {"error": f"Would hide {len(to_delete_ids)} of {examined} history rows "
                         f"(more than {ORPHAN_MAX_SHARE:.0%}) — refusing; re-run with "
                         f"force=true if {server} really lost that much",
                "archived": 0, "would_archive": len(to_delete_ids), "examined": examined}

    if to_delete_ids or returned:
        await run_write(set_datetime, "recs_invalidate_at", datetime.utcnow())

    logger.info("Orphan-cleanup done: %d rows hidden, %d back", len(to_delete_ids), returned)
    return {
        "archived": len(to_delete_ids),
        "returned": returned,
        "live_keys_seen": len(live_keys),
        "examined": examined,
    }


# ─────────────────────────────────────────────────────────────────────────────
# TASTE VECTOR COMPUTATION
# ─────────────────────────────────────────────────────────────────────────────

MEDIA_TYPE_GROUPS = {
    "music":  {"track", "album"},
    "movie":  {"movie"},
    "show":   {"episode", "season", "show"},
    "anime":  {"anime"},
}


TYPE_LABELS = {
    "music": "music (artists, albums, tracks)",
    "movie": "movies",
    "show":  "TV series",
    "anime": "anime",
    "other": "other media",
}

async def _generate_taste_summary(
    user_id: int,
    genre_affinity: dict,
    top_titles: list,
    watch_count: int,
    avg_completion: float,
    themes: list = None,
    moods: list = None,
    media_type: str = "movie",
    genre_aversion: dict = None,
    dropped_titles: list = None,
    binges: list = None,
) -> str:
    """Ask Ollama to write a concise per-type taste summary using the CURATOR model."""
    top_genres = sorted(genre_affinity.items(), key=lambda x: x[1], reverse=True)[:8]
    genres_str = ", ".join(g for g, _ in top_genres)
    titles_str = ", ".join(top_titles[:12])
    themes_str = ", ".join(themes or [])
    moods_str  = ", ".join(moods or [])
    type_label = TYPE_LABELS.get(media_type, media_type)

    # Build aversion context strings
    aversion_str = ", ".join(list((genre_aversion or {}).keys())[:8]) or "None detected"
    dropped_titles_str = ", ".join((dropped_titles or [])[:5]) or "None detected"

    # Volume line: completion percentages are meaningless for music (every
    # play row is "completed") — plays only there, plays + completion for video.
    if media_type == "music":
        volume_str = f"{watch_count} plays"
    else:
        volume_str = f"{watch_count} plays, {avg_completion:.0%} avg completion"
    binge_line = ""
    if binges:
        binge_bits = ", ".join(f"{b['series']} ({b['episodes']} eps in {b['hours']}h)"
                               for b in binges[:3] if b.get("series"))
        if binge_bits:
            binge_line = f"- Recent Binges: {binge_bits}\n"

    # Load domain-filtered memories so music profiles never pull film memories
    memories = await retrieve_memories(
        user_id,
        f"general taste rules exceptions for {media_type}",
        top_k=5,
        media_category=media_type,
    )
    memory_context = format_memories_for_context(memories)

    # Pass 47 (Pass-40 gap #2): the taste summary is downstream fuel for
    # every pitch, deletion proposal, and chat opener — if it's written in
    # English it acts as a hidden English anchor in the system. Detect the
    # user's chat language and pass the directive in so the summary lands
    # in the same language as the other LLM surfaces (Pass 40).
    from src.database.connection import get_db_session

    def _lang():
        with get_db_session() as _db:
            return detect_user_language(user_id, _db)

    user_lang = await run_read(_lang)
    lang_line = language_directive(user_lang)

    # Pass 47 (A4-drift): use the canonical BLACKLISTED_PITCH_PHRASES list
    # via ``_blacklist_rule`` instead of an inline shorter copy that had
    # drifted out of sync (was missing 7 of the 17 banned phrases).
    from src.services.recommendations_engine import _blacklist_rule

    prompt = f"""[MODE: USER TASTE PROFILE GENERATION]
{lang_line}

You are Curatarr, an analytical media curator. Write a 4-6 sentence summary (one tight paragraph, no essay) of the user's taste in the '{type_label}' category.

DATA:
- Volume: {volume_str}
- Top Watched / Favorite Titles: {titles_str}
- Top Genres: {genres_str}
- Top Moods/Themes: {moods_str} | {themes_str}
- Abandoned / Dropped Genres: {aversion_str}
- Dropped Titles (abandoned early): {dropped_titles_str}
{binge_line}- User Memories: {memory_context if memory_context else "None"}

CRITICAL RULES (YOU MUST OBEY):
1. ABSTRACTION OVER ANCHORING: DO NOT explicitly name the 'Top Watched' titles in your text. Instead, synthesize the *aesthetic, thematic, and structural qualities* those titles share.
{_blacklist_rule(2)}
3. LEXICAL DIVERSITY: Use precise, sophisticated cinematic or literary vocabulary.
4. EMBRACE CONTRADICTIONS: If the data shows conflicting patterns (e.g., heavy drama vs. light sitcoms), highlight this contrast playfully without forcing a unifying theory.
5. NEGATIVE SPACE: One sentence on what the user rejects or abandons, from the Abandoned/Dropped data only; when that data says none, leave the sentence out.
6. TONE: Perceptive and precise. Describe what they watch and how, never their character, mood or a decline. Speak directly to the user in the second person.
7. DOMAIN LOCK: This profile covers {type_label} ONLY — never mention other media domains or rules from them (an anime rule does not belong in a music profile).
"""

    try:
        ollama_url = ollama_for("curator")

        # CURATOR (27B) first: the taste summary is the justification base
        # for every pitch, every judge verdict (OWNER TASTE line) and the
        # chat opener — quality beats speed here, and it only runs on
        # recompute. The 8B stays as fallback (it half-inverted memories:
        # "insists on retaining Nukitashi" became "you swiftly abandon").
        model_order = [
            settings.CURATOR_MODEL,    settings.BASE_CURATOR_MODEL,
            settings.SUMMARIZER_MODEL, settings.BASE_SUMMARIZER_MODEL,
        ]
        # Curator-tier attempts run through background_curator_call (they
        # used to post past the gate after a bare wait_for_curator: a chat
        # turn then queued inside Ollama behind a 700-token summary); the 8B
        # fallback first makes room (quiet window + idle-curator evict).
        from src.services.llm_priority import (background_curator_call,
                                               make_room_for_summarizer)
        from src.services.llm_utils import is_curator_model, keep_alive_for, options_for
        # Evict the embedding model BEFORE the 27B call. The recompute's
        # embedding phase leaves nomic resident (keep_alive 2m), and the
        # packed curator then runs in partial CPU offload — measured 0.5 t/s
        # instead of 15, which is what actually blew the 300s timeouts
        # (125 tokens took 257s). Two seconds of unload buys a 30x speedup.
        try:
            from src.services.embed_service import evict_embedder
            await evict_embedder()
        except Exception as _e:  # noqa: BLE001 - speed only; the summary still runs
            logger.debug("Taste summary: embedder evict failed: %s", _e)
        for model in model_order:
            if not model:
                continue
            # Timeout PER MODEL, not around the whole chain: a queued/cold
            # curator used to abort straight to the rule-based stats dump
            # without ever trying the 8B (the anime profile shipped as
            # "You've watched 779 items. Top genres: …" because of it).
            try:
                # num_predict 700, not 2000: the 2000 was a DeepSeek-R1
                # think-token relic — the 27B writes ~15 t/s on the packed
                # 4090, so an output allowed to run to a 2000 cap plus a
                # cold load blew the timeout (3x reproduced on anime).
                # 4-6 sentences need <300 tokens; 700 is generous.
                # 420s: cold 20GB load + eval headroom.
                # options_for / keep_alive_for: the curator's runner options
                # on the curator, the summariser bake's on the 8B — one shared
                # set reloaded the 8B at the curator's 16k window, and the
                # missing keep_alive cut the curator's 1h residency to 5m.
                async def _post(model=model):
                    async with ollama_client(timeout=420) as client:
                        return await client.post(
                            f"{ollama_url}/api/chat",
                            json={
                                "model": model,
                                "messages": [{"role": "user", "content": prompt}],
                                "stream": False,
                                "keep_alive": keep_alive_for(model),
                                **options_for(model, temperature=0.8, num_predict=700),
                            },
                        )
                if is_curator_model(model):
                    resp = await background_curator_call("taste summary", _post)
                else:
                    await make_room_for_summarizer()
                    resp = await _post()
            except httpx.TimeoutException:
                logger.warning("Taste summary: %r timed out after 420s — trying next model", model)
                continue
            d = resp.json() if resp.status_code == 200 else {}
            if d.get("eval_count"):
                logger.info("Taste summary: %r generated %d tokens in %.0fs",
                            model, d["eval_count"],
                            (d.get("eval_duration") or 0) / 1e9)
            if resp.status_code == 200:
                return strip_think_tags((d.get("message") or {}).get("content", "").strip())
            if resp.status_code == 404:
                logger.info("Taste summary: model %r not found, trying next...", model)
                continue
            logger.warning("Taste summary: Ollama returned %s for model %r", resp.status_code, model)
            break
    except Exception as e:
        logger.warning("Taste summary generation failed: %s", e)

    # Fallback without LLM
    return (
        f"You've watched {watch_count} items ({avg_completion:.0%} avg completion). "
        f"Top genres: {genres_str}. "
        + (f"Recurring themes: {themes_str}. " if themes_str else "")
        + f"Frequently watched: {titles_str}."
    )


async def get_user_taste_context(user_id: int, query: str = "",
                                 category: str = None) -> str:
    """
    Return taste context for the LLM system prompt.
    When a query is provided, injects only the relevant categories
    to save tokens and reduce noise.

    ``category`` pins the scope outright and skips the keyword guess. A
    deletion discussion KNOWS what it is about; the keyword detector only
    sees the user's reply — and a reply like "but they have gigantic
    titties" names no category, so the fallback handed a movie discussion
    the full profile, music included. That music section then supplied the
    material for an invented motive when the curator was asked about an
    unrelated language switch. The judge has been category-scoped all
    along (pillars builds its OWNER TASTE line per category); a discussion
    defending the judge's verdict reasons from the same base.
    """
    def _load() -> Optional[tuple]:
        with get_db_session() as db:
            tv = db.query(TasteVectorEntry).filter(TasteVectorEntry.user_id == user_id).first()
            if not tv:
                return None
            return (json.loads(tv.genre_affinity or "{}"),
                    json.loads(tv.top_titles or "{}"),
                    tv.summary_text or "", tv.watch_count or 0, tv.computed_at)

    loaded = await run_read(_load)
    if loaded is None:
        return ""
    type_data, top_titles_by_type, summary_text, watch_count, computed_at = loaded

    # Detect which categories are relevant to the query — unless the caller
    # already knows (an active discussion carries its item's category).
    if category and category in type_data:
        relevant_cats = [category]
    else:
        relevant_cats = _detect_relevant_categories(query, type_data)

    type_labels = {
        "music": "🎵 Music", "movie": "🎬 Movies",
        "show": "📺 TV Series", "anime": "⛩️ Anime",
    }

    lines = [
        f"USER TASTE PROFILE — {watch_count} items total, "
        f"updated {computed_at.strftime('%Y-%m-%d') if computed_at else 'unknown'}",
        "",
    ]

    for mtype, ts in type_data.items():
        if mtype not in relevant_cats:
            continue
        if not isinstance(ts, dict) or ts.get("watch_count", 0) < 5:
            continue

        label = type_labels.get(mtype, mtype.upper())
        top_genres = sorted(
            (ts.get("genre_affinity") or {}).items(),
            key=lambda x: x[1], reverse=True
        )[:6]
        genres_str = ", ".join(g for g, _ in top_genres)
        top_themes = list((ts.get("themes") or {}).keys())[:5]
        titles = (top_titles_by_type.get(mtype) or ts.get("top_titles") or [])[:8]

        completion = ts.get("avg_completion", 0)
        lines.append(f"{label} ({ts['watch_count']} items, {completion:.0%} avg completion):")
        if genres_str:
            lines.append(f"  Genres/styles: {genres_str}")
        if top_themes:
            lines.append(f"  Themes: {', '.join(top_themes)}")
        if titles:
            lines.append(f"  Top titles: {', '.join(titles)}")
        lines.append("")

    # Add per-category LLM summaries for relevant cats only
    if summary_text:
        import re
        summary_parts = []
        for cat in relevant_cats:
            match = re.search(rf'\[{cat.upper()}\]([^\[]*)', summary_text)
            if match:
                summary_parts.append(f"[{cat.upper()}] {match.group(1).strip()}")
        if summary_parts:
            lines.append("TASTE SUMMARIES:")
            lines.extend(summary_parts)

    return "\n".join(lines)


def _detect_relevant_categories(query: str, type_data: dict) -> list:
    """
    Detect which media categories are relevant to the user's message.
    Falls back to all categories if query is general.
    """
    if not query:
        return list(type_data.keys())

    q = query.lower()

    # Explicit category keywords
    signals = {
        "music":  ["music", "song", "album", "artist", "track", "listen", "band",
                   "playlist", "spotify", "metal", "rock", "pop", "jazz", "hip hop",
                   "rap", "classical", "concert", "genre", "last.fm"],
        "movie":  ["movie", "film", "cinema", "watch", "director", "actor",
                   "box office", "netflix", "streaming", "sequel", "prequel",
                   "radarr", "imdb", "rotten tomatoes"],
        "anime":  ["anime", "manga", "episode", "season", "shonen", "shojo",
                   "isekai", "mecha", "crunchyroll", "funimation", "subtitles",
                   "dub", "sub", "anilist", "myanimelist"],
        "show":   ["series", "show", "episode", "season", "binge", "sonarr",
                   "tv", "television", "netflix", "hbo", "disney", "streaming"],
    }

    matched = set()
    for cat, keywords in signals.items():
        if any(kw in q for kw in keywords):
            matched.add(cat)

    # Title matching — check if query mentions titles from any category
    # (simple check, not exhaustive)
    if not matched:
        return list(type_data.keys())  # general query → all categories

    # Always include a category if it has significant history
    # and the query is somewhat general
    general_words = {"recommend", "suggest", "what should", "something", "anything",
                     "good", "like", "similar", "more", "next", "watch", "listen"}
    is_general = any(w in q for w in general_words)
    if is_general and len(matched) <= 1:
        # Include all well-populated categories for general recommendations
        for cat, ts in type_data.items():
            if isinstance(ts, dict) and ts.get("watch_count", 0) >= 5:
                matched.add(cat)

    return list(matched) if matched else list(type_data.keys())


# ─────────────────────────────────────────────────────────────────────────────
# ARR INCREMENTAL SYNC HELPER
# ─────────────────────────────────────────────────────────────────────────────

# ════════════════════════════════════════════════════════════════════════════
#  TECHNICAL METADATA SYNC (size-outlier intelligence)
# ════════════════════════════════════════════════════════════════════════════
# Collect per-item resolution / codec / HDR / size / runtime from Plex so the
# size-norm engine can learn "normal MB-per-minute" per class and the curator
# can flag genuine bloat instead of blanket file size. Distinct from the watch
# sync above: covers the WHOLE library (no viewCount filter) and reads the
# Media/Part/Stream tree the watch sync ignores. Movies = one row each; shows =
# episodes (Plex type 4) aggregated per series incl. specials, with series ids
# merged from the show items (type 2); music = tracks (type 10) per artist.

_PLEX_TECH_TYPE = {"movie": "1", "show": "4", "anime": "4", "music": "10"}


def _res_bucket(res: str) -> Optional[str]:
    """Normalise Plex videoResolution → a coarse bucket for class grouping."""
    r = (res or "").lower().strip()
    if not r:
        return None
    if r in ("4k", "2160", "2160p"):
        return "4k"
    if r.startswith("1080"):
        return "1080"
    if r.startswith("720"):
        return "720"
    if r in ("sd", "480", "480p", "576", "576p", "240", "360"):
        return "sd"
    return r


def _parse_guids(item: dict) -> dict:
    """Pull tmdb_id / tvdb_id ints out of a Plex item's Guid[] array."""
    out = {"tmdb_id": None, "tvdb_id": None}
    for g in (item.get("Guid") or []):
        gid = (g.get("id") or "")
        if gid.startswith("tmdb://"):
            v = gid[7:].split("?")[0]
            if v.isdigit():
                out["tmdb_id"] = int(v)
        elif gid.startswith("tvdb://"):
            v = gid[7:].split("?")[0]
            if v.isdigit():
                out["tvdb_id"] = int(v)
    return out


def _parse_media(item: dict) -> dict:
    """Extract size / duration / resolution / codec / HDR / langs from a Plex
    item's Media[]/Part[]/Stream[] tree. Reads ALL Media entries (a title kept in
    several qualities — 4K Remux + 1080p Bluray — has multiple Media): total size
    sums every version (real footprint), but resolution/codec/HDR and the
    bitrate basis come from the PRIMARY (largest) version, so a duplicate doesn't
    masquerade as bitrate bloat. ``versions`` = how many copies, ``primary_bytes``
    = the main copy's size (for mb_per_min). Best-effort; missing → None/0."""
    medias = item.get("Media") or []
    duration_ms = item.get("duration") or 0
    if not medias:
        return {"size_bytes": 0, "primary_bytes": 0, "duration_ms": duration_ms,
                "resolution": None, "codec": None, "hdr": False,
                "audio": set(), "subs": set(), "versions": 0}
    total_size = 0
    primary = medias[0]
    primary_size = 0
    for media in medias:
        part = (media.get("Part") or [{}])[0] or {}
        sz = part.get("size") or 0
        total_size += sz
        duration_ms = max(duration_ms, media.get("duration") or 0)
        if sz >= primary_size:
            primary_size, primary = sz, media

    ppart = (primary.get("Part") or [{}])[0] or {}
    streams = ppart.get("Stream") or primary.get("Stream") or []
    hdr = False
    audio, subs = set(), set()
    for s in streams:
        st = s.get("streamType")
        if st == 1:  # video
            trc = (s.get("colorTrc") or "").lower()
            disp = ((s.get("displayTitle") or "") + " "
                    + (s.get("extendedDisplayTitle") or "")).lower()
            if (s.get("DOVIPresent") or trc in ("smpte2084", "arib-std-b67")
                    or "hdr" in disp or "dolby vision" in disp):
                hdr = True
        elif st == 2 and s.get("languageCode"):
            audio.add(s["languageCode"])
        elif st == 3 and s.get("languageCode"):
            subs.add(s["languageCode"])
    vdr = (primary.get("videoDynamicRange") or "").lower()
    if vdr and vdr != "sdr":
        hdr = True
    # Remux detection from the primary part's file path (Radarr/Sonarr naming
    # carries the quality title, e.g. "…Bluray.REMUX.AVC…"). Untouched disc
    # streams are legitimately several times an encode's bitrate — they need
    # their own size class or every remux reads as "bloated".
    is_remux = "remux" in ((ppart.get("file") or "").lower())
    return {
        "size_bytes": total_size, "primary_bytes": primary_size,
        "duration_ms": duration_ms,
        "resolution": _res_bucket(primary.get("videoResolution")),
        "codec": (primary.get("videoCodec") or "").lower() or None,
        "hdr": hdr, "audio": audio, "subs": subs, "versions": len(medias),
        "remux": is_remux,
    }


_LAST_FETCH_COMPLETE: dict = {}   # (section key, type) -> did the paginated fetch finish cleanly


def _prune_stale_tech_profiles(live_keys: set, categories: set) -> int:
    """Delete MediaTechProfile rows whose rating key Plex no longer has.

    A Plex re-add, a library move (anime <-> TV reclassify) or a rebuilt
    section hands the same title a new rating key; the profile row of the old
    key stayed for ever and the redundancy audit counted it as a second copy.
    2026-09-13: 1,373 such phantom groups (2,809 rows) in an 11.5k-profile
    library - the curator told the owner he kept "two separate copies, 2.7 GB
    redundant" of a series that exists once. Only categories whose sections
    were fetched COMPLETELY and non-empty are pruned: a Plex outage or an
    aborted page walk must never read as an emptied library."""
    if not categories:
        return 0
    from src.database.models import MediaTechProfile
    live = {str(k) for k in live_keys}
    with get_db_session() as db:
        rows = (db.query(MediaTechProfile.id, MediaTechProfile.plex_rating_key)
                  .filter(MediaTechProfile.media_type.in_(sorted(categories))).all())
        stale_ids = [r.id for r in rows if str(r.plex_rating_key) not in live]
        for i in range(0, len(stale_ids), 500):
            (db.query(MediaTechProfile)
               .filter(MediaTechProfile.id.in_(stale_ids[i:i + 500]))
               .delete(synchronize_session=False))
        db.commit()
    if stale_ids:
        logger.info("[tech] pruned %d stale profiles in %s", len(stale_ids), sorted(categories))
    return len(stale_ids)


async def _iter_section_pages(client, plex_url, headers, sec_key, type_num):
    """Paginated walk of every item of a Plex type in a section (no view
    filter), one page (400 raw items) at a time. The tech sync folds each
    page into its accumulator and drops it: collecting the whole section
    first held every episode's raw Media/Part/Guid tree at once (hundreds
    of MB on a big show library). Completeness lands in _LAST_FETCH_COMPLETE
    once the walk ends."""
    PAGE = 400
    start = 0
    complete = True
    try:
        while True:
            try:
                r = await client.get(
                    f"{plex_url}/library/sections/{sec_key}/all",
                    headers={**headers, "X-Plex-Container-Start": str(start),
                             "X-Plex-Container-Size": str(PAGE)},
                    params={"type": type_num, "includeGuids": "1"},
                )
            except Exception as e:
                logger.warning("[tech] fetch %s/%s failed: %s", sec_key, type_num, e)
                complete = False
                break
            if r.status_code != 200:
                complete = False
                break
            items = r.json().get("MediaContainer", {}).get("Metadata", []) or []
            if items:
                yield items
            if len(items) < PAGE:
                break
            start += len(items)
    finally:
        _LAST_FETCH_COMPLETE[(str(sec_key), str(type_num))] = complete


async def _fetch_section_all(client, plex_url, headers, sec_key, type_num) -> list:
    """The whole walk as one list (small sections and tests)."""
    return [it async for page in _iter_section_pages(client, plex_url, headers, sec_key, type_num)
            for it in page]


def _persist_tech_profiles(agg: dict) -> int:
    """Upsert MediaTechProfile rows from the accumulator (by plex_rating_key)."""
    from src.database.models import MediaTechProfile
    written = 0
    with get_db_session() as db:
        for ck, a in agg.items():
            dur_min = round((a["duration_ms"] or 0) / 60000.0, 2)
            size_mb = round((a["size_bytes"] or 0) / (1024 * 1024), 2)
            primary_mb = round((a.get("primary_bytes", 0) or 0) / (1024 * 1024), 2)
            redundant_mb = round((a.get("redundant_bytes", 0) or 0) / (1024 * 1024), 2)
            # bitrate from the PRIMARY (largest) version so a kept duplicate copy
            # doesn't inflate mb_per_min into a false "bloated" reading.
            mb_per_min = (round(primary_mb / dur_min, 2)
                          if dur_min >= 1 and primary_mb else None)
            res = a["res"].most_common(1)[0][0] if a["res"] else None
            codec = a["codec"].most_common(1)[0][0] if a["codec"] else None
            row = db.query(MediaTechProfile).filter(
                MediaTechProfile.plex_rating_key == ck).first()
            if not row:
                row = MediaTechProfile(plex_rating_key=ck)
                db.add(row)
            row.media_type = a["media_type"]
            row.title = (a["title"] or "")[:512] or None
            row.tmdb_id = a["tmdb_id"]
            row.tvdb_id = a["tvdb_id"]
            row.size_mb = size_mb
            row.duration_min = dur_min
            row.mb_per_min = mb_per_min
            row.resolution = res
            row.codec = codec
            row.hdr = bool(a["hdr"])
            row.audio_langs = (",".join(sorted(a["audio"]))[:200]) or None
            row.sub_langs = (",".join(sorted(a["subs"]))[:200]) or None
            row.item_count = a["count"]
            row.versions = a.get("versions", 1)
            row.redundant_mb = redundant_mb
            # series = majority-of-episodes; movies = the one file
            row.is_remux = (a.get("remux_files", 0) * 2) > (a["count"] or 1)
            row.updated_at = datetime.utcnow()
            written += 1
        db.commit()
    return written


async def sync_tech_profiles(force: bool = False, include_music: bool = False) -> dict:
    """Whole-library technical-metadata sync → MediaTechProfile rows.

    Music is OFF by default: a large library is hundreds of thousands of tracks
    (≈one fetch page per 400), and the size pain the curator hits is video
    (4K/specials). The norms + scoring + curator context all work per media_type,
    so music can be switched on later via include_music without other changes."""
    from collections import Counter
    plex_url = settings.effective_plex_url
    plex_token = settings.effective_plex_token
    if not plex_url or not plex_token:
        return {"error": "PLEX_URL / PLEX_TOKEN not configured"}

    last = await run_read(get_datetime, "last_tech_sync_at")
    if not force and last and (datetime.utcnow() - last).total_seconds() < 12 * 3600:
        return {"skipped": True, "last": last.isoformat()}

    headers = plex_headers(plex_token)
    from src.database.models import LibraryConfig

    def _load_configs() -> dict:
        with get_db_session() as db:
            return {c.plex_section_key: (c.media_category, c.plex_section_title)
                    for c in db.query(LibraryConfig).all()}

    lib_configs = await run_read(_load_configs)

    _task = task_monitor.create(name="Tech-metadata sync", category="sync")
    task_monitor.start(_task)
    agg: dict = {}
    scanned, incomplete = set(), set()   # categories safe to prune vs. never
    from src.services.media_server.plex_adapter import to_media_item
    id_items: list = []                  # the same walk, for the id memory (server_id_map)

    async with httpx.AsyncClient(verify=tls_context(), timeout=90) as client:
        for sec_key, (category, sec_title) in lib_configs.items():
            type_num = _PLEX_TECH_TYPE.get(category)
            if not type_num:
                continue
            if category == "music" and not include_music:
                continue
            n_items = 0
            async for page in _iter_section_pages(client, plex_url, headers, sec_key, type_num):
                n_items += len(page)
                for it in page:
                    mi = to_media_item(it, str(sec_key))
                    if mi is not None:
                        id_items.append(mi)
                    if category == "movie":
                        ck = str(it.get("ratingKey"))
                        title = it.get("title")
                        ids = _parse_guids(it)
                    else:
                        ck = str(it.get("grandparentRatingKey")
                                 or it.get("parentRatingKey") or it.get("ratingKey"))
                        title = it.get("grandparentTitle") or it.get("title")
                        ids = {"tmdb_id": None, "tvdb_id": None}
                    if not ck or ck == "None":
                        continue
                    a = agg.setdefault(ck, {
                        "rating_key": ck, "media_type": category, "title": title,
                        "tmdb_id": ids["tmdb_id"], "tvdb_id": ids["tvdb_id"],
                        "size_bytes": 0, "primary_bytes": 0, "redundant_bytes": 0,
                        "duration_ms": 0, "res": Counter(), "codec": Counter(),
                        "hdr": False, "audio": set(), "subs": set(),
                        "count": 0, "versions": 1, "remux_files": 0})
                    m = _parse_media(it)
                    note_arrival(a.setdefault("arrivals", {}), it.get("addedAt"), m["size_bytes"])
                    a["size_bytes"] += m["size_bytes"] or 0           # total footprint
                    a["primary_bytes"] += m["primary_bytes"] or 0     # bitrate basis
                    a["redundant_bytes"] += (m["size_bytes"] or 0) - (m["primary_bytes"] or 0)
                    a["versions"] = max(a["versions"], m["versions"])
                    a["duration_ms"] += m["duration_ms"] or 0
                    if m["resolution"]:
                        a["res"][m["resolution"]] += 1
                    if m["codec"]:
                        a["codec"][m["codec"]] += 1
                    a["hdr"] = a["hdr"] or m["hdr"]
                    a["audio"] |= m["audio"]
                    a["subs"] |= m["subs"]
                    a["count"] += 1
                    if m.get("remux"):
                        a["remux_files"] += 1

            if n_items and _LAST_FETCH_COMPLETE.get((str(sec_key), str(type_num)), False):
                scanned.add(category)
            else:
                incomplete.add(category)   # partial or empty: this category is not pruned
            task_monitor.log(_task, f"{sec_title}: {n_items} parts")
            # Shows: merge series ids/title from the show items (type 2).
            if category in ("show", "anime"):
                for sh in await _fetch_section_all(client, plex_url, headers, sec_key, "2"):
                    mi = to_media_item(sh, str(sec_key))
                    if mi is not None:
                        id_items.append(mi)
                    rk = str(sh.get("ratingKey"))
                    if rk in agg:
                        gids = _parse_guids(sh)
                        agg[rk]["tmdb_id"] = agg[rk]["tmdb_id"] or gids["tmdb_id"]
                        agg[rk]["tvdb_id"] = agg[rk]["tvdb_id"] or gids["tvdb_id"]
                        agg[rk]["title"] = agg[rk]["title"] or sh.get("title")

    written = await run_write(_persist_tech_profiles, agg)
    try:
        # The same walk, filed in the id memory a server switch runs on
        # (docs/JELLYFIN_DESIGN.md §8.2). Additive: it never deletes a row.
        from src.services.media_server import active_kind, id_map
        if active_kind() == "plex":
            ids = await id_map.record_walk("plex", id_items)
            task_monitor.log(_task, f"id memory: {ids['added']} new, {ids['updated']} changed, "
                                    f"{ids['verified']} confirmed")
    except Exception as e:  # noqa: BLE001 - the profiles stand without it; the next walk files the ids
        logger.warning("[id-map] server ids not filed this walk (%s)", e)
    arr_cov = None
    try:
        # The arrs' own record first (services/arr_ledger): what they imported
        # since their last read, so this walk's size changes are not counted
        # a second time. The titles they cover get no addedAt arrivals here.
        from src.services import arr_ledger
        await arr_ledger.run_arr_ledger(since_only=True)
        arr_cov = await run_read(arr_ledger.covered)
    except Exception as e:  # noqa: BLE001 - the walk goes on without it
        logger.warning("[ledger] arr history not read before the walk (%s)", e)
    try:
        # The same walk, kept: titles that left, and the arrivals of what no
        # arr covers. Its own transaction — a ledger fault never costs the profiles.
        await run_write(persist_ledger, agg, scanned - incomplete, None, arr_cov)
    except Exception as e:
        logger.warning("[ledger] library ledger not written this walk (%s) - the next walk "
                       "catches up, arrivals are back-dated", e)
    pruned = await run_write(_prune_stale_tech_profiles, set(agg.keys()), scanned - incomplete)
    if pruned:
        task_monitor.log(_task, f"pruned {pruned} stale profiles (rating keys Plex no longer has)")
        from src.services.size_norms import invalidate_norms_cache
        invalidate_norms_cache()
    await run_write(set_datetime, "last_tech_sync_at", datetime.utcnow())
    task_monitor.done(_task, f"{written} tech profiles")
    logger.info("[tech] wrote %d MediaTechProfile rows across %d items", written, len(agg))
    return {"profiles": written, "items": len(agg), "pruned": pruned}
