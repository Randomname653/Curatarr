"""Plays filed under a Plex rating key that now belongs to another show.

Plex reuses the newest keys after deletions; a history event keeps its own
episode title but names the key's NEW show. These checks pin the detection
(two real titles on one episode key, today's item from Plex), the refiling
(to the show another play of that episode names, else off the key), and the
sync no longer lending such an event the listing's metadata.

In-memory SQLite, a fake Plex, invented titles only.

    python tests/test_reused_keys.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta

from sqlalchemy.orm import sessionmaker

import src.services.reused_keys as rk
import src.services.plex_sync as ps
from src.database.models import Base, WatchHistoryEntry
from _checks import memory_engine, with_users

engine = memory_engine()
with_users(engine, 1, 2)
Base.metadata.create_all(engine)
Session = sessionmaker(bind=engine, autoflush=False)


@contextmanager
def fake_db_session():
    db = Session()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


rk.get_db_session = fake_db_session
T0 = datetime(2026, 1, 10, 20, 0)


def play(uid, key, title, series, ep, days, season=1, media="anime"):
    return WatchHistoryEntry(user_id=uid, plex_user_id=str(uid), plex_item_id=key, title=title,
                             series_title=series, season=season, episode=ep, media_type=media,
                             viewed_at=T0 + timedelta(days=days), completed=True)


def seed(rows):
    with Session() as db:
        db.query(WatchHistoryEntry).delete()
        db.add_all(rows)
        db.commit()


def all_rows():
    with Session() as db:
        return {e.id: (e.plex_item_id, e.series_title, e.title)
                for e in db.query(WatchHistoryEntry).order_by(WatchHistoryEntry.id)}


# ── pure parts ───────────────────────────────────────────────────────────────
check("placeholder titles are no evidence",
      [rk.real_title(t) for t in ("Episode 5", "Folge 12", "TBA", "", None, " 7 ", "The Lantern Fair")]
      == ["", "", "", "", "", "", "the lantern fair"])

rows = [{"id": 1, "user_id": 1, "plex_item_id": "900", "title": "Paper Boats", "season": 1, "episode": 1,
         "series_title": "Nowhere Show"},
        {"id": 2, "user_id": 1, "plex_item_id": "900", "title": "Iron Lanterns", "season": 1, "episode": 1,
         "series_title": "Nowhere Show"},
        {"id": 3, "user_id": 1, "plex_item_id": "901", "title": "Episode 2", "season": 1, "episode": 2,
         "series_title": "Calm Show"},
        {"id": 4, "user_id": 1, "plex_item_id": "901", "title": "Quiet Harbour", "season": 1, "episode": 2,
         "series_title": "Calm Show"},
        {"id": 5, "user_id": 1, "plex_item_id": "sonarr:12", "title": "A", "season": 1, "episode": 1,
         "series_title": "X"},
        {"id": 6, "user_id": 1, "plex_item_id": "sonarr:12", "title": "B", "season": 1, "episode": 2,
         "series_title": "X"}]
groups = rk.suspect_keys(rows)
check("two real titles on one Plex key make it a suspect", list(groups) == [(1, "900")])
check("a placeholder renamed later is no suspect", (1, "901") not in groups)
check("arr keys are never Plex keys", (1, "sonarr:12") not in groups)

cur = {"900": ("episode", "Iron Lanterns")}
check("the play whose title is not today's episode is the stray",
      [r["id"] for r in rk.foreign_rows(groups, cur)] == [1])
check("a key Plex no longer has leaves its plays alone", rk.foreign_rows(groups, {}) == [])
check("a key that now names a whole series leaves its plays alone",
      rk.foreign_rows(groups, {"900": ("show", "Nowhere Show")}) == [])
check("when no play is today's episode every real-titled one is a stray",
      sorted(r["id"] for r in rk.foreign_rows(groups, {"900": ("episode", "Brand New")})) == [1, 2])

me = {"plex_item_id": "900"}
check("one other show for the same episode resolves it",
      rk.resolve(me, [{"plex_item_id": "50", "series_title": "Paper Show"}]) == ("Paper Show", "50"))
check("two different shows resolve nothing",
      rk.resolve(me, [{"plex_item_id": "50", "series_title": "Paper Show"},
                      {"plex_item_id": "60", "series_title": "Other Show"}]) is None)
check("the stray's own key or an unfiled play is no witness",
      rk.resolve(me, [{"plex_item_id": "900", "series_title": "Nowhere Show"},
                      {"plex_item_id": "reused:70", "series_title": None}]) is None)

# ── the whole pass on a database ─────────────────────────────────────────────
# Key 859 is today's "Nowhere Show" episode 1 (never watched). Three plays of
# other shows sit on it; one of them has a twin play under its own key.
seed([
    play(1, "859", "Paper Boats", "Nowhere Show", 1, 0),
    play(1, "859", "Iron Lanterns", "Nowhere Show", 1, 1),
    play(1, "859", "Salt Road", "Nowhere Show", 1, 2),
    play(1, "412", "Paper Boats", "Paper Show", 1, 40),            # the twin, marked later
    play(1, "860", "Quiet Harbour", "Calm Show", 2, 3),             # untouched key
    play(2, "859", "Iron Lanterns", "Nowhere Show", 1, 5),          # another member, one title
    play(1, "861", "Morning Bell", "Real Show", 3, 4),
    play(1, "861", "Morning Bell", "Real Show", 3, 9),              # a true rewatch
])

asked: list = []


class FakeResp:
    def __init__(self, status, payload):
        self.status_code, self._p = status, payload

    def json(self):
        return self._p


class FakeClient:
    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, headers=None):
        asked.append(url)
        if plex_down:
            return FakeResp(503, {})
        keys = url.rsplit("/", 1)[-1].split(",")
        items = {"859": {"ratingKey": "859", "type": "episode", "title": "Bright Classroom"}}
        return FakeResp(200, {"MediaContainer": {"Metadata": [items[k] for k in keys if k in items]}})


rk.httpx.AsyncClient = FakeClient
plex_down = True
before = all_rows()
down = asyncio.run(rk.repair_reused_keys("http://plex", {}))
check("Plex not answering refiles nothing", all_rows() == before and down["moved"] == down["unfiled"] == 0
      and "error" in down, down)
plex_down = False
asked.clear()
res = asyncio.run(rk.repair_reused_keys("http://plex", {}))
after = all_rows()
check("only the suspect key is asked about", asked == ["http://plex/library/metadata/859"], asked)
check("pass result counts the moves",
      res == {"checked": 1, "moved": 1, "unfiled": 2, "merged": 0, "dropped": 0}, res)
check("the play with a twin moves to the twin's show and key", after[1] == ("412", "Paper Show", "Paper Boats"))
check("plays without a twin lose the wrong show and the key",
      after[2] == ("reused:859", None, "Iron Lanterns") and after[3] == ("reused:859", None, "Salt Road"))
check("another member's single play on the key shows no trace and stays", after[6][0] == "859")
check("a true rewatch is untouched", after[7] == after[8] == ("861", "Real Show", "Morning Bell"))
check("an unrelated key is untouched", after[5] == ("860", "Calm Show", "Quiet Harbour"))

asked.clear()
res2 = asyncio.run(rk.repair_reused_keys("http://plex", {}))
check("a second pass finds nothing left", res2["checked"] == 0 and not asked, res2)

# ── the sync files the event under the old key again: no copy stacks up ─────
# Each sync re-inserted a moved play under the key its history event names,
# and each pass moved it onto the show again: one more copy per sync.
from src.database.models import ShokoWatchSync  # noqa: E402

with Session() as db:
    db.add_all([play(1, "859", "Paper Boats", "Nowhere Show", 1, 0),      # re-inserted
                play(1, "859", "Salt Road", "Nowhere Show", 1, 2),        # re-inserted, unfiled before
                play(1, "859", "Bright Classroom", "Nowhere Show", 1, 70)])  # today's episode, watched
    db.commit()
    again = [e.id for e in db.query(WatchHistoryEntry).filter(
        WatchHistoryEntry.plex_item_id == "859", WatchHistoryEntry.user_id == 1,
        WatchHistoryEntry.title != "Bright Classroom")]
    db.add(ShokoWatchSync(watch_history_id=again[0], user_id=1, status="sent"))
    db.commit()
asked.clear()
res3 = asyncio.run(rk.repair_reused_keys("http://plex", {}))
after = all_rows()
check("a play its show already holds is deleted, not moved a second time",
      res3["merged"] == 2 and res3["moved"] == res3["unfiled"] == 0
      and not set(again) & set(after), res3)
check("...the show keeps one row of that viewing, the old key only today's episode",
      sum(1 for k, s, t in after.values() if t == "Paper Boats" and k == "412") == 2   # day 0 + day 40
      and sum(1 for k, s, t in after.values() if t == "Salt Road") == 1
      and [t for k, s, t in after.values() if k == "859"] == ["Iron Lanterns", "Bright Classroom"])
with Session() as db:
    check("...and the deleted copy's Shoko report goes with it",
          db.query(ShokoWatchSync).count() == 0)

# ── the copies the loop left are deleted once ────────────────────────────────
seed([
    play(1, "700", "Glass Tide", "Harbour Show", 3, 0),
    play(1, "700", "Glass Tide", "Harbour Show", 3, 0),      # copy
    play(1, "700", "Glass Tide", "Harbour Show", 3, 0),      # copy
    play(1, "700", "Glass Tide", "Harbour Show", 3, 9),      # a real rewatch
    play(2, "700", "Glass Tide", "Harbour Show", 3, 0),      # another member at the same moment
    play(1, "701", "Episode 4", "Harbour Show", 4, 1),
    play(1, "701", "Tin Crown", "Harbour Show", 4, 1),        # the title differs: left alone
])
with Session() as db:
    db.add_all([WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id="n1", title="Night Ferry",
                                  series_title="Ferry Show", season=1, episode=1, media_type="show",
                                  viewed_at=T0, completed=True, source="netflix") for _ in range(2)])
    db.commit()
    copies = sorted(e.id for e in db.query(WatchHistoryEntry).filter(
        WatchHistoryEntry.plex_item_id == "700", WatchHistoryEntry.user_id == 1,
        WatchHistoryEntry.viewed_at == T0))[1:]
    db.add(ShokoWatchSync(watch_history_id=copies[0], user_id=1, status="already"))
    db.commit()
check("the extra copies of one viewing are deleted, the oldest stays", rk.drop_copies() == 2)
after = all_rows()
check("...a rewatch, another member's play, another title and Netflix's same-day rows stay",
      not set(copies) & set(after) and len(after) == 7, after)
with Session() as db:
    check("...with the copies' Shoko reports", db.query(ShokoWatchSync).count() == 0)
check("a second run deletes nothing", rk.drop_copies() == 0)

# a bulk mark gives several episodes one moment: another episode there is no copy
seed([play(1, "reused:880", "Tin Bell", None, 2, 0),
      play(1, "880", "Glass Bell", "Nowhere Show", 1, 0)])
with Session() as db:
    stray = next(rk._row(e) for e in db.query(WatchHistoryEntry).filter(
        WatchHistoryEntry.plex_item_id == "880"))
res4 = rk.refile([stray])
check("another episode at the same moment under the target is no copy: the play is kept",
      res4 == {"moved": 0, "unfiled": 1, "merged": 0}
      and sorted(t for k, s_, t in all_rows().values()) == ["Glass Bell", "Tin Bell"], res4)

# the row kept takes what only a copy holds
seed([play(1, "702", "Salt Bell", "Harbour Show", 5, 0),
      play(1, "702", "Salt Bell", "Harbour Show", 5, 0)])
with Session() as db:
    first, second = db.query(WatchHistoryEntry).order_by(WatchHistoryEntry.id).all()
    second.duration_ms, second.player = 1_400_000, "Living Room"
    db.commit()
    first_id = first.id
check("one copy deleted", rk.drop_copies() == 1)
with Session() as db:
    kept = db.get(WatchHistoryEntry, first_id)
    check("...the oldest row stays and takes the copy's length and player",
          kept is not None and kept.duration_ms == 1_400_000 and kept.player == "Living Room")

# ── the sync: an event whose play was moved is no new play ───────────────────
seed([play(1, "412", "Paper Boats", "Paper Show", 1, 0)])
ev = {"_category": "anime", "index": 1, "parentIndex": 1, "title": "Paper Boats", "ratingKey": "859"}
with Session() as db:
    check("the moved play is found under its show by moment, episode and title",
          ps._refiled_elsewhere(db, 1, T0, ev))
    check("...not at another moment, for another member, or another episode",
          not ps._refiled_elsewhere(db, 1, T0 + timedelta(hours=1), ev)
          and not ps._refiled_elsewhere(db, 2, T0, ev)
          and not ps._refiled_elsewhere(db, 1, T0, {**ev, "index": 2}))
    check("...and a placeholder title or a film is no evidence",
          not ps._refiled_elsewhere(db, 1, T0, {**ev, "title": "Episode 1"})
          and not ps._refiled_elsewhere(db, 1, T0, {**ev, "_category": "movie"}))

# ── the sync no longer lends a stray event the listing's metadata ───────────
lib = {"5": ("anime", None, "Anime")}
listing = [{"ratingKey": "859", "lastViewedAt": int((T0 + timedelta(days=60)).timestamp()),
            "title": "Bright Classroom", "grandparentTitle": "Nowhere Show", "_category": "anime",
            "Genre": [{"tag": "Comedy"}]}]


def event(title, days):
    ev = {"ratingKey": "859", "viewedAt": int((T0 + timedelta(days=days)).timestamp()), "type": "episode",
          "title": title, "grandparentTitle": "Nowhere Show", "grandparentKey": "/library/metadata/850",
          "parentIndex": 1, "index": 1, "librarySectionID": "5", "parentTitle": "Season 1", "deviceID": None}
    return tuple(ev[k] for k in ps._HISTORY_EVENT_KEYS)


out = ps._owner_history_entries([event("Paper Boats", 0), event("Bright Classroom", 30), event("", 31)],
                                lib, listing)
check("three history plays come through", len(out) == 3, out)
check("a stray event keeps its own title and drops the borrowed show",
      out[0]["title"] == "Paper Boats" and out[0]["grandparentTitle"] is None and "Genre" not in out[0])
check("an event of today's episode still borrows the listing's metadata",
      out[1]["title"] == "Bright Classroom" and out[1].get("Genre"))
check("an event without a title is no evidence and borrows as before", out[2].get("Genre"))

check.done()
