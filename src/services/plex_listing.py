"""
Curatarr - Plex library listings

What the mapped Plex libraries list as played and as begun, read for one
sync: every item with its ids, without the plays that are none.
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from src.database.connection import get_db_session
from src.database.models import LibraryConfig
from src.database.runner import run_write
from src.services.app_state import get_state, set_state
from src.services.media_server.plex_http import page_listing

logger = logging.getLogger(__name__)

# Plex's item types, per category. Series and anime are read by episode.
_PLAYED_TYPE = {"movie": "1", "show": "4", "anime": "4", "music": "10"}
_BEGUN_TYPE = {"movie": "1", "show": "4", "anime": "4"}

# Guid scheme -> the field an entry carries the id in.
_ID_FIELDS = (
    ("tmdb://", "_tmdb_id"),
    ("tvdb://", "_tvdb_id"),
    ("imdb://", "_imdb_id"),
    ("hama://anidb-", "_anidb_id"),
    ("anilist://", "_anilist_id"),
    ("mal://", "_mal_id"),
)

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


async def section_confirmed_gone(client, plex_url: str, headers: dict, sec_key) -> bool:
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


def _drop_library(sec_key) -> None:
    with get_db_session() as db:
        dead = db.query(LibraryConfig).filter(LibraryConfig.plex_section_key == sec_key).first()
        if dead:
            db.delete(dead)
            db.commit()
    set_state(_section_miss_key(sec_key), "0")


# "Mark as played" in Plex sets lastViewedAt (and viewCount) for every item it
# touches to the same second and writes no history event. Nobody finishes
# three episodes in one second: whole seasons can sit on one second, and each
# would be read as a fresh viewing.
_MARKED_MIN = 3


def song_key(artist, title) -> tuple:
    return ((artist or "").strip().lower(), (title or "").strip().lower())


def drop_music_copies(items: list) -> int:
    """One song played, every copy of it marked: Plex gives each copy of a
    track in the library (the album, the remaster, a compilation) the same
    lastViewedAt second, while its history holds one play. Keep one per song
    and second - the one Plex knows a genre for - and drop the others from
    ``items``; returns how many."""
    groups: dict = {}
    for it in items:
        ts = it.get("lastViewedAt")
        if ts and not it.get("_in_progress"):
            key = (*song_key(it.get("grandparentTitle"), it.get("title")), int(ts))
            groups.setdefault(key, []).append(it)
    drop = set()
    for group in groups.values():
        if len(group) > 1:
            keep = next((it for it in group if it.get("Genre")), group[0])
            drop.update(id(it) for it in group if it is not keep)
    if drop:
        items[:] = [it for it in items if id(it) not in drop]
    return len(drop)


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


@dataclass
class Played:
    """What the libraries list as played."""
    entries: list = field(default_factory=list)
    # Titles of the libraries that answered with an error: their plays were
    # not seen, so the watermark must not move past them.
    failed: list = field(default_factory=list)
    # Keys of the libraries read from their beginning.
    read_whole: list = field(default_factory=list)


async def played_items(client: Any, plex_url: str, headers: dict, lib_configs: dict, *,
                       since_ts: Optional[int], read_whole: set,
                       progress: Callable[[str, int, int, str], None],
                       listed: Callable[[str, int], None],
                       token_refused: Callable[[], Awaitable[None]]) -> Played:
    """Ask every mapped library for what was played since ``since_ts`` (None:
    ever), the ones in ``read_whole`` for everything. ``progress`` is told
    before each library, ``listed`` how many items it held, ``token_refused``
    when Plex answers 401. A Plex that cannot be reached raises."""
    out = Played()
    sections = [k for k, v in lib_configs.items() if v[0] != "ignore"]
    for sec_key, (category, _, sec_title) in lib_configs.items():
        if category == "ignore":
            continue
        progress("library", sections.index(sec_key), len(sections), sec_title)
        type_num = _PLAYED_TYPE.get(category)
        if not type_num:
            continue

        # viewCount>>=0 lists every item ever played.
        params = {"type": type_num, "viewCount>>": "0", "includeGuids": "1"}
        whole = str(sec_key) in read_whole
        if whole:
            logger.info("Library %r was mapped since the last sync: reading its whole history",
                        sec_title)
        elif since_ts:
            params["lastViewedAt>>"] = str(since_ts - 60)  # 60s overlap for safety

        resp = await page_listing(client, f"{plex_url}/library/sections/{sec_key}/all",
                                  headers=headers, params=params)
        if resp.status_code == 404:
            # A 404 is not proof the library is gone: a misrouting proxy, a
            # Plex still starting or a wrong PLEX_URL answer the same, and
            # the orphan cleanup reads the history of a library that left the
            # mapping as orphaned.
            if await section_confirmed_gone(client, plex_url, headers, sec_key):
                logger.warning("Library %r (key=%s) absent from Plex's section list for %d "
                               "syncs in a row — removing from config",
                               sec_title, sec_key, SECTION_MISS_LIMIT)
                try:
                    await run_write(_drop_library, sec_key)
                except Exception as e:
                    # kept: the next sync retries the removal
                    logger.warning("Could not remove dead library config: %s", e)
                continue
            logger.warning("Library %r (key=%s) returned 404 — kept; treated as not fetched",
                           sec_title, sec_key)
            out.failed.append(sec_title)
            continue
        if resp.status_code != 200:
            logger.warning("Library fetch failed for %r: HTTP %s", sec_title, resp.status_code)
            if resp.status_code == 401:
                await token_refused()
            out.failed.append(sec_title)
            continue
        try:   # it answered: any 404 streak ends (best-effort, never fails the sync)
            await run_write(_reset_section_miss, sec_key)
        except Exception as e:  # noqa: BLE001 - only a 404-streak counter; the next sync resets it
            logger.debug("Section miss streak reset failed: %s", e)

        items = resp.items
        logger.info("Library %r (cat=%s): %d %s items", sec_title, category, len(items),
                    "new/updated" if since_ts else "watched")
        listed(sec_title, len(items))
        for item in items:
            item["_category"] = category
            item["_library_title"] = sec_title
            for guid in (item.get("Guid") or []):
                gid = guid.get("id", "")
                for scheme, id_field in _ID_FIELDS:
                    if gid.startswith(scheme):
                        item[id_field] = gid[len(scheme):]
                        break
        if category == "music":
            copies = drop_music_copies(items)
            if copies:
                logger.info("Library %r: %d copies of songs played once (same song, same "
                            "second) left out", sec_title, copies)
        marked = mark_bulk_marked(items)
        if marked:
            logger.info("Library %r: %d item(s) marked as played in Plex (one second "
                        "shared by several), not viewings", sec_title, marked)

        out.entries.extend(items)
        if whole:
            out.read_whole.append(str(sec_key))

    logger.info("Total %s items: %d", "new/updated" if since_ts else "watched", len(out.entries))
    return out


async def begun_items(client: Any, plex_url: str, headers: dict, lib_configs: dict) -> list:
    """The films and episodes begun and never finished (``_in_progress``),
    with how far they got. A library that answers with an error is left out;
    a Plex that cannot be reached raises."""
    entries: list = []
    for sec_key, (category, _, sec_title) in lib_configs.items():
        type_num = _BEGUN_TYPE.get(category)
        if not type_num:
            continue
        resp = await page_listing(client, f"{plex_url}/library/sections/{sec_key}/all",
                                  headers=headers,
                                  params={"type": type_num, "viewOffset>>": "1",
                                          "viewCount": "0", "includeGuids": "1"})
        if resp.status_code != 200:
            continue
        logger.info("Library %r in-progress: %d items", sec_title, len(resp.items))
        for item in resp.items:
            item["_category"] = category
            item["_library_title"] = sec_title
            item["_in_progress"] = True
            for guid in (item.get("Guid") or []):
                gid = guid.get("id", "")
                if gid.startswith("tmdb://"):
                    item["_tmdb_id"] = gid[7:]
        entries.extend(resp.items)

    logger.info("In-progress items: %d", len(entries))
    return entries
