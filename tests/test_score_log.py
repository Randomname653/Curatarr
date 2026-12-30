"""The development log (services/score_log): off it leaves no trace, on it
keeps scores and suggestions without changing them.

    python tests/test_score_log.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

conn = app_db()

import src.services.imdb_ratings as ir  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402
import src.services.score_log as sl  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.soulsync_client as ss  # noqa: E402
from src.config import Settings, settings  # noqa: E402
from src.database.models import EncryptedTasteVector, TasteVectorEntry, User  # noqa: E402

tmp = Path(tempfile.mkdtemp())
sl.LOG_PATH = tmp / "score_log.db"
ir.RATINGS_DB_PATH = tmp / "imdb.db"
c = sqlite3.connect(ir.RATINGS_DB_PATH)
c.execute("CREATE TABLE imdb_ratings (tconst TEXT PRIMARY KEY, rating REAL, votes INTEGER)")
c.execute("INSERT INTO imdb_ratings VALUES ('tt0000001', 7.0, 1234)")
c.commit()
c.close()

with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="1", plex_username="Owner", is_admin=True),
                User(id=2, plex_user_id="2", plex_username="Member")])
    db.flush()
    db.add(TasteVectorEntry(user_id=1, summary_text="[ANIME] slow", genre_affinity=json.dumps({})))
    db.add(EncryptedTasteVector(user_id=1, media_category="anime", salt="unencrypted", encrypted_blob=json.dumps(
        {"embedding": [1.0, 0.0], "version": 0, "cal_p10": 0.0, "cal_p90": 0.9})))
    db.commit()


async def _nobody():
    return []


def cand(n, cosine, **item):
    return {"item": {"title": f"Anime {n}", "arr_id": n, "plex_rating_key": f"sonarr:{n}", "size_mb": 10, **item},
            "cosine": cosine, "drop_cos": None, "hh_fits": [], "size_gb": 1.0, "rating": 5.5,
            "rating_breakdown": {}, "arr_rating": 0, "cached_rating": None, "user_rating": None}


async def _prelim(*a, **k):
    return [cand(1, 0.95, imdb_id="tt0000001", year=2001), cand(2, 0.0), cand(3, 0.4)]


SEEN: list = []


async def _keep(user_id, category, scored):
    SEEN.append([(x["item"]["title"], round(x["score"], 3)) for x in scored])
    return scored


ss.watchlist_artists, ss._configured = _nobody, lambda: True
eng._prelim_candidates, eng._apply_keep_values = _prelim, _keep
eng._pool_plan = lambda scored, pooled, profile: (set(), [], 0, 0)      # stops before any model call
sn.load_tech_index = lambda: {}


def scan():
    asyncio.run(eng.generate_deletion_proposals(1, [{"title": "Anime 1"}], "anime"))


def rows(sql, *a):
    con = sqlite3.connect(sl.LOG_PATH)
    try:
        return con.execute(sql, a).fetchall()
    finally:
        con.close()


settings.CURATARR_DEV_DETAILS = ""
scan()
sl.log_recs(1, "movie", "library", [{"title": "Film A"}], [{"title": "Film A"}])
check("off: no file appears", not sl.LOG_PATH.exists())
check("a blank value in .env is off, not an error", Settings(_env_file=None, CURATARR_DEV_DETAILS="").CURATARR_DEV_DETAILS == "")

settings.CURATARR_DEV_DETAILS = "1"
scan()
got = rows("SELECT rank, title, points, terms, year FROM items ORDER BY rank")
check("on: every scored title is logged, also the ones under the bar", len(got) == 3 and len(SEEN[1]) < 3, got)
check("... the most deletable first", [r[1] for r in got] == ["Anime 2", "Anime 3", "Anime 1"], got)
terms = json.loads(got[2][3])
check("... with cosine and IMDb votes, without a rating",
      terms["cosine"] == 0.95 and terms["votes"] == 1234 and not [k for k in terms if "rating" in k], terms)
check("the shortlist is the same with and without the log", SEEN[0] == SEEN[1], SEEN)
scan()
check("a second run within four weeks is not logged", rows("SELECT COUNT(*) FROM runs")[0][0] == 1)
con = sqlite3.connect(sl.LOG_PATH)
con.execute("UPDATE runs SET at=?", ((datetime.utcnow() - timedelta(days=29)).isoformat(),))
con.commit()
con.close()
scan()
check("... after four weeks it is", rows("SELECT COUNT(*) FROM runs")[0][0] == 2)
check("films are not logged for deletion", not sl.deletion_due(1, "movie"))

pool = [{"title": "Film A", "tmdb_id": 1}, {"title": "Film B", "tmdb_id": 2}, {"title": "Film C", "tmdb_id": 3}]
sl.log_recs(1, "movie", "library", [{"title": "Film C"}, {"title": "Film A"}], pool)
check("suggestions: the pool in its order, with what was shown",
      rows("SELECT i.rank, i.title, i.shown FROM items i JOIN runs r ON r.id=i.run_id WHERE r.kind='recs' ORDER BY i.rank")
      == [(1, "Film A", 2), (2, "Film B", None), (3, "Film C", 1)])
sl.log_recs(1, "movie", "library", [], [{"title": "Film D", "_rec_fit": {"rank": 7, "slot": "known", "known_rank": 2}}])
check("... and for films the place each one got",
      json.loads(rows("SELECT terms FROM items WHERE title='Film D'")[0][0]) == {"slot": "known", "taste_rank": 7, "known_rank": 2})
sl.log_recs(1, "music", "discovery", [{"title": "Artist A"}], None)
check("a lane without a pool logs what was shown",
      rows("SELECT i.rank, i.title, i.shown FROM items i JOIN runs r ON r.id=i.run_id WHERE r.lane='discovery'")
      == [(None, "Artist A", 1)])
n = rows("SELECT COUNT(*) FROM runs")[0][0]
sl.log_recs(2, "movie", "library", [{"title": "Film A"}], pool)
check("other members are not logged", rows("SELECT COUNT(*) FROM runs")[0][0] == n)

keep = sl.LOG_PATH
sl.LOG_PATH = tmp                      # a folder: cannot be opened as a database
sl.log_recs(1, "movie", "library", [{"title": "Film A"}], pool)
scan()
check("a log that cannot be written does not stop a run", len(SEEN) == 5, len(SEEN))
sl.LOG_PATH = keep
sl.forget(1)
check("Delete data empties it", rows("SELECT COUNT(*) FROM items")[0][0] == 0 and rows("SELECT COUNT(*) FROM runs")[0][0] == 0)

# What Delete data and a deleted log leave on disk.
sl.sqlite_connect = lambda *a, **k: (lambda c: (c.execute("PRAGMA secure_delete=OFF"), c)[1])(sqlite3.connect(*a, **k))
sl.log_recs(1, "movie", "library", [], [{"title": f"wiped title {n} " + "x" * 80} for n in range(300)])
sl.forget(1)
left = sl.LOG_PATH.read_bytes().count(b"wiped title")
check("... and nothing readable stays in the file's free pages", left == 0, left)
sl.LOG_PATH.unlink()
sl.log_recs(1, "movie", "library", [], pool)
check("a new log is readable by the app's user only",
      os.name == "nt" or sl.LOG_PATH.stat().st_mode & 0o077 == 0, oct(sl.LOG_PATH.stat().st_mode))
bdir = tmp / "backups"
bdir.mkdir()
sl.backup(str(bdir), "20260101", 7)
sl.LOG_PATH.unlink()
sl.backup(str(bdir), "20260102", 7)
check("a deleted log keeps its last copies for a week", len(list(bdir.glob("score_log_*.db"))) == 1)
for p in bdir.glob("score_log_*.db"):
    os.utime(p, (p.stat().st_atime, p.stat().st_mtime - 8 * 86400))
sl.backup(str(bdir), "20260110", 7)
check("... then they go too", not list(bdir.glob("score_log_*.db")), list(bdir.iterdir()))
check.done()
