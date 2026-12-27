"""Curatarr's writes into Jellyfin (docs/JELLYFIN_DESIGN.md §5, phase 4).

The Jellyfin side of ``plex_playlists``, ``plex_collections`` and
``plex_watchlist``: those modules hand over here on a Jellyfin install, with
the same inputs and the same answers, so the custodian jobs, the Wrap-Up
page and the chat's protection hook work unchanged.

What differs from Plex:
- one API key writes every member's playlists (``UserId`` owns them): no
  per-user token, so nobody is skipped for lacking one;
- playlists and collections are edited in place, never deleted and
  recreated, so their ids (and a member's pins) survive a refresh;
- collections span libraries; the "Curatarr · " prefix still marks ours;
- the watchlist is a per-user playlist, "Curatarr Watchlist" (design D7).

Keys a recommendation row carries are re-checked and, when gone (or never
resolved), found again by title in the category's libraries, then healed
onto the row - the same self-heal the Plex push does.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Collection, Optional

from src.services.media_server.base import ServerUser, is_jellyfin_key
from src.services.i18n import failed, table

logger = logging.getLogger(__name__)

WATCHLIST_TITLE = "Curatarr Watchlist"
_KIND = {"movie": "movie", "show": "series", "anime": "series"}


def _adapter(adapter=None):
    if adapter is not None:
        return adapter
    from src.services.media_server import get_adapter
    return get_adapter()


def _server_user_row(user_id: int):
    from src.database.connection import get_db_session
    from src.database.models import User
    with get_db_session() as db:
        u = db.query(User.plex_user_id, User.plex_username).filter(User.id == user_id).first()
        return (u.plex_user_id, u.plex_username) if u else (None, None)


async def server_user(user_id: int) -> Optional[ServerUser]:
    from src.database.runner import run_read
    key, name = await run_read(_server_user_row, user_id)
    return ServerUser(key=key, name=name or "") if is_jellyfin_key(key) else None


def _due(prev: dict, rows: list) -> bool:
    """The Plex push's freshness rule: never pushed, recommendations newer
    than the last push, or the last push older than a week."""
    from src.services.plex_playlists import _REPUSH_HOURS
    pushed_at = (prev or {}).get("pushed_at")
    if not pushed_at:
        return True
    try:
        pushed = datetime.fromisoformat(pushed_at)
    except (ValueError, TypeError):
        return True
    newest = max((r["cached_at"] for r in rows if r.get("cached_at")), default=None)
    fresh = newest is None or newest <= pushed
    recent = (datetime.utcnow() - pushed).total_seconds() < _REPUSH_HOURS * 3600
    return not (fresh and recent)


async def _resolve(adapter, title: str, category: str, key: Optional[str], sections: list,
                   *, user_id: Optional[int] = None, year: Optional[int] = None) -> Optional[str]:
    """A rec row's key if Jellyfin still has it, else found again by title
    (and healed onto the row when ``user_id`` is given)."""
    from src.database.runner import run_write
    from src.services.plex_playlists import _heal_rec_key
    if key and is_jellyfin_key(key) and await adapter.key_exists(key):
        return key
    found = await adapter.search(title, _KIND.get(category, "movie"), library_keys=sections, year=year)
    if found and user_id is not None and found != key:
        await run_write(_heal_rec_key, user_id, category, title, found)
    return found


async def push_user_playlists(user, *, adapter=None) -> dict:
    """The "Curatarr Recommended · Movies / Shows / Anime" playlists."""
    from src.database.runner import run_read, run_write
    from src.services.plex_playlists import push_poster
    from src.services.plex_playlists import (PLAYLIST_TITLES, _library_recs, _load_snapshot,
                                             _save_snapshot, _section_keys)
    from src.services.playlist_names import name as playlist_name, names as playlist_names
    from src.services.user_language import user_language
    who = await server_user(user.id)
    if who is None:
        return {"pushed": [], "skipped": "no_jellyfin_account"}
    adapter = _adapter(adapter)
    snap = await run_read(_load_snapshot, user.id)
    lang = await run_read(user_language, user.id)
    pushed = []
    from src.services.plex_playlists import _because_recs
    for category in [*PLAYLIST_TITLES, "because"]:
        title = playlist_name(category, lang)
        rows = (await run_read(_because_recs, user.id) if category == "because"
                else await run_read(_library_recs, user.id, category, 10))
        if not rows or not _due(snap.get(category), rows):
            continue
        keys, titles, items = [], [], []
        for r in rows:
            cat = r.get("category") or category
            sections = await run_read(_section_keys, cat)
            key = await _resolve(adapter, r["title"], cat, r["key"], sections, user_id=user.id)
            if key and cat in ("show", "anime"):
                key = await adapter.next_episode(who, key)   # a series id expands to every episode
            if key:
                keys.append(key)
                titles.append(r["title"])
                items.append((r["title"], cat))
        if not keys:
            logger.info("[playlists] %s/%s: nothing resolvable in Jellyfin - skipped", who.name, category)
            continue
        pid = await adapter.upsert_playlist(who, title, keys, "Video", aliases=playlist_names(category))
        prev = snap.get(category) or {}
        poster = await push_poster(None, pid, title, items,
                                   prev.get("poster") if str(prev.get("playlist_key")) == str(pid) else None,
                                   upload=lambda _t, k, j: adapter.set_primary_image(k, j))
        snap[category] = {"pushed_at": datetime.utcnow().isoformat(), "playlist_key": pid,
                          "titles": titles, "poster": poster}
        pushed.append(category)
        logger.info("[playlists] %s: pushed '%s' (%d items, Jellyfin)", who.name, title, len(keys))
    await run_write(_save_snapshot, user.id, snap)
    return {"pushed": pushed}


async def push_user_music_playlist(user, *, adapter=None) -> dict:
    """One unheard album per recommended artist (an album id adds its tracks)."""
    from src.database.runner import run_read, run_write
    from src.services.plex_playlists import (_MAX_MUSIC_ARTISTS, _library_recs,
                                             _load_snapshot, _save_snapshot, _section_keys)
    who = await server_user(user.id)
    if who is None:
        return {"pushed": [], "skipped": "no_jellyfin_account"}
    adapter = _adapter(adapter)
    rows = await run_read(_library_recs, user.id, "music", _MAX_MUSIC_ARTISTS)
    snap = await run_read(_load_snapshot, user.id)
    if not rows or not _due(snap.get("music"), rows):
        return {"pushed": []}
    sections = await run_read(_section_keys, "music")
    keys, titles = [], []
    for r in rows:
        artist = await adapter.search(r["title"], "artist", library_keys=sections)
        album = await adapter.unheard_album(who, artist) if artist else None
        if album:
            keys.append(album)
            titles.append(r["title"])
        else:
            logger.info("[playlists] %s/music: %r not in Jellyfin - skipped", who.name, r["title"])
    if not keys:
        return {"pushed": []}
    from src.services.playlist_names import name as playlist_name, names as playlist_names
    from src.services.user_language import user_language
    pid = await adapter.upsert_playlist(who, playlist_name("music", await run_read(user_language, user.id)),
                                        keys, "Audio", aliases=playlist_names("music"))
    snap["music"] = {"pushed_at": datetime.utcnow().isoformat(), "playlist_key": pid, "titles": titles}
    await run_write(_save_snapshot, user.id, snap)
    return {"pushed": ["music"]}


async def push_wrapup_playlist(user, label: str, videos: list, tracks: list, *, adapter=None,
                               name=None, aliases: tuple = ()) -> dict:
    """The Wrap-Up's titles one tap away: ``{"pushed": [{title, items, key}],
    "missing": [title]}``, as the Plex push answers; ``key`` the playlist's
    id, for a link that plays it. ``name`` / ``aliases`` as the Plex push."""
    from src.database.runner import run_read
    from src.services.plex_playlists import (_MAX_WRAPUP_ITEMS, _MAX_WRAPUP_TRACKS, WRAPUP_PLAYLIST_PREFIX,
                                             _section_keys)
    who = await server_user(user.id)
    if who is None:
        return {"skipped": "no_jellyfin_account"}
    adapter = _adapter(adapter)
    title = name or WRAPUP_PLAYLIST_PREFIX + label
    missing, video_keys, track_keys, sections = [], [], [], {}
    for v in videos[:_MAX_WRAPUP_ITEMS]:
        cat = v.get("media_type")
        if cat not in _KIND:
            continue
        if cat not in sections:
            sections[cat] = await run_read(_section_keys, cat)
        key = await adapter.search(v["title"], _KIND[cat], library_keys=sections[cat])
        if key and cat in ("show", "anime"):
            key = await adapter.next_episode(who, key)
        (video_keys.append(key) if key else missing.append(v["title"]))
    music = await run_read(_section_keys, "music") if tracks else []
    searched = 0
    for t in tracks[:_MAX_WRAPUP_TRACKS]:
        key = t.get("key")          # the server's own id of the song (plex_playlists.push_wrapup_playlist)
        if not key:
            if searched >= _MAX_WRAPUP_ITEMS:
                missing.append(t["track"])     # not looked up: a few are, not a hundred - but it is said
                continue
            searched += 1
            key = await adapter.search(t["track"], "track", library_keys=music, artist=t.get("artist"))
        if key and key not in track_keys:
            track_keys.append(key)
        elif not key:
            missing.append(t["track"])
    pushed = []
    for media, keys, suffix in (("Video", video_keys, ""), ("Audio", track_keys, " · Music")):
        if not keys:
            continue
        tail = suffix if video_keys and track_keys else ""
        pid = await adapter.upsert_playlist(who, title + tail, keys, media,
                                            aliases=tuple(a + tail for a in aliases))
        pushed.append({"title": title + tail, "items": len(keys), "key": str(pid) if pid else None})
    return {"pushed": pushed, "missing": missing}


# Jellyfin's home screen has no row for one collection (docs/MEDIA_SERVERS.md):
# the shelf says where it lives, so the gap is visible where it is met.
# In the household's (the owner's) language, as the shelves' names.
JELLYFIN_SHELF_NOTES = table("jf.shelf_note")
JELLYFIN_SHELF_NOTE = JELLYFIN_SHELF_NOTES["en"]


def _owner_language() -> str:
    """Blocking: the owner's language (services/user_language), English
    without an owner."""
    from src.database.connection import get_db_session
    from src.database.models import User
    from src.services.user_language import user_language
    with get_db_session() as db:
        owner = db.query(User.id).filter(User.is_admin == True).first()  # noqa: E712
    return user_language(owner[0]) if owner else "en"


async def push_collections(designs: list, *, keep: Collection[str] = (), adapter=None) -> dict:
    """The designer's shelves as Jellyfin collections: each one created or
    edited in place, its overview the designer's line plus where to find it
    (JELLYFIN_SHELF_NOTE); our earlier shelves not in this rotation removed
    (the titles in them stay), except those of the ``keep`` sections and, for
    each new shelf that could not be written, one of its library's earlier
    ones. Same snapshot as the Plex push."""
    from src.database.runner import run_write
    from src.services.app_state import set_state
    from src.services.app_state import get_state
    from src.services.plex_collections import (COLLECTION_PREFIX, kept_designs, poster_items,
                                               shelf_items, sort_title)
    from src.services.plex_playlists import push_poster
    adapter = _adapter(adapter)
    from src.database.runner import run_read
    note = JELLYFIN_SHELF_NOTES.get(await run_read(_owner_language), JELLYFIN_SHELF_NOTE)
    posters: dict = {}
    results: list = []
    unwritten: list = []        # the section of every shelf that failed
    prev: dict = {}
    try:
        prev = json.loads(await run_read(get_state, "curatarr_collections") or "{}")
        posters = {str(d.get("rating_key")): d.get("poster") for d in prev.get("designs", [])}
        results = kept_designs(prev, keep)
    except (ValueError, TypeError, AttributeError):
        prev = {}   # no usable snapshot: no posters to reuse, no shelf known by section
    created = deleted = 0
    stay = {d.get("title") for d in results}
    for i, d in enumerate(designs):
        try:
            line = (d.get("description") or "").strip()
            cid = await adapter.upsert_collection(
                None, d["title"], d["keys"],
                summary=f"{line}\n\n{note}" if line else note,
                sort_name=sort_title(i, d["title"]))
        except Exception as e:  # noqa: BLE001 - one shelf's failure must not cost the others; logged
            unwritten.append(str(d.get("section_key")))
            logger.warning("[collections] %r not written to Jellyfin: %s", d.get("title"), e)
            continue
        created += 1
        stay.add(d["title"])
        poster = await push_poster(None, cid, d["title"], poster_items(d), posters.get(str(cid)),
                                   upload=lambda _t, k, j: adapter.set_primary_image(k, j))
        results.append({"title": d["title"], "section_key": str(d.get("section_key")),
                        "count": len(d["keys"]), "rating_key": cid, "poster": poster,
                        "category": d.get("category"), "items": shelf_items(d)})
    # Jellyfin collections belong to no library, so only the snapshot knows
    # whose an earlier shelf is. One stays per failed write, not all of them:
    # the retry brings new names, and the shelves would pile up.
    for sec in set(unwritten):
        old = [d for d in kept_designs(prev, {sec}) if d.get("title") not in stay]
        results += old[:unwritten.count(sec)]
    stay |= {d.get("title") for d in results}
    for coll in await adapter.collections(COLLECTION_PREFIX):
        if coll["title"] not in stay:
            await adapter.remove_collection(coll["key"])
            deleted += 1
    if created:
        try:
            if not await adapter.collections_view_ready():
                await adapter.refresh_library()
                logger.info("[collections] Jellyfin's Collections library has no view yet; "
                            "a library scan was started so the shelves show")
        except Exception as e:  # noqa: BLE001 - the shelves exist; they show after Jellyfin's next scan; logged
            logger.warning("[collections] Jellyfin library scan not started: %s", e)
    await run_write(set_state, "curatarr_collections", json.dumps({
        "pushed_at": datetime.utcnow().isoformat(), "designs": results}))
    return {"created": created, "deleted": deleted, "failed": len(unwritten)}


async def add_to_watchlist(user_id: int, title: str, year: Optional[int] = None,
                           media_type: Optional[str] = None, *, adapter=None) -> dict:
    """``title`` onto this user's "Curatarr Watchlist" playlist. Only titles
    in the library: Jellyfin has no catalogue of the rest. A series goes on
    as its next unwatched episode. Never raises (the Plex function's contract)."""
    from src.database.runner import run_read
    from src.services.plex_playlists import _section_keys
    try:
        who = await server_user(user_id)
        if who is None:
            return failed("err.watchlist.no_jf_account")
        adapter = _adapter(adapter)
        cats = [media_type] if media_type in _KIND else ["movie", "show", "anime"]
        key = cat = None
        for c in cats:
            key = await adapter.search(title, _KIND[c], library_keys=await run_read(_section_keys, c), year=year)
            if key:
                cat = c
                break
        if not key:
            return failed("err.watchlist.jf_missing", title=title)
        if cat in ("show", "anime"):
            # The series id itself is no playlist entry: Jellyfin drops it
            # without a word, and this said ok over an empty watchlist
            # (a Jellyfin that had not attached its episodes yet).
            key = await adapter.next_episode(who, key)
            if not key:
                return failed("err.watchlist.jf_no_episode", title=title)
        from src.services.playlist_names import name as playlist_name, names as playlist_names
        from src.services.user_language import user_language
        wl = playlist_name("watchlist", await run_read(user_language, user_id))
        current = await adapter.playlist_keys(who, wl, aliases=playlist_names("watchlist"))
        if key not in current:
            await adapter.upsert_playlist(who, wl, current + [key], "Video", aliases=playlist_names("watchlist"))
        logger.info("[watchlist] user %d: %s on the Curatarr Watchlist (Jellyfin)", user_id, title)
        return {"ok": True, "matched": f"{title} ({year})" if year else title}
    except Exception as e:  # noqa: BLE001 - the contract is "never raises"; the caller logs the error text
        return {"ok": False, "error": str(e)}
