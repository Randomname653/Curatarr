"""Thin data is neutral, not a reason to cut.

  * imdb_ratings: the gzipped TSV becomes a local table, a short or broken
    download keeps the old one, lookups never download
  * verified data: the IMDb rating and vote count print as their own line
  * pillars: no reception of any kind is recognised, the unwatched line does
    not say how long the title waited, and the law calls missing stature
    neutral in both profiles
  * the Level-2 owner call weighs the owner's record, never lists gaps

    python tests/test_thin_data_verdicts.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import gzip
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from src.services import embed_service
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
more = good[:3] + [f"tt10{i:05d}\t6.0\t{i + 1}" for i in range(37)]
check("a larger dump replaces the table", ir._parse_and_rebuild(dump(more)) == 40)
check("a later dump below 95% of the table is refused, the table stays whole",
      ir._parse_and_rebuild(dump(more[:37])) == 0 and ir._rows() == 40)
check("...one within 95% replaces it", ir._parse_and_rebuild(dump(more[:38])) == 38)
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

def ago(days):
    return (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


conn = app_db()
from src.database.models import LibraryItem, User  # noqa: E402

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.add(LibraryItem(plex_rating_key="k1", media_type="movie", title="Film B", tmdb_id=77,
                       added_at=datetime(2025, 3, 9)))
    db.add(LibraryItem(plex_rating_key="k2", media_type="show", title="Series A", tmdb_id=77,
                       added_at=datetime(2024, 5, 9)))
    db.commit()

_rated = {"imdb_score": {"rating": 6.1, "votes": 1234}}
check.table("an acclaim-free record gets a neutral fact line", [
    ("nothing on record", "  Rating: 6/10", _rated, {}, True),
    ("critics on record", "  Critics: Metacritic 70/100", _rated, {}, False),
    ("awards on record", "  Notable: Awards: 2 wins", _rated, {}, False),
    ("significance on record", "  Significance: a first", _rated, {}, False),
    ("significance not checked yet", "  Plot: x", _rated, {"significance_unchecked": True}, False),
], lambda text, vd, flags: bool(pillars._no_acclaim_line(text, vd, flags)))
check("the line names the IMDb vote count, or niche works without one",
      "rated by 1,234 people on IMDb" in pillars._no_acclaim_line("", _rated, {})
      and "common for niche works" in pillars._no_acclaim_line("", {}, {}))
check("the line states quality as untouched both ways",
      "says nothing about its quality, for or against" in pillars._no_acclaim_line("", {}, {}))


class _Stub:
    asked: list = []


async def _vd(title, category, **kw):
    _Stub.asked.append(title)
    return {"title": title} if title != "Film C" else None

import src.services.media_enricher as me  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402

me.ensure_verified_data = _vd
eng.FILL_DEFERRED_MAX = 2


async def _no_vector(*a, **k):
    return None

embed_service.embed_query = _no_vector
_facts = asyncio.run(pillars.build_evidence(
    {"title": "Film B", "tmdb_id": 77, "added": ago(570), "genres": "Drama"}, 1, "movie"))["facts"]
_owner = next(ln for ln in _facts.splitlines() if ln.startswith("OWNER:"))
check("an unwatched title is just that: how long it waited is no evidence",
      _owner.rstrip(".") == "OWNER: not watched by the owner", _owner)
_Stub.asked.clear()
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
