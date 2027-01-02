"""
Curatarr — anime-offline-database loader (the AniDB-gold carrier).

AniDB's API is rate-limited into unusability (1 req/2-4s, ~150/day, IP bans),
but the manami-project publishes a WEEKLY aggregate of ten providers (AniDB,
MAL, AniList, Kitsu, …) as one ~60 MB JSON release: per anime all provider
ids, title + synonyms, the AniDB community tags ("footage reuse", "non-linear
storytelling" — production/content signals no curated keyword list carries), score
aggregates, studios, episodes. One download a week replaces thousands of
banned API calls.

Validated by a prototype before wiring: all test titles resolved via
provider id; the anidb-id space DRIFTED for one title (pointed at a 1-episode
OVA) while the anilist id was right — so lookups here go anilist > mal >
title+year > anidb, and a caller-supplied year is verified when present.

Mirrors anime_mapping.py: weekly re-download, SQLite cache, module singleton.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import sqlite3
import time
from datetime import timedelta
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

# manami-project archived the database on 2026-07-04 (last release 2026-27);
# cedya77 continues it weekly under the same licence (ODbL 1.0 + DbCL 1.0)
# and the same file names. Credit: services/external_services, "anime-lists".
DUMP_URL = ("https://github.com/cedya77/anime-offline-database"
            "/releases/latest/download/anime-offline-database-minified.json")
# repo-root-anchored — background/standalone runners don't share the app CWD
from src.paths import ROOT as _REPO_ROOT
from src.database.loop_guard import sqlite_connect
from src.services.http_client import tls_context
OFFLINE_DB_PATH = _REPO_ROOT / "data" / "cache" / "anime_offline.db"
MAX_AGE_DAYS = 7

_load_lock: Optional[asyncio.Lock] = None
_lookup_failures = 0


def _get_load_lock() -> asyncio.Lock:
    global _load_lock
    if _load_lock is None:
        _load_lock = asyncio.Lock()
    return _load_lock


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _id_from(sources: list, provider: str) -> Optional[int]:
    for s in sources or []:
        if provider in s:
            m = re.search(r"/(\d+)$", s)
            if m:
                return int(m.group(1))
    return None


def _fresh() -> bool:
    if not OFFLINE_DB_PATH.exists():
        return False
    age = timedelta(seconds=time.time() - OFFLINE_DB_PATH.stat().st_mtime)
    if age >= timedelta(days=MAX_AGE_DAYS):
        return False
    try:
        with contextlib.closing(sqlite_connect(OFFLINE_DB_PATH)) as con:
            n = con.execute("SELECT COUNT(*) FROM offline_anime").fetchone()[0]
            con.execute("SELECT status, season, duration_s FROM offline_anime LIMIT 1")
        return n > 10000
    except sqlite3.Error as e:
        # corrupt file / dropped table: not fresh, so the caller rebuilds it
        logger.debug("[anime-offline] snapshot unreadable, treating as stale: %s", e)
        return False


_failed_at = 0.0               # monotonic time of the last failed refresh
_FAILED_REST_S = 6 * 3600


async def ensure_offline_db(allow_download: bool = True) -> bool:
    """Make sure the weekly snapshot exists locally. Returns True when a
    usable DB is present. ``allow_download=False`` (JIT paths) never blocks
    on the 60 MB fetch — it just reports whether the local copy is usable."""
    # Every SQLite open, the ~60 MB parse and the ~30k-row rebuild run in a
    # worker thread: on the loop they froze the whole app for the rebuild.
    if await asyncio.to_thread(_fresh):
        return True
    if not allow_download:
        return OFFLINE_DB_PATH.exists()
    async with _get_load_lock():
        if await asyncio.to_thread(_fresh):
            return True
        global _failed_at
        if _failed_at and time.monotonic() - _failed_at < _FAILED_REST_S:
            return await asyncio.to_thread(_usable)    # failed lately: not 60 MB again per caller
        from src.services.http_client import conditional_headers, save_validators
        tag_file = OFFLINE_DB_PATH.with_suffix(".etag")
        try:
            t0 = time.time()
            ask = conditional_headers(tag_file) if await asyncio.to_thread(_usable) else {}
            async with httpx.AsyncClient(verify=tls_context(), timeout=300, follow_redirects=True) as client:
                r = await client.get(DUMP_URL, headers=ask)
            if r.status_code == 304:                    # unchanged: the snapshot is current again
                await asyncio.to_thread(OFFLINE_DB_PATH.touch)
                logger.info("[anime-offline] snapshot unchanged upstream")
                return True
            if r.status_code != 200:
                logger.warning("[anime-offline] download HTTP %s", r.status_code)
                _failed_at = time.monotonic()
                return await asyncio.to_thread(_usable)
            n = await asyncio.to_thread(_parse_and_rebuild, r.content)
            if not n:
                logger.warning("[anime-offline] download held 0 entries — keeping snapshot")
                _failed_at = time.monotonic()
                return await asyncio.to_thread(_usable)
            await asyncio.to_thread(save_validators, tag_file, r)
            _failed_at = 0.0
            logger.info("[anime-offline] snapshot rebuilt: %d entries in %.0fs",
                        n, time.time() - t0)
            return True
        except Exception as e:
            logger.warning("[anime-offline] refresh failed: %s", e)
            _failed_at = time.monotonic()
            # exists() alone said True for a file whose tables were dropped
            # by a half-finished rebuild; report whether lookups can work.
            return await asyncio.to_thread(_usable)


def _parse_and_rebuild(body: bytes) -> int:
    """Parse the dump and rebuild the snapshot from it; the entry count, 0
    when the dump held none (the snapshot is then left alone)."""
    entries = (json.loads(body).get("data")) or []
    if not entries:
        return 0
    _rebuild(entries)
    return len(entries)


def _usable() -> bool:
    """The snapshot file exists AND its table holds rows."""
    if not OFFLINE_DB_PATH.exists():
        return False
    try:
        con = sqlite_connect(OFFLINE_DB_PATH)
        try:
            # A snapshot from before the status/season/length columns is rebuilt.
            con.execute("SELECT status, season, duration_s FROM offline_anime LIMIT 1")
            return con.execute("SELECT COUNT(*) FROM offline_anime").fetchone()[0] > 0
        finally:
            con.close()
    except sqlite3.Error as e:
        logger.warning("[anime-offline] snapshot unusable: %s", e)
        return False


def _seconds(duration) -> Optional[int]:
    """An entry's episode length ({"value": 1440, "unit": "SECONDS"}) in seconds."""
    try:
        return int(duration["value"]) if (duration or {}).get("unit") == "SECONDS" else None
    except (TypeError, ValueError, KeyError):
        return None


