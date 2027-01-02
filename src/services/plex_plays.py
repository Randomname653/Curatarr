"""
Curatarr - Plex plays written to the watch history

One sync's entries as rows: whose play each is, whether it is stored already
or ends one that was only begun, and the ids its title is known by.
"""

import calendar
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from sqlalchemy import func

from src.database import orphaned
from src.database.models import MediaIdentity, User, WatchHistoryEntry
from src.services import clock
from src.services.reused_keys import real_title

logger = logging.getLogger(__name__)

# How far back a finished view may reach to claim an earlier unfinished row as
# its own beginning. Long enough to cover "started it, finished it next
# weekend"; short enough that an abandonment from months ago stays its own
# piece of history instead of being rewritten as today's viewing.
RESUME_WINDOW_DAYS = 30

# Plex sometimes truncates seconds between the section listing and the history.
SAME_PLAY_S = 90

# New history rows per commit in a sync.
_WRITE_BATCH = 2000

_ID_NAMES = ("tmdb_id", "tvdb_id", "imdb_id", "anidb_id", "anilist_id", "mal_id")


def same_play_s(entry: dict) -> int:
    """How far apart the listing's and the history's stamp of ONE play may
    lie. Plex truncates seconds for video; for a song the two stamps are the
    start and the end of it, so the window is the song's length."""
    if entry.get("type") == "track" or entry.get("_category") == "music":
        # a history event carries no length: a song's typical one
        return max(SAME_PLAY_S, int(entry.get("duration") or 360_000) // 1000)
    return SAME_PLAY_S


def player_of(device_id, rating_key: str, ts: int, play_devices: dict, players: dict) -> tuple:
    """(player name, platform) of one play: its own history event's device,
    else the event of the same item within 90 s (a listed play)."""
    if device_id is None:
        near = [(abs(t - ts), d) for t, d in play_devices.get(str(rating_key), ()) if abs(t - ts) <= SAME_PLAY_S]
        device_id = min(near)[1] if near else None
    try:
        return players.get(int(device_id), (None, None)) if device_id is not None else (None, None)
    except (TypeError, ValueError):
        return None, None


def refiled_elsewhere(db, user_id: int, viewed_at: datetime, entry: dict) -> bool:
    """True when this episode play is stored under another key already: the
    reused-key pass (services/reused_keys) moved it off the key its history
    event still names, and inserting it again would stack one copy per sync.
    Same user, same moment, same season, episode and real title is the same
    play."""
    if entry.get("_category") not in ("show", "anime") or entry.get("index") is None:
        return False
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


@dataclass
class HistoryWalk:
    """What Plex's history and account list say about single plays."""
    account_at: dict        # (rating key, time) -> account id
    events: dict            # rating key -> [(time, account id)]
    account_names: dict     # the server's own account id -> name
    devices: dict           # rating key -> [(time, device id)]
    players: dict           # device id -> (name, platform)

    def account_of(self, rating_key: str, ts: int) -> Optional[int]:
        """The account that played the item in that second, else the one of
        the nearest event within 90 s."""
        exact = self.account_at.get((rating_key, ts))
        if exact is not None:
            return exact
        candidates = self.events.get(rating_key)
        if not candidates:
            return None
        best = min(candidates, key=lambda c: abs(c[0] - ts))
        return best[1] if abs(best[0] - ts) <= SAME_PLAY_S else None


@dataclass
class Written:
    """What one sync did to the history."""
    synced: int = 0
    skipped: int = 0
    resumed: int = 0        # unfinished rows promoted to the finished view
    unattributed: int = 0   # plays of an account nobody here has, filed with the owner
    new_plays: list = field(default_factory=list)   # for the watched-a-recommendation follow-up


class _Members:
    """Which user here an account on the Plex server is."""

    def __init__(self, users: list, account_names: dict):
        # An account shared from plex.tv comes under its global id, the one
        # the login stored.
        self._by_plex_id = {u.plex_user_id: u for u in users}
        self.owner = next((u for u in users if u.is_admin), users[0] if users else None)
        self._by_account: dict = {}
        for local_id, name in account_names.items():
            if local_id == "1":
                # accountID=1 is always the Plex server owner
                self._by_account[local_id] = self.owner
            elif name:
                matched = next((u for u in users if u.plex_username.lower() == name.lower()), None)
                if matched:
                    self._by_account[local_id] = matched
        logger.info("Resolved account map: %d of %d server accounts are members here",
                    len(self._by_account), len(account_names))
        logger.debug("Resolved account map: %s",
                     {k: v.plex_username for k, v in self._by_account.items()})
        logger.debug("DB users: %s", [(u.id, u.plex_user_id, u.plex_username) for u in users])
        logger.debug("local_account_map (raw names): %s", account_names)

    def of(self, account_id) -> Optional[User]:
        if account_id is None:
            return None
        return self._by_account.get(str(account_id)) or self._by_plex_id.get(str(account_id))


class _Stored:
    """The plays of the listed items the history holds already.

    Only the items this sync carries are read: every lookup is keyed by one
    of their rating keys, and the whole table is a few hundred thousand rows,
    mostly Spotify plays no Plex key can match."""

    def __init__(self, db, users: list, entries: list):
        self._db = db
        self.exact: set = set()     # (user, item, viewed_at)
        # Unix times per (user, item): a history event whose seconds differ
        # from the listing's lastViewedAt is still the same play.
        self._times: dict = {}
        self._newest: dict = {}
        self._ended: set = set()    # ids of the begun rows a view of this sync finished
        listed = sorted({str(e.get("ratingKey", "")) for e in entries} - {""})
        for i in range(0, len(listed), 500):
            for row in db.query(
                WatchHistoryEntry.user_id,
                WatchHistoryEntry.plex_item_id,
                WatchHistoryEntry.viewed_at,
            ).filter(   # user_id first: idx_wh_user_item leads with it
                WatchHistoryEntry.user_id.in_([u.id for u in users]),
                WatchHistoryEntry.plex_item_id.in_(listed[i:i + 500]),
            ):
                self.exact.add((row.user_id, row.plex_item_id, row.viewed_at))
                if row.viewed_at is not None:
                    self.note(row.user_id, row.plex_item_id, calendar.timegm(row.viewed_at.utctimetuple()))

    def note(self, user_id: int, rating_key: str, ts: int) -> None:
        self._times.setdefault((user_id, rating_key), []).append(ts)

    def times(self, user_id: int, rating_key: str) -> list:
        return self._times.get((user_id, rating_key), [])

    def moved(self, row: WatchHistoryEntry, viewed_at: datetime) -> None:
        """Give a stored row the time of the view it turned out to be."""
        self.exact.discard((row.user_id, row.plex_item_id, row.viewed_at))
        row.viewed_at = viewed_at
        self.exact.add((row.user_id, row.plex_item_id, viewed_at))

    def finished(self, row: WatchHistoryEntry, viewed_at: datetime) -> None:
        """Make a begun row the view that finished it: from here on it is
        that view, and no other one's beginning."""
        self.moved(row, viewed_at)
        row.completed = True
        self._ended.add(row.id)
        self.note(row.user_id, row.plex_item_id, calendar.timegm(viewed_at.utctimetuple()))

    def newest(self, rating_key: str):
        """The newest stored play of an item: the metadata a history event
        the listing did not carry lacks."""
        if rating_key not in self._newest:
            self._newest[rating_key] = (
                self._db.query(WatchHistoryEntry.duration_ms, WatchHistoryEntry.genres, WatchHistoryEntry.tmdb_id)
                .filter(WatchHistoryEntry.plex_item_id == rating_key)
                .order_by(WatchHistoryEntry.viewed_at.desc()).first())
        return self._newest[rating_key]

    def unfinished(self, user_id: int, rating_key: str, since: Optional[datetime] = None,
                   until: Optional[datetime] = None) -> Optional[WatchHistoryEntry]:
        """The newest row of an item begun and not finished. A Netflix play
        of the same film is its own viewing.

        The times are compared here, not in the query: the session does not
        autoflush, so the table still has a row this sync moved where it was.
        Flushing instead would hold SQLite's write lock for the whole walk."""
        rows = self._db.query(WatchHistoryEntry).filter(
            WatchHistoryEntry.user_id == user_id,
            WatchHistoryEntry.plex_item_id == rating_key,
            WatchHistoryEntry.completed == False,  # noqa: E712
            func.coalesce(WatchHistoryEntry.source, "") != "netflix",
        ).all()
        open_rows = [row for row in rows if row.id not in self._ended
                     and (since is None or row.viewed_at >= since)
                     and (until is None or row.viewed_at <= until)]
        return max(open_rows, key=lambda row: row.viewed_at, default=None)

    def beginning_of(self, user_id: int, rating_key: str, viewed_at: datetime) -> Optional[WatchHistoryEntry]:
        """The unfinished row a view finished at ``viewed_at`` began with.
        Bounded: an abandonment from months ago is real history, not the
        first half of today's viewing."""
        return self.unfinished(user_id, rating_key,
                               since=viewed_at - timedelta(days=RESUME_WINDOW_DAYS), until=viewed_at)


class _Identities:
    """The ids a title is known by (MediaIdentity), a series under its own key."""

    def __init__(self, db):
        self._db = db
        self._noted: dict = {}

    def note(self, entry: dict, rating_key: str, media_type: str) -> tuple:
        """Store what the entry says about its title; returns the key it is
        stored under and the TMDB id of the play."""
        series_key = entry.get("grandparentRatingKey") if media_type in ("show", "anime") else None
        ids = self._series_ids(entry, str(series_key)) if series_key else self._own_ids(entry)
        key = str(series_key) if series_key else rating_key

        known = self._noted.get(key)
        if not known:
            known = self._find(key)
            if not known:
                known = MediaIdentity(
                    plex_rating_key=key,
                    media_type=media_type,
                    title=entry.get("grandparentTitle") or entry.get("title") or "",
                    year=entry.get("year"),
                )
                self._db.add(known)
            self._noted[key] = known
        for name, value in ids.items():
            if name == "imdb_id":
                if value:
                    known.imdb_id = str(value)
            elif _number(value) is not None:
                setattr(known, name, _number(value))
        return key, _number(ids["tmdb_id"])

    def _find(self, key: str) -> Optional[MediaIdentity]:
        return self._db.query(MediaIdentity).filter(MediaIdentity.plex_rating_key == key).first()

    def _own_ids(self, entry: dict) -> dict:
        return {name: entry.get(f"_{name}") for name in _ID_NAMES}

    def _series_ids(self, entry: dict, series_key: str) -> dict:
        """An episode's own TMDB id names the episode, never its series."""
        series = self._find(series_key)
        if series:
            return {name: getattr(series, name) for name in _ID_NAMES}
        return {**self._own_ids(entry), "tmdb_id": None}


def _number(value: Any) -> Optional[int]:
    return int(value) if value and str(value).isdigit() else None


@dataclass
class _Play:
    """One entry, with whose play it is and how far it came."""
    entry: dict
    user: User
    account_id: Any         # None when Plex names no account
    rating_key: str
    ts: int
    viewed_at: datetime
    in_progress: bool
    duration_ms: Any = None
    offset_ms: Any = None
    completed: bool = True

    def measure(self) -> None:
        self.duration_ms = self.entry.get("duration")
        self.offset_ms = self.entry.get("viewOffset", 0) if self.in_progress else self.duration_ms
        if self.in_progress and self.duration_ms and self.duration_ms > 0:
            self.completed = min(1.0, (self.offset_ms or 0) / self.duration_ms) >= 0.9


class _Writer:
    def __init__(self, db, entries: list, walk: HistoryWalk, genres: dict):
        self.db, self.walk, self.genres = db, walk, genres
        self.out = Written()
        users = db.query(User).all()
        self.members = _Members(users, walk.account_names)
        self.stored = _Stored(db, users, entries)
        self.identities = _Identities(db)

    def write(self, entry: dict) -> None:
        play = self._play_of(entry)
        if play is None or self._nothing_new(play):
            return
        if entry.get("_history_extra"):
            self._complete(play)
        play.measure()
        if self._same_second(play) or self._continues(play):
            return
        if entry.get("_history_extra") and refiled_elsewhere(self.db, play.user.id, play.viewed_at, entry):
            self.out.skipped += 1
            return
        self._insert(play)

    def _play_of(self, entry: dict) -> Optional[_Play]:
        """Whose play an entry is. None: nobody's here, or no play at all."""
        rating_key = str(entry.get("ratingKey", ""))
        # /library/sections/all uses lastViewedAt (unix ts), not viewedAt
        stamp = entry.get("lastViewedAt") or entry.get("viewedAt")
        if not rating_key or not stamp:
            return None
        ts = int(stamp)
        in_progress = entry.get("_in_progress", False)
        # The history has no row for a play still in progress: the owner's.
        account_id = entry.get("_account_id")
        if account_id is None and not in_progress:
            account_id = self.walk.account_of(rating_key, ts)
        user = self.members.of(account_id)
        if user is None:
            if entry.get("_account_id") is not None:
                # A member's own history row whose account is no Curatarr
                # user: never parked on the admin.
                self.out.skipped += 1
                return None
            # No account known, or one that has not logged in here yet: filed
            # with the owner under its own account id, for the re-attribution.
            user = self.members.owner
            if account_id is not None:
                self.out.unattributed += 1
            if not user:
                return None
        return _Play(entry, user, account_id, rating_key, ts, clock.utc_from_timestamp(ts), in_progress)

    def _nothing_new(self, play: _Play) -> bool:
        """A check, a mark or a history event of a play that is stored."""
        entry, times = play.entry, self.stored.times(play.user.id, play.rating_key)
        if entry.get("_seek_check") and times:
            # a check finishes nothing: an earlier play stands for the film
            self.out.skipped += 1
            return True
        if entry.get("_marked") and times:
            # Started, then marked: that unfinished row is the viewing. It
            # keeps its own evening and the minutes really watched; only
            # "finished" comes from the mark.
            begun = self.stored.beginning_of(play.user.id, play.rating_key, play.viewed_at)
            if begun is not None:
                begun.completed = True
                self.out.resumed += 1
            else:
                self.out.skipped += 1
            return True
        if entry.get("_history_extra") and any(abs(t - play.ts) <= same_play_s(entry) for t in times):
            self.out.skipped += 1
            return True
        return False

    def _complete(self, play: _Play) -> None:
        """Length, genres and TMDB id a history event lacks, from the item's
        newest stored play."""
        entry = play.entry
        if entry.get("duration") and entry.get("Genre"):
            return
        newest = self.stored.newest(play.rating_key)
        if newest is None:
            return
        entry["duration"] = entry.get("duration") or newest.duration_ms
        if not entry.get("Genre") and newest.genres:
            entry["Genre"] = [{"tag": g} for g in newest.genres.split(",") if g]
        if newest.tmdb_id and not entry.get("_tmdb_id"):
            entry["_tmdb_id"] = str(newest.tmdb_id)

    def _same_second(self, play: _Play) -> bool:
        """The very play is stored; one in progress may have come further."""
        if (play.user.id, play.rating_key, play.viewed_at) not in self.stored.exact:
            return False
        if play.in_progress and play.offset_ms:
            # By its time too, or an earlier play of the item would be changed.
            row = self.db.query(WatchHistoryEntry).filter(
                WatchHistoryEntry.user_id == play.user.id,
                WatchHistoryEntry.plex_item_id == play.rating_key,
                WatchHistoryEntry.viewed_at == play.viewed_at,
            ).first()
            if row:
                row.view_offset_ms = int(play.offset_ms)
                row.completed = play.completed
        self.out.skipped += 1
        return True

    def _continues(self, play: _Play) -> bool:
        """A begun row goes on, or is finished by this play. Plex moves the
        stamp of an unfinished item and lists the finished one elsewhere: a
        new row each time would turn one viewing into several."""
        if play.in_progress:
            begun = self.stored.unfinished(play.user.id, play.rating_key)
            if begun is None or begun.viewed_at == play.viewed_at:
                return False
            self.stored.moved(begun, play.viewed_at)
            begun.view_offset_ms = int(play.offset_ms or 0)
            begun.completed = play.completed
            self.out.skipped += 1
            return True
        begun = self.stored.beginning_of(play.user.id, play.rating_key, play.viewed_at)
        if begun is None:
            return False
        self.stored.finished(begun, play.viewed_at)
        begun.view_offset_ms = int(play.offset_ms) if play.offset_ms else None
        self.out.resumed += 1
        return True

    def _insert(self, play: _Play) -> None:
        entry, user = play.entry, play.user
        genres = ",".join(g for g in (x.get("tag", "") for x in (entry.get("Genre") or [])) if g)
        if not genres:
            genres = ",".join(self.genres.get(play.rating_key, {}).get("genres", []))
        media_type = entry.get("_category", "other")
        series_title, season, episode = entry.get("grandparentTitle"), entry.get("parentIndex"), entry.get("index")
        player, platform = player_of(entry.get("_device_id"), play.rating_key, play.ts,
                                     self.walk.devices, self.walk.players)
        identity_key, tmdb_id = self.identities.note(entry, play.rating_key, media_type)
        # The Plex accountID lives on plex_user_id so re-attribution can
        # find the row even if the Curatarr user_id was a fallback.
        account = str(play.account_id) if play.account_id is not None else str(user.plex_user_id or "")
        self.db.add(WatchHistoryEntry(
            user_id=user.id,
            plex_user_id=account or str(user.plex_user_id),
            plex_item_id=play.rating_key,
            title=entry.get("title") or "",
            media_type=media_type,
            series_title=series_title,
            season=int(season) if season else None,
            episode=int(episode) if episode else None,
            viewed_at=play.viewed_at,
            duration_ms=int(play.duration_ms) if play.duration_ms else None,
            view_offset_ms=int(play.offset_ms) if play.offset_ms else None,
            completed=play.completed,
            genres=genres,
            tmdb_id=tmdb_id,
            # a track's album (Plex: the parent); NULL for video
            album=((entry.get("parentTitle") or "")[:512] or None) if media_type == "music" else None,
            # Seen, but not when or for how long (wrapup_facts.a_play).
            source="marked" if entry.get("_marked") else None,
            player=player, platform=platform,
        ))
        self.stored.note(user.id, play.rating_key, play.ts)
        self.stored.exact.add((user.id, play.rating_key, play.viewed_at))
        # A play recovered from old history is not news to follow up.
        if not entry.get("_backfill") and not entry.get("_marked"):
            self.out.new_plays.append({
                "user_id": user.id,
                # the series' key for an episode, as CachedRecommendation stores it
                "identity_key": identity_key,
                "title": entry.get("title", ""),
                "series_title": series_title,
                "media_type": media_type,
                "tmdb_id": tmdb_id,
                "viewed_at": play.viewed_at.isoformat(),
            })
        self.out.synced += 1
        # A first or backlog sync is 10^4-10^5 rows: one commit at the end
        # would hold SQLite's write lock for the whole flush. Chunks are safe
        # to re-run: the duplicate check reads the table, and the watermark
        # only moves after a complete sync.
        if self.out.synced % _WRITE_BATCH == 0:
            self.db.commit()


def write_plays(entries: list, walk: HistoryWalk, genres: dict, session: Callable) -> Written:
    """Write one sync's entries. ``genres``: rating key -> {"genres": [...]}
    of the items whose entry has none. Synchronous, for a worker thread."""
    with session() as db:
        # A hidden play of a gone item is still a stored play: the duplicate
        # check must see it (database/orphaned).
        orphaned.include(db)
        writer = _Writer(db, entries, walk, genres)
        for entry in entries:
            writer.write(entry)
        db.commit()
    return writer.out
