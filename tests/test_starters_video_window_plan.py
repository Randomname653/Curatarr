"""collect_facts finds the newest 200 video plays by seeking, not by walking
the music history.

Every chat open builds chips from these facts. ORDER BY viewed_at over
"media_type IN (...)" scanned the viewed_at index past every music play first,
so a listener with 3000 music plays and no video read them all. Pinned: no
statement the call runs SCANs watch_history, and the facts (newest video play,
orphans hidden) are the same."""
import _harness  # noqa: F401,I001 - first: temp stores
from _harness import app_db, check

import datetime as dt

from sqlalchemy import event, text

db_mod = app_db()
from src.database.models import User, WatchHistoryEntry
from src.services import chat_starters as cs

NOW = dt.datetime(2026, 11, 20, 20, 0)
cs.user_zone_by_id = lambda uid: dt.timezone.utc

with db_mod.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="u1"))
    db.add(User(id=2, plex_user_id="p2", plex_username="u2"))
    db.flush()
    rows = [dict(user_id=1, plex_user_id="p1", plex_item_id=f"m{i}", title=f"T{i}",
                 media_type="music", series_title=f"A{i % 40}",
                 viewed_at=NOW - dt.timedelta(minutes=i + 1)) for i in range(3000)]
    for i in range(250):   # more than the 200-row window, across two types
        rows.append(dict(user_id=2, plex_user_id="p2", plex_item_id=f"s{i}",
                         title=f"Ep {i}", media_type="show", series_title="Show",
                         season=1, episode=i + 1, completed=True,
                         viewed_at=NOW - dt.timedelta(hours=2 * i + 5)))
    rows.append(dict(user_id=2, plex_user_id="p2", plex_item_id="f", title="Newest Film",
                     media_type="movie", completed=True, viewed_at=NOW - dt.timedelta(hours=1)))
    rows.append(dict(user_id=2, plex_user_id="p2", plex_item_id="g", title="Ghost Film",
                     media_type="movie", completed=True, viewed_at=NOW - dt.timedelta(minutes=5),
                     orphaned_at=NOW))
    db.bulk_insert_mappings(WatchHistoryEntry, rows)
    db.execute(text("ANALYZE"))

seen = []
engine = db_mod.engine


def _record(c, cur, stmt, params, ctx, many):
    seen.append((stmt, params))


event.listen(engine, "before_cursor_execute", _record)
cs.collect_facts(1, now=NOW)
facts2 = cs.collect_facts(2, now=NOW)
event.remove(engine, "before_cursor_execute", _record)

plans = []
with engine.connect() as c:
    for stmt, params in seen:
        if "FROM watch_history" in stmt:
            plans.append(" | ".join(r[3] for r in c.exec_driver_sql("EXPLAIN QUERY PLAN " + stmt, params)))
check("watch_history statements ran", len(plans) >= 6)
check("none of them scans watch_history", not any("SCAN watch_history" in p for p in plans))
last = [f for f in facts2 if f["kind"] == "last_watched"]
check("newest non-orphaned video play leads", bool(last) and last[0]["title"] == "Newest Film")
check.done()
