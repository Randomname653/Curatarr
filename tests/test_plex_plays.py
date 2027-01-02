"""What a Plex sync writes to the watch history.

Pinned through ``sync_plex_history`` on the real app database. The entries
come from a stand-in for the library listings, the history's accounts and
devices from a stand-in for its walk; looked at are the rows, the ids per
title, the counts and what the follow-up of a recommendation is told.

    python tests/test_plex_plays.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import calendar
import copy
import logging
import sqlite3
import threading
import types
from datetime import datetime, timedelta

from sqlalchemy import event

conn = app_db()

from src.database.connection import get_db_session  # noqa: E402
from src.database.models import AppState, LibraryConfig, MediaIdentity, User, WatchHistoryEntry as W  # noqa: E402
from src.services import plex_sync as ps, reused_keys  # noqa: E402
from src.services.app_state import get_datetime, set_datetime, set_state  # noqa: E402

LAST = datetime(2026, 9, 1, 20, 0, 0)
AT = LAST + timedelta(hours=1)
T = calendar.timegm(AT.utctimetuple())
DAY = 86_400
OWNER = {"id": 1, "plex_user_id": "1001", "plex_username": "owner", "is_admin": True}
MEMBER = {"id": 2, "plex_user_id": "314", "plex_username": "Member", "is_admin": False}


class _Lines(logging.Handler):
    """The services' log, wherever the code that writes a line lives."""
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append((record.levelname, record.getMessage()))


log = _Lines()
logging.getLogger("src.services").addHandler(log)
logging.getLogger("src.services").setLevel(logging.DEBUG)


class Client:
    """Plex's accounts (id -> name) and the genres of single items."""
    accounts, genres = {}, {}

    def __init__(self, **_kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, headers=None, params=None):
        if url.endswith("/accounts"):
            found = [{"id": k, "name": v} for k, v in self.accounts.items()]
            return types.SimpleNamespace(status_code=200, json=lambda: {"MediaContainer": {"Account": found}})
        tags = self.genres.get(url.rsplit("/", 1)[1])
        if tags is None:
            return types.SimpleNamespace(status_code=404, text="")
        inner = "".join(f'<Genre tag="{g}"/>' for g in tags)
        return types.SimpleNamespace(status_code=200, text=f"<M><Video>{inner}<Media/></Video></M>")


async def nothing(*a, **kw):
    return None


async def no_members(*a, **kw):
    return [], False


async def nothing_begun(*a, **kw):
    return []


async def none_refiled(*a, **kw):
    return {"moved": 0, "unfiled": 0}


ps.settings = types.SimpleNamespace(effective_plex_url="http://plex.invalid", effective_plex_token="tok",
                                    PLEX_SESSION_POLL_S=0)
ps.httpx = types.SimpleNamespace(AsyncClient=Client, HTTPError=OSError)
ps.begun_items = nothing_begun
ps._member_history_entries = no_members
ps._sync_music_ratings = ps._add_missed_views = nothing
reused_keys.repair_reused_keys = none_refiled


