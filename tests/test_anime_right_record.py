"""An anime series gets its own record, not that of its film, a special or
another season: the ids come from the offline snapshot (TVDB crossref, name,
year), and stored records that name another work are found and re-enriched.
All titles and ids are invented.

    python tests/test_anime_right_record.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import sqlite3
import tempfile
from pathlib import Path

conn = app_db()

from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.database.models import (ArrEnrichmentStatus as AES, EnrichmentStatus as ES,  # noqa: E402
                                 MediaMatchOverride as MO, SeriesEdition)
from src.services import anime_crossref as X, anime_mapping as am, anime_offline as ao  # noqa: E402
from src.services import media_enricher as me  # noqa: E402

tmp = Path(tempfile.mkdtemp())
ao.OFFLINE_DB_PATH = tmp / "offline.db"
am.MAPPING_DB_PATH = tmp / "mapping.db"


def entry(anidb, anilist, mal, title, year, kind, episodes, *names):
    src = [f"https://anidb.net/anime/{anidb}", f"https://anilist.co/anime/{anilist}",
           f"https://myanimelist.net/anime/{mal}"]
    return {"sources": src, "title": title, "synonyms": list(names), "type": kind,
            "episodes": episodes, "animeSeason": {"year": year}}


ao._rebuild([
    entry(11, 101, 1001, "Anime A", 2019, "TV", 12),
    entry(12, 102, 1002, "Anime A the Film", 2022, "MOVIE", 1, "Anime A"),
    entry(21, 201, 2001, "Anime B Side Story", 2009, "OVA", 2, "Anime B"),
    entry(22, 202, 2002, "Anime B", 2010, "TV", 13),
    entry(31, 301, 3001, "Anime C Romaji", 2015, "TV", 24),
    entry(41, 401, 4001, "Another Film", 2020, "MOVIE", 1, "Anime D"),
    entry(51, 501, 5001, "Anime E", 1990, "MOVIE", 1),
    entry(61, 601, 6001, "Anime F", 2018, "TV", 17),
    entry(62, 602, 6002, "Prologue", 2017, "SPECIAL", 1, "Anime F"),
])

# ── which work a series is ──────────────────────────────────────────────────
pick = ao.anilist_for_title
check("the crossref's entry of the right year is the series", pick("Anime A", 2019, anidb_id=11) == 101)
check("...also when no name matches", pick("Anime C in English", 2015, anidb_id=31) == 301)
check("a year off, the entry of that name and exact year wins", pick("Anime B", 2010, anidb_id=21) == 202)
check("a trailing year in the title is no part of the name", pick("Anime B (2010)", 2010, anidb_id=21) == 202)
check("a film of another name is not the series", pick("Anime D", 2020, anidb_id=41) is None)
check("nor is a special that aired in the exact year", pick("Anime F", 2017, anidb_id=61) == 601)
check("a film of that very name is", pick("Anime E", 1990, anidb_id=51) == 501)

got = asyncio.run(me._resolve_anime_ids("Anime A", 2019, tvdb_id=None, anilist_id=None,
                                        anidb_id=11, mal_id=None))
check("the MyAnimeList id comes along, so its title search is not needed", got == (101, 11, 1001), got)
got = asyncio.run(me._resolve_anime_ids("Anime A", 2019, tvdb_id=None, anilist_id=202,
                                        anidb_id=None, mal_id=None))
check("a pinned AniList id stays and brings its own", got == (202, None, 2002), got)

# ── stored records of another work ──────────────────────────────────────────
con = sqlite3.connect(am.MAPPING_DB_PATH)
con.execute("CREATE TABLE anime_mapping (anidb_id INTEGER, tvdb_id INTEGER, anilist_id INTEGER, "
            "is_primary INTEGER NOT NULL DEFAULT 0)")
con.executemany("INSERT INTO anime_mapping VALUES (?,?,NULL,1)", [(11, 910), (22, 920), (31, 930)])
con.commit()
con.close()
with conn.get_db_session() as db:
    for arr_id, tvdb, title, year in ((1, 910, "Anime A", 2019), (2, 920, "Anime B", 2010),
                                      (3, 930, "Anime C in English", 2015), (4, 910, "Anime A", 2019)):
        db.add(AES(service="sonarr", arr_id=arr_id, category="anime", title=title, tvdb_id=tvdb,
                   tmdb_id=7000 + arr_id, enriched=True))
        db.add(SeriesEdition(service="sonarr", arr_id=arr_id, title=title, category="anime",
                             tvdb_id=tvdb, year=year))
        db.add(ES(plex_rating_key=f"sonarr:{arr_id}", title=title, media_category="anime", enriched=True))
    db.add(MO(service="sonarr", arr_id=4, category="anime", anilist_id=102))
    db.commit()
with MetadataCache() as mc:
    mc.set_cache("raw:anime:7001", {"title": "Anime A", "mal_id": 1002}, days=30)       # the film's record
    mc.set_cache("raw:anime:7002", {"title": "Anime B", "anilist_id": 202}, days=30)    # its own
    mc.set_cache("raw:anime:7003", {"title": "Anime C", "mal_id": 999999}, days=30)     # not in the snapshot
    mc.set_cache("raw:anime:7004", {"title": "Anime A", "mal_id": 1002}, days=30)       # the owner's pin

res = asyncio.run(X.run_anime_crossref())
with conn.get_db_session() as db:
    pins = {r.arr_id: (r.anilist_id, r.note) for r in db.query(MO)}
    open_ = {r.arr_id for r in db.query(AES).filter(AES.enriched.is_(False))}
check("a record of another work is pinned to the series and re-enriched",
      pins.get(1) == (101, X.NOTE) and open_ == {1}, (pins, open_))
check("the right record, an unknown one and the owner's pin stay", set(pins) == {1, 4} and res["pinned"] == 1, res)
with MetadataCache() as mc:
    check("the wrong record is gone from the cache", not mc.get_cache("raw:anime:7001"))
check("a second run finds nothing", asyncio.run(X.run_anime_crossref())["pinned"] == 0)

check.done()
