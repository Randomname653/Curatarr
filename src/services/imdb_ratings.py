"""
Curatarr - IMDb ratings from IMDb's own non-commercial dataset.

IMDb publishes ``title.ratings.tsv.gz`` daily (about 8 MB): every title's
average rating and number of votes, niche ones included. The vote count is
the one size signal almost every film and series has: a title with no
article, award or critic score still shows whether 300 or 300,000 people
rated it.

Each install downloads its own copy for its own use (IMDb's terms: personal,
non-commercial, local copies allowed) and never passes it on. Refreshed at
most weekly; switched off in Settings -> Integrations, the copy on disk
stays in use. Mirrors anime_offline.py: SQLite snapshot, rebuilt in one
transaction, lookups never download.
"""
from __future__ import annotations

import asyncio
import gzip
import io
import logging
import sqlite3
import time
from datetime import timedelta
from typing import Optional

import httpx

from src.database.loop_guard import sqlite_connect
from src.paths import ROOT as _REPO_ROOT
from src.services.http_client import tls_context

logger = logging.getLogger(__name__)

DUMP_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
RATINGS_DB_PATH = _REPO_ROOT / "data" / "cache" / "imdb_ratings.db"
MAX_AGE_DAYS = 7
_MIN_ROWS = 100_000          # first build: a real dump holds well over a million
_KEEP_SHARE = 0.95           # later builds: at least 95% of the table they replace
_FAILED_REST_S = 6 * 3600

_load_lock: Optional[asyncio.Lock] = None
_failed_at = 0.0


def _get_load_lock() -> asyncio.Lock:
    global _load_lock
    if _load_lock is None:
        _load_lock = asyncio.Lock()
    return _load_lock


def _rows() -> int:
    """Rows in the snapshot; 0 when it is missing or unreadable."""
    if not RATINGS_DB_PATH.exists():
        return 0
    try:
        con = sqlite_connect(RATINGS_DB_PATH)
        try:
            return con.execute("SELECT COUNT(*) FROM imdb_ratings").fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error as e:
        logger.debug("[imdb] snapshot unreadable: %s", e)
        return 0


def _fresh() -> bool:
    if not RATINGS_DB_PATH.exists():
        return False
    age = timedelta(seconds=time.time() - RATINGS_DB_PATH.stat().st_mtime)
    return age < timedelta(days=MAX_AGE_DAYS) and _rows() >= _MIN_ROWS


def _parse(body: bytes) -> list[tuple]:
    """(tconst, rating, votes) from the gzipped TSV; the header and bad
    lines are skipped."""
    out = []
    with gzip.open(io.BytesIO(body), "rt", encoding="utf-8") as fh:
        next(fh, None)                                   # tconst  averageRating  numVotes
        for line in fh:
            parts = line.rstrip("\n").split("\t")
            if len(parts) != 3 or not parts[0].startswith("tt"):
                continue
            try:
                out.append((parts[0], float(parts[1]), int(parts[2])))
            except ValueError:
                continue
    return out


def _rebuild(rows: list[tuple]) -> None:
    """Swap in a new table in ONE transaction: a failure keeps the old one."""
    RATINGS_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite_connect(RATINGS_DB_PATH, isolation_level=None)
    try:
        cur = con.cursor()
        cur.execute("BEGIN")
        cur.execute("DROP TABLE IF EXISTS imdb_ratings_new")
        cur.execute("CREATE TABLE imdb_ratings_new (tconst TEXT PRIMARY KEY, "
                    "rating REAL, votes INTEGER) WITHOUT ROWID")
        cur.executemany("INSERT OR REPLACE INTO imdb_ratings_new VALUES (?,?,?)", rows)
        cur.execute("DROP TABLE IF EXISTS imdb_ratings")
        cur.execute("ALTER TABLE imdb_ratings_new RENAME TO imdb_ratings")
        cur.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def _parse_and_rebuild(body: bytes) -> int:
    rows = _parse(body)
    # The dump only ever grows, so the table we hold is the baseline: a
    # download far below it is truncated or broken, not a smaller IMDb.
    if len(rows) < max(_MIN_ROWS, int(_rows() * _KEEP_SHARE)):
        return 0
    _rebuild(rows)
    return len(rows)


async def ensure_ratings_db(allow_download: bool = True) -> bool:
    """Make sure a usable snapshot is on disk, downloading at most weekly.
    True when lookups can work. Never raises."""
    if await asyncio.to_thread(_fresh):
        return True
    if not allow_download:
        return await asyncio.to_thread(_rows) > 0
    async with _get_load_lock():
        if await asyncio.to_thread(_fresh):
            return True
        global _failed_at
        if _failed_at and time.monotonic() - _failed_at < _FAILED_REST_S:
            return await asyncio.to_thread(_rows) > 0
        from src.services.http_client import conditional_headers, save_validators
        tag_file = RATINGS_DB_PATH.with_suffix(".etag")
        try:
            t0 = time.time()
            have = await asyncio.to_thread(_rows) > 0
            ask = await asyncio.to_thread(conditional_headers, tag_file) if have else {}
            async with httpx.AsyncClient(verify=tls_context(), timeout=300,
                                         follow_redirects=True) as client:
                r = await client.get(DUMP_URL, headers=ask)
            if r.status_code == 304:
                await asyncio.to_thread(RATINGS_DB_PATH.touch)
                return True
            if r.status_code != 200:
                logger.warning("[imdb] ratings download HTTP %s", r.status_code)
                _failed_at = time.monotonic()
                return have
            n = await asyncio.to_thread(_parse_and_rebuild, r.content)
            if not n:
                logger.warning("[imdb] ratings download held fewer rows than the snapshot "
                               "allows; keeping the snapshot")
                _failed_at = time.monotonic()
                return have
            await asyncio.to_thread(save_validators, tag_file, r)
            _failed_at = 0.0
            logger.info("[imdb] ratings snapshot rebuilt: %d titles in %.0fs", n, time.time() - t0)
            return True
        except Exception as e:  # noqa: BLE001 - a failed refresh keeps the old copy
            logger.warning("[imdb] ratings refresh failed: %s", e)
            _failed_at = time.monotonic()
            return await asyncio.to_thread(_rows) > 0


def lookup(imdb_id) -> Optional[tuple]:
    """(rating, votes) for an IMDb id like "tt0000001"; None when it is not
    in the snapshot or there is no snapshot. Local read, no download."""
    tconst = str(imdb_id or "").strip()
    if not tconst.startswith("tt") or not RATINGS_DB_PATH.exists():
        return None
    try:
        con = sqlite_connect(RATINGS_DB_PATH)
        try:
            row = con.execute("SELECT rating, votes FROM imdb_ratings WHERE tconst=?",
                              (tconst,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error as e:
        logger.debug("[imdb] lookup %s failed: %s", tconst, e)
        return None
    return (row[0], row[1]) if row else None


def votes_of(imdb_ids) -> dict:
    """{IMDb id: votes} for the ids the snapshot knows, on one connection.
    Local read, no download."""
    ids = sorted({str(i) for i in imdb_ids if str(i or "").startswith("tt")})
    if not ids or not RATINGS_DB_PATH.exists():
        return {}
    out: dict = {}
    try:
        con = sqlite_connect(RATINGS_DB_PATH)
        try:
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                out.update(con.execute("SELECT tconst, votes FROM imdb_ratings WHERE tconst IN (%s)"
                                       % ",".join("?" * len(part)), part).fetchall())
        finally:
            con.close()
    except sqlite3.Error as e:
        logger.debug("[imdb] votes failed: %s", e)
    return out