class Run:
    """One sync. ``stored``: rows from before. ``events``: rating key ->
    [(time, account)], the history near which a play finds its account;
    ``exact`` the same by (key, time)."""
    def __init__(self, entries, *, stored=(), ids=(), users=(OWNER, MEMBER), refuse=None, **plex):
        with get_db_session() as db:
            for table in (LibraryConfig, AppState, W, MediaIdentity, User):
                db.query(table).delete()
            db.commit()
            db.add(LibraryConfig(plex_section_key="1", plex_section_title="Films", plex_section_type="movie",
                                 media_category="movie"))
            db.add_all([User(**u) for u in users])
            db.commit()
            for row in stored:
                db.add(W(**{"user_id": 1, "plex_user_id": "1001", "title": "Old", "media_type": "movie",
                            "completed": True, **row}))
                db.commit()
            db.add_all([MediaIdentity(**{"media_type": "show", "title": "Known", **i}) for i in ids])
            db.commit()
        set_state(ps.OWNER_BACKFILL_KEY, "1")
        set_state(ps.MEMBER_BACKFILL_KEY, "1")
        set_datetime("last_sync_at", LAST)
        self.sync(entries, refuse=refuse, **plex)

    def sync(self, entries, *, accounts=None, exact=None, events=None, devices=None, players=None, genres=None,
             refuse=None):
        self.hits, self.threads, self.reads, self.error, log.lines = None, set(), [], None, []
        Client.accounts, Client.genres = accounts or {}, genres or {}

        async def listed(*a, **kw):
            return types.SimpleNamespace(entries=copy.deepcopy(list(entries)), failed=[], read_whole=[])

        async def walked(url, headers, since_ts=None, capture=None):
            capture["devices"] = devices or {}
            return exact or {}, events or {}

        async def known_players(*a, **kw):
            return players or {}

        def told(hits):
            self.hits = hits

        def watch(_c, _cur, sql, params, _ctx, _many):
            if "watch_history" in sql and not sql.startswith("INSERT"):
                self.reads.append((sql, params))
            if sql.startswith("INSERT INTO watch_history"):
                self.threads.add(threading.current_thread().name.rsplit("_", 1)[0])
                if refuse and refuse in str(params):
                    raise sqlite3.IntegrityError("refused")

        ps.played_items, ps._fetch_plex_history_lookup, ps.fetch_players = listed, walked, known_players
        ps._process_rec_watch_hits = told
        event.listen(conn.engine, "before_cursor_execute", watch)
        try:
            self.result = asyncio.run(ps.sync_plex_history(force=True, recompute_taste=False))
        except Exception as e:  # noqa: BLE001 - looked at by the check
            self.result, self.error = {}, e
        finally:
            event.remove(conn.engine, "before_cursor_execute", watch)
        with get_db_session() as db:
            db.info["include_orphaned"] = True
            self.rows = [{c.name: getattr(r, c.name) for c in W.__table__.columns}
                         for r in db.query(W).order_by(W.id)]
            self.ids = {i.plex_rating_key: {c.name: getattr(i, c.name) for c in MediaIdentity.__table__.columns}
                        for i in db.query(MediaIdentity)}
        return self

    def got(self, *names):
        return [tuple(r[n] for n in names) for r in self.rows]

    @property
    def counts(self):
        return tuple(self.result.get(k) for k in ("synced", "skipped", "resumed", "unattributed"))

    def lines(self, *parts):
        return [(lv, m) for lv, m in log.lines if any(p in m for p in parts)]


def play(key, at=T, **more):
    return {"ratingKey": key, "lastViewedAt": at, "title": f"Title {key}", "duration": 6_000_000,
            "Genre": [{"tag": "Drama"}], "_category": "movie", **more}


def begun(key, at=T, offset=600_000, **more):
    return play(key, at, viewOffset=offset, _in_progress=True, **more)


def old(key, at=AT, **more):
    return {"plex_item_id": key, "viewed_at": at, **more}


def days(n):
    return AT - timedelta(days=n)


print("\n-- what a row holds --")
r = Run([play(10, _tmdb_id="77", year=2020, Genre=[{"tag": "Drama"}, {}, {"tag": "War"}], viewOffset=5,
              parentTitle="Box A")])
row = {k: v for k, v in r.rows[0].items() if v is not None and k != "id"}
check("a film: its time, length, genres and TMDB id, finished and seen to its end", row == {
    "user_id": 1, "plex_user_id": "1001", "plex_item_id": "10", "title": "Title 10", "media_type": "movie",
    "viewed_at": AT, "duration_ms": 6_000_000, "view_offset_ms": 6_000_000, "completed": True,
    "genres": "Drama,War", "tmdb_id": 77}, row)
check("... counted", r.counts == (1, 0, 0, 0) and r.result["total_fetched"] == 1, r.result)
check("... written by a worker thread, neither the loop's nor the writer's", r.threads == {"asyncio"}, r.threads)
r = Run([play("m", _category="music", grandparentTitle="Artist A", parentTitle="B" * 600, parentIndex="2",
              index="7"),
         play("n", _category="music", parentTitle=""),
         play("e", _category="show", grandparentTitle="Series A", parentTitle="Season 1", parentIndex=0, index=0)])
