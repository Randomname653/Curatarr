"""Curatarr - music plays under a Plex track id the server no longer has.

A Plex music library that is built again gives every track a new rating
key. The plays keep the old one, and everything that asks about a played
song by its id found nothing for them: the moods and styles, the Wrap-Up's
songs and clips, the lyrics' listen counts, the track ratings. One rebuild
can leave a large share of the track ids dead. Plex's own history lists those plays without any key, so a
sync never brings the old ids back, and moving the plays cannot make it
import them twice.

Once a night the music plays under an id the local track index
(services/lyrics, plex_music.db) does not hold are checked with Plex. An
id it still has for the same song stays (the index had not seen it yet);
an id that holds another song now was handed out again, and its plays move
like a dead one's. Each moves to the track that has the same artist and
title today:

* one such track: that one ("only");
* several (an album and its deluxe edition, a live album): the one of the
  same length where the play knows its length ("length"), else the one on
  the play's album ("album"), else the earliest album's ("earliest");
* a length on both sides and none within LENGTH_SLACK_MS: not moved - that
  is another recording.

No match, no move: the id is asked again after RETRY_DAYS (the album may
come back). A member's track rating under a moved id moves with it unless
they rated the new id already. Every move is kept in ``music_key_moves``
with its old id, which is also how one is undone. Plex only.
"""
from __future__ import annotations

import logging
from collections import namedtuple
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import httpx
from src.services.i18n import num, spec

logger = logging.getLogger(__name__)

LENGTH_SLACK_MS = 3000
RETRY_DAYS = 30
MAX_KEYS = 30000            # ids looked at per run: one rebuild's worth, ~10 minutes of Plex at worst
_BATCH = 50                 # ids per Plex request
_CHUNK = 400                # ids per UPDATE (SQLite's variable cap is ~999)

Track = namedtuple("Track", "key album length year")


def _norm(s) -> str:
    from src.services.music_matcher import _normalize
    return _normalize(str(s or ""))


def _index_path() -> Optional[Path]:
    try:
        from src.services.lyrics import PLEX_MUSIC_DB_PATH
        return Path(PLEX_MUSIC_DB_PATH)
    except ImportError:                                      # pragma: no cover
        return None


def load_index(path) -> tuple[set, dict]:
    """(every track id the index holds, {(artist, title): [Track]}) over the
    tracks not gone. Read-only on the lyrics collector's database. Blocking."""
    from src.database.loop_guard import sqlite_connect
    con = sqlite_connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        rows = con.execute("select plex_rating_key, artist, title, album, duration_ms, album_year "
                           "from track_lyrics where gone = 0").fetchall()
    finally:
        con.close()
    live: set = set()
    by_song: dict = {}
    for key, artist, title, album, length, year in rows:
        live.add(str(key))
        if artist and title:
            by_song.setdefault((_norm(artist), _norm(title)), []).append(
                Track(str(key), _norm(album), int(length or 0), int(year or 0)))
    return live, by_song


def suspects(live: set, now: datetime, limit: int = MAX_KEYS) -> list:
    """[{key, title, artist, album, length, plays}] for the Plex ids of music
    plays the index does not hold, leaving out the ids already looked at in
    the last RETRY_DAYS. Blocking."""
    from sqlalchemy import func
    from src.database.connection import get_db_session
    from src.database.models import MusicKeyMove, WatchHistoryEntry as W
    from src.services.media_server.base import is_plex_key
    with get_db_session() as db:
        rows = (db.query(W.plex_item_id, func.max(W.title), func.max(W.series_title), func.max(W.album),
                         func.max(W.duration_ms), func.count())
                .filter(W.media_type == "music", W.plex_item_id.notlike("%:%"))
                .group_by(W.plex_item_id).all())
        recent = {k for (k,) in db.query(MusicKeyMove.old_key)
                  .filter(MusicKeyMove.checked_at >= now - timedelta(days=RETRY_DAYS))}
    out = [{"key": str(k), "title": t, "artist": a, "album": al, "length": int(d or 0), "plays": int(n)}
           for k, t, a, al, d, n in rows
           if is_plex_key(k) and str(k) not in live and str(k) not in recent and t and a]
    out.sort(key=lambda s: -s["plays"])
    return out[:limit]


def match(song: dict, tracks: list) -> tuple:
    """(new id, how) for one dead id's song, or (None, why not). Pure."""
    if not tracks:
        return None, "no_track"
    pool, how = list(tracks), None
    if song.get("length"):
        timed = [t for t in pool if t.length and abs(t.length - song["length"]) <= LENGTH_SLACK_MS]
        if timed:
            pool, how = timed, "length"
        else:
            pool = [t for t in pool if not t.length]
            if not pool:
                return None, "length_differs"
    if len(pool) == 1:
        return pool[0].key, how or "only"
    album = _norm(song.get("album"))
    same = [t for t in pool if album and t.album == album]
    if len(same) == 1:
        return same[0].key, "album"
    pool = same or pool
    best = min(pool, key=lambda t: (t.year or 9999, int(t.key) if t.key.isdigit() else 0))
    return best.key, "earliest"


