"""Music plays under a Plex track id the server gave up (services/music_rekey).

A rebuilt music library hands every track a new id; the plays keep the old
one. These checks pin the matching (one track, the same length, the same
album, the earliest album, another recording), the Plex check (an id still
holding the same song stays, one handed out again moves), the move of the
plays and track ratings with its record, the retry pause, and the guards
(no index, Plex away, not Plex).

In-memory SQLite, a temp track index, a fake Plex, invented titles only.

    python tests/test_music_rekey.py
"""
from _harness import TMP, check  # noqa: I001 - first: temp stores

import asyncio
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta

from sqlalchemy.orm import sessionmaker

import src.database.connection as connection
import src.services.music_rekey as mr
from src.config import settings
from src.database.models import Base, MusicKeyMove, PlexRating, WatchHistoryEntry
from _checks import memory_engine, with_users

T = mr.Track

# ── 1. matching ─────────────────────────────────────────────────────────────
song = {"title": "Paper Moons", "artist": "Quiet Engines", "album": None, "length": 0}
check("no track of that artist and title: not moved", mr.match(song, []) == (None, "no_track"))
check("one track: that one", mr.match(song, [T("900001", "harbour", 0, 0)]) == ("900001", "only"))
two = [T("900002", "harbour", 241_000, 2019), T("900003", "harbour deluxe", 199_000, 2021)]
check("several, the play knows its length: the one within 3 s",
      mr.match(dict(song, length=200_500), two) == ("900003", "length"))
check("a length on both sides and none close: another recording, not moved",
      mr.match(dict(song, length=320_000), two) == (None, "length_differs"))
check("several of the same length: the play's album decides",
      mr.match(dict(song, album="Harbour Deluxe"),
               [T("900004", "harbour", 0, 2019), T("900005", "harbour deluxe", 0, 2021)]) == ("900005", "album"))
check("...else the earliest album's",
      mr.match(song, [T("900007", "live at the pier", 0, 2023), T("900006", "harbour", 0, 2019)])
      == ("900006", "earliest"))
check("a track without a length still counts when none has one close",
      mr.match(dict(song, length=320_000), [T("900008", "harbour", 0, 2019)]) == ("900008", "only"))

# ── 2. the Plex check ───────────────────────────────────────────────────────
s1 = {"key": "100", "title": "Paper Moons"}
s2 = {"key": "101", "title": "Paper Moons"}
s3 = {"key": "102", "title": "Paper Moons"}
there = mr.still_there([s1, s2, s3], {"100": {"type": "track", "title": "Paper Moons"},
                                      "101": {"type": "track", "title": "Another Song"},
                                      "102": {"type": "episode", "title": "Paper Moons"}})
check("an id Plex still has for the same song stays; one handed out again moves", there == {"100"}, there)

# ── 3. the whole pass ───────────────────────────────────────────────────────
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


connection.get_db_session = fake_db_session

index = TMP / "rekey_plex_music.db"
con = sqlite3.connect(index)
con.execute("create table track_lyrics (plex_rating_key text, artist text, title text, album text, "
            "duration_ms integer, album_year integer, gone integer not null default 0)")
con.executemany("insert into track_lyrics values (?,?,?,?,?,?,?)", [
    ("900010", "Quiet Engines", "Paper Moons", "Harbour", 200_000, 2019, 0),
    ("900011", "Quiet Engines", "Tin Kettles", "Harbour", 180_000, 2019, 0),
    ("900012", "Quiet Engines", "Tin Kettles", "Harbour (Live)", 260_000, 2022, 0),
    ("900013", "Mild Weather", "Window Seat", "Commute", 150_000, 2020, 0),
    ("500099", "Mild Weather", "Old Gone", "Commute", 150_000, 2020, 1),   # gone: no live id
])
con.commit()
con.close()

NOW = datetime(2026, 12, 4, 3, 0)


def play(uid, key, title, artist, days, length=None, source=None):
    return WatchHistoryEntry(user_id=uid, plex_user_id=str(uid), plex_item_id=key, title=title,
                             series_title=artist, media_type="music", source=source,
                             viewed_at=NOW - timedelta(days=days), duration_ms=length, completed=True)


