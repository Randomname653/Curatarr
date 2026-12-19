"""Shoko's episode index is parsed once per stored state, not per series.

The chat's starter chips ask weak_opener for a dozen series per load, and
each ask parsed every stored series' episode JSON to find one episode.
The parsed index is now kept until a series is saved again, and the
answers stay what they were.

    python tests/test_shoko_episode_index_memo.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime, timedelta

conn = app_db()

from src.database.models import ShokoWatchSync, User, WatchHistoryEntry as W  # noqa: E402
import src.services.shoko_meta as sm  # noqa: E402

now = datetime(2026, 11, 14, 20, 0)


def eps(base, n=6, low_first=False):
    out = []
    for i in range(1, n + 1):
        rating = 3.0 if (low_first and i == 1) else 8.0
        out.append({"id": base + i, "type": "Episode", "number": i, "title": f"Ep {i}",
                    "air_date": "2024-01-01", "rating": rating, "votes": 50})
    out.append({"id": base + 99, "type": "Special", "number": 1, "title": "Recap",
                "air_date": "2024-01-01", "rating": None, "votes": 0})
    return out


with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="u1"))
    db.flush()
    for title, ep_id, days in (("Series A", 101, 3), ("Series B", 201, 2), ("Series B", 299, 1)):
        w = W(user_id=1, plex_user_id="p1", plex_item_id=f"k{ep_id}", title=f"Ep {ep_id}",
              series_title=title, media_type="anime", season=1, episode=1,
              viewed_at=now - timedelta(days=days), completed=True)
        db.add(w)
        db.flush()
        db.add(ShokoWatchSync(watch_history_id=w.id, user_id=1, status="sent", shoko_episode_ids=str(ep_id)))
    db.commit()

sm._save(1, {"title": "Series A", "anidb_id": 11}, eps(100, low_first=True), [], now)
sm._save(2, {"title": "Series B", "anidb_id": 12}, eps(200), [], now)

first = sm.weak_opener(1, "Series A")
index_after_first = sm._EP_INDEX["index"]
second = sm.weak_opener(1, "Series B")
check("a weak opener is still found", first is not None and first["left_after_episode"] == 1, first)
check("a strong opener is still not", second is None, second)
check("the second series reuses the parsed index", sm._EP_INDEX["index"] is index_after_first)
check("a play on a recap special is not regular", sm.non_regular_play_ids(1) != set(),
      sm.non_regular_play_ids(1))
check("...and that reuses it too", sm._EP_INDEX["index"] is index_after_first)

sm._save(2, {"title": "Series B", "anidb_id": 12}, eps(200, low_first=True), [], now + timedelta(days=1))
again = sm.weak_opener(1, "Series B")
check("a re-saved series rebuilds the index", sm._EP_INDEX["index"] is not index_after_first)
check("...and its new data counts", again is not None and again["left_after_episode"] == 1, again)

rebuilt = sm._EP_INDEX["index"]
sm._save(3, {"title": "Series C", "anidb_id": 13}, eps(300), [], now)   # an older fetch, a new row
check("a new series rebuilds it even with an older fetch time",
      (sm.weak_opener(1, "Series A") is not None) and sm._EP_INDEX["index"] is not rebuilt
      and 301 in sm._EP_INDEX["index"])

with conn.get_db_session() as db:   # a Shoko series the ledger files as a show, not anime
    w = W(user_id=1, plex_user_id="p1", plex_item_id="k401", title="Ep 1", series_title="Series D",
          media_type="show", season=1, episode=1, viewed_at=now, completed=True)
    db.add(w)
    db.flush()
    db.add(ShokoWatchSync(watch_history_id=w.id, user_id=1, status="sent", shoko_episode_ids="401"))
    db.commit()
sm._save(4, {"title": "Series D", "anidb_id": 14}, eps(400, low_first=True), [], now + timedelta(days=2))
check("a play filed as a show is still read", sm.weak_opener(1, "Series D") is not None)

check.done()
