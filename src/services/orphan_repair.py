"""
Curatarr - Orphaned Library Repair Service

Finds Plex history plays from library sections Curatarr has no category for
and that Curatarr does not hold yet, and lets the owner bring them in or
leave them out.

Two kinds of section turn up: one Plex still has (a library added after the
setup) gets its category like any other library; one Plex no longer has (a
library deleted or rebuilt) can only be read from the history once. Plex
lists a deleted library's plays without an item id, so each is matched to
the item it names: a song through the local track index, anything else
through the plays Curatarr already stores of the same title. A section dealt
with (left out, or read in) is remembered, so the check stops naming it.
"""

import asyncio
import bisect
import calendar
import json
import logging
from collections import Counter
from datetime import datetime

import httpx
from src.services.clock import utc_from_timestamp
from src.services.i18n import error_of
from src.services.media_server.plex_http import page_listing, plex_headers

from src.config import settings
from src.database.connection import get_db_session
from src.database.models import LibraryConfig, WatchHistoryEntry
from src.database.runner import run_read, run_write
from src.services.http_client import tls_context

logger = logging.getLogger(__name__)

PLEX_TYPE_NUM = {"movie": "1", "show": "4", "anime": "4", "music": "10"}
TYPE_FROM_PLEX = {"movie": "movie", "episode": "show", "track": "music"}
CATEGORIES = ("anime", "music", "movie", "show")

# {section id: "ignore" | "imported"}: sections the owner dealt with.
SETTLED_KEY = "orphan_sections_settled"
# A stored play of the same title this far from Plex's stamp (or an hour or
# two later: rows a sync on a machine running Central European time wrote
# carry its local time) is the same play.
_CLOCK_SHIFTS = (0, 3600, 7200)


def _plex_is_active() -> bool:
    """Plex history sections mean nothing on a Jellyfin install, even with a
    Plex still named in .env (a server switch needs both): its sections are
    not this install's libraries."""
    from src.services.media_server import active_kind
    return active_kind() == "plex"


def _norm(s) -> str:
    from src.services.music_matcher import _normalize
    return _normalize(str(s or ""))


def _epoch(dt: datetime) -> int:
    return calendar.timegm(dt.timetuple())


def settled() -> dict:
    from src.services.app_state import get_state
    try:
        got = json.loads(get_state(SETTLED_KEY) or "{}")
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def _settle(section_ids: list, how: str) -> None:
    """Remember sections as dealt with. Writer thread."""
    from src.services.app_state import set_state
    if not section_ids:
        return
    got = settled()
    got.update({str(s): how for s in section_ids})
    set_state(SETTLED_KEY, json.dumps(got, sort_keys=True))


def _stored_plays() -> dict:
    """{normalized title: sorted epoch seconds} of every stored play, the
    hidden ones of media gone from the server included. Blocking."""
    from src.database import orphaned
    names: dict = {}
    out: dict = {}
    with get_db_session() as db:
        orphaned.include(db)
        for title, viewed in db.query(WatchHistoryEntry.title, WatchHistoryEntry.viewed_at).filter(
                WatchHistoryEntry.viewed_at.isnot(None)).yield_per(5000):
            if title not in names:
                names[title] = _norm(title)
            if names[title]:
                out.setdefault(names[title], []).append(_epoch(viewed))
    for stamps in out.values():
        stamps.sort()
    return out


def already_have(stored: dict, item: dict) -> bool:
    """True when Curatarr holds this history play: a stored play of the same
    title at its stamp (a song's whole length apart at most: Plex stamps a
    song's end in one place and its start in the other)."""
    from src.services.plex_sync import _same_play_s
    stamps = stored.get(_norm(item.get("title")))
    if not stamps or not item.get("viewedAt"):
        return False
    ts, slack = int(item["viewedAt"]), _same_play_s(item)
    for shift in _CLOCK_SHIFTS:
        i = bisect.bisect_left(stamps, ts + shift - slack)
        if i < len(stamps) and stamps[i] <= ts + shift + slack:
            return True
    return False