def still_there(songs: list, items: dict) -> set:
    """The ids Plex still holds for the same song (the index had not seen
    them yet). An id that holds another song now was handed out again."""
    out = set()
    for s in songs:
        m = items.get(s["key"])
        if m and m.get("type") == "track" and _norm(m.get("title")) == _norm(s["title"]):
            out.add(s["key"])
    return out


def apply(moves: list, misses: list, now: datetime) -> dict:
    """Move the plays and track ratings of ``moves`` [(old, new, how, plays)]
    and file every id in ``music_key_moves``; ``misses`` [(old, why)] are
    filed to be asked again later. Blocking, one transaction."""
    from sqlalchemy import case
    from src.database.connection import get_db_session
    from src.database.models import MusicKeyMove, PlexRating, WatchHistoryEntry as W
    plays = ratings = 0
    with get_db_session() as db:
        for i in range(0, len(moves), _CHUNK):
            chunk = moves[i:i + _CHUNK]
            to = {old: new for old, new, _how, _n in chunk}
            plays += (db.query(W).filter(W.media_type == "music", W.plex_item_id.in_(list(to)))
                      .update({"plex_item_id": case(to, value=W.plex_item_id)}, synchronize_session=False))
            rated = {(u, k) for u, k in db.query(PlexRating.user_id, PlexRating.plex_item_id)
                     .filter(PlexRating.plex_item_id.in_(list(set(to.values()))))}
            moved_r: dict = {}
            for r in db.query(PlexRating).filter(PlexRating.plex_item_id.in_(list(to)),
                                                 PlexRating.media_type == "track"):
                new = to[r.plex_item_id]
                if (r.user_id, new) in rated:
                    continue          # the member rated the new id: that is the newer word
                moved_r[r.plex_item_id] = moved_r.get(r.plex_item_id, 0) + 1
                rated.add((r.user_id, new))
                r.plex_item_id = new
            ratings += sum(moved_r.values())
            for old, new, how, n in chunk:
                db.merge(MusicKeyMove(old_key=old, new_key=new, method=how, plays=n,
                                      ratings=moved_r.get(old, 0), checked_at=now))
        for old, why in misses:
            db.merge(MusicKeyMove(old_key=old, new_key=None, method=why, plays=0, ratings=0, checked_at=now))
        db.commit()
    return {"plays": plays, "ratings": ratings}


async def run_music_rekey(task=None, *, index_path=None, client_cls=None, now=None) -> dict:
    """The nightly pass (data_custodian). Returns its numbers; a server
    that is not Plex, no index yet or Plex away: nothing moved."""
    import asyncio
    from src.config import settings
    from src.database.runner import run_read, run_write
    from src.services.http_client import tls_context
    from src.services.media_server import active_kind
    from src.services.media_server.plex_http import items_by_key, plex_headers
    now = now or datetime.utcnow()
    if active_kind() != "plex":
        return {"skipped": "not plex"}
    url, token = settings.effective_plex_url, settings.effective_plex_token
    path = Path(index_path) if index_path else _index_path()
    if not url or not token or not path or not path.exists():
        return {"skipped": "no plex or no track index"}
    live, by_song = await asyncio.to_thread(load_index, path)
    if not live:
        return {"skipped": "track index empty"}     # every id would look dead
    songs = await run_read(suspects, live, now)
    if not songs:
        return {"checked": 0, "moved": 0}
    try:
        async with (client_cls or httpx.AsyncClient)(verify=tls_context(), timeout=60) as client:
            items = await items_by_key(client, url.rstrip("/"), plex_headers(token),
                                       [s["key"] for s in songs], batch=_BATCH)
    except (httpx.HTTPError, RuntimeError, ValueError) as e:
        logger.warning("[music-rekey] Plex not asked (%s): nothing moved", e)
        return {"checked": len(songs), "moved": 0, "error": str(e)}
    there = still_there(songs, items)
    moves, misses, how_many = [], [], {}
    for s in songs:
        if s["key"] in there:
            continue
        new, how = match(s, by_song.get((_norm(s["artist"]), _norm(s["title"])), []))
        how_many[how] = how_many.get(how, 0) + 1
        if new and new != s["key"]:
            moves.append((s["key"], new, how, s["plays"]))
        else:
            misses.append((s["key"], how))
    done = await run_write(apply, moves, misses, now)
    out = {"checked": len(songs), "still_there": len(there), "moved": len(moves),
           "plays": done["plays"], "ratings": done["ratings"], "unmatched": len(misses), "by": how_many}
    if moves or misses:
        logger.info("[music-rekey] %d dead track ids: %d moved (%d plays, %d ratings), %d without a "
                    "match; %d still on the server. By: %s", len(moves) + len(misses), len(moves),
                    done["plays"], done["ratings"], len(misses), len(there), how_many)
    if task is not None:
        try:
            from src.services.task_monitor import task_monitor
            task_monitor.update(task, processed=len(songs), total=len(songs),
                                message=spec("task.rekey.done", moves=num(len(moves)), plays=num(done["plays"])))
        except Exception:  # noqa: BLE001 - progress card only
            pass
    return out