check("a song has its album, cut to what the column holds; an episode has none",
      r.got("album", "series_title", "season", "episode") == [
          ("B" * 512, "Artist A", 2, 7), (None, None, None, None), (None, "Series A", None, None)],
      r.got("album", "series_title", "season", "episode"))
r = Run([{"ratingKey": "x", "viewedAt": T}, play("y", _tmdb_id="n/a", duration=None), play("", T), play("z", None),
         play("v", str(T + 5), viewedAt=T)])
check("what Plex leaves out stays empty; without a key or a time there is no play",
      r.got("plex_item_id", "title", "media_type", "duration_ms", "view_offset_ms", "completed", "genres",
            "tmdb_id") == [("x", "", "other", None, None, True, "", None),
                           ("y", "Title y", "movie", None, None, True, "Drama", None),
                           ("v", "Title v", "movie", 6_000_000, 6_000_000, True, "Drama", None)]
      and r.counts == (3, 0, 0, 0), r.rows)
check("... and the listing's own stamp goes before the event's", r.rows[2]["viewed_at"] == AT + timedelta(seconds=5))
r = Run([play("a", Genre=None), play("b", Genre=[{"tag": ""}]), play("c", Genre=None)], genres={"a": ["War", "", "Spy"]})
check("genres the listing lacks come from the item itself", r.got("genres") == [("War,,Spy",), ("",), ("",)],
      r.got("genres"))

print("\n-- whose play it is --")
NAMES = {"1": "Member", "5": "MEMBER", "6": "", "9": "Stranger"}
r = Run([play("a"), play("b"), play("c"), play("d"), play("e"), play("f")], accounts=NAMES,
        exact={("a", T): 1, ("b", T): 5, ("c", T): 314, ("d", T): 9, ("e", T): 6, ("a", T + 1): 5})
check("the server's owner, a member by name or by Plex id; an unknown account waits with the owner", r.got(
    "plex_item_id", "user_id", "plex_user_id") == [
        ("a", 1, "1"), ("b", 2, "5"), ("c", 2, "314"), ("d", 1, "9"), ("e", 1, "6"), ("f", 1, "1001")], r.rows)
check("... and is counted, a play without any account is not", r.counts == (6, 0, 0, 2), r.counts)
check("the names stay out of INFO", r.lines("Resolved account map", "DB users", "raw names") == [
    ("INFO", "Resolved account map: 2 of 4 server accounts are members here"),
    ("DEBUG", "Resolved account map: {'1': 'owner', '5': 'Member'}"),
    ("DEBUG", "DB users: [(1, '1001', 'owner'), (2, '314', 'Member')]"),
    ("DEBUG", "local_account_map (raw names): {'1': 'Member', '5': 'MEMBER', '6': '', '9': 'Stranger'}")],
    r.lines("account map", "DB users", "raw names"))
r = Run([play("a"), play("b"), play("c"), play("d")], accounts=NAMES, exact={("d", T): 1},
        events={"a": [(T - 80, 9), (T + 90, 9), (T - 30, 5)], "b": [(T + 90, 5)], "c": [(T - 91, 5)], "d": [(T, 5)]})
check("no event in that second: the nearest within 90 seconds", r.got("plex_item_id", "user_id") == [
    ("a", 2), ("b", 2), ("c", 1), ("d", 1)] and r.counts[3] == 0, r.rows)
r = Run([begun("a"), play("b", _account_id=314), play("c", _account_id=9), play("d", _account_id=5)], accounts=NAMES,
        exact={("a", T): 5, ("b", T): 1, ("c", T): 1})
check("a begun play is the owner's whatever the history says; a member's own event goes by its account, or nowhere",
      r.got("plex_item_id", "user_id", "plex_user_id") == [("a", 1, "1001"), ("b", 2, "314"), ("d", 2, "5")]
      and r.counts == (3, 1, 0, 0), r.rows)