def _rebuild(entries: list[dict]) -> None:
    """Rebuild the snapshot tables in ONE transaction (build *_new, then swap).

    The old version ran DROP TABLE through executescript (autocommit), so a
    failure mid-insert left empty tables behind while ensure_offline_db()
    still reported the DB usable. Now the old tables survive any failure.
    """
    OFFLINE_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite_connect(OFFLINE_DB_PATH, isolation_level=None)
    try:
        cur = con.cursor()
        cur.execute("BEGIN")
        cur.execute("DROP TABLE IF EXISTS offline_anime_new")
        cur.execute("DROP TABLE IF EXISTS offline_names_new")
        cur.execute("""
            CREATE TABLE offline_anime_new (
                id INTEGER PRIMARY KEY,
                anidb INTEGER, anilist INTEGER, mal INTEGER,
                title TEXT, year INTEGER, type TEXT, episodes INTEGER,
                score_median REAL, studios TEXT, tags TEXT,
                status TEXT, season TEXT, duration_s INTEGER
            )
        """)
        cur.execute("CREATE TABLE offline_names_new (name TEXT, anime_id INTEGER)")
        for i, e in enumerate(entries):
            src = e.get("sources") or []
            cur.execute(
                "INSERT INTO offline_anime_new VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (i, _id_from(src, "anidb.net"), _id_from(src, "anilist.co"),
                 _id_from(src, "myanimelist.net"),
                 e.get("title"), (e.get("animeSeason") or {}).get("year"),
                 e.get("type"), e.get("episodes"),
                 (e.get("score") or {}).get("median"),
                 json.dumps(e.get("studios") or []),
                 json.dumps(e.get("tags") or []),
                 e.get("status"), (e.get("animeSeason") or {}).get("season"), _seconds(e.get("duration"))),
            )
            names = {_norm(e.get("title") or "")}
            names.update(_norm(s) for s in (e.get("synonyms") or []))
            cur.executemany("INSERT INTO offline_names_new VALUES (?,?)",
                            [(n, i) for n in names if n])
        cur.execute("DROP TABLE IF EXISTS offline_anime")
        cur.execute("DROP TABLE IF EXISTS offline_names")
        cur.execute("ALTER TABLE offline_anime_new RENAME TO offline_anime")
        cur.execute("ALTER TABLE offline_names_new RENAME TO offline_names")
        cur.execute("CREATE INDEX idx_off_anilist ON offline_anime(anilist)")
        cur.execute("CREATE INDEX idx_off_anidb   ON offline_anime(anidb)")
        cur.execute("CREATE INDEX idx_off_mal     ON offline_anime(mal)")
        cur.execute("CREATE INDEX idx_off_name    ON offline_names(name)")
        cur.execute("CREATE INDEX idx_off_name_of ON offline_names(anime_id)")
        cur.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def anilist_for_title(title: str, year, anidb_id=None) -> Optional[int]:
    """The AniList id of the snapshot entry an arr series is; None without a
    year to check, or when it stays a guess. ``anidb_id`` is the TVDB
    crossref's entry: it settles it in the exact year. A year off it may be a
    side story, so one entry of that name in the exact year goes first (AniDB
    ids drift). A film or special counts only under its own title, not a synonym."""
    return anilist_for_titles([(title, year, anidb_id)])[0]


