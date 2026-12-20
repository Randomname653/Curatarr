"""The anime database's own facts reach the curator's verified block.

The weekly snapshot was read for ids and tags only; its score across the
anime sites, studios, format, airing status and episode length now fill
the block, as fallbacks where the API profile has none. A snapshot from
before the new columns counts as unusable, so it is rebuilt.

    python tests/test_anime_harvest.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import sqlite3
import tempfile
from pathlib import Path

app_db()

import src.services.anime_offline as ao  # noqa: E402
from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.services import verified_data as vd  # noqa: E402

TMP = Path(tempfile.mkdtemp())
ao.OFFLINE_DB_PATH = TMP / "anime_offline.db"
ao._rebuild([
    {"sources": ["https://anilist.co/anime/900001", "https://anidb.net/anime/77"],
     "title": "Series AX", "type": "OVA", "episodes": 6, "status": "ONGOING",
     "animeSeason": {"season": "FALL", "year": 2019}, "duration": {"value": 1440, "unit": "SECONDS"},
     "score": {"median": 8.14}, "studios": ["Studio S"], "tags": ["mecha"], "synonyms": []},
])
hit = ao.lookup(anilist_id=900001)
check("the snapshot keeps status, season and episode length",
      (hit["status"], hit["season"], hit["duration_s"], hit["type"]) == ("ONGOING", "FALL", 1440, "OVA"), hit)

c = MetadataCache()
c.set_cache("raw:anime:900001", {"title": "Series AX", "year": 2019})
block = vd.format_verified_block(vd.build_verified_data("Series AX", "anime", anilist_id=900001, cache=c))
check("score, studio, format, status and length fill the block",
      all(s in block for s in ("Anime sites' score: 8.1/10", "Studio: Studio S", "Anime format: OVA",
                               "Status: ongoing", "6 episodes x 24 min")), block)
c.set_cache("raw:anime:900001", {"title": "Series AX", "year": 2019, "studios": ["Studio T"],
                                 "episodes_total": 7, "runtime_min": 25})
block = vd.format_verified_block(vd.build_verified_data("Series AX", "anime", anilist_id=900001, cache=c))
check("the API profile's own studio and format win over the snapshot",
      "Studio: Studio T" in block and "Studio S" not in block and "7 episodes x 25 min" in block, block)
c.close()

# A snapshot built before the new columns.
old = TMP / "old.db"
with sqlite3.connect(old) as con:
    con.execute("CREATE TABLE offline_anime (id INTEGER, title TEXT)")
    con.execute("INSERT INTO offline_anime VALUES (1, 'x')")
ao.OFFLINE_DB_PATH = old
check("a snapshot without the new columns is not usable, so it is rebuilt", ao._usable() is False)