r = Run([play("a")], users=({**MEMBER, "id": 1}, {**OWNER, "id": 2}))
check("the admin is the owner, also when somebody else came first", r.got("user_id") == [(2,)], r.rows)
r = Run([play("a")], users=(MEMBER, {**OWNER, "is_admin": False}), accounts={"1": "x"}, exact={("a", T): 1})
check("without an admin the first user stands in", r.got("user_id") == [(1,)] and r.counts == (1, 0, 0, 0), r.rows)
r = Run([play("a"), play("b")], users=(), exact={("a", T): 7})
check("without users nothing is written", r.rows == [] and r.counts == (0, 0, 0, 1), r.counts)
r = Run([play("a"), begun("b")], users=({**OWNER, "plex_user_id": ""},))
check("an owner without a Plex id leaves the account empty", r.got("plex_user_id") == [("",), ("",)], r.rows)

print("\n-- where it was played --")
r = Run([play("a", _device_id=7), play("b"), play("c"), play("d", _device_id="odd")],
        devices={"b": [(T + 80, 9), (T - 20, 7)], "c": [(T + 91, 7)]},
        players={7: ("Phone", "iOS"), 9: ("Desk", "Linux")})
check("its own event's device, or the nearest event's within 90 seconds", r.got("player", "platform") == [
    ("Phone", "iOS"), ("Phone", "iOS"), (None, None), (None, None)], r.rows)

r = Run([play(k) for k in "abcd"], players={7: ("Phone", "iOS"), 9: ("Desk", "Linux")},
        devices={"a": [(T + 90, 7)], "b": [(T - 90, 7)], "c": [(T - 91, 7)], "d": [(T - 50, 7), (T + 10, 9)]})
check("... before it or after it", r.got("player") == [("Phone",), ("Phone",), (None,), ("Desk",)], r.got("player"))

print("\n-- what is stored already --")
r = Run([play("a"), play("b"), play("b"), play("a", T + 1)], stored=[old("a")])
check("the same play again is skipped, another time of the same film is another play",
      r.got("plex_item_id", "viewed_at") == [("a", AT), ("b", AT), ("a", AT + timedelta(seconds=1))]
      and r.counts == (2, 2, 0, 0), r.rows)
r = Run([play("a")], stored=[old("a", orphaned_at=AT)])
check("... also one hidden since its item left Plex", r.counts == (0, 1, 0, 0) and len(r.rows) == 1)
r = Run([play("a")], stored=[old("a", user_id=2)])
check("... a play of somebody else's is not it", r.counts == (1, 0, 0, 0))
many = [play(f"k{i:04}", T + i) for i in range(1001)]
r = Run(many, stored=[old(k, AT + timedelta(seconds=i)) for k, i in (("k0000", 0), ("k0499", 499), ("k0500", 500),
                                                                   ("k1000", 1000))])
check("... found in a listing of any length", r.counts == (997, 4, 0, 0), r.counts)
first = next(p for sql, p in r.reads if " IN (" in sql)
check("... asked 500 items at a time, by user first", len(first) == 502 and first[:2] == (1, 2), first[:3])

print("\n-- begun, and finished later --")
r = Run([begun("a"), begun("b", offset=5_400_000), begun("c", offset=5_399_999), begun("d", duration=None),
         begun("e", offset=9_000_000), begun("f", offset=None), begun("g", duration=0)])
check("a begun play keeps how far it came; nine tenths are the whole film", r.got("view_offset_ms", "completed") == [
    (600_000, False), (5_400_000, True), (5_399_999, False), (600_000, True), (9_000_000, True), (None, False),
    (600_000, True)], r.got("view_offset_ms", "completed"))
r = Run([begun("a", offset=5_500_000), begun("b", offset=0)],
        stored=[old("a", days(1), completed=False, view_offset_ms=1), old("a", completed=False, view_offset_ms=2),
                old("b", completed=False, view_offset_ms=3)])