def anilist_for_titles(series: list) -> list:
    """``anilist_for_title``'s answer for each (title, year, AniDB id), in
    their order, over one connection: a run over a library asks once."""
    asked = []                   # per series: (its names, its year, its AniDB id)
    for title, year, anidb_id in series:
        year = _whole(year) or 0
        # Sonarr sets a year behind a title that two series share.
        names = {_norm(title), _norm(re.sub(r"\s*\(\d{4}\)\s*$", "", title or ""))} - {""}
        asked.append((names if year else set(), year, _whole(anidb_id)))
    if not any(names for names, _, _ in asked) or not OFFLINE_DB_PATH.exists():
        return [None] * len(asked)
    cols = "a.anilist, a.year, a.type, a.title FROM offline_anime a "
    try:
        with contextlib.closing(sqlite_connect(OFFLINE_DB_PATH)) as con:
            named = _rows_by(con, f"SELECT n.name, {cols}JOIN offline_names n ON a.id=n.anime_id WHERE n.name",
                             {n for names, _, _ in asked for n in names})
            linked = _rows_by(con, f"SELECT a.anidb, {cols}WHERE a.anidb",
                              {anidb for names, _, anidb in asked if names and anidb})
    except Exception as e:  # noqa: BLE001 - no snapshot answer, the online search decides
        logger.debug("[anime-offline] the entries of %d title(s) failed: %s", len(asked), e)
        return [None] * len(asked)
    return [_series_entry(names, year, [r for n in names for r in named.get(n, ())], linked.get(anidb, ()))
            for names, year, anidb in asked]


