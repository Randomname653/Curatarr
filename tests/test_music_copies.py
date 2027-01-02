"""One song played is one play (plex_sync + the schema 4 migration).

Reading a music library whole stored many copies of
songs played once: Plex gives every copy of a track (album, remaster,
compilation) the same lastViewedAt second, while its history holds one
play ("Track A" three times at one second). And a song stored from the
listing and from the history landed twice, the two stamps 120 s apart - the
90-second same-play rule is for video. The
migration takes those extra rows out and left Spotify and video alone.

    python tests/test_music_copies.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

import src.database.connection as conn_mod
import src.services.plex_listing as pl
import src.services.plex_plays as plays
import src.services.plex_sync as ps
from src.database.models import Base, User, WatchHistoryEntry as W

# ── the sync keeps one copy per song and second ─────────────────────────────
T = 1772366400
items = [
    {"ratingKey": "1001", "lastViewedAt": T, "title": "Track A", "grandparentTitle": "Artist A",
     "Genre": [{"tag": "Soul"}], "_category": "music"},
    {"ratingKey": "1002", "lastViewedAt": T, "title": "Track A", "grandparentTitle": "Artist A",
     "_category": "music"},
    {"ratingKey": "1003", "lastViewedAt": T, "title": "track a ", "grandparentTitle": "ARTIST A",
     "_category": "music"},
    {"ratingKey": "2001", "lastViewedAt": T, "title": "Another Song", "grandparentTitle": "Artist A",
     "_category": "music"},
    {"ratingKey": "3001", "lastViewedAt": T + 400, "title": "Track A", "grandparentTitle": "Artist A",
     "_category": "music"},
]
n = pl.drop_music_copies(items)
keys = [i["ratingKey"] for i in items]
check("three copies of one song at one second are one play, the one with a genre kept",
      n == 2 and "1001" in keys and "1002" not in keys and "1003" not in keys, keys)
check("another song at that second, and the same song later, stay", "2001" in keys and "3001" in keys)
check("...so the three-in-a-second mark rule no longer counts copies",
      pl.mark_bulk_marked(items) == 0)

# ── one play from the listing and the history is one ────────────────────────
song = {"type": "track", "_category": "music", "duration": 210_000}
check("a song's same-play window is its length; video keeps 90 s; a history event without a length a song's",
      plays.same_play_s(song) == 210 and plays.same_play_s({"type": "movie", "duration": 7_200_000}) == 90
      and plays.same_play_s({"type": "track"}) == 360)

listing = [{"ratingKey": "1004", "lastViewedAt": T, "title": "Track B", "grandparentTitle": "Artist B",
            "type": "track", "_category": "music", "duration": 210_000},
           {"ratingKey": "1001", "lastViewedAt": T, "title": "Track A", "grandparentTitle": "Artist A",
            "type": "track", "_category": "music", "duration": 240_000}]
libs = {"1": ("music", "artist", "Music")}


def ev(rk, at, title, artist):
    d = {"ratingKey": rk, "viewedAt": at, "type": "track", "title": title, "grandparentTitle": artist,
         "librarySectionID": "1"}
    return tuple(d.get(k) for k in ps._HISTORY_EVENT_KEYS)


extra = ps._owner_history_entries(
    [ev("1004", T + 120, "Track B", "Artist B"),                         # the same play, its other end
     ev("1003", T + 30, "Track A", "Artist A"),            # the play, on another copy
     ev("1004", T + 2000, "Track B", "Artist B")], libs, listing)        # a second play, later
check("the history's stamp of a listed song, 120 s off, is the same play",
      not any(e["viewedAt"] == T + 120 for e in extra), extra)
check("a play the history holds on another copy of a listed song is the same play",
      not any(e["ratingKey"] == "1003" for e in extra), extra)
check("a later play of the song is its own", [e["viewedAt"] for e in extra] == [T + 2000], extra)

# ── the migration repairs what the first read stored ────────────────────────
from _checks import memory_engine  # noqa: E402
eng = memory_engine()
conn_mod.engine = eng
Base.metadata.create_all(bind=eng)
with eng.begin() as c:
    c.exec_driver_sql("PRAGMA user_version = 3")
S = sessionmaker(bind=eng)
db = S()
db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
at = datetime(2026, 3, 1, 13, 0, 0)


def row(rk, title, artist, when, source=None, genres=None, dur=241_000, mt="music"):
    db.add(W(user_id=1, plex_user_id="1", plex_item_id=rk, title=title, series_title=artist, media_type=mt,
             viewed_at=when, source=source, genres=genres, duration_ms=dur, completed=True))


row("1001", "Track A", "Artist A", at, "marked", "Soul")
row("1002", "Track A", "Artist A", at, "marked", "Soul")
row("1003", "Track A", "Artist A", at, None, None)
row("1004", "Track B", "Artist B", at + timedelta(minutes=10), None, "Soul", 210_000)
row("1004", "Track B", "Artist B", at + timedelta(minutes=10, seconds=120), None, "Soul", 210_000)
row("1004", "Track B", "Artist B", at + timedelta(minutes=30), None, "Soul", 210_000)          # played again later
row("sp1", "Track A", "Artist A", at, "spotify", "Soul")                            # Spotify: not a copy
row("e1", "Ep 1", "Show", at, "marked", mt="show")
row("e2", "Ep 2", "Show", at, "marked", mt="show")
db.commit()
db.close()
conn_mod._migrate_columns()
db = S()
song_rows = db.query(W).filter(W.title == "Track A", W.source.isnot("spotify") | W.source.is_(None)).all()
plex_song = [r for r in song_rows if r.source != "spotify"]
check("the three copies are one row, with its genre, counted as a play",
      len(plex_song) == 1 and plex_song[0].genres == "Soul" and plex_song[0].source is None,
      [(r.plex_item_id, r.source, r.genres) for r in plex_song])
cozy = sorted(r.viewed_at for r in db.query(W).filter(W.title == "Track B").all())
check("one play stored twice 120 s apart is one; the play twenty minutes later stays",
      cozy == [at + timedelta(minutes=10), at + timedelta(minutes=30)], cozy)
check("Spotify plays and video marks are left alone",
      db.query(W).filter(W.source == "spotify").count() == 1
      and db.query(W).filter(W.media_type == "show").count() == 2)
check("the migration runs once (schema generation 4)",
      db.execute(text("PRAGMA user_version")).scalar() == conn_mod.SCHEMA_VERSION >= 4)
db.close()

check.done()