check("seen further in the same second: that row moves, no other", r.got("viewed_at", "view_offset_ms", "completed") == [
    (days(1), 1, False), (AT, 5_500_000, True), (AT, 3, False)] and r.counts == (0, 2, 0, 0), r.rows)
r = Run([play("a")], stored=[old("a", completed=False, view_offset_ms=2)])
check("... a finished play of that second leaves it as it is", r.got("view_offset_ms", "completed") == [(2, False)]
      and r.counts == (0, 1, 0, 0), r.rows)
r = Run([begun("a"), begun("a")], stored=[old("a", days(400), completed=False), old("a", days(90), completed=False),
                                         old("a", days(3))])
check("another evening of the same unfinished film moves the newest unfinished row, however old",
      r.got("viewed_at", "view_offset_ms", "completed") == [
          (days(400), None, False), (AT, 600_000, False), (days(3), None, True)]
      and r.counts == (0, 2, 0, 0), r.rows)
r = Run([begun("a", offset=5_500_000), begun("b", offset=None)],
        stored=[old("a", days(1), completed=False), old("b", days(1), completed=False, view_offset_ms=4)])
check("... finishes it when nearly through, and notes no progress as none",
      r.got("viewed_at", "view_offset_ms", "completed") == [(AT, 5_500_000, True), (AT, 0, False)], r.rows)
r = Run([begun("a", T - DAY)], stored=[old("a", completed=False)])
check("... an older stamp moves it back", r.got("viewed_at") == [(days(1),)], r.rows)
r = Run([begun("a"), play("b"), play("c", _marked=True)],
        stored=[old(k, days(1), completed=False, source="netflix") for k in "abc"])
check("a Netflix play of the same film is its own viewing",
      r.got("plex_item_id", "viewed_at", "completed") == [
          ("a", days(1), False), ("b", days(1), False), ("c", days(1), False), ("a", AT, False), ("b", AT, True)]
      and r.counts == (2, 1, 0, 0), r.rows)
r = Run([begun("a"), play("b"), play("c", _marked=True)],
        stored=[old("a", days(1), completed=False, user_id=2), old("b", days(1), completed=False, user_id=2),
                old("c", days(1), completed=False, user_id=2), old("c", days(2))])
check("... and so is a member's", [x["completed"] for x in r.rows[:3]] == [False] * 3 and r.counts == (2, 1, 0, 0), r.rows)
r = Run([play("a"), play("a"), play("b"), play("c"), play("d")],
        stored=[old("a", days(2), completed=False, view_offset_ms=5), old("a", days(1), completed=False),
                old("b", days(30), completed=False), old("c", days(30) - timedelta(seconds=1), completed=False),
                old("d", AT + timedelta(seconds=1), completed=False)])
check("finished within 30 days of its beginning: that row is the viewing, the newest one, once",
      r.got("plex_item_id", "viewed_at", "view_offset_ms", "completed") == [
          ("a", days(2), 5, False), ("a", AT, 6_000_000, True), ("b", AT, 6_000_000, True),
          ("c", days(30) - timedelta(seconds=1), None, False), ("d", AT + timedelta(seconds=1), None, False),
          ("c", AT, 6_000_000, True), ("d", AT, 6_000_000, True)] and r.counts == (2, 1, 2, 0), r.rows)
check("... which is no news", [h["identity_key"] for h in r.hits] == ["c", "d"], r.hits)
r = Run([play("a", duration=None)], stored=[old("a", days(1), completed=False, view_offset_ms=5)])
check("... without a length its progress is unknown", r.got("view_offset_ms", "completed") == [(None, True)], r.rows)
r = Run([begun("a"), begun("a", T - DAY)], stored=[old("a", days(1), completed=False)])
check("a moved row no longer holds its old second", r.got("viewed_at") == [(days(1),)] and r.counts == (0, 2, 0, 0), r.rows)
# The listing names the newest view, the history the earlier ones after it.
EARLIER = {"_account_id": 1, "_history_extra": True}
owner = {"1": "owner"}
half = [old("a", days(1), completed=False, view_offset_ms=5)]
r = Run([play("a", T + DAY), play("a", **EARLIER)], stored=half, accounts=owner)
check("finished twice since it was begun: two viewings, one of them the begun row",
      r.got("viewed_at", "completed") == [(AT + timedelta(days=1), True), (AT, True)]
      and r.counts == (1, 0, 1, 0), (r.rows, r.counts))