async def _plex_history_and_sections() -> tuple:
    """(history events, {section id: (title, type)} of the sections Plex has),
    or (None, {}) when Plex does not answer."""
    plex_url = settings.effective_plex_url
    headers = plex_headers(settings.effective_plex_token)
    async with httpx.AsyncClient(verify=tls_context(), timeout=60) as client:
        r = await page_listing(client, f"{plex_url}/status/sessions/history/all",
                               headers=headers, params={"sort": "viewedAt:desc"})
        if r.status_code != 200:
            return None, {}
        live: dict = {}
        try:
            s = await client.get(f"{plex_url}/library/sections",
                                 headers={**headers, "Accept": "application/json"})
            if s.status_code == 200:
                for d in (s.json().get("MediaContainer") or {}).get("Directory") or []:
                    if d.get("key") is not None:
                        live[str(d["key"])] = (d.get("title") or "", d.get("type") or "")
        except (httpx.HTTPError, ValueError) as e:
            logger.debug("Plex sections not read: %s", e)
    return r.items, live


async def detect_orphaned_sections(fetched: tuple = None) -> list:
    """The sections whose history holds plays Curatarr is missing:
    [{section_id, count, plex_types, sample_titles, suggested_category,
    live, title}], ``count`` being the plays not stored yet. Sections the
    owner dealt with are left out. ``fetched``: the (history, sections)
    a caller already read (the whole history is minutes of Plex paging)."""
    if not _plex_is_active():
        return []
    if not settings.effective_plex_url or not settings.effective_plex_token:
        return []

    def _skip():
        with get_db_session() as db:
            known = {c.plex_section_key for c in db.query(LibraryConfig).all()}
        return known | set(settled())

    skip = await run_read(_skip)
    items, live = fetched or await _plex_history_and_sections()
    if not items:
        return []
    candidates = [it for it in items
                  if str(it.get("librarySectionID", "?")) not in skip
                  and it.get("librarySectionID") is not None]
    if not candidates:
        return []
    stored = await run_read(_stored_plays)

    unknown: dict = {}
    for item in candidates:
        if already_have(stored, item):
            continue
        sid = str(item["librarySectionID"])
        data = unknown.setdefault(sid, {"count": 0, "types": Counter(), "titles": set()})
        data["count"] += 1
        data["types"][item.get("type", "?")] += 1
        title = item.get("grandparentTitle") or item.get("title", "")
        if title:
            data["titles"].add(title)

    result = []
    for sid, data in sorted(unknown.items(), key=lambda x: -x[1]["count"]):
        dominant_type = data["types"].most_common(1)[0][0] if data["types"] else "?"
        result.append({
            "section_id": sid,
            "count": data["count"],
            "plex_types": dict(data["types"]),
            "sample_titles": list(data["titles"])[:8],
            "suggested_category": TYPE_FROM_PLEX.get(dominant_type, "show"),
            "live": sid in live,
            "title": live.get(sid, ("", ""))[0] or None,
        })
    return result


async def refresh_orphan_state(fetched: tuple = None) -> list:
    """Run the check and store what it found for Settings > Health
    (services/notifications._orphan_section_items); "" when nothing."""
    from src.services.app_state import set_state
    from src.services.notifications import ORPHAN_STATE_KEY
    orphans = await (detect_orphaned_sections(fetched) if fetched else detect_orphaned_sections())
    found = [{"section_id": o.get("section_id"), "count": o.get("count")} for o in orphans or []]
    await run_write(set_state, ORPHAN_STATE_KEY, json.dumps(found) if found else "")
    return found


def _known_items() -> tuple:
    """({(series, title): plex id}, {(series, season, episode): plex id}) of
    the Plex plays stored, the newest play's id winning. Blocking."""
    from src.database import orphaned
    from src.services.media_server.base import is_plex_key
    by_title: dict = {}
    by_episode: dict = {}
    W = WatchHistoryEntry
    with get_db_session() as db:
        orphaned.include(db)
        rows = db.query(W.series_title, W.title, W.season, W.episode, W.plex_item_id).filter(
            W.viewed_at.isnot(None)).order_by(W.viewed_at).yield_per(5000)
        for series, title, season, episode, key in rows:
            if not is_plex_key(key):
                continue
            by_title[(_norm(series), _norm(title))] = key
            if season is not None and episode is not None and series:
                by_episode[(_norm(series), season, episode)] = key
    return by_title, by_episode