def _whole(value) -> Optional[int]:
    """An id or a year as a number; None for none, 0 or something else."""
    try:
        return int(value or 0) or None
    except (TypeError, ValueError):
        return None


def _rows_by(con, select: str, keys) -> dict:
    """{key: its rows without the key} for a SELECT whose first column is the
    key and whose text ends on the column to match."""
    keys, out = sorted(keys), {}
    for i in range(0, len(keys), 500):
        some = keys[i:i + 500]
        for key, *row in con.execute(f"{select} IN ({','.join('?' * len(some))})", some):  # nosec B608 - callers pass literals, values are bound
            out.setdefault(key, []).append(row)
    return out


def _series_entry(names: set, year: int, rows, linked) -> Optional[int]:
    """Which entry a series is, of those with its name (``rows``) and the
    crossref's (``linked``); each is (AniList id, year, type, title)."""
    def ids(found, exact=False):
        return {a for a, y, kind, own in found
                if a is not None and y is not None and abs(y - year) <= (0 if exact else 1)
                and (kind not in ("MOVIE", "SPECIAL") or _norm(own) in names)}
    near = any(a is not None and y is not None and abs(y - year) <= 1 for a, y, _, _ in linked)
    for found in (ids(linked, exact=True), ids(rows, exact=True) if near else (),
                  ids(linked), ids(rows)):
        if len(found) == 1:
            return next(iter(found))
    return None


def entries_for_records(records: list) -> list:
    """For each (AniList id, MyAnimeList id) the AniList id of the snapshot
    entry ``lookup`` finds, as a one-tuple (an entry may have none); None when
    the snapshot has no such entry. One connection for all of them."""
    # An AniList id that is no number: the record is not trusted, as in ``lookup``.
    asked = [(_whole(a), _whole(m) if _whole(a) or not a else None) for a, m in records]
    if not any(a or m for a, m in asked) or not OFFLINE_DB_PATH.exists():
        return [None] * len(asked)
    try:
        with contextlib.closing(sqlite_connect(OFFLINE_DB_PATH)) as con:
            by_anilist = _rows_by(con, "SELECT anilist, anilist FROM offline_anime WHERE anilist",
                                  {a for a, _ in asked if a})
            by_mal = _rows_by(con, "SELECT mal, anilist, id FROM offline_anime WHERE mal",
                              {m for a, m in asked if m and a not in by_anilist})
    except Exception as e:  # noqa: BLE001 - a missing snapshot only means "no second opinion"
        logger.warning("[anime-offline] entries of %d records failed: %r", len(asked), e)
        return [None] * len(asked)
    # Two entries on one MyAnimeList id: the first answers.
    first = {m: (min(rows, key=lambda r: r[1])[0],) for m, rows in by_mal.items()}
    return [(a,) if a in by_anilist else first.get(m) for a, m in asked]


def names_for(anilist_id) -> Optional[tuple]:
    """(every normalised name - title and synonyms -, year) of one AniList
    entry in the snapshot, or None when it is not there. For the audit's
    wrong-entity check: "Anime D" is one of "Anime E"'s
    names, and AniList's own title is often the romanised one."""
    return names_for_many([anilist_id]).get(anilist_id)