r.sync([play("a", T + DAY), play("a", **EARLIER)], accounts=owner)
check("... and the next sync finds both", len(r.rows) == 2 and r.counts == (0, 2, 0, 0), (r.rows, r.counts))
r = Run([play("a", T + DAY), play("a", **EARLIER)], accounts=owner,
        stored=[old("a", days(2), completed=False), *half])
check("... begun twice: each view ends one", r.got("viewed_at", "completed") == [
    (AT, True), (AT + timedelta(days=1), True)] and r.counts == (0, 0, 2, 0), (r.rows, r.counts))
r = Run([begun("a", T + DAY), play("a", **EARLIER)], stored=half, accounts=owner)
check("finished, then begun anew: the finished view and the new beginning",
      sorted(r.got("viewed_at", "completed")) == [(AT, True), (AT + timedelta(days=1), False)], (r.rows, r.counts))
r = Run([play("a", **EARLIER), play("a", T + 60, **EARLIER)], stored=half, accounts=owner)
check("two events of one view, a minute apart, stay one viewing", r.got("completed") == [(True,)], (r.rows, r.counts))
r = Run([play("a", T + DAY, _marked=True), play("a", **EARLIER)], stored=half, accounts=owner)
check("finished, then marked: one viewing, at the time it was finished",
      r.got("viewed_at", "completed") == [(AT, True)], (r.rows, r.counts))

print("\n-- marked as played, or only looked into --")
r = Run([play("a", _marked=True), play("b", _marked=True), play("c", _marked=True), play("d", _marked=True)],
        stored=[old("a", days(5)), old("c", days(30), completed=False, view_offset_ms=5),
                old("c", days(29), completed=False, view_offset_ms=6),
                old("d", days(30) - timedelta(seconds=1), completed=False)])
check("a mark on a stored viewing adds none; a first one is a row that says so",
      r.got("plex_item_id", "source")[-1] == ("b", "marked") and len(r.rows) == 5, r.rows)
check("... a begun one is finished by it and keeps its evening and its minutes",
      r.got("viewed_at", "view_offset_ms", "completed")[1:4] == [
          (days(30), 5, False), (days(29), 6, True), (days(30) - timedelta(seconds=1), None, False)]
      and r.counts == (1, 2, 1, 0), (r.rows, r.counts))
r = Run([play("a", _marked=True)], stored=[old("a", days(30), completed=False)])
check("... up to 30 days back", r.got("completed") == [(True,)] and r.counts == (0, 0, 1, 0), r.rows)
r = Run([play("a", _marked=True)], stored=[old("a", completed=False)])
check("... and begun in that very second", r.got("completed") == [(True,)] and r.counts == (0, 0, 1, 0), r.rows)
r = Run([play("a", _marked=True)], stored=[old("a", AT + timedelta(seconds=1), completed=False)])
check("... none begun after it", r.got("completed") == [(False,)] and r.counts == (0, 1, 0, 0), r.rows)
r = Run([play("a"), play("a", T + DAY, _marked=True), play("a", T + 2 * DAY, _seek_check=True)])
check("a play of this same sync counts as stored", r.counts == (1, 2, 0, 0) and r.got("viewed_at") == [(AT,)], r.rows)
r = Run([play("a", _seek_check=True), play("b", _seek_check=True)], stored=[old("a", days(3), completed=False)])
check("a check of a stored film is left out and finishes nothing, a first one is kept",
      r.got("plex_item_id", "completed") == [("a", False), ("b", True)] and r.counts == (1, 1, 0, 0), r.rows)
check("marks are no news, a check is", [h["identity_key"] for h in r.hits] == ["b"]
      and Run([play("a", _marked=True)]).hits == [], r.hits)

