"""Curatarr — a film Plex counted as played that nobody watched: a check.

Plex writes a history event when a play passes about 90 % of the film, and
a mark as played writes none. Jumping to the end to check a transcode, the
subtitles or the audio track therefore reads exactly like two hours of film
(a film seen once can stand at several "viewings", the others being such
checks). The event itself carries only the time, device and
account.

The session watcher (services/plex_sessions) reads /status/sessions every
few minutes anyway; each read is kept here for ``KEEP_DAYS``. A film's play
is judged only when those reads cover its whole run without a gap: if they
saw it playing (not paused) for less than ``SHARE`` of its length, it was a
check. It is then stored like a mark - seen, but no viewing with a time and
a length (``source="marked"``, wrapup_facts.a_play). Without full coverage
(the app was down, the watcher off, a read failed) a play counts as before.
Episodes are left alone: at 20-odd minutes one missed read is a quarter.
"""
import json
import logging
from datetime import datetime, timedelta
from typing import Optional

from src.database.connection import get_db_session
from src.database.models import SessionPoll
from src.services.clock import utc_from_timestamp

logger = logging.getLogger(__name__)

KEEP_DAYS = 14
SHARE = 0.25                     # less than this of the film seen playing: a check
MIN_FILM_MS = 40 * 60_000        # shorter items: one missed read is too much of them
_QUIET_FACTOR = 3                # plex_sessions.QUIET_FACTOR: the longest regular gap


def record(now: datetime, sessions: list) -> None:
    """Store one read (``sessions``: LiveSession) and drop the old ones."""
    items = [[s.item_key, int(s.position_ms or 0), bool(s.paused)] for s in sessions]
    with get_db_session() as db:
        db.add(SessionPoll(polled_at=now, items=json.dumps(items)))
        db.query(SessionPoll).filter(
            SessionPoll.polled_at < now - timedelta(days=KEEP_DAYS)).delete(synchronize_session=False)
        db.commit()


def load(since: datetime, until: datetime, session=None) -> list:
    """[(polled_at, [[item key, position, paused], ...]), ...] in time order.
    ``session``: the caller's (the sync passes its own)."""
    with (session or get_db_session)() as db:
        rows = (db.query(SessionPoll.polled_at, SessionPoll.items)
                .filter(SessionPoll.polled_at >= since, SessionPoll.polled_at <= until)
                .order_by(SessionPoll.polled_at).all())
    out = []
    for at, raw in rows:
        try:
            out.append((at, json.loads(raw or "[]")))
        except ValueError:
            out.append((at, []))
    return out


def verdict(polls: list, item_key: str, viewed_at: datetime, duration_ms: int,
            base_s: int) -> Optional[str]:
    """"check", "viewing", or None when the reads do not cover the run (or
    the item is no film-length one). ``viewed_at``: when Plex counted it."""
    if not duration_ms or duration_ms < MIN_FILM_MS or base_s <= 0:
        return None
    run = timedelta(milliseconds=duration_ms)
    max_gap = timedelta(seconds=base_s * (_QUIET_FACTOR + 1))
    start = viewed_at - run
    times = [at for at, _ in polls]
    before = [t for t in times if t <= start]
    after = [t for t in times if t >= viewed_at - max_gap]
    if not before or not after:
        return None
    inside = [before[-1]] + [t for t in times if start < t < viewed_at] + [after[0]]
    if any(b - a > max_gap for a, b in zip(inside, inside[1:])):
        return None
    # what follows the count is the last tenth at most (credits), not more film
    lo, hi = viewed_at - 2 * run, viewed_at + run / 10 + timedelta(seconds=base_s)
    seen = sum(1 for at, items in polls if lo <= at <= hi
               for key, _pos, paused in items if str(key) == str(item_key) and not paused)
    return "check" if seen * base_s * 1000 < SHARE * duration_ms else "viewing"


def _ts(entry: dict) -> Optional[datetime]:
    ts = entry.get("viewedAt") or entry.get("lastViewedAt")
    return utc_from_timestamp(int(ts)) if ts else None


def window(entries: list) -> Optional[tuple]:
    """(since, until) of the reads the films among ``entries`` need."""
    spans = [(_ts(e), int(e.get("duration") or 0)) for e in entries
             if e.get("_category") == "movie" and _ts(e) and int(e.get("duration") or 0) >= MIN_FILM_MS]
    if not spans:
        return None
    return (min(t - timedelta(milliseconds=2 * d) for t, d in spans) - timedelta(hours=1),
            max(t for t, _ in spans) + timedelta(hours=1))


def mark_seek_checks(entries: list, polls: list, base_s: int) -> int:
    """Flag the film plays the reads show as checks ``_marked`` (and
    ``_seek_check``, so they never finish an earlier unfinished viewing)."""
    n = 0
    for e in entries:
        if e.get("_category") != "movie" or e.get("_marked") or e.get("_in_progress"):
            continue
        at = _ts(e)
        if at and verdict(polls, str(e.get("ratingKey") or ""), at,
                          int(e.get("duration") or 0), base_s) == "check":
            e["_marked"] = e["_seek_check"] = True
            n += 1
    return n
