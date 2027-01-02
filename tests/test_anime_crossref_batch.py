"""The daily search for anime stored under another work opens the two local
anime files as often for a large library as for a small one, and finds what
asking series by series finds. All titles and ids are invented.

    python tests/test_anime_crossref_batch.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import sqlite3
import tempfile
from pathlib import Path

conn = app_db()

import src.database.loop_guard as lg  # noqa: E402
from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.database.models import ArrEnrichmentStatus as AES, SeriesEdition  # noqa: E402
from src.services import anime_crossref as X, anime_mapping as am, anime_offline as ao  # noqa: E402

N = 620          # more than one batch of ids
tmp = Path(tempfile.mkdtemp())
ao.OFFLINE_DB_PATH, am.MAPPING_DB_PATH = tmp / "offline.db", tmp / "mapping.db"


def entry(i, title, year, kind="TV", names=(), anilist=True):
    src = [f"https://anidb.net/anime/{i}", f"https://myanimelist.net/anime/{200000 + i}"]
    return {"sources": src + ([f"https://anilist.co/anime/{100000 + i}"] if anilist else []),
            "title": title, "synonyms": list(names), "type": kind, "animeSeason": {"year": year}}


# Series i is entry i; its film is entry 10000+i and carries the series' name as a synonym.
ao._rebuild([entry(i, f"Anime {i}", 2000 + i % 20, names=[f"Alias {i}"]) for i in range(1, N + 1)]
            + [entry(10000 + i, f"Anime {i} the Film", 2001 + i % 20, "MOVIE", [f"Anime {i}"])
               for i in range(1, N + 1)]
            + [entry(20000, "No AniList", 2005, anilist=False),
               # two entries on one MyAnimeList id: the first answers
               {**entry(20001, "Second Entry", 1970), "sources": ["https://myanimelist.net/anime/200001",
                                                                  "https://anilist.co/anime/120001"]}])


def write_mapping(primary=True):
    am.MAPPING_DB_PATH.unlink(missing_ok=True)
    con = sqlite3.connect(am.MAPPING_DB_PATH)
    con.execute("CREATE TABLE anime_mapping (anidb_id INTEGER, tvdb_id INTEGER"
                + (", is_primary INTEGER NOT NULL DEFAULT 0)" if primary else ")"))
    rows = []
    for i in range(1, N + 1):
        if i % 11 == 0:
            continue                                      # no mapping: the name decides
        rows.append((i, 900000 + i, 0 if i % 13 == 0 else 1))    # the only row, primary or not
        if i % 7 == 0:
            rows.append((10000 + i, 900000 + i, 1 if i % 14 == 0 else 0))    # a second entry, or a second main one
    con.executemany(f"INSERT INTO anime_mapping VALUES ({'?,?,?' if primary else '?,?'})",
                    rows if primary else [r[:2] for r in rows])
    con.commit()
    con.close()


def record(i):
    """What is stored for series i: every third holds the film, a few something odd."""
    if i % 50 == 0:
        return {"title": "x", "mal_id": "no number"}
    if i % 50 == 1:
        return {"title": "x"}                                          # no id at all
    if i % 50 == 2:
        return {"title": "x", "anilist_id": 999999, "mal_id": 210000 + i}    # unknown id, then the film
    if i % 50 == 3:
        return {"title": "x", "mal_id": 220000}                        # an entry without an AniList id
    if i % 50 == 4:
        return {"title": "x", "mal_id": 200001}
    if i % 50 == 5:
        return {"title": "x", "anilist_id": 110000 + i, "mal_id": "no number"}    # the AniList id answers
    if i % 50 == 6:
        return {"title": "x", "anilist_id": "no number", "mal_id": 210000 + i}    # not trusted
    if i % 3 == 0:
        return {"title": "x", "mal_id": 210000 + i}
    return {"title": "x", "anilist_id": str(100000 + i) if i % 2 else 100000 + i}


write_mapping()
with conn.get_db_session() as db:
    for i in range(1, N + 1):
        title = f"Anime {i} ({2000 + i % 20})" if i % 5 == 0 else f"Unlisted {i}" if i % 17 == 0 else f"Anime {i}"
        db.add(AES(service="sonarr", arr_id=i, category="anime", title=title, tvdb_id=900000 + i, enriched=True))
        db.add(SeriesEdition(service="sonarr", arr_id=i, title=title, category="anime", tvdb_id=900000 + i,
                             year=2000 + i % 20 + (i % 19 == 0)))
    db.commit()
with MetadataCache() as mc:
    for i in range(1, N + 1):
        if i % 23:
            mc.set_cache(f"raw:anime:{900000 + i}", record(i), days=30)


def one_by_one(db):
    """The same search, asking the single-series functions for each row."""
    years = dict(db.query(SeriesEdition.arr_id, SeriesEdition.year))
    out = []
    with MetadataCache() as mc:
        for r in db.query(AES.arr_id, AES.title, AES.tvdb_id):
            rec = (mc.get_cache(f"raw:anime:{r.tvdb_id}") or {}).get("response") or {}
            have = ao.lookup(anilist_id=rec.get("anilist_id"), mal_id=rec.get("mal_id"))
            pick = have and ao.anilist_for_title(r.title, years[r.arr_id], anidb_id=X.main_anidb(r.tvdb_id))
            if pick and pick != have["anilist_id"]:
                out.append({"arr_id": r.arr_id, "title": r.title, "pick": pick,
                            "profile_anilist_id": have["anilist_id"]})
    return sorted(out, key=lambda c: c["arr_id"])


OPENED = []
real = sqlite3.connect


class Counting:
    """sqlite3 as loop_guard sees it, with every opened file noted."""
    def __getattr__(self, name):
        return getattr(sqlite3, name)

    def connect(self, path, *a, **kw):
        OPENED.append(Path(str(path)).name)
        return real(path, *a, **kw)


def search(limit=None):
    with conn.get_db_session() as db:
        if limit:
            db.query(AES).filter(AES.arr_id > limit).delete()
            db.flush()
        lg.sqlite3 = Counting()
        OPENED.clear()
        try:
            found = X.drifted(db)
        finally:
            lg.sqlite3 = sqlite3
        opened = [f for f in OPENED if f in ("offline.db", "mapping.db")]
        want = one_by_one(db)
        if limit:
            db.rollback()
    return opened, sorted(found, key=lambda c: c["arr_id"]), want


few, found, want = search(limit=30)
check("a small library: the same finds as series by series", found == want and found, (found, want))
many, found, want = search()
check("a large one too", found == want, [c for c in found + want if c not in found or c not in want][:5])
check("...the film's record is found, and one without an AniList id",
      len(found) > 100 and any(c["profile_anilist_id"] is None for c in found), len(found))
check("the files are opened as often for 620 series as for 30", len(few) == len(many) <= 3, (len(few), len(many)))

write_mapping(primary=False)
_, found, want = search()
check("a mapping file from before the main-entry column answers the same", found == want and found)

ao.OFFLINE_DB_PATH = tmp / "missing.db"
am.MAPPING_DB_PATH = tmp / "missing_too.db"
check("without the files there is nothing to find", search()[1] == [])

check.done()