print("\n-- plays only the history has --")
X = {"_history_extra": True}
r = Run([play("a", **X), play("b", **X), play("c", **X), play("s", _category="music", duration=300_000, **X),
         play("t", _category="music", duration=300_999, **X)],
        stored=[old("a", AT - timedelta(seconds=90)), old("b", AT + timedelta(seconds=91)),
                old("s", AT - timedelta(seconds=300)), old("t", AT - timedelta(seconds=301))])
check("within 90 seconds of a stored one, or a song's length, it is that play",
      [x["plex_item_id"] for x in r.rows[4:]] == ["b", "c", "t"] and r.counts == (3, 2, 0, 0), r.rows)
TPL = [old("a", days(9), duration_ms=1, genres="Older", tmdb_id=1),
       old("a", days(3), duration_ms=90, genres="War,,Spy", tmdb_id=55, user_id=2)]
bare = {"duration": None, "Genre": None, **X}
r = Run([play("a", **bare), play("a", T + 500, **{**bare, "duration": 70}),
         play("a", T + 1000, **{**bare, "Genre": [{"tag": "Drama"}], "_tmdb_id": "66"}), play("a", T + 1500, **X),
         play("b", **bare), play("a", T + 2000, duration=None, Genre=None)], stored=TPL)
check("what it lacks comes from the item's newest stored play, anybody's",
      r.got("plex_item_id", "duration_ms", "view_offset_ms", "genres", "tmdb_id")[2:] == [
          ("a", 90, 90, "War,Spy", 55), ("a", 70, 70, "War,Spy", 55), ("a", 90, 90, "Drama", 66),
          ("a", 6_000_000, 6_000_000, "Drama", None), ("b", None, None, "", None), ("a", None, None, "", None)], r.rows)
check("... read once per item", len([1 for sql, _ in r.reads if sql.startswith("SELECT watch_history.duration_ms")]) == 2,
      [sql[:60] for sql, _ in r.reads])
r = Run([play("a", **bare)], stored=[old("a", days(3), duration_ms=90)])
check("... as far as that one has it", r.got("duration_ms", "genres", "tmdb_id")[1] == (90, "", None), r.rows)
episode = {"_category": "show", "parentIndex": 1, "index": 4, "title": "Invented A", "grandparentRatingKey": "g"}
moved = old("new", title="Invented A", media_type="show", season=1, episode=4)
r = Run([play("e", **episode, **X)], stored=[moved])
check("an episode refiled under another key since is not written again", r.counts == (0, 1, 0, 0) and r.ids == {}, r.rows)
for name, entry, row in (("with another title", {"title": "Invented B"}, {}), ("of another season", {}, {"season": 2}),
                         ("without a real title", {"title": "Episode 4"}, {"title": "Episode 4"}),
                         ("that is a film", {"_category": "movie"}, {})):
    r = Run([play("e", **{**episode, **X, **entry})], stored=[{**moved, **row}])
    check(f"... one {name} is", r.counts == (1, 0, 0, 0), r.counts)
for name, entry, row in (("the play", {"parentIndex": None}, {}), ("the stored row", {}, {"season": None})):
    r = Run([play("e", **{**episode, **X, **entry})], stored=[{**moved, **row}])
    check(f"... a season missing from {name} is the first", r.counts == (0, 1, 0, 0), r.counts)
r = Run([play("e", **episode)], stored=[moved])
check("... one from the listing is", r.counts == (1, 0, 0, 0), r.rows)
r = Run([play("a", _backfill=True, **X), play("b", **X)])
check("recovered history is no news", [h["identity_key"] for h in r.hits] == ["b"] and r.counts[0] == 2, r.hits)

print("\n-- the ids of a title --")
IDS = {"_tmdb_id": "11", "_tvdb_id": "22", "_imdb_id": "tt33", "_anidb_id": "44", "_anilist_id": "55", "_mal_id": "66"}
NUM = {"tmdb_id": 11, "tvdb_id": 22, "imdb_id": "tt33", "anidb_id": 44, "anilist_id": 55, "mal_id": 66}