def names_for_many(anilist_ids) -> dict:
    """{id as handed in: ``names_for``'s answer} for the ids the snapshot
    holds, over one connection: a run over a library asks once."""
    asked: dict = {}             # the number -> the ids as handed in
    for v in anilist_ids:
        try:
            if v:
                asked.setdefault(int(v), set()).add(v)
        except (TypeError, ValueError):
            continue
    ids = sorted(asked)
    if not ids or not OFFLINE_DB_PATH.exists():
        return {}
    out: dict = {}
    try:
        with contextlib.closing(sqlite_connect(OFFLINE_DB_PATH)) as con:
            for i in range(0, len(ids), 500):
                some = ids[i:i + 500]
                found: dict = {}       # entry id -> (AniList id, its names, year)
                seen: set = set()
                for entry, anilist, title, year in con.execute(
                        "SELECT id, anilist, title, year FROM offline_anime WHERE anilist IN "  # nosec B608 - only '?' placeholders are interpolated
                        f"({','.join('?' * len(some))}) ORDER BY id", some):
                    if anilist not in seen:      # two entries on one id: the first
                        seen.add(anilist)
                        found[entry] = (anilist, {_norm(title or "")}, year)
                for entry, name in con.execute(
                        "SELECT anime_id, name FROM offline_names WHERE anime_id IN "  # nosec B608 - only '?' placeholders are interpolated
                        f"({','.join('?' * len(found))})", list(found)):
                    found[entry][1].add(name)
                for anilist, names, year in found.values():
                    out.update(dict.fromkeys(asked[anilist], (frozenset(names - {""}), year)))
    except Exception as e:  # noqa: BLE001 - a missing snapshot only means "no second opinion"
        logger.debug("[anime-offline] names of %d ids failed: %s", len(ids), e)
        return {}
    return out


def lookup(*, anilist_id=None, mal_id=None, anidb_id=None,
           title: str = None, year: int = None, strict: bool = False) -> Optional[dict]:
    """Resolve one anime from the snapshot. Priority: anilist > mal >
    title+year (±1) > anidb (the drifting id space, last resort). A known
    year must roughly match the entry or the hit is rejected.

    ``strict=True`` raises instead of returning None when the snapshot is
    missing or unreadable, for callers that would otherwise write "not in
    AniDB" over a value they already hold."""
    if not OFFLINE_DB_PATH.exists():
        if strict:
            raise FileNotFoundError(f"offline snapshot missing: {OFFLINE_DB_PATH}")
        return None
    try:
        con = sqlite_connect(OFFLINE_DB_PATH)
        try:
            con.row_factory = sqlite3.Row
            row = None
            for col, val in (("anilist", anilist_id), ("mal", mal_id)):
                if val:
                    row = con.execute(
                        f"SELECT * FROM offline_anime WHERE {col}=?", (int(val),)).fetchone()  # nosec B608 - col is one of two literals above, value is bound
                    if row:
                        break
            if row is None and title:
                cands = con.execute(
                    "SELECT a.* FROM offline_names n JOIN offline_anime a "
                    "ON a.id=n.anime_id WHERE n.name=?", (_norm(title),)).fetchall()
                if year:
                    cands = [c for c in cands if c["year"] and abs(c["year"] - year) <= 1]
                row = cands[0] if cands else None
            if row is None and anidb_id:
                row = con.execute(
                    "SELECT * FROM offline_anime WHERE anidb=?", (int(anidb_id),)).fetchone()
        finally:
            con.close()
        if row is None:
            return None
        if year and row["year"] and abs(row["year"] - year) > 1:
            return None   # wrong entry (id drift / homonym) — refuse
        return {
            "anidb_id": row["anidb"], "anilist_id": row["anilist"],
            "mal_id": row["mal"], "title": row["title"], "year": row["year"],
            "episodes": row["episodes"], "score_median": row["score_median"],
            "studios": json.loads(row["studios"] or "[]"),
            "tags": json.loads(row["tags"] or "[]"),
            "type": row["type"],
            **{k: row[k] if k in row.keys() else None for k in ("status", "season", "duration_s")},
        }
    except Exception as e:
        # A broken snapshot (missing table, corrupt file) read as "not in the
        # snapshot", so AniDB tags silently vanished from every anime. Warn
        # the first few times, then drop to DEBUG to avoid per-item spam.
        if strict:
            raise
        global _lookup_failures
        _lookup_failures += 1
        level = logging.WARNING if _lookup_failures <= 3 else logging.DEBUG
        logger.log(level, "[anime-offline] lookup failed: %r", e)
        return None
