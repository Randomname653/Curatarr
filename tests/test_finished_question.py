"""\"You just finished X\" is asked about a finished series only.

One finished episode counted as a finished series, however many there are.
A series the library holds in part is not over either when that part is
watched.

Every title here is invented.

    python tests/test_finished_question.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta

conn = app_db()

import src.services.milestones as ms  # noqa: E402
import src.services.proactive_messages as pm  # noqa: E402
import src.services.verification_session as vs  # noqa: E402
from src.database.models import User, WatchHistoryEntry as W  # noqa: E402
from src.services.series_progress import get_series_progress  # noqa: E402

NOW = datetime.utcnow().replace(microsecond=0)


def stats(here, whole, status="ended"):
    return {"total_episodes": here, "series_episodes": whole, "per_season": {1: here},
            "total_seasons": 1, "status": status, "series_type": "anime"}


INDEX = {"by_tvdb": {}, "by_title": {
    "series a": [stats(12, 12)], "series b": [stats(1, 24)], "series c": [stats(3, 3)],
    "series d": [stats(3, 3, "continuing")], "series f": [stats(3, 3)], "series g": [stats(3, 3)]}}


async def index():
    return INDEX


pm._get_sonarr_index = index


def play(title, ep, days, done=True):
    return W(user_id=1, plex_user_id="p1", plex_item_id=f"{title}-{ep}-{days}", media_type="anime",
             title=f"Part {ep}", series_title=title, season=1, episode=ep, completed=done,
             duration_ms=1_000_000, view_offset_ms=1_000_000 if done else 100_000,
             viewed_at=NOW - timedelta(days=days))


with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="member", is_admin=True))
    db.add_all([play("Series A", 1, 1), play("Series B", 1, 1), play("Series E", 1, 1)]
               + [play("Series C", e, 4 - e) for e in (1, 2, 3)]
               + [play("Series D", e, 4 - e) for e in (1, 2, 3)]
               + [play("Series F", e, 400 - e) for e in (1, 2, 3)] + [play("Series F", 1, 1)]
               + [play("Series G", 1, 3), play("Series G", 2, 2, done=False), play("Series G", 3, 1)])
    db.commit()


def asked():
    return {q["title"] for q in asyncio.run(vs.generate_verification_questions(1))
            if q["type"] == "completed_series"}


got = asked()
check("one episode of twelve is no finished series", "Series A" not in got, got)
check("nor is the only episode the library holds of a longer one", "Series B" not in got, got)
check("a series Sonarr does not know is never called finished", "Series E" not in got, got)
check("every episode of an ended series: asked", "Series C" in got, got)
check("a series still running has no ending yet", "Series D" not in got, got)
check("the first episode again, long after the end, is no finish", "Series F" not in got, got)
check("an episode only begun is missing", "Series G" not in got, got)


async def away():
    return {"by_tvdb": {}, "by_title": {}}


pm._get_sonarr_index = away
check("Sonarr away: no question about an ending", asked() == set(), asked())

entry = {"title": "Part 1", "series_title": "Series B", "media_type": "anime", "season": 1, "episode": 1,
         "viewed_at": NOW, "duration_ms": 10, "view_offset_ms": 10, "completed": True}
p = get_series_progress([entry], "Series B", "anime", sonarr=stats(1, 24), now=NOW)
check("all the library holds of a longer series is not the end", p["finished"] is False, p)
check("...it says that the rest is missing, not that they stopped",
      "24" in p["phrase"] and "library" in p["phrase"] and "stopped" not in p["phrase"], p["phrase"])
p = get_series_progress([entry], "Series B", "anime", sonarr=stats(1, 1), now=NOW)
check("a series of one episode is finished", p["finished"] is True, p["phrase"])



def counted(*names):
    """How many finished series the milestones count, with only these known."""
    seen = []
    real, ms._crossings = ms._crossings, lambda events, kind: seen.append((kind, len(events))) or []
    try:
        ms.compute(1, {"by_tvdb": {}, "by_title": {n: INDEX["by_title"][n] for n in names}}, now=NOW)
    finally:
        ms._crossings = real
    return dict(seen)["anime"]


check("milestones count a series that was finished", counted("series c") == 1)
check("...and not one whose rest is missing", counted("series b") == 0)

check.done()
