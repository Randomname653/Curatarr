"""What a Plex sync reads from the library listings.

Pinned through ``sync_plex_history`` on the real app database, with Plex
answering from a script: which libraries are asked and how, what an item
carries afterwards, what counts as no viewing, and what becomes of a library
that does not answer. The plays are looked at where the listings are through,
at the door of the members' history.

    python tests/test_plex_listing.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import calendar
import copy
import json
import logging
import re
import sqlite3
import types
from datetime import datetime

from sqlalchemy import event

conn = app_db()

from src.database.connection import get_db_session  # noqa: E402
from src.database.models import (AppState, LibraryConfig, MediaIdentity, User,  # noqa: E402
                                 WatchHistoryEntry)
from src.services import key_health, plex_sync as ps, reused_keys  # noqa: E402
from src.services.app_state import get_datetime, get_state, set_datetime, set_state  # noqa: E402
from src.services.task_monitor import task_monitor, TaskStatus  # noqa: E402

with get_db_session() as _db:
    _db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    _db.commit()

URL = "http://plex.invalid"
LAST = datetime(2026, 9, 1, 20, 0, 0)
LAST_TS = calendar.timegm(LAST.utctimetuple())
T = LAST_TS + 3600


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


class Answer:
    def __init__(self, status=200, mc=None):
        self.status_code, self.mc, self.headers, self.text = status, mc or {}, {}, ""

    def json(self):
        return {"MediaContainer": self.mc}


class Run:
    """One sync. ``watched`` / ``started``: section key -> its items, a
    status, or a function of the page's start. ``directory``: Plex's own list
    of its sections (keys, or a status)."""
    def __init__(self, libs, watched=None, started=None, *, directory=(), last=LAST, whole=(),
                 state=None, no_write=None):
        self.watched, self.started, self.directory = watched or {}, started or {}, directory
        self.asked, self.clients, self.entries, self.refused = [], [], None, []
        self.error = None
        with get_db_session() as db:
            for table in (LibraryConfig, AppState, WatchHistoryEntry, MediaIdentity):
                db.query(table).delete()
            for key, title, category in libs:
                db.add(LibraryConfig(plex_section_key=key, plex_section_title=title,
                                     plex_section_type="x", media_category=category))
            db.commit()
        set_state(ps.OWNER_BACKFILL_KEY, "1")
        set_state(ps.MEMBER_BACKFILL_KEY, "1")
        if last:
            set_datetime("last_sync_at", last)
        if whole:
            set_state(ps.NEW_SECTIONS_KEY, json.dumps(list(whole)))
        for k, v in (state or {}).items():
            set_state(k, v)
        self.sync(no_write)

    def sync(self, no_write=None):
        """``no_write``: (start of the statement, text in its values) of a
        write the database refuses."""
        def refuse(_c, _cur, sql, params, _ctx, _many):
            if no_write and sql.startswith(no_write[0]) and no_write[1] in str(params):
                raise sqlite3.IntegrityError("refused")   # an OperationalError is retried

        log.lines = []
        self.asked, self.clients, self.refused, self.entries = [], [], [], None
        ps.httpx = types.SimpleNamespace(AsyncClient=lambda **kw: Client(self, kw), HTTPError=OSError)
        ps._member_history_entries = self.members
        key_health.server_token = self.token
        before = set(task_monitor._tasks)
        event.listen(conn.engine, "before_cursor_execute", refuse)
        try:
            self.result = asyncio.run(ps.sync_plex_history(force=True, recompute_taste=False))
        except OSError as e:
            self.result, self.error = None, e
        finally:
            event.remove(conn.engine, "before_cursor_execute", refuse)
        self.card = next(t for k, t in task_monitor._tasks.items() if k not in before)
        self.said = [m.message for m in self.card.logs]
        return self

    async def members(self, url, headers, libs, since, entries):
        self.entries = copy.deepcopy(entries)
        return [], False

    async def token(self, *args):
        self.refused.append(args)

    def get(self, url, headers, params):
        m = re.fullmatch(re.escape(URL) + r"/library/sections/([^/]+)/all", url)
        if m:
            kind = "watched" if "viewCount>>" in params else "started"
            start = int(headers["X-Plex-Container-Start"])
            self.asked.append((kind, m[1], params, headers.get("X-Plex-Token")))
            said = getattr(self, kind).get(m[1], [])
            if callable(said):
                said = said(start)
            if isinstance(said, Exception):
                raise said
            if isinstance(said, int):
                return Answer(said)
            return Answer(200, {"Metadata": copy.deepcopy(said)})
        if url == f"{URL}/library/sections":
            self.asked.append(("directory", None, params, headers.get("X-Plex-Token")))
            if isinstance(self.directory, int):   # with a usable list all the same
                return Answer(self.directory, {"Directory": [{"key": "2"}]})
            return Answer(200, {"Directory": [{"key": k} for k in self.directory]})
        return Answer(404)

    def keys(self):
        return [e["ratingKey"] for e in self.entries]

    def of(self, kind):
        return [(sec, params) for k, sec, params, _ in self.asked if k == kind]

    def lines(self, *parts):
        return [(lv, m) for lv, m in log.lines if any(p in m for p in parts)]


class Client:
    def __init__(self, run, kw):
        self.run = run
        run.clients.append(kw.get("timeout"))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, headers=None, params=None):
        return self.run.get(url, headers or {}, params or {})


async def nothing(*a, **kw):
    return None


async def no_history(*a, **kw):
    return {}, {}


async def no_players(*a, **kw):
    return {}


async def none_refiled(*a, **kw):
    return {"moved": 0, "unfiled": 0}


ps.settings = types.SimpleNamespace(effective_plex_url=URL, effective_plex_token="tok", PLEX_SESSION_POLL_S=0)
ps._fetch_plex_history_lookup = no_history
ps.fetch_players = no_players
ps._sync_music_ratings = nothing
ps._add_missed_views = nothing
reused_keys.repair_reused_keys = none_refiled


def item(key, at=T, **more):
    return {"ratingKey": key, "lastViewedAt": at, "title": f"Title {key}", "duration": 1000,
            "Genre": [{"tag": "Drama"}], **more}


ALL = [("1", "Films", "movie"), ("2", "Series", "show"), ("3", "Anime", "anime"), ("4", "Songs", "music"),
       ("5", "Home videos", "ignore"), ("6", "Photos", "photo")]

print("\n-- what is asked --")
r = Run(ALL, last=None)
base = {"viewCount>>": "0", "includeGuids": "1"}
check("a first sync asks every mapped library for all it ever played, by its own item type",
      r.of("watched") == [("1", {"type": "1", **base}), ("2", {"type": "4", **base}),
                          ("3", {"type": "4", **base}), ("4", {"type": "10", **base})], r.of("watched"))
begun = {"viewOffset>>": "1", "viewCount": "0", "includeGuids": "1"}
check("... then the films and episodes begun and not finished, no songs",
      r.of("started") == [("1", {"type": "1", **begun}), ("2", {"type": "4", **begun}),
                          ("3", {"type": "4", **begun})], r.of("started"))
check("... in this order, each with the server's token",
      [a[0] for a in r.asked] == ["watched"] * 4 + ["started"] * 3 and {a[3] for a in r.asked} == {"tok"})
check("... over two connections that wait a minute", r.clients[:2] == [60, 60], r.clients)
check("the card names the library it reads, counting all that are not ignored, and what it held", r.said == [
    "Reading the library Films (1 of 5)", "Films: 0 items", "Reading the library Series (2 of 5)", "Series: 0 items",
    "Reading the library Anime (3 of 5)", "Anime: 0 items", "Reading the library Songs (4 of 5)", "Songs: 0 items",
    "Reading the library Photos (5 of 5)", "No new watched items"], r.said)
check("a first sync's log speaks of watched items", r.lines("Library '", "Total ", "In-progress") == [
    ("INFO", "Library 'Films' (cat=movie): 0 watched items"),
    ("INFO", "Library 'Series' (cat=show): 0 watched items"),
    ("INFO", "Library 'Anime' (cat=anime): 0 watched items"),
    ("INFO", "Library 'Songs' (cat=music): 0 watched items"),
    ("INFO", "Total watched items: 0"),
    ("INFO", "Library 'Films' in-progress: 0 items"),
    ("INFO", "Library 'Series' in-progress: 0 items"),
    ("INFO", "Library 'Anime' in-progress: 0 items"),
    ("INFO", "In-progress items: 0")], r.lines("Library '", "Total ", "In-progress"))

r = Run(ALL[:2], whole=["2", "9"])
since = {"lastViewedAt>>": str(LAST_TS - 60)}
check("a later sync asks from a minute before the last one, a library mapped since then for everything",
      r.of("watched") == [("1", {"type": "1", **base, **since}), ("2", {"type": "4", **base})], r.of("watched"))
check("... and says so", r.lines("whole history", "(cat=", "Total ") == [
    ("INFO", "Library 'Films' (cat=movie): 0 new/updated items"),
    ("INFO", "Library 'Series' was mapped since the last sync: reading its whole history"),
    ("INFO", "Library 'Series' (cat=show): 0 new/updated items"),
    ("INFO", "Total new/updated items: 0")], r.lines("whole history", "(cat=", "Total "))

r = Run(ALL[:2], {"1": [item("a")], "2": [item("b")]}, whole=["1", "2", "9"])
check("read whole once: only the library that was not there to read stays pending",
      json.loads(get_state(ps.NEW_SECTIONS_KEY)) == ["9"], get_state(ps.NEW_SECTIONS_KEY))
r = Run(ALL[:2], {"1": 500, "2": [item("b")]}, whole=["1", "2"])
check("... and one that answered with an error", json.loads(get_state(ps.NEW_SECTIONS_KEY)) == ["1"],
      get_state(ps.NEW_SECTIONS_KEY))

r = Run(ALL[:1], {"1": [item("a")]})
check("... and with nothing pending, nothing is noted", get_state(ps.NEW_SECTIONS_KEY) is None)
r = Run([("6", "Photos", "photo"), ALL[3], ("7", "Short films", "movie")], {"7": [item("a")]},
        {"7": [item("b", viewOffset=1)]})
check("a library of a kind that is not read keeps none behind it from being read", r.keys() == ["a", "b"], r.keys())

print("\n-- what an item carries --")
IDS = ["tmdb://11", "tvdb://22", "imdb://tt33", "hama://anidb-44", "anilist://55", "mal://66", "plex://x/77"]
guids = [{"id": i} for i in IDS] + [{}]
r = Run(ALL[:3], {"1": [item("a", Guid=guids)], "3": [item("b", T + 5), item("c", T + 9, Guid=None)]},
        {"1": [item("d", viewOffset=400, Guid=guids)], "2": [item("e", viewOffset=1)]})
check("the plays of every library, then the ones begun", r.keys() == ["a", "b", "c", "d", "e"], r.keys())
added = [{k: v for k, v in e.items() if k.startswith("_")} for e in r.entries]
check("a played item has its library, its category and every id", added[0] == {
    "_category": "movie", "_library_title": "Films", "_tmdb_id": "11", "_tvdb_id": "22", "_imdb_id": "tt33",
    "_anidb_id": "44", "_anilist_id": "55", "_mal_id": "66"}, added[0])
check("... without ids, the first two",
      added[1] == added[2] == {"_category": "anime", "_library_title": "Anime"}, added[1:3])
check("a begun one is marked as such and has its TMDB id",
      added[3] == {"_category": "movie", "_library_title": "Films", "_in_progress": True, "_tmdb_id": "11"}
      and added[4] == {"_category": "show", "_library_title": "Series", "_in_progress": True}, added[3:])
check("the counts on the card and in the log",
      r.said[1:6:2] == ["Films: 1 item", "Series: 0 items", "Anime: 2 items"]
      and r.lines("Total ", "In-progress items") == [("INFO", "Total new/updated items: 3"),
                                                     ("INFO", "In-progress items: 2")], r.said)

print("\n-- plays that are none --")
SONG = {"title": "Track A", "grandparentTitle": "Artist A"}
twins = [item("a", **{**SONG, "Genre": None}), item("b", **SONG), item("c", **SONG), item("d", T + 1, **SONG)]
r = Run([ALL[0], ALL[3]], {"1": twins[:2], "4": twins})
check("a song's copies played in the same second are one play, films stay as listed",
      r.keys() == ["a", "b", "b", "d"] and not any("_marked" in e for e in r.entries), r.keys())
check("... and the log counts them", r.lines("copies of songs", "(cat=music)") == [
    ("INFO", "Library 'Songs' (cat=music): 4 new/updated items"),
    ("INFO", "Library 'Songs': 2 copies of songs played once (same song, same second) left out")],
    r.lines("copies of songs", "(cat=music)"))
r = Run(ALL[:2], {"1": [item("a"), item("b")], "2": [item("c"), item("d"), item("e"), item("f", T + 1)]},
        {"2": [item("g"), item("h"), item("i")]})
check("three of one library in one second were marked as played; two libraries do not add up, begun ones do not count",
      [e["ratingKey"] for e in r.entries if e.get("_marked")] == ["c", "d", "e"], r.entries)
check("... and the log counts them", r.lines("marked as played in Plex") == [
    ("INFO", "Library 'Series': 3 item(s) marked as played in Plex (one second shared by several), not viewings")],
    r.lines("marked as played in Plex"))

print("\n-- a library that does not answer --")
MISS = "plex_section_missing:1"


def libraries():
    with get_db_session() as db:
        return sorted(c.plex_section_key for c in db.query(LibraryConfig).all())


KEPT = ("WARNING", "Library 'Films' (key=1) returned 404 — kept; treated as not fetched")
GONE = ("WARNING", "Library 'Films' (key=1) absent from Plex's section list for 3 syncs in a row — "
                   "removing from config")
r = Run(ALL[:2], {"1": 404, "2": [item("b")]}, {"1": 404}, directory=["2"])
check("one 404 and Plex's own list without it: kept, asked again from the old point",
      r.result["skipped_sections"] == ["Films"] and get_datetime("last_sync_at") == LAST
      and get_state(MISS) == "1" and libraries() == ["1", "2"], r.result)
check("... the others are read all the same", r.keys() == ["b"] and r.lines("(key=1)") == [KEPT],
      r.lines("(key=1)"))
check("... asking for the list with the token, before the next library",
      [(a[0], a[1], a[3]) for a in r.asked[:3]] == [("watched", "1", "tok"), ("directory", None, "tok"),
                                                    ("watched", "2", "tok")], r.asked[:3])
r.sync()
check("a second one: still kept", r.result["skipped_sections"] == ["Films"] and get_state(MISS) == "2"
      and libraries() == ["1", "2"])
r.sync()
check("the third in a row: the library leaves the mapping and its count, and holds nothing back",
      libraries() == ["2"] and get_state(MISS) == "0" and r.result["skipped_sections"] == []
      and get_datetime("last_sync_at") > LAST and r.lines("(key=1)") == [GONE], (r.result, r.lines("(key=1)")))
check("... no line on the card for it", "Films: 0 items" not in r.said and r.said[0] == "Reading the library Films (1 of 2)")
r = Run(ALL[:2], {"1": 404, "2": [item("b")]}, directory=["2"], state={MISS: "2"},
        no_write=("DELETE FROM library_config", "1"))
check("a mapping that cannot be removed is tried again next time, and the sync goes on",
      libraries() == ["1", "2"] and get_state(MISS) == "3" and r.keys() == ["b"]
      and r.result["skipped_sections"] == [] and len(r.lines("Could not remove dead library config")) == 1,
      (r.result, get_state(MISS)))
for name, directory in (("lists it after all", ["1", "2"]), ("answers with an error", 503), ("is empty", [])):
    r = Run(ALL[:2], {"1": 404, "2": [item("b")]}, directory=directory, state={MISS: "2"})
    check(f"Plex's list {name}: kept, the count as it was",
          libraries() == ["1", "2"] and get_state(MISS) == "2" and r.result["skipped_sections"] == ["Films"]
          and r.lines("(key=1)") == [KEPT], (r.result, get_state(MISS)))
r = Run(ALL[:1], {"1": [item("a")]}, state={MISS: "2"})
check("an answer ends the count", get_state(MISS) == "0")
r = Run(ALL[:1], {"1": [item("a")]}, state={MISS: "2"}, no_write=("INSERT INTO app_state", MISS))
check("... and when that cannot be written the library is read all the same",
      get_state(MISS) == "2" and r.keys() == ["a"] and r.result["skipped_sections"] == []
      and len(r.lines("Section miss streak reset failed")) == 1, r.lines("streak"))

r = Run(ALL[:3], {"1": 401, "2": 500, "3": [item("c")]})
check("an error is no answer: both are named and asked again, the third is read",
      r.result["skipped_sections"] == ["Films", "Series"] and r.keys() == ["c"]
      and get_datetime("last_sync_at") == LAST, r.result)
check("... a refused token reaches the bell, another error does not",
      r.refused == [("plex", "tok", 401)], r.refused)
check("... and the log has the status", r.lines("Library fetch failed") == [
    ("WARNING", "Library fetch failed for 'Films': HTTP 401"),
    ("WARNING", "Library fetch failed for 'Series': HTTP 500")], r.lines("Library fetch failed"))
check("... without asking Plex for its list", not r.of("directory"))


def half(start):
    return [item(f"p{i}", T + i) for i in range(500)] if start == 0 else 502


r = Run(ALL[:1], {"1": half})
check("a listing that breaks off after its first page counts as not read",
      r.entries == [] and r.result["skipped_sections"] == ["Films"] and len(r.of("watched")) == 2, r.result)
r = Run(ALL[:2], started={"1": 500, "2": [item("e", viewOffset=1)]})
check("a listing of begun items that fails is left out without a word",
      r.keys() == ["e"] and r.result["skipped_sections"] == []
      and not [x for x in log.lines if x[0] == "WARNING"], log.lines)
r = Run(ALL[:2], {"1": [item("a")], "2": OSError("no route")})
check("a Plex out of reach ends the sync with its card in error and the old point kept",
      str(r.error) == "no route" and r.entries is None and r.card.status == TaskStatus.ERROR
      and get_datetime("last_sync_at") == LAST)
r = Run(ALL[:2], {"1": [item("a")]}, {"2": OSError("no route")})
check("... among the begun ones too", str(r.error) == "no route" and r.entries is None)

check.done()
