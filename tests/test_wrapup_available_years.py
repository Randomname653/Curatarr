"""wrapup_facts.available - the years with plays come from index probes.

The page asks for it on every open. The years used to be a DISTINCT
strftime() over every play of the member (a temp b-tree built from the whole
history); now each kind of play is probed over its own span through
ix_wh_user_type_viewed, so no statement reads the history to answer it.

    python tests/test_wrapup_available_years.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime

db = app_db()
from sqlalchemy import event  # noqa: E402
from src.database.models import User, WatchHistoryEntry as W  # noqa: E402
from src.services import wrapup_facts as wf  # noqa: E402


def play(uid, when, kind, n=[0]):
    n[0] += 1
    return W(user_id=uid, plex_user_id=str(uid), plex_item_id=str(n[0]), title=f"t{n[0]}", media_type=kind, viewed_at=when)


with db.get_db_session() as s:
    s.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    s.add(User(id=2, plex_user_id="2", plex_username="member"))
    s.flush()
    s.add_all([
        play(1, datetime(2019, 12, 31, 23, 59, 59), "music"),
        play(1, datetime(2021, 1, 1, 0, 0, 0), "music"),       # 2020 has no play: a gap
        play(1, datetime(2021, 6, 1), "movie"),
        play(1, datetime(2023, 3, 3), "movie"),
        play(1, datetime(2024, 8, 8), None),                    # a play without a kind still counts
        play(1, datetime(2025, 2, 2), "game"),                  # a kind that is no scope still counts
        play(1, datetime(2025, 7, 9), "anime"),
        play(1, datetime(2025, 5, 9), "anime"),
        play(2, datetime(2018, 4, 4), "music"),                 # another member's years are not mine
        play(2, datetime(2022, 4, 4), "music"),
    ])

seen = []
event.listen(db.engine, "before_cursor_execute", lambda c, cur, st, p, ctx, m: seen.append((st, p)))
a = wf.available(1)
check("years: gaps stay out, NULL and unlisted kinds count, newest first",
      a["years"] == [2025, 2024, 2023, 2021, 2019])
check("another member's years", wf.available(2)["years"] == [2022, 2018])
check("scopes and seasons unchanged", a["scopes"] == ["all", "movie", "anime", "music"]
      and a["seasons"] == ["season:2025-summer", "season:2025-spring"])
check("a member with no plays", wf.available(3) == {"scopes": ["all"], "years": [], "seasons": []})
check("no statement reads the history to list the years",
      not any("strftime" in q and "%Y" in p for q, p in seen))
check.done()
