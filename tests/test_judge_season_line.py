"""The owner's episode count reaches the judge with the season it sits in.

    python tests/test_judge_season_line.py

"3 episodes of a 20-episode series" reads as a lost interest; "3 episodes,
all in season 1 of 2" reads as halfway through a self-contained run. The
watch rows are read from a real temp database (pillars._owner_watch) and the
line is checked in the facts build_evidence hands the judge. Verified data is
faked per title; nothing reaches the network. Invented titles throughout.
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime

conn = app_db()

import src.services.episodic_memory as em  # noqa: E402
import src.services.media_enricher as me  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.subtitle_signals as ss  # noqa: E402
from src.database.models import User, WatchHistoryEntry  # noqa: E402
from src.services import pillars  # noqa: E402

# (series, season, episode) per owner play; a None season is a play the
# source could not place.
PLAYS = [("Series S", 1, 1), ("Series S", 1, 2), ("Series S", 1, 3),
         ("Series T", 1, 1), ("Series T", 2, 1), ("Series T", 2, 2),
         ("Series U", 1, 1), ("Series U", 1, 2),
         ("Series V", 1, 1), ("Series V", None, 4),
         ("Series W", 3, 1)]

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="Owner A", is_admin=True))
    db.flush()
    for i, (series, season, ep) in enumerate(PLAYS):
        db.add(WatchHistoryEntry(
            user_id=1, plex_user_id="1", plex_item_id=f"e{i}",
            title=f"Episode {ep}", series_title=series, media_type="show",
            season=season, episode=ep, viewed_at=datetime(2026, 11, 1, 20, i),
            completed=True))
    db.commit()

# ── the watch read ─────────────────────────────────────────────────────────
with conn.get_db_session() as db:
    def seasons(title):
        return pillars._owner_watch(db, 1, {"title": title}, "show")["seasons_watched"]

    check("plays inside one season report that season", seasons("Series S") == [1])
    check("plays across two seasons report both, sorted", seasons("Series T") == [1, 2])
    check("a play with no season is left out, not counted as a season",
          seasons("Series V") == [1])
    check("an unwatched series has no watch record at all",
          pillars._owner_watch(db, 1, {"title": "Series X"}, "show") is None)

# ── the line the judge reads ───────────────────────────────────────────────
VD = {
    "Series S": {"title": "Series S", "episodes_total": 20, "seasons": 2},
    "Series T": {"title": "Series T", "episodes_total": 20, "seasons": 2},
    "Series U": {"title": "Series U", "episodes_total": 10, "seasons": 1},
    "Series V": {"title": "Series V", "episodes_total": 20},
    "Series W": {"title": "Series W", "episodes_total": 30, "seasons": 3},
}


async def _verified(title, category, **kw):
    return dict(VD[title]) if title in VD else None


async def _empty(*a, **k):
    return []


async def _no_wiki(*a, **k):
    return ""


me.ensure_verified_data = _verified
me.fetch_wikipedia_summary = _no_wiki
em.retrieve_considerations = _empty
ss.subtitle_facts = lambda *a, **k: ""
sn.tech_profile_for = lambda **k: None


def facts(title):
    return asyncio.run(pillars.build_evidence({"title": title, "year": 2010},
                                              1, "show"))["facts"]


SAME = "all of the owner's plays are in season"

f = facts("Series S")
check("the episode count is joined with the series total",
      "3 episodes played" in f and "series total: 20 episodes across 2 seasons" in f, f)
check("...and says the plays all sit in season 1",
      "(series total: 20 episodes across 2 seasons; "
      "all of the owner's plays are in season 1)" in f, f)
check("plays spread over two seasons get no single-season note",
      "series total: 20 episodes across 2 seasons" in facts("Series T")
      and SAME not in facts("Series T"))
check("a one-season series gets no note: its total already is that season",
      "series total: 10 episodes across 1 seasons" in facts("Series U")
      and SAME not in facts("Series U"))
check("without a season count the note is not guessed",
      "series total: 20 episodes" in facts("Series V") and SAME not in facts("Series V"))
f = facts("Series W")
check("a single play is no episode run: no series total, no note",
      "series total" not in f and SAME not in f, f)

check.done()
