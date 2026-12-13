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
from _harness import check  # noqa: I001 - first: temp stores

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

check("both judge profiles call missing stature neutral",
      "none on record is NEUTRAL" in pillars.PILLAR_CONSTITUTION
      and "none on record is neutral" in pillars.PILLAR_CONSTITUTION_COMPACT)
check("the Level-2 owner call weighs the owner's record and lists no gaps",
      "weigh the owner's own record first" in _LEVEL_2_REEVAL_FRAMING
      and "never list it as a gap" in _LEVEL_2_REEVAL_FRAMING
      and "say what the data lacks" not in _LEVEL_2_REEVAL_FRAMING)

check.done()
