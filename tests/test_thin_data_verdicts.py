"""Thin data is neutral, not a reason to cut.

  * imdb_ratings: the gzipped TSV becomes a local table, a short or broken
    download keeps the old one, lookups never download
  * verified data: the IMDb rating and vote count print as their own line
  * pillars: no reception of any kind is recognised, the unwatched line says
    how long the title has sat in the library, and the law calls missing
    stature neutral in both profiles
  * the Level-2 owner call weighs the owner's record, never lists gaps

    python tests/test_thin_data_verdicts.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import gzip
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from src.services import imdb_ratings as ir
from src.services import pillars
from src.services.chat_discuss import _LEVEL_2_REEVAL_FRAMING
from src.services.verified_data import format_verified_block

tmp = Path(tempfile.mkdtemp())
ir.RATINGS_DB_PATH = tmp / "imdb_ratings.db"
ir._MIN_ROWS = 3


def dump(rows) -> bytes:
    body = "tconst\taverageRating\tnumVotes\n" + "".join(f"{r}\n" for r in rows)
    return gzip.compress(body.encode())


good = ["tt0000001\t7.4\t1234", "tt0000002\t5.1\t48", "tt0000003\t8.9\t250000",
        "broken line", "nm0000001\t6.0\t10", "tt0000004\tx\t5"]
check("a dump becomes a table: bad lines and non-title ids skipped",
      ir._parse_and_rebuild(dump(good)) == 3 and ir.lookup("tt0000001") == (7.4, 1234)
      and ir.lookup("tt0000004") is None)
check("a dump with too few rows keeps the old table",
      ir._parse_and_rebuild(dump(["tt0000009\t1.0\t1"])) == 0
      and ir.lookup("tt0000002") == (5.1, 48) and ir.lookup("tt0000009") is None)
check("lookups take only IMDb title ids", ir.lookup(None) is None and ir.lookup("12345") is None)
check("a fresh snapshot needs no download",
      asyncio.run(ir.ensure_ratings_db(allow_download=False)) is True and ir._fresh())

block = format_verified_block({"media_type": "movie", "title": "Film A",
                               "imdb_score": {"rating": 7.4, "votes": 1234}})
check("verified data prints the IMDb rating with its vote count",
      "  IMDb: 7.4/10 (1,234 votes)" in block, block)
check("no votes, no IMDb line",
      "IMDb" not in format_verified_block({"media_type": "movie", "title": "Film A",
                                           "imdb_score": None}))

check.table("no reception of any kind is recognised", [
    ("nothing", None, True),
    ("a plot only", {"plot": "A clerk finds a hidden room."}, True),
    ("a score without votes", {"rating": 7.0}, True),
    ("a score with votes", {"rating": 7.0, "vote_count": 40}, False),
    ("IMDb votes", {"imdb_score": {"rating": 6.1, "votes": 300}}, False),
    ("reception text", {"reception": "Viewers praised the pacing."}, False),
    ("significance", {"significance": "A cult favourite."}, False),
    ("AniList lists", {"anilist_popularity": 900}, False),
], pillars._reception_unknown)

since = (datetime.utcnow() - timedelta(days=95)).strftime("%Y-%m-%dT%H:%M:%SZ")
line = pillars._library_since(since)
check("the unwatched line says how long the title has sat in the library",
      line.endswith("(3 months)") and len(line.split()) == 4, line)
check("no added date, no library line", pillars._library_since(None) == "")

def ago(days):
    return (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


st = pillars.library_age_stats([{"added": ago(d)} for d in (31, 95, 400, 700, 1500)] + [{}])
check("the library's age yardstick: median, shortest, longest, how many",
      st == {"median": 13, "min": 1, "max": 50, "n": 5}, st)
check("too few dated items, no yardstick",
      pillars.library_age_stats([{"added": ago(10)}] * 4) is None)

conn = app_db()
from src.database.models import User, WatchHistoryEntry  # noqa: E402

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.flush()
    for i, (t, s, days) in enumerate([("Film B", None, 10), ("Film C", None, 20),
                                      ("Film B", None, 30), ("Film D", None, 200),
                                      ("Ep 1", "Series A", 5)]):
        db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id=str(i), title=t,
                                 series_title=s, media_type="show" if s else "movie",
                                 viewed_at=datetime.utcnow() - timedelta(days=days)))
    db.commit()
    seen = pillars._owner_titles_since(db, 1, {"added": ago(60)}, "movie")
    seen_show = pillars._owner_titles_since(db, 1, {"added": ago(60)}, "show")
    no_date = pillars._owner_titles_since(db, 1, {}, "movie")
check("other titles played since it was added: distinct, this category only",
      (seen, seen_show, no_date) == (2, 1, None), (seen, seen_show, no_date))


class _Stub:
    asked: list = []


async def _vd(title, category, **kw):
    _Stub.asked.append(title)
    return {"title": title} if title != "Film C" else None

import src.services.media_enricher as me  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402

me.ensure_verified_data = _vd
eng.FILL_DEFERRED_MAX = 2
n = asyncio.run(eng.fill_deferred("movie", [{"title": "Film B", "size_mb": 100},
                                            {"title": "Film C", "size_mb": 9000},
                                            {"title": "Film D", "size_mb": 5000}]))
check("deferred titles are filled biggest first, capped, counting the ones with data",
      _Stub.asked == ["Film C", "Film D"] and n == 1, (_Stub.asked, n))

check("both judge profiles call missing stature neutral",
      "none on record is NEUTRAL" in pillars.PILLAR_CONSTITUTION
      and "none on record is neutral" in pillars.PILLAR_CONSTITUTION_COMPACT)
check("the Level-2 owner call weighs the owner's record and lists no gaps",
      "weigh the owner's own record first" in _LEVEL_2_REEVAL_FRAMING
      and "never list it as a gap" in _LEVEL_2_REEVAL_FRAMING
      and "say what the data lacks" not in _LEVEL_2_REEVAL_FRAMING)

check.done()
