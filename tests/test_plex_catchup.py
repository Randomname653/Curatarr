"""Plex sync: views whose date is older than the last sync (plex_catchup).

Plex gives a re-added title its old view date back, and the incremental sync
only asks for dates since its last run: such a title read as never started.

    python tests/test_plex_catchup.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta

from _checks import memory_engine
from sqlalchemy.orm import sessionmaker

import src.database.connection as conn
from src.database.models import Base, LibraryConfig, User, WatchHistoryEntry as W

engine = memory_engine()
Base.metadata.create_all(engine)
conn.engine = engine
conn.SessionLocal.configure(bind=engine)
Session = sessionmaker(bind=engine)

import src.services.media_server.plex_catchup as pc  # noqa: E402
import src.services.plex_sync as ps  # noqa: E402
from src.services.library_memory import seen_index  # noqa: E402
from src.services.taste_engine import _is_drop  # noqa: E402
from src.services.watch_status import watch_tag, watched_lookup  # noqa: E402

NOW = datetime.utcnow()
OLD = NOW - timedelta(days=300)


def ts(dt):
    import calendar
    return calendar.timegm(dt.utctimetuple())


def ep(key, show, show_key, season, number, at=OLD, **kw):
    return {"ratingKey": key, "title": f"{show} part {number}", "grandparentTitle": show,
            "grandparentRatingKey": show_key, "parentIndex": season, "index": number,
            "lastViewedAt": ts(at), "viewCount": 1, "duration": 1_400_000, **kw}


SHOWS = [
    {"ratingKey": "10", "title": "Series A", "lastViewedAt": ts(OLD), "viewedLeafCount": 0,
     "Guid": [{"id": "tmdb://9001"}], "Genre": [{"tag": "Comedy"}]},
    {"ratingKey": "20", "title": "Series B", "viewedLeafCount": 1},
    {"ratingKey": "30", "title": "Series C", "lastViewedAt": ts(OLD), "viewedLeafCount": 1},
    {"ratingKey": "40", "title": "Series D", "viewedLeafCount": 0},
    {"ratingKey": "50", "title": "Series E (new name)", "lastViewedAt": ts(OLD),
     "Guid": [{"id": "tmdb://9005"}]},
    {"ratingKey": "60", "title": "Series F", "lastViewedAt": ts(OLD)},
    {"ratingKey": "70", "title": "Series G", "lastViewedAt": ts(NOW)},
]
EPISODES = [ep("21", "Series B", "20", 1, 1), ep("31", "Series C", "30", 1, 1),
            ep("32", "Series C", "30", 1, 2), ep("22", "Series B", "20", 1, 2, at=NOW)]
FILMS = [{"ratingKey": "90", "title": "Film A", "lastViewedAt": ts(OLD), "viewCount": 1, "duration": 6_000_000},
         {"ratingKey": "91", "title": "Film B", "lastViewedAt": ts(OLD), "viewCount": 1, "duration": 6_000_000}]
broken: set = set()
asked: list = []


class Resp:
    def __init__(self, status, items=()):
        self.status_code, self._items, self.headers = status, list(items), {}

    def json(self):
        return {"MediaContainer": {"Metadata": self._items, "totalSize": len(self._items)}}


class Client:
    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, headers=None, params=None):
        kind = str((params or {}).get("type"))
        asked.append((url.split("/")[-2], kind))
        if kind in broken:
            return Resp(503)
        return Resp(200, {"1": FILMS, "2": SHOWS, "4": EPISODES}.get(kind, []))


pc.httpx = type("H", (), {"AsyncClient": Client})


def row(**kw):
    base = {"user_id": 1, "plex_user_id": "1", "media_type": "anime", "completed": True, "viewed_at": OLD}
    return W(**{**base, **kw})


with Session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.add(User(id=2, plex_user_id="2", plex_username="member", is_admin=False))
    db.add(LibraryConfig(plex_section_key="1", plex_section_title="Anime", plex_section_type="show",
                         media_category="anime"))
    db.add(LibraryConfig(plex_section_key="2", plex_section_title="Films", plex_section_type="movie",
                         media_category="movie"))
    # Series C, episode 1: stored under the key it had before it was re-added
    db.add(row(plex_item_id="5031", title="Series C part 1", series_title="Series C", season=1, episode=1))
    # Series E: stored under its former name; Series F: only a hidden play
    db.add(row(plex_item_id="5050", title="x", series_title="Series E", season=1, episode=1, tmdb_id=9005))
    db.add(row(plex_item_id="5060", title="y", series_title="Series F", season=1, episode=1, orphaned_at=NOW))
    db.add(row(plex_item_id="5091", title="Film B", media_type="movie"))
    # a member's own play is not the owner's
    db.add(row(plex_item_id="5010", title="z", series_title="Series A", season=1, episode=1, user_id=2))
    db.commit()

CONFIGS = {"1": ("anime", "show", "Anime"), "2": ("movie", "movie", "Films"), "3": ("music", "artist", "Music")}


def run():
    return asyncio.run(pc.catch_up("http://plex", "tok", CONFIGS))


def added():
    with Session() as db:
        return {r.plex_item_id: r for r in db.query(W).filter(W.source == "marked").all()}


check("before: the started series reads as never seen", "series a" not in seen_index(1, "anime")["titles"])
broken.add("4")
check("a library that answers with an error adds nothing from it", run() == 1 and set(added()) == {"90"}, added())
broken.clear()
check("... and is asked again on the next sync", run() == 3, added().keys())
rows = added()
check("an old view of a re-added episode is stored", {"21", "32"} <= set(rows))
check("a series viewed without a viewed episode is stored as started", "10" in rows
      and not rows["10"].completed and rows["10"].episode is None and rows["10"].series_title == "Series A")
check("known under an older key, name or as a hidden play: nothing twice",
      not {"31", "50", "60", "91"} & set(rows), rows.keys())
check("a view of the last day is left to the normal sync", not {"22", "70"} & set(rows))
check("a series without a view stays unseen", "40" not in rows)
check("the date is the one Plex gives", rows["21"].viewed_at == datetime.utcfromtimestamp(ts(OLD)))
check("music is not asked", {a for a, _ in asked} == {"1", "2"}, asked)
check("after: recommendations count it as started", "series a" in seen_index(1, "anime")["titles"])
tag = watch_tag(watched_lookup(1, ["Series A"], "anime").get("Series A"))
check("the curator reads it as started, not finished", tag.startswith("started, not finished"), tag)
r = rows["10"]
check("an unknown stopping point is no drop for the taste", not _is_drop(
    {"completed": r.completed, "duration_ms": r.duration_ms, "view_offset_ms": r.view_offset_ms,
     "viewed_at": r.viewed_at}, NOW))

n = len(asked)
check("once a day is enough", run() == 0 and len(asked) == n)
pc.set_state(pc.STATE_KEY, "")
check("a second full pass stores nothing twice", run() == 0 and len(asked) > n)

with Session() as db:
    db.add(row(plex_item_id="11", title="Series A part 1", series_title="Series A", season=1, episode=1, viewed_at=NOW))
    db.commit()
pc.set_state(pc.STATE_KEY, "")
run()
check("a real episode play replaces the series' own row", "10" not in added(), added().keys())

# One view, several libraries: Plex shows it on every copy (same guid).
def film(key, title, guid):
    return {"ratingKey": key, "guid": guid, "title": title, "lastViewedAt": ts(OLD), "viewCount": 1}


one, two = ("plex://episode/h1", "plex://episode/h2")
copies = [
    ("movie", [film("101", "Film H", "plex://movie/h")], [], []),
    ("movie", [film("201", "Film H", "plex://movie/h"), film("202", "Film J", "plex://movie/j1"),
               film("203", "Film J", "plex://movie/j2"), film("204", "Film K", None),
               film("205", "Film L", None)], [], []),
    ("show", [], [], [ep("111", "Series H", "110", 1, 1, guid=one), ep("112", "Series H", "110", 1, 2, guid=two)]),
    ("show", [], [{"ratingKey": "210", "title": "Series H", "guid": "plex://show/h", "lastViewedAt": ts(OLD)}],
     [ep("211", "Series H", "210", 1, 1, guid=one)]),
    ("show", [], [{"ratingKey": "310", "title": "Series J", "guid": "plex://show/j", "lastViewedAt": ts(OLD)}], []),
    ("anime", [], [{"ratingKey": "410", "title": "Series J", "guid": "plex://show/j", "lastViewedAt": ts(OLD)}], []),
]
pc._store(copies, NOW - pc.RECENT)
rows = added()
check("a film in two libraries is one view", len({"101", "201"} & set(rows)) == 1, rows.keys())
check("... and reads as watched once",
      watch_tag(watched_lookup(1, ["Film H"], "movie").get("Film H")).startswith("watched, last"))
check("an episode in two libraries is one view", len({"111", "211"} & set(rows)) == 1 and "112" in rows, rows.keys())
check("a series started in two libraries is one row", len({"310", "410"} & set(rows)) == 1, rows.keys())
check("two films of one name are two views", {"202", "203"} <= set(rows), rows.keys())
check("films without a guid are all kept", {"204", "205"} <= set(rows), rows.keys())

# Every season has its own "Episode 1": the title alone does not name one.
def named(key, show, season, number, title):
    return ep(key, show, "s" + show, season, number, title=title)


with Session() as db:
    for n in (1, 2):
        db.add(row(plex_item_id=f"51{n}", title=f"Episode {n}", series_title="Series M", season=1, episode=n))
    db.add(row(plex_item_id="520", title="The Harbour", series_title="Series N", season=1, episode=13))
    # an import without a number; a special, whose season 0 the sync stores as none
    db.add(row(plex_item_id="530", title="Episode 1", series_title="Series O"))
    db.add(row(plex_item_id="540", title="Behind the Scenes", series_title="Series P", episode=1))
    db.commit()
listing = [named(f"6{s}{n}", "Series M", s, n, f"Episode {n}") for s in (1, 2) for n in (1, 2)] + [
    named("620", "Series N", 2, 1, "The Harbour"),
    named("631", "Series O", 1, 1, "Episode 1"), named("632", "Series O", 2, 1, "Episode 1"),
    named("640", "Series P", 0, 1, "Behind the Scenes")]
stored = pc._store([("show", [], [], listing)], NOW - pc.RECENT)
rows = added()
check("season 2 is stored although season 1 has the same episode titles", {"621", "622"} <= set(rows), rows.keys())
check("... and both seasons read as played", watch_tag(watched_lookup(1, ["Series M"], "show").get("Series M"))
      .startswith("4 episodes played"), watched_lookup(1, ["Series M"], "show"))
check("season 1 is not stored twice", not {"611", "612"} & set(rows), rows.keys())
check("an episode with a new number is known by its title", "620" not in rows, rows.keys())
check("a play without a number is known by its title", not {"631", "632"} & set(rows), rows.keys())
check("a special is known by its title", "640" not in rows, rows.keys())
check("a second pass stores none of them again", stored == 2
      and pc._store([("show", [], [], listing)], NOW - pc.RECENT) == 0, stored)

# the sync runs it, and stays finished when it fails
ran: list = []


async def main_sync(*a, **kw):
    ran.append("sync")
    return {"synced": 5}


async def failing(*a, **kw):
    ran.append("catch-up")
    raise RuntimeError("Plex went away")

ps.settings = type("S", (), {"effective_plex_url": "http://plex", "effective_plex_token": "tok"})
ps._run_plex_sync, pc.catch_up = main_sync, failing
out = asyncio.run(ps._sync_plex_history_impl(force=True))
check("the sync runs it afterwards, a failure there does not fail the sync",
      ran == ["sync", "catch-up"] and out == {"synced": 5}, (ran, out))

# the orphan cleanup must know the series' own key
seen_types: list = []


async def keys_of(client, url, headers, sec, type_num):
    seen_types.append(type_num)
    return {"k" + str(type_num)}


async def mark(live, force, server):
    return live

ps._section_rating_keys, ps._mark_orphans = keys_of, mark
live = asyncio.run(ps.cleanup_orphan_watch_history())
check("the orphan cleanup counts series keys as live", {"k2", "k4", "k1"} <= set(live), live)
check.done()