with Session() as db:
    db.add_all([
        play(1, "500001", "Paper Moons", "Quiet Engines", 200),             # dead -> 900010
        play(1, "500001", "Paper Moons", "Quiet Engines", 190),
        play(2, "500001", "Paper Moons", "Quiet Engines", 150),
        play(1, "500002", "Tin Kettles", "Quiet Engines", 180, 181_000),   # length -> 900011
        play(1, "500003", "Unknown Tune", "Empty Pier", 170),              # no track: stays
        play(1, "500004", "Window Seat", "Mild Weather", 160),               # Plex still has it: stays
        play(1, "900013", "Window Seat", "Mild Weather", 2),                 # in the index: never asked
        play(1, "spotify:track:abc", "Paper Moons", "Quiet Engines", 100, source="spotify"),
    ])
    db.add_all([
        PlexRating(user_id=1, plex_item_id="500001", media_type="track", rating=10.0, artist_name="Quiet Engines"),
        PlexRating(user_id=2, plex_item_id="500001", media_type="track", rating=6.0, artist_name="Quiet Engines"),
        PlexRating(user_id=2, plex_item_id="900010", media_type="track", rating=8.0, artist_name="Quiet Engines"),
    ])
    db.commit()

asked: list = []
plex_down = False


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
        items = {"500004": {"ratingKey": "500004", "type": "track", "title": "Window Seat"}}
        found = [items[k] for k in keys if k in items]
        return FakeResp(200 if found else 404, {"MediaContainer": {"Metadata": found}})


settings.PLEX_BASE_URL, settings.PLEX_AUTH_TOKEN = "http://plex.test", "test-token"
settings.PLEX_URL, settings.PLEX_TOKEN = None, None


def keys_of(title):
    with Session() as db:
        return sorted(k for (k,) in db.query(WatchHistoryEntry.plex_item_id).filter(WatchHistoryEntry.title == title))


def run(**kw):
    return asyncio.run(mr.run_music_rekey(index_path=index, client_cls=FakeClient, now=NOW, **kw))


plex_down = True
down = run()
check("Plex away: nothing moved, nothing filed", "error" in down and keys_of("Paper Moons").count("500001") == 3
      and Session().query(MusicKeyMove).count() == 0, down)
plex_down = False

out = run()
check("one pass looks at the four ids the index does not hold, never at a live or an import id",
      out["checked"] == 4 and not any("900013" in u or "spotify" in u for u in asked), out)
check("all three plays of a dead id move to the track's id today, the import keeps its own",
      keys_of("Paper Moons") == ["900010", "900010", "900010", "spotify:track:abc"], keys_of("Paper Moons"))
check("the length picks the studio take over the live one", keys_of("Tin Kettles") == ["900011"])
check("no track of that song: the play keeps its id", keys_of("Unknown Tune") == ["500003"])
check("an id Plex still has for the song stays", keys_of("Window Seat") == ["500004", "900013"])
with Session() as db:
    r = {(x.user_id, x.plex_item_id): x.rating for x in db.query(PlexRating)}
    moves = {m.old_key: (m.new_key, m.method, m.plays, m.ratings) for m in db.query(MusicKeyMove)}
check("a rating moves with its track; one the member already gave the new id is kept",
      r == {(1, "900010"): 10.0, (2, "500001"): 6.0, (2, "900010"): 8.0}, r)
check("every move is filed with its old id (the undo), a miss without a new one",
      moves == {"500001": ("900010", "only", 3, 1), "500002": ("900011", "length", 1, 0),
                "500003": (None, "no_track", 0, 0)}, moves)
check("the numbers add up", out["moved"] == 2 and out["plays"] == 4 and out["ratings"] == 1
      and out["unmatched"] == 1 and out["still_there"] == 1, out)

asked.clear()
again = run()
check("the next night: the miss waits out its pause, the id Plex still has is asked again",
      again["checked"] == 1 and again["moved"] == 0 and len(asked) == 1 and "500004" in asked[0], again)
later = asyncio.run(mr.run_music_rekey(index_path=index, client_cls=FakeClient,
                                       now=NOW + timedelta(days=mr.RETRY_DAYS + 1)))
check("...and after the pause it is looked at again", later["checked"] == 2, later)

# ── 4. guards ───────────────────────────────────────────────────────────────
empty = TMP / "rekey_empty.db"
c2 = sqlite3.connect(empty)
c2.execute("create table track_lyrics (plex_rating_key text, artist text, title text, album text, "
           "duration_ms integer, album_year integer, gone integer not null default 0)")
c2.commit()
c2.close()
check("an empty track index moves nothing (every id would look dead)",
      asyncio.run(mr.run_music_rekey(index_path=empty, client_cls=FakeClient, now=NOW)).get("skipped"))
check("no track index at all: skipped",
      asyncio.run(mr.run_music_rekey(index_path=TMP / "missing.db", client_cls=FakeClient, now=NOW)).get("skipped"))
settings.MEDIA_SERVER_TYPE = "jellyfin"
check("a Jellyfin install: skipped", run().get("skipped") == "not plex")
settings.MEDIA_SERVER_TYPE = None

check.done()
