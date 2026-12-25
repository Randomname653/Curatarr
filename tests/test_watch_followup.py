"""How a watched suggestion or a first episode is asked about.

- the newest play first, film and series before music, nothing older than a week;
- a series once an episode is finished, a film once it is;
- two a day at most, the second only when no first one waits;
- suggestions of the "because you watched" row and Curatarr's collections count too;
- a series nobody suggested gets the same question after its first episode.

Every title here is invented.

    python tests/test_watch_followup.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import json
from datetime import datetime, timedelta

conn = app_db()

import src.services.plex_sync as ps  # noqa: E402
import src.services.post_watch as pw  # noqa: E402
import src.services.proactive_messages as pm  # noqa: E402
import src.services.watch_followup as wf  # noqa: E402
from src.database.models import CachedRecommendation, ProactiveMessage, User, WatchHistoryEntry as W  # noqa: E402
from src.services.app_state import get_state, set_state  # noqa: E402

NOW = datetime.utcnow().replace(microsecond=0)
NONE = {"titles": set(), "series": {}}


def play(title, ep, hours, done=True, kind="anime"):
    series = kind != "movie"
    return W(user_id=1, plex_user_id="p1", plex_item_id=f"{title}-{ep}-{hours}", media_type=kind,
             title=f"Part {ep}" if series else title, series_title=title if series else None,
             season=1 if series else None, episode=ep, completed=done, duration_ms=1_000_000,
             view_offset_ms=1_000_000 if done else 50_000, viewed_at=NOW - timedelta(hours=hours))


def setup(plays=(), hits=(), messages=()):
    with conn.get_db_session() as db:
        db.query(W).delete()
        db.query(ProactiveMessage).delete()
        db.add_all(plays)
        db.add_all(messages)
        db.commit()
    set_state("rec_watch_hits:user_id=1", json.dumps([
        {"rec_id": 1, "title": t, "category": c, "watched_at": (NOW - timedelta(hours=h)).isoformat(), "via": via}
        for t, c, h, via in hits]))


def ask(asked=None):
    return wf.detect_recommendation(1, asked or NONE, NOW)


with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="member", is_admin=True))
    db.commit()

print("which suggestion")
setup([play("Series A", 1, 20), play("Series B", 1, 2)],
      [("Artist A", "music", 1, None), ("Series A", "anime", 20, None), ("Series B", "anime", 2, None)])
check("the newest play first, a series before music", ask()["title"] == "Series B", ask())
check("then the one before it", ask({"titles": set(), "series": {"series b": None}})["title"] == "Series A")
check("music when nothing else waits",
      ask({"titles": set(), "series": {"series a": None, "series b": None}})["title"] == "Artist A")
setup([play("Series A", 1, 2, done=False)], [("Series A", "anime", 2, None)])
check("no episode finished yet: not asked", ask() is None, ask())
setup([play("Film A", None, 2, kind="movie")], [("Film A", "movie", 2, None)])
check("a finished film is asked about", (ask() or {}).get("title") == "Film A")
setup([play("Series A", 1, 24 * 8)], [("Series A", "anime", 24 * 8, None), ("Artist A", "music", 24 * 8, None)])
check("nothing older than a week", ask() is None, ask())

print("not suggested")
setup([play("Series C", 1, 3)])
got = wf.detect_first_episode(1, NONE, NOW)
check("a first episode is asked about without a suggestion", got and got["title"] == "Series C", got)
check("...once", wf.detect_first_episode(1, {"titles": set(), "series": {"series c": None}}, NOW) is None)
setup([play("Series C", 1, 24 * 40), play("Series C", 2, 3)])
check("a series begun long ago is no first episode", wf.detect_first_episode(1, NONE, NOW) is None)
setup([play("Series C", e, 10 - e) for e in range(1, 6)])
check("nor five episodes in a row", wf.detect_first_episode(1, NONE, NOW) is None)
setup([play("Series C", 1, 3, done=False)])
check("nor one only begun", wf.detect_first_episode(1, NONE, NOW) is None)
setup([play("Series C", 1, 3)], [("Series C", "anime", 3, None)])
check("a suggested one is left to the other question", wf.detect_first_episode(1, NONE, NOW) is None)

print("how many")


def msg(kind, hours, read=False):
    return ProactiveMessage(user_id=1, trigger_type=kind, trigger_data="{}", message="x", read=read,
                            created_at=NOW - timedelta(hours=hours), expires_at=NOW + timedelta(days=3))


def may():
    with conn.get_db_session() as db:
        return wf.may_ask(db, 1, NOW)


setup()
check("the first of the day", may())
setup(messages=[msg("recommendation_followup", 1)])
check("no second while the first waits", not may())
setup(messages=[msg("recommendation_followup", 1, read=True)])
check("a second once it was answered or put away", may())
setup(messages=[msg("recommendation_followup", 1, read=True), msg("first_episode", 2, read=True)])
check("no third within a day, whichever kind", not may())
setup(messages=[msg("rewatch", 1)])
check("other messages do not count", may())
hits = [("rewatch", {"type": "rewatch"}), ("last_night", {"type": "last_night"}),
        ("first_episode", {"type": "first_episode"})]
check("it goes before the morning line", pm._pick_trigger(hits, {}, NOW)["type"] == "first_episode")

print("what counts as suggested")
set_state("rec_watch_hits:user_id=1", "[]")
with conn.get_db_session() as db:
    for title, lane in (("Series D", "library"), ("Series E", "because"), ("Series F", "discovery")):
        db.add(CachedRecommendation(user_id=1, title=title, category="anime", lane=lane))
    db.commit()
set_state("curatarr_collections", json.dumps({"designs": [
    {"title": "Curatarr \u00b7 Shelf A", "category": "anime", "items": [{"key": "77", "title": "Series G"}]},
    {"title": "Curatarr \u00b7 Older shelf", "count": 5}]}))
ps._process_rec_watch_hits([
    {"user_id": 1, "identity_key": k, "title": "Part 1", "series_title": t, "media_type": "anime",
     "tmdb_id": None, "viewed_at": NOW.isoformat()}
    for t, k in (("Series D", "1"), ("Series E", "2"), ("Series G", "77"), ("Series H", "5"))])
queue = {h["title"]: h.get("via") for h in json.loads(get_state("rec_watch_hits:user_id=1"))}
check("the playlist, the because row and a collection's title",
      queue == {"Series D": "playlist", "Series E": "because", "Series G": "Shelf A"}, queue)

print("the question")
t = {"type": "recommendation_followup", "trigger_type": "recommendation_followup", "title": "Series G",
     "category": "anime", "media_type": "anime", "via": "Shelf A",
     "progress_phrase": "watched episode 1 of 24 so far", "register": "curious"}
p = pm._compose_prompt(t, "")
check("it names the collection it came from", "Shelf A" in p, p)
check("it knows how far they are", "1 of 24" in p and "never the ending" in p, p)
p = pm._compose_prompt({**t, "type": "first_episode", "trigger_type": "first_episode"}, "")
check("without a suggestion it claims none", p and "recommend" not in p.lower() and "1 of 24" in p, p)
check("one tap answers it", pw.subject_of("first_episode", json.dumps(t)) == {"title": "Series G", "category": "anime"}
      and "first_episode" in pm.FOLLOWUP_TYPES)
soon = pm._expiry_for({"type": "first_episode", "watched_at": (NOW - timedelta(days=5)).isoformat()}, NOW)
check("it leaves a week after the play", soon == NOW + timedelta(days=2), soon)
setup([play("Series A", 1, 20)])
trigger = {"type": "first_episode", "title": "Series A", "category": "anime", "media_type": "anime"}
pm._attach_series_progress(trigger, 1, {"by_tvdb": {}, "by_title": {"series a": [
    {"total_episodes": 13, "series_episodes": 13, "per_season": {1: 13}, "total_seasons": 1, "status": "ended",
     "series_type": "anime"}]}})
check("yesterday's first episode is not called abandoned",
      "has 13 episodes" in trigger["progress_phrase"] and "stopped" not in trigger["progress_phrase"], trigger)

check.done()
