"""Curatarr — plays filed under a Plex rating key that now belongs to another show.

Plex hands the newest rating keys out again once their items are deleted. A
history event keeps its own episode title, season and number from the day it
was watched, but its ``grandparentTitle`` names whatever show holds the key
NOW. A household that watches a show and deletes it saw the next show added
inherit those plays (2026-12: 21 plays of four other series filed under one
show nobody watched, read back as "rewatched 15 times").

One episode key holding two different real titles is the trace: an item has
one title (a placeholder like "Episode 5" renamed later is no evidence). Plex
is asked what the key holds today; the plays whose title is not that
episode's were filed under the wrong show. Each one moves to the show another
play of the same episode (title, season, number) under another key names,
when exactly one does; otherwise it keeps the play and loses the show it
never belonged to (``series_title`` NULL, key ``reused:<key>`` so no later
sync or orphan pass ties it to the key's new owner again).

A key with only ONE foreign play shows no trace in the history and stays
as it is; the sync's listing no longer lends such a play its metadata
(plex_sync._owner_history_entries).
"""
import logging
import re
from collections import defaultdict
from typing import Optional

import httpx

from src.database.connection import get_db_session
from src.database.models import WatchHistoryEntry
from src.database.runner import run_read, run_write
from src.services.http_client import tls_context
from src.services.media_server.base import is_plex_key
from src.services.media_server.plex_http import items_by_key

logger = logging.getLogger(__name__)

SERIES_TYPES = ("show", "anime")
REUSED_PREFIX = "reused:"
_BATCH = 50
# Titles Plex's agents give an episode before its real one arrives.
_PLACEHOLDER = re.compile(r"(episode|folge|épisode|episodio|ep\.?|tba|tbd)?\s*[#\d.\s]*")


def real_title(title: Optional[str]) -> str:
    """The title compared, casefolded; "" for none or a placeholder."""
    t = (title or "").strip().casefold()
    return "" if not t or _PLACEHOLDER.fullmatch(t) else t


def suspect_keys(rows: list) -> dict:
    """{(user_id, key): [row, ...]} for the Plex episode keys whose plays
    carry two or more different real titles. ``rows``: dicts with id,
    user_id, plex_item_id, title, season, episode, series_title."""
    groups: dict = defaultdict(list)
    for r in rows:
        if is_plex_key(r["plex_item_id"]):
            groups[(r["user_id"], r["plex_item_id"])].append(r)
    return {k: v for k, v in groups.items()
            if len({real_title(r["title"]) for r in v} - {""}) > 1}


def foreign_rows(groups: dict, current: dict) -> list:
    """The rows of ``groups`` whose title is not the one their key's episode
    has today. ``current``: {key: (plex type, title)}; a key Plex no longer
    has, or that names no episode (a whole series matched to one key), is
    left alone: nothing says which of its plays are the stray ones."""
    out = []
    for (_uid, key), rows in groups.items():
        kind, title = current.get(key, (None, None))
        now = real_title(title)
        if kind != "episode" or not now:
            continue
        out.extend(r for r in rows if real_title(r["title"]) not in ("", now))
    return out


def resolve(row: dict, candidates: list) -> Optional[tuple]:
    """(series_title, key) of the one show another play of this episode is
    filed under, or None when none or several are. ``candidates``: rows of
    the same user with the same real title, season and number."""
    hits = {(c["series_title"], c["plex_item_id"]) for c in candidates
            if c["plex_item_id"] != row["plex_item_id"] and c["series_title"]
            and not str(c["plex_item_id"]).startswith(REUSED_PREFIX)}
    shows = {s for s, _ in hits}
    if len(shows) != 1:
        return None
    return sorted(hits)[0]


def _row(e: WatchHistoryEntry) -> dict:
    return {"id": e.id, "user_id": e.user_id, "plex_item_id": e.plex_item_id, "title": e.title,
            "season": e.season, "episode": e.episode, "series_title": e.series_title}


