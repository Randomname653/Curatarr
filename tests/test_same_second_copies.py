"""One play stored twice at one second under one item is one play (schema 7).

    python tests/test_same_second_copies.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

import src.database.connection as conn_mod
from src.database.models import Base, User, WatchHistoryEntry as W
from _checks import memory_engine

eng = memory_engine()
conn_mod.engine = eng
Base.metadata.create_all(bind=eng)
with eng.begin() as c:
    c.exec_driver_sql("PRAGMA user_version = 6")
S = sessionmaker(bind=eng)
db = S()
db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
at = datetime(2026, 5, 1, 13, 0, 0)


def row(rk, title, *, acc="1", source=None, dur=None, platform=None, mt="music", when=at):
    db.add(W(user_id=1, plex_user_id=acc, plex_item_id=rk, title=title, series_title="Artist A",
             media_type=mt, viewed_at=when, source=source, duration_ms=dur, view_offset_ms=dur,
             platform=platform, completed=True))


# a retagged title under two account ids: the one with a length stays
row("2001", "Track A (remix)", platform="Windows")
row("2001", "Track A (feat. B) (Remix)", acc="900", dur=200_000)
# an episode stored twice
row("3001", "Ep 1", mt="show", platform="Android")
row("3001", "Ep 1", mt="show")
# lengths far apart: left alone
row("2002", "Track C", dur=200_000)
row("2002", "Track C", dur=260_000)
# Spotify: two streams can map to one track
row("2003", "Track D", source="spotify", dur=180_000)
row("2003", "Track D", source="spotify", dur=180_000)
# a play one second later is its own
row("2004", "Track E", dur=150_000)
row("2004", "Track E", dur=150_000, when=datetime(2026, 5, 1, 13, 0, 1))
db.commit()
db.close()

conn_mod._migrate_columns()
db = S()
left = {}
for r in db.query(W).all():
    left.setdefault(r.plex_item_id, []).append(r)
check("a retagged play under two account ids is one row, the one with a length",
      len(left["2001"]) == 1 and left["2001"][0].duration_ms == 200_000,
      [(r.title, r.duration_ms) for r in left["2001"]])
check("an episode stored twice is one, the one with a player kept",
      len(left["3001"]) == 1 and left["3001"][0].platform == "Android")
check("two rows whose lengths differ by more than 2 s are left alone", len(left["2002"]) == 2)
check("Spotify plays are left alone", len(left["2003"]) == 2)
check("a play a second later is its own", len(left["2004"]) == 2)
check("the migration runs once (schema generation 7)",
      db.execute(text("PRAGMA user_version")).scalar() == conn_mod.SCHEMA_VERSION >= 7)
db.close()

check.done()
