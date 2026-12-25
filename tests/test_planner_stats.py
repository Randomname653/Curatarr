"""Every watch_history index gets planner statistics at start.

An index added after the last ANALYZE has none, and SQLite then picks it for
lookups it does not fit: every play of the member is read.

    python tests/test_planner_stats.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime, timedelta

from sqlalchemy import text

conn = app_db()
from src.database.models import User, WatchHistoryEntry as W  # noqa: E402

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="u1", is_admin=True))
    db.flush()
    db.bulk_insert_mappings(W, [
        dict(user_id=1, plex_user_id="p1", plex_item_id=f"k{i}", title=f"Track {i % 900}",
             series_title=f"Artist {i % 300}", media_type="music", completed=True,
             viewed_at=datetime(2026, 1, 1) - timedelta(minutes=i)) for i in range(6000)])
    db.commit()


def rows(sql):
    with conn.engine.connect() as c:
        return [r[0] for r in c.execute(text(sql))]


def with_stats():
    return set(rows("SELECT idx FROM sqlite_stat1 WHERE tbl='watch_history'"))


INDEXES = set(rows("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='watch_history'"))
conn._refresh_planner_stats()
check("the first run covers every index of the table", INDEXES <= with_stats(), INDEXES - with_stats())

# The index of the history page's status poll, as an update adds it.
with conn.engine.begin() as c:
    c.execute(text("DELETE FROM sqlite_stat1 WHERE idx='ix_wh_user_type_progress'"))
conn._refresh_planner_stats()
check("an index without statistics is caught at the next start",
      "ix_wh_user_type_progress" in with_stats())

# One no list in the code knows.
with conn.engine.begin() as c:
    c.execute(text("CREATE INDEX ix_wh_added_later ON watch_history (user_id, platform)"))
conn._refresh_planner_stats()
check("...also one added later", "ix_wh_added_later" in with_stats())

# Complete and fresh: nothing to do. A marker value survives only if so.
with conn.engine.begin() as c:
    c.execute(text("UPDATE sqlite_stat1 SET stat='6001 7' WHERE idx='ix_wh_title'"))
conn._refresh_planner_stats()
check("complete statistics are left alone",
      rows("SELECT stat FROM sqlite_stat1 WHERE idx='ix_wh_title'") == ["6001 7"])

check.done()