def _load_track_index() -> dict:
    """{(artist, title): [Track]} of the local Plex track index, {} without
    one. Blocking."""
    from src.services import music_rekey
    path = music_rekey._index_path()
    if not path or not path.exists():
        return {}
    try:
        return music_rekey.load_index(path)[1]
    except Exception as e:  # noqa: BLE001 - songs then fall back to the stored plays
        logger.warning("Orphan repair: track index not read: %s", e)
        return {}


def resolve_key(item: dict, tracks: dict, by_title: dict, by_episode: dict):
    """The Plex id a history play without one stands for, or None: a song
    through the track index (the album decides between versions), an episode
    by its show, season and number, anything through the stored plays of
    the same title. Pure."""
    from src.services import music_rekey
    series, title = _norm(item.get("grandparentTitle")), _norm(item.get("title"))
    if not title:
        return None
    if item.get("type") == "track" and series:
        key, _how = music_rekey.match({"album": item.get("parentTitle")}, tracks.get((series, title), []))
        if key:
            return key
    if item.get("type") == "episode" and item.get("parentIndex") is not None \
            and item.get("index") is not None:
        key = by_episode.get((series, int(item["parentIndex"]), int(item["index"])))
        if key:
            return key
    return by_title.get((series, title))


async def _configure_live(mappings: list, live: dict) -> int:
    """Map sections Plex still has like the library settings do; the next
    sync reads their whole history (plex_sync.follow_libraries)."""
    if not mappings:
        return 0

    def _write():
        from src.services.app_state import get_state
        with get_db_session() as db:
            for m in mappings:
                sid = str(m["section_id"])
                if db.query(LibraryConfig).filter_by(plex_section_key=sid).first():
                    continue
                title, plex_type = live[sid]
                db.add(LibraryConfig(plex_section_key=sid, plex_section_title=title or f"Library {sid}",
                                     plex_section_type=plex_type or m.get("plex_type") or "show",
                                     media_category=m["category"]))
            db.commit()
        if get_state("last_sync_at"):
            from src.services.plex_sync import follow_libraries
            follow_libraries([str(m["section_id"]) for m in mappings])

    await run_write(_write)
    return len(mappings)