def load_suspects(session=None) -> dict:
    """The suspect groups, read from the plays of shows and anime: SQL finds
    the keys with more than one title, Python drops the placeholders."""
    from sqlalchemy import func
    with (session or get_db_session)() as db:
        keys = (db.query(WatchHistoryEntry.user_id, WatchHistoryEntry.plex_item_id)
                .filter(WatchHistoryEntry.media_type.in_(SERIES_TYPES))
                .group_by(WatchHistoryEntry.user_id, WatchHistoryEntry.plex_item_id)
                .having(func.count(func.distinct(func.lower(WatchHistoryEntry.title))) > 1)
                .all())
        rows = []
        for uid, key in keys:
            if not is_plex_key(key):
                continue
            rows.extend(_row(e) for e in db.query(WatchHistoryEntry).filter(
                WatchHistoryEntry.user_id == uid, WatchHistoryEntry.plex_item_id == key,
                WatchHistoryEntry.media_type.in_(SERIES_TYPES)))
    return suspect_keys(rows)


async def current_items(plex_url: str, headers: dict, keys: list, client_cls=None) -> dict:
    """{key: (type, title)} of what Plex holds under each key today. A key
    Plex no longer has is simply absent."""
    async with (client_cls or httpx.AsyncClient)(verify=tls_context(), timeout=30) as client:
        items = await items_by_key(client, plex_url, headers, keys, batch=_BATCH)
    return {k: (m.get("type"), m.get("title")) for k, m in items.items()}


def _delete_plays(db, ids: list) -> None:
    """Delete these plays and their Shoko reports (shoko_watch_sync points
    at the play)."""
    from src.database.models import ShokoWatchSync
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        db.query(ShokoWatchSync).filter(ShokoWatchSync.watch_history_id.in_(part)).delete(
            synchronize_session=False)
        db.query(WatchHistoryEntry).filter(WatchHistoryEntry.id.in_(part)).delete(
            synchronize_session=False)


def refile(foreign: list, session=None) -> dict:
    """Move each stray play to its show, or off the key it was never
    watched under; a play the target already holds (same user, same moment)
    is that play's copy and is deleted instead. Returns {"moved": n,
    "unfiled": n, "merged": n}."""
    moved = unfiled = 0
    copies: list = []
    # a play under a key that holds strays is no witness for another
    strays = {f["plex_item_id"] for f in foreign}
    with (session or get_db_session)() as db:
        for r in foreign:
            e = db.get(WatchHistoryEntry, r["id"])
            if e is None or e.plex_item_id != r["plex_item_id"]:
                continue
            want = real_title(e.title)
            same = [_row(c) for c in db.query(WatchHistoryEntry).filter(
                WatchHistoryEntry.user_id == e.user_id,
                WatchHistoryEntry.media_type.in_(SERIES_TYPES),
                WatchHistoryEntry.episode == e.episode,
                WatchHistoryEntry.id != e.id,
            ) if c.season == e.season and c.plex_item_id not in strays
                and real_title(c.title) == want]
            hit = resolve(_row(e), same)
            target = hit[1] if hit else f"{REUSED_PREFIX}{e.plex_item_id}"[:64]
            # The sync files the history event under its old key again on
            # every run; moving it each time stacked one copy per sync on the
            # show (2026-12: a 12-episode series read back with 16 viewings of
            # each episode). The same episode only: a bulk mark gives many
            # episodes one moment, and an unfiled key holds several episodes.
            if want and any(c.season == e.season and real_title(c.title) == want
                   for c in db.query(WatchHistoryEntry.season, WatchHistoryEntry.title).filter(
                       WatchHistoryEntry.user_id == e.user_id,
                       WatchHistoryEntry.plex_item_id == target,
                       WatchHistoryEntry.viewed_at == e.viewed_at,
                       WatchHistoryEntry.episode == e.episode,
                       WatchHistoryEntry.id != e.id,
                   ).execution_options(include_orphaned=True)):
                copies.append(e.id)
                continue
            if hit:
                e.series_title, e.plex_item_id = hit
                moved += 1
            else:
                e.series_title = None
                e.plex_item_id = target
                unfiled += 1
        if copies:
            _delete_plays(db, copies)
        db.commit()
    return {"moved": moved, "unfiled": unfiled, "merged": len(copies)}


