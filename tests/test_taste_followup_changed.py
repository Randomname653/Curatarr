"""The follow-up after a Plex sync rebuilds only the taste that moved.

A sync finds new plays nearly every hour, usually one member's music. The
follow-up rebuilt every active member's four taste vectors, each with a
fresh summary from the curator, every time: the model and the Chroma
thread were busy for minutes, and chats queued behind it. Now it rebuilds
only the members and categories whose plays changed since its last run.

    python tests/test_taste_followup_changed.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime

conn = app_db()
from src.database.models import User, WatchHistoryEntry as W  # noqa: E402
from src.services import app_state  # noqa: E402
from src.services import data_custodian as dc  # noqa: E402
from src.services import scheduler as sched  # noqa: E402
from src.services import taste_engine as te  # noqa: E402

with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="p1", plex_username="admin", is_admin=True, is_active=True),
                User(id=2, plex_user_id="p2", plex_username="member", is_active=True)])
    db.commit()

n = [0]


def play(uid, mt):
    n[0] += 1
    with conn.get_db_session() as db:
        db.add(W(user_id=uid, plex_user_id=f"p{uid}", plex_item_id=f"k{n[0]}", title=f"Title {n[0]}",
                 media_type=mt, viewed_at=datetime(2026, 11, 1)))
        db.commit()

for uid, mt in ((1, "music"), (1, "movie"), (2, "anime"), (2, "show")):
    play(uid, mt)

calls: list = []
chain_ok = {"v": True}


async def fake_taste(uid, categories=None, **kw):
    calls.append(("taste", uid, sorted(categories or [])))


async def fake_chain(user_id=None, categories=None):
    calls.append(("chain", user_id, sorted(categories or [])))
    return chain_ok["v"]

te.compute_all_taste_vectors = fake_taste
sched._recompute_and_cache_recs = fake_chain
sched._gaming = lambda: False
ALL = ["anime", "movie", "music", "show"]


def run():
    calls.clear()
    app_state.set_state(dc._FOLLOWUP_FLAG, "2026-11-01T12:00:00")
    return asyncio.run(dc._run_plex_followup())

check("the first follow-up builds everything, the admin last",
      run() is True and calls == [("taste", 2, ALL), ("chain", 1, ALL)], calls)
check("nothing new: nobody is rebuilt, the flag is still cleared",
      run() is True and calls == [] and app_state.get_state(dc._FOLLOWUP_FLAG) == "0", calls)

play(1, "music")
check("the admin's new song: only the admin's music, the member untouched",
      run() is True and calls == [("chain", 1, ["music"])], calls)

play(2, "anime")
play(2, "movie")
check("the member's new anime and film: only those two of the member's",
      run() is True and calls == [("taste", 2, ["anime", "movie"])], calls)

with conn.get_db_session() as db:
    db.query(W).filter(W.user_id == 2, W.media_type == "show").delete()
    db.commit()
check("a removed play counts as a change too",
      run() is True and calls == [("taste", 2, ["show"])], calls)

play(1, "anime")
chain_ok["v"] = False
run()
chain_ok["v"] = True
check("a failed admin chain is not marked done: the next follow-up tries again",
      run() is True and calls == [("chain", 1, ["anime"])], calls)

app_state.set_state(dc._MARKS_KEY.format(2), "not json")
check("an unreadable record rebuilds everything for that member",
      run() is True and calls == [("taste", 2, ALL)], calls)

check.done()