def ids_of(run, key):
    return {k: run.ids[key][k] for k in NUM}


r = Run([play("a", year=1999, **IDS), play("b", _tmdb_id="x", _tvdb_id="x", _anidb_id="x", _anilist_id="x", _mal_id="x"),
         play("e", _category="show", grandparentTitle="Series A", **IDS)])
check("a film is noted with its title, year and every id",
      (r.ids["a"]["media_type"], r.ids["a"]["title"], r.ids["a"]["year"]) == ("movie", "Title a", 1999)
      and ids_of(r, "a") == NUM, r.ids)
check("... an id that is no number is none", set(ids_of(r, "b").values()) == {None}, r.ids["b"])
check("an episode whose series has no key is noted as itself", ids_of(r, "e") == NUM and r.ids["e"]["title"] == "Series A")
r = Run([play("a", _tmdb_id="12")], ids=[{"plex_rating_key": "a", "imdb_id": "tt9", "tmdb_id": 1}])
check("a known title gets what is new and keeps the rest", (ids_of(r, "a")["tmdb_id"], r.ids["a"]["imdb_id"],
      r.ids["a"]["title"]) == (12, "tt9", "Known"), r.ids)
EP = {"_category": "show", "grandparentRatingKey": 900, "grandparentTitle": "Series A", "year": 2001}
r = Run([play("e1", **EP, **IDS), play("e2", T + 1, **EP, _tvdb_id="23")])
check("a new series is noted once under its own key, without an episode's TMDB id",
      list(r.ids) == ["900"] and r.ids["900"]["title"] == "Series A" and r.ids["900"]["year"] == 2001
      and ids_of(r, "900") == {**NUM, "tmdb_id": None, "tvdb_id": 23} and r.got("tmdb_id") == [(None,), (None,)], r.ids)
r = Run([play("e1", **{**EP, "_category": "anime"}, **IDS)],
        ids=[{"plex_rating_key": "900", "tmdb_id": 500, "anidb_id": 7}])
check("a known series keeps its ids and gives the play its TMDB id",
      ids_of(r, "900") == {**dict.fromkeys(NUM), "tmdb_id": 500, "anidb_id": 7}
      and r.got("tmdb_id") == [(500,)], (r.ids, r.rows))
r = Run([play("s", _category="music", grandparentRatingKey=900, grandparentTitle="Artist A", **IDS)])
check("a song is noted under its own key", list(r.ids) == ["s"] and ids_of(r, "s") == NUM
      and r.ids["s"]["title"] == "Artist A", r.ids)
r = Run([{"ratingKey": "x", "viewedAt": T}])
check("... one without any name too", r.ids["x"]["title"] == "" and r.ids["x"]["media_type"] == "other", r.ids)

print("\n-- what the follow-up is told --")
r = Run([play("a", _tmdb_id="12"), play("e1", **EP), {"ratingKey": "x", "viewedAt": T}], exact={("e1", T): 314})
check("who watched what, a series by its own key", r.hits == [
    {"user_id": 1, "identity_key": "a", "title": "Title a", "series_title": None, "media_type": "movie",
     "tmdb_id": 12, "viewed_at": AT.isoformat()},
    {"user_id": 2, "identity_key": "900", "title": "Title e1", "series_title": "Series A", "media_type": "show",
     "tmdb_id": None, "viewed_at": AT.isoformat()},
    {"user_id": 1, "identity_key": "x", "title": "", "series_title": None, "media_type": "other", "tmdb_id": None,
     "viewed_at": AT.isoformat()}], r.hits)

print("\n-- a write that fails --")
many = [play(f"k{i}", T + i, _category="music") for i in range(2001)]
r = Run(many, refuse="Title k2000'")
check("2,000 plays are kept as they are written; the sync ends and asks from the old point again",
      len(r.rows) == 2000 and r.error is not None and get_datetime("last_sync_at") == LAST, (len(r.rows), r.error))
r.sync(many)
check("... and the next one adds the rest", r.counts == (1, 2000, 0, 0) and len(r.rows) == 2001, r.counts)

check.done()
