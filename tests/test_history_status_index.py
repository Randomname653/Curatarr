"""The history page's status poll reads an index, not the plays.

GET /api/history/status counts per family how many plays are completed, in
progress, dropped (stopped before 40 %) or nearly done (past 80 %). The
filter is user + family + not orphaned, the sums read completed, offset and
duration: without an index holding all of them SQLite fetched every play of
the member from the table, seconds on a large history, once per poll.

- the counts are right (invented plays);
- the endpoint's own statement, recorded and EXPLAINed under large-install
  statistics, runs on the covering index ix_wh_user_type_progress.

    python tests/test_history_status_index.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime

from sqlalchemy import event, text

conn = app_db()
from src.database.models import User, WatchHistoryEntry as W  # noqa: E402

H = 3_600_000
with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="u1", is_admin=True))
    db.flush()
    rows = [  # (family, completed, offset, duration)
        ("movie", True, H, H), ("movie", False, int(0.1 * H), H), ("movie", False, int(0.9 * H), H),
        ("movie", False, int(0.5 * H), H), ("movie", False, None, H),
        ("show", True, H, H), ("show", False, int(0.2 * H), H),
        ("music", True, 1000, 2000),
    ]
    for i, (mt, done, off, dur) in enumerate(rows):
        db.add(W(user_id=1, plex_user_id="p1", plex_item_id=f"k{i}", title=f"Title {i}",
                 media_type=mt, completed=done, view_offset_ms=off, duration_ms=dur,
                 viewed_at=datetime(2026, 11, 1)))
    # a play of media gone from the server is not counted
    db.add(W(user_id=1, plex_user_id="p1", plex_item_id="gone", title="Film Z", media_type="movie",
             completed=True, duration_ms=H, view_offset_ms=H, viewed_at=datetime(2026, 11, 2),
             orphaned_at=datetime(2026, 11, 3)))
    db.commit()

# Planner statistics in the shape of a large install (row counts only): the
# few test rows alone plan differently from a big table.
with conn.engine.begin() as c:
    c.execute(text("ANALYZE"))
    c.execute(text("DELETE FROM sqlite_stat1"))
    for idx, stat in (("ix_watch_history_user_id", "400000 200000"),
                      ("ix_wh_user_type_viewed", "400000 200000 50000 2"),
                      ("ix_wh_user_type_series", "400000 200000 50000 20 20"),
                      ("ix_wh_user_type_progress", "400000 200000 50000 50000 25000 20 20")):
        c.execute(text("INSERT INTO sqlite_stat1 (tbl, idx, stat) VALUES ('watch_history', :i, :s)"),
                  {"i": idx, "s": stat})
conn.engine.dispose()

seen: list = []


def _rec(c, cur, stmt, params, ctx, many):
    if "nearly_done" in stmt:
        seen.append((stmt, params))


event.listen(conn.engine, "before_cursor_execute", _rec)
import src.routers.history as hist  # noqa: E402
fn = hist.sync_status
while hasattr(fn, "__wrapped__"):
    fn = fn.__wrapped__
with conn.get_db_session() as db:
    out = fn(user=User(id=1, plex_user_id="p1", plex_username="u1", is_admin=True), db=db)
event.remove(conn.engine, "before_cursor_execute", _rec)

check("the endpoint ran its grouped count once", len(seen) == 1, len(seen))
with conn.engine.connect() as c:
    got = {r[0]: tuple(r[1:]) for r in c.exec_driver_sql(seen[0][0], seen[0][1])}
# per family: total, completed, in progress, dropped, nearly done
check("films: the gone one not counted, 1 dropped and 1 nearly done of 3 in progress",
      got.get("movie") == (5, 1, 3, 1, 1), got.get("movie"))
check("series and music counted on their own",
      got.get("show") == (2, 1, 1, 1, 0) and got.get("music") == (1, 1, 0, 0, 0), got)
check("the response counts the plays, the gone one not", out.get("watch_history_entries") == 8, out.get("watch_history_entries"))

with conn.engine.connect() as c:
    plan = " | ".join(r[3] for r in c.exec_driver_sql("EXPLAIN QUERY PLAN " + seen[0][0], seen[0][1]))
check("...on the covering index, no play row read", "COVERING INDEX ix_wh_user_type_progress (" in plan, plan)

check.done()