def drop_copies(session=None) -> int:
    """Delete the extra copies of an episode play: rows of one user, key,
    moment, episode and title. The refile loop above left up to 16 copies of
    a viewing before it was closed; they read as replays ("watched episode 9
    forty-nine times"). The oldest row stays and takes what only a copy
    holds (duration, position, player). A date-only or Netflix row is left
    alone: two viewings of a day share its midnight. Returns the count."""
    from sqlalchemy import func, or_
    with (session or get_db_session)() as db:
        rows = (db.query(WatchHistoryEntry.id, WatchHistoryEntry.user_id,
                         WatchHistoryEntry.plex_user_id,
                         WatchHistoryEntry.plex_item_id, WatchHistoryEntry.viewed_at,
                         WatchHistoryEntry.season, WatchHistoryEntry.episode,
                         WatchHistoryEntry.title, WatchHistoryEntry.source,
                         WatchHistoryEntry.orphaned_at)
                .filter(WatchHistoryEntry.media_type.in_(SERIES_TYPES),
                        WatchHistoryEntry.viewed_at.isnot(None),
                        or_(WatchHistoryEntry.date_only.is_(None),
                            WatchHistoryEntry.date_only == False),  # noqa: E712
                        func.coalesce(WatchHistoryEntry.source, "") != "netflix")
                .execution_options(include_orphaned=True)
                .order_by(WatchHistoryEntry.id).all())
        kept: dict = {}
        extra: dict = {}
        for r in rows:
            key = (r.user_id, r.plex_user_id, r.plex_item_id, r.viewed_at, r.season,
                   r.episode, (r.title or "").casefold(), r.source, r.orphaned_at is None)
            if key in kept:
                extra[r.id] = kept[key]
            else:
                kept[key] = r.id
        if extra:
            for copy_id, keep_id in extra.items():
                keep, copy = db.get(WatchHistoryEntry, keep_id), db.get(WatchHistoryEntry, copy_id)
                for f in _FILLED:
                    if getattr(keep, f) in (None, "") and getattr(copy, f) not in (None, ""):
                        setattr(keep, f, getattr(copy, f))
            db.flush()
            _delete_plays(db, list(extra))
            db.commit()
    return len(extra)


# what a copy may hold that the row kept lacks
_FILLED = ("duration_ms", "view_offset_ms", "player", "platform", "genres", "tmdb_id",
           "series_title", "album")


async def repair_reused_keys(plex_url: str, headers: dict, session=None,
                             client_cls=None) -> dict:
    """The whole pass: suspects from the database, today's items from Plex,
    the stray plays refiled. {"checked": keys, "moved": n, "unfiled": n}.
    ``session`` / ``client_cls``: the caller's (the sync passes its own)."""
    dropped = await run_write(drop_copies, session)
    if dropped:
        logger.info("Reused Plex keys: %d extra copy(ies) of a play deleted", dropped)
    groups = await run_read(load_suspects, session)
    if not groups:
        return {"checked": 0, "moved": 0, "unfiled": 0, "merged": 0, "dropped": dropped}
    try:
        current = await current_items(plex_url, headers, sorted({k for _, k in groups}), client_cls)
    except (httpx.HTTPError, RuntimeError, ValueError) as e:
        # nothing is refiled on a guess: the next sync asks again
        logger.warning("Reused Plex keys: today's items not read (%s), nothing refiled", e)
        return {"checked": len(groups), "moved": 0, "unfiled": 0, "merged": 0,
                "dropped": dropped, "error": str(e)}
    foreign = foreign_rows(groups, current)
    done = (await run_write(refile, foreign, session) if foreign
            else {"moved": 0, "unfiled": 0, "merged": 0})
    if foreign:
        logger.info("Reused Plex keys: %d play(s) filed under another show's key - "
                    "%d moved to their own show, %d kept without one, %d already there",
                    len(foreign), done["moved"], done["unfiled"], done["merged"])
    return {"checked": len(groups), "dropped": dropped, **done}