async def apply_orphan_mapping(mappings: list) -> dict:
    """
    Apply the owner's choices for orphaned sections.
    mappings: [{section_id, category, title}]

    "ignore" leaves a section out for good. A section Plex still has gets
    its category (the next sync reads it). A section Plex no longer has has
    its plays read from the history once, each matched to an item when Plex
    lists it without one; Curatarr's own copies of a play are not added again.
    """
    if not _plex_is_active():
        return error_of("err.orphans.plex_only")
    plex_url = settings.effective_plex_url
    headers = plex_headers(settings.effective_plex_token)

    ignored = [str(m["section_id"]) for m in mappings if m.get("category") == "ignore"]
    active = [m for m in mappings if m.get("category") in CATEGORIES]

    all_items, live = await _plex_history_and_sections()
    if all_items is None:
        await run_write(_settle, ignored, "ignore")
        await refresh_orphan_state()
        return {"saved": len(active), "synced": 0, **error_of("err.orphans.history_failed")}

    configured = await _configure_live([m for m in active if str(m["section_id"]) in live], live)
    gone = [m for m in active if str(m["section_id"]) not in live]
    section_map = {str(m["section_id"]): m["category"] for m in gone}

    synced = unresolved = 0
    if section_map:
        # history/all is EVERY Plex account's plays, each tagged with accountID.
        # Crediting them all to the admin moved a member's watches into the
        # admin's taste vector and drop centroid — and out of Pillar III, the one
        # place their engagement protects their shows. Resolve each account to
        # its local user; only an unresolvable account is parked on the admin
        # (where /admin/re-attribute can still move it).
        def _users() -> list:
            from types import SimpleNamespace
            from src.database.models import User
            with get_db_session() as db:
                return [SimpleNamespace(id=u.id, is_admin=u.is_admin,
                                        plex_username=u.plex_username,
                                        plex_user_id=u.plex_user_id)
                        for u in db.query(User).all()]

        from src.services.plex_sync import _fetch_account_to_user_map, fetch_players
        acct_map = await _fetch_account_to_user_map(plex_url, headers,
                                                    await run_read(_users))
        players = await fetch_players(plex_url, headers)
        tracks = await asyncio.to_thread(_load_track_index)
        stored = await run_read(_stored_plays)
        by_title, by_episode = await run_read(_known_items)

        # Find admin user, dedupe and insert: read-modify-write, so ONE helper
        # on the writer thread.
        def _import_entries() -> tuple:
            with get_db_session() as db:
                from src.database import orphaned
                from src.database.models import User
                # a hidden play (its media gone for now) is still a play: a copy
                # beside it doubles once the media is back
                orphaned.include(db)
                admin = db.query(User).filter_by(is_admin=True).first()
                admin_user_id = admin.id if admin else None
                admin_plex_id = admin.plex_user_id if admin else "1"

                existing_keys = set()
                for row in db.query(
                    WatchHistoryEntry.user_id,
                    WatchHistoryEntry.plex_item_id,
                    WatchHistoryEntry.viewed_at,
                ).all():
                    existing_keys.add((row.user_id, row.plex_item_id, row.viewed_at))

                synced = unresolved = 0
                for item in all_items:
                    sid = str(item.get("librarySectionID", "?"))
                    if sid not in section_map:
                        continue
                    viewed_at_ts = item.get("viewedAt")
                    if not viewed_at_ts or already_have(stored, item):
                        continue
                    category = section_map[sid]
                    rating_key = str(item.get("ratingKey") or "") or \
                        resolve_key(item, tracks, by_title, by_episode)
                    if not rating_key:
                        unresolved += 1
                        continue

                    viewed_at = utc_from_timestamp(int(viewed_at_ts))
                    acc = str(item.get("accountID") or "")
                    owner = acct_map.get(acc) if acc else None
                    uid = owner.id if owner else admin_user_id
                    plex_uid = ((owner.plex_user_id if owner else None)
                                or acc or str(admin_plex_id))
                    dedup = (uid, rating_key, viewed_at)
                    # The admin-parked copy an earlier (pre-attribution) repair
                    # wrote counts too: re-attribution moves it, a re-run must
                    # not add a second copy beside it.
                    if dedup in existing_keys or \
                            (admin_user_id, rating_key, viewed_at) in existing_keys:
                        continue

                    genres_list = [g.get("tag", "") for g in (item.get("Genre") or [])]

                    # Plex history events are typically completed plays. Honor any
                    # `viewOffset` returned (in-progress); else assume completed.
                    # A history event carries no duration: that is no reason to call
                    # it unfinished (such plays would read as
                    # 0 h in the wrap-up); its length is estimated downstream.
                    duration_ms = item.get("duration")
                    view_offset_ms = item.get("viewOffset") or duration_ms
                    completed = not duration_ms or (
                        view_offset_ms is None or view_offset_ms >= duration_ms * 0.9
                    )

                    try:
                        _player = players.get(int(item.get("deviceID")), (None, None))
                    except (TypeError, ValueError):
                        _player = (None, None)
                    db.add(WatchHistoryEntry(
                        user_id=uid,
                        plex_user_id=str(plex_uid),
                        plex_item_id=rating_key,
                        title=item.get("title", ""),
                        media_type=category,
                        series_title=item.get("grandparentTitle"),
                        season=int(item["parentIndex"]) if item.get("parentIndex") else None,
                        episode=int(item["index"]) if item.get("index") else None,
                        viewed_at=viewed_at,
                        duration_ms=duration_ms,
                        view_offset_ms=view_offset_ms,
                        completed=completed,
                        genres=",".join(g for g in genres_list if g),
                        tmdb_id=None,
                        player=_player[0], platform=_player[1],
                    ))
                    existing_keys.add(dedup)
                    synced += 1

                db.commit()
            return synced, unresolved

        synced, unresolved = await run_write(_import_entries)

    await run_write(_settle, ignored, "ignore")
    await run_write(_settle, list(section_map), "imported")
    await refresh_orphan_state((all_items, live))
    logger.info("Orphan repair: %d section(s) mapped, %d left out, %d play(s) imported, "
                "%d without a match left out", len(active), len(ignored), synced, unresolved)
    return {"saved": len(active), "configured": configured, "synced": synced,
            "unresolved": unresolved, "ignored": len(ignored)}
