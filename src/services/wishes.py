"""
Curatarr — music wishes (the Wanted list) and their push to SoulSync.

Artists asked for while no arr is configured become ``MusicWish`` rows; the
owner fulfils them in SoulSync. The HTTP routes, their auth dependencies and
``WishRequest`` live in ``src/routers/library.py``; this module holds what
they do.
"""

import json
import logging
from datetime import datetime
from typing import Callable, Optional

from src.database.models import User
from src.services.i18n import UserError

logger = logging.getLogger(__name__)


# None until the first warning: time.monotonic() counts from boot, so a 0.0
# start swallowed the first one on a host up for less than the window.
_wish_lookup_warned_at: Optional[float] = None


def _wish_in_library(title: str, mbid: Optional[str]) -> Optional[bool]:
    """True/False from the Plex artist index; None when the index could not
    be read - "unknown", which the UI must not show as "not in library"."""
    global _wish_lookup_warned_at
    try:
        from src.services.lyrics import plex_artist_lookup
        return plex_artist_lookup(name=title, mbid=mbid) is not None
    except Exception as e:
        import time as _t
        # once a minute: list_wishes looks up every row
        now = _t.monotonic()
        if _wish_lookup_warned_at is None or now - _wish_lookup_warned_at > 60:
            _wish_lookup_warned_at = now
            logger.warning("[wishes] Plex artist lookup failed for %r - "
                           "in_library unknown: %s", title, e)
        return None


def list_wishes(user: User, is_deleted: Callable[..., bool]) -> dict:
    """The open wishes, newest first. ``is_deleted(name, mbid)`` flags
    artists the owner deleted."""
    from src.database.connection import get_db_session
    from src.database.models import MusicWish
    with get_db_session() as db:
        names = {uid: (n or f"user {uid}")
                 for uid, n in db.query(User.id, User.plex_username).all()}
        rows = (db.query(MusicWish).filter(MusicWish.resolved_at.is_(None))
                .order_by(MusicWish.created_at.desc()).all())
        wishes = [{"id": w.id, "title": w.title, "mbid": w.mbid, "source": w.source, "note": w.note,
                   "created_at": w.created_at.isoformat() if w.created_at else None,
                   "in_library": _wish_in_library(w.title, w.mbid),
                   "deleted": is_deleted(w.title, w.mbid),
                   # Household list: everyone sees who asked; the owner or
                   # the one who asked may take a wish back.
                   "wished_by": names.get(w.user_id, f"user {w.user_id}"),
                   "own": w.user_id == user.id,
                   "can_remove": bool(user.is_admin) or w.user_id == user.id,
                   "soulsync": _json_or_none(w.soulsync)}
                  for w in rows]
    return {"wishes": wishes, "total": len(wishes), "soulsync_ready": _soulsync_ready()}


def add_wish(user: User, title: Optional[str], mbid: Optional[str],
             source: str, note: Optional[str]) -> dict:
    """Add a wish; a second one for the same artist (by mbid, else name)
    returns the existing row. Members have an hourly budget and a cap on
    open wishes, since every wish is work for the owner."""
    from sqlalchemy import func
    from src.database.connection import get_db_session
    from src.database.models import MusicWish
    from src.services import rate_limit as _rl
    title = (title or "").strip()
    if not title:
        raise UserError(400, "err.arr.need_title")
    member = not user.is_admin
    in_lib = _wish_in_library(title, mbid)
    with get_db_session() as db:
        q = db.query(MusicWish).filter(MusicWish.resolved_at.is_(None))
        dup = (q.filter(MusicWish.mbid == mbid).first() if mbid else None) \
            or q.filter(func.lower(MusicWish.title) == title.lower()).first()
        if dup:
            return {"ok": True, "id": dup.id, "already": True, "in_library": in_lib}
        if member:
            open_n = q.filter(MusicWish.user_id == user.id).with_entities(func.count(MusicWish.id)).scalar() or 0
            if open_n >= _rl.MEMBER_OPEN_WISHES:
                raise UserError(429, "err.wish.too_many", count=open_n)
            _rl.enforce("wish", user.id, _rl.MEMBER_WISHES_PER_HOUR, 3600,
                        "err.rate.wishes")
        w = MusicWish(user_id=user.id, title=title, mbid=mbid, source=source, note=note)
        db.add(w)
        db.flush()
        wid = w.id
    return {"ok": True, "id": wid, "already": False, "in_library": in_lib}


def remove_wish(wish_id: int, user: User) -> dict:
    """The owner removes any wish; a member only their own."""
    from src.database.connection import get_db_session
    from src.database.models import MusicWish
    with get_db_session() as db:
        w = db.query(MusicWish).filter(MusicWish.id == wish_id).first()
        # A member probing someone else's wish id learns nothing: 404 either way.
        if not w or (not user.is_admin and w.user_id != user.id):
            raise UserError(404, "err.wish.none")
        w.resolved_at = datetime.utcnow()
    return {"ok": True}


def _soulsync_ready() -> bool:
    """SoulSync is set up, so the owner's wishes can go to its wishlist."""
    from src.services.soulsync_client import _configured
    return _configured()


def _json_or_none(raw):
    try:
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None


# A wish sends at most this many of the artist's streamed tracks.
_WISH_TRACKS_MAX = 100


def _wish_spotify_tracks(user_id: int, artist: str) -> list:
    """What ``user_id`` streamed on Spotify by ``artist`` and the music
    server does not have, as SoulSync wishlist entries, most played first."""
    from sqlalchemy import func
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    from src.services.soulsync_client import spotify_track_data
    with get_db_session() as db:
        rows = (db.query(W.spotify_uri, func.max(W.title), func.max(W.album))
                .filter(W.user_id == user_id, W.media_type == "music", W.source == "spotify",
                        W.plex_item_id.like("spotify%"), W.spotify_uri.like("spotify:track:%"),
                        func.lower(W.series_title) == (artist or "").strip().lower())
                .group_by(W.spotify_uri)
                .order_by(func.count(W.id).desc(), func.max(W.title))
                .limit(_WISH_TRACKS_MAX).all())
    return [d for d in (spotify_track_data(u, t, artist, a) for u, t, a in rows) if d]


async def send_wish_to_soulsync(wish_id: int) -> dict:
    """Send an open wish to SoulSync's wishlist: the tracks the wisher
    streamed on Spotify by that artist. A sent wish remembers what SoulSync
    did with it."""
    from src.database.connection import get_db_session
    from src.database.models import MusicWish
    from src.database.runner import run_read, run_write
    from src.services.soulsync_client import wishlist_tracks

    def _load():
        with get_db_session() as db:
            w = (db.query(MusicWish)
                 .filter(MusicWish.id == wish_id, MusicWish.resolved_at.is_(None)).first())
            return (w.user_id, w.title) if w else None

    found = await run_read(_load)
    if not found:
        raise UserError(404, "err.wish.none_open")
    if not _soulsync_ready():
        raise UserError(409, "err.wish.no_soulsync")
    tracks = await run_read(_wish_spotify_tracks, *found)
    res = await wishlist_tracks(tracks)
    if res.get("sent"):
        note = {k: res[k] for k in ("sent", "added", "already", "refused", "rejected")}
        note["at"] = datetime.utcnow().isoformat()

        def _store():
            with get_db_session() as db:
                w = db.get(MusicWish, wish_id)
                if w:
                    w.soulsync = json.dumps(note)
        await run_write(_store)
    return res
