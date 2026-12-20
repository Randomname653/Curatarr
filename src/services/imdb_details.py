"""
Curatarr - IMDb details for the library from IMDb's non-commercial datasets.

Part of "Lighten API load" (settings.LIGHTEN_API_LOAD). Once a week four
files are streamed, never stored whole, and only the library's titles kept
(by the IMDb ids Plex reports):

  title.episode     (~60 MB)   which episodes belong to a library series
  title.basics      (~230 MB)  type, years, runtime, genres
  title.principals  (~800 MB)  cast with their roles, and the crew behind
                               the look and sound: cinematography, music,
                               editing, production design
  name.basics       (~310 MB)  the names of the people above

With title.ratings (imdb_ratings.py) each season of a series gets its
average episode rating. Same terms as the ratings file: personal,
non-commercial, a local copy per install.
"""
from __future__ import annotations

import asyncio
import contextlib
import gzip
import io
import json
import logging
import os
import sqlite3
import time
from collections import defaultdict
from datetime import timedelta
from typing import Optional

import httpx

from src.database.loop_guard import sqlite_connect
from src.paths import ROOT as _REPO_ROOT
from src.services.http_client import USER_AGENT, tls_context
from src.services.i18n import error_of, num, spec

logger = logging.getLogger(__name__)

BASE = "https://datasets.imdbws.com"
DB_PATH = _REPO_ROOT / "data" / "cache" / "imdb_details.db"
MAX_AGE_DAYS = 7
# The crew that shapes how a title looks and sounds, in print order.
CREW = {"director": "Director", "cinematographer": "Cinematography", "composer": "Music",
        "editor": "Editing", "production_designer": "Production design", "writer": "Writing"}
MAX_CAST = 8


def enabled() -> bool:
    from src.config import settings
    return bool(getattr(settings, "LIGHTEN_API_LOAD", False))


def _fresh() -> bool:
    if not DB_PATH.exists():
        return False
    return timedelta(seconds=time.time() - DB_PATH.stat().st_mtime) < timedelta(days=MAX_AGE_DAYS)


def remove() -> bool:
    gone = False
    for p in (DB_PATH, DB_PATH.with_suffix(".db.part")):
        with contextlib.suppress(FileNotFoundError):
            p.unlink()
            gone = True
    return gone


def _library() -> set:
    """The library's IMDb ids, as bytes (the TSV lines are matched raw): the
    cached Radarr and Sonarr lists (Plex reports few), Plex's and the owner's pins."""
    from src.cache.metadata_cache import MetadataCache
    from src.database.connection import get_db_session
    from src.database.models import MediaIdentity, MediaMatchOverride
    out: set = set()
    with MetadataCache() as mc:
        for svc in ("radarr", "sonarr"):
            hit = mc.get_cache(f"arr_library:{svc}") or {}
            for item in (hit.get("response") or {}).get("items_raw") or []:
                tc = str(item.get("imdbId") or "").strip()
                if tc.startswith("tt"):
                    out.add(tc.encode())
    with get_db_session() as db:
        for model in (MediaIdentity, MediaMatchOverride):
            for (tc,) in db.query(model.imdb_id).filter(model.imdb_id.like("tt%")).all():
                out.add(tc.strip().encode())
    return out


def _rows(name: str, keep, progress: dict, stop, max_bytes=None):
    """The split TSV rows of one dataset whose first column ``keep`` accepts."""
    from src.services.mb_offline import _Body
    with httpx.stream("GET", f"{BASE}/{name}.tsv.gz", headers={"User-Agent": USER_AGENT}, timeout=120,
                      verify=tls_context(), follow_redirects=True) as resp:
        if resp.status_code != 200:
            raise PermissionError(resp.status_code)
        progress.update(file=name, total=int(resp.headers.get("content-length") or 0) or None)
        body = _Body(resp.iter_bytes(1 << 20),
                     lambda: stop() or bool(max_bytes and body.read_bytes >= max_bytes))
        progress["body"] = body
        with gzip.GzipFile(fileobj=io.BufferedReader(body, 1 << 20)) as f:
            next(f, None)                                   # the header line
            for line in f:
                if keep(line[:line.find(b"\t")]):
                    yield line.rstrip(b"\r\n").decode("utf-8", "replace").split("\t")


def _n(v: str):
    return None if v == "\\N" else v


def _build(lib: set, progress: dict, stop, max_bytes=None) -> dict:
    """Stream the four files into a new database and move it over the old one."""
    part = DB_PATH.with_suffix(".db.part")
    part.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        part.unlink()
    con = sqlite_connect(part)
    try:
        con.executescript("""
            CREATE TABLE title (tconst TEXT PRIMARY KEY, type TEXT, start_year INTEGER,
                end_year INTEGER, runtime INTEGER, genres TEXT);
            CREATE TABLE season (parent TEXT, season INTEGER, rating REAL, votes INTEGER,
                episodes INTEGER, PRIMARY KEY (parent, season));
            CREATE TABLE person (tconst TEXT, ord INTEGER, category TEXT, nconst TEXT,
                name TEXT, roles TEXT, PRIMARY KEY (tconst, ord));
        """)
        episodes: dict = {}
        for tc, parent, season, _ep in _episode_rows(lib, progress, stop, max_bytes):
            episodes[tc] = (parent, season)
        for r in _rows("title.basics", lib.__contains__, progress, stop, max_bytes):
            con.execute("INSERT OR REPLACE INTO title VALUES (?,?,?,?,?,?)",
                        (r[0], r[1], _n(r[5]), _n(r[6]), _n(r[7]), _n(r[8])))
        people: dict = defaultdict(list)
        for r in _rows("title.principals", lib.__contains__, progress, stop, max_bytes):
            if r[3] == "actor" or r[3] == "actress" or r[3] in CREW:
                people[r[2]].append((r[0], int(r[1]), "actor" if r[3] == "actress" else r[3], _n(r[5])))
        wanted = {k.encode() for k in people}
        for r in _rows("name.basics", wanted.__contains__, progress, stop, max_bytes):
            for tc, order, cat, roles in people.pop(r[0], ()):
                con.execute("INSERT OR REPLACE INTO person VALUES (?,?,?,?,?,?)",
                            (tc, order, cat, r[0], r[1], roles))
        con.executemany("INSERT OR REPLACE INTO season VALUES (?,?,?,?,?)", _seasons(episodes))
        con.commit()
        kept = {"titles": con.execute("SELECT COUNT(*) FROM title").fetchone()[0],
                "people": con.execute("SELECT COUNT(*) FROM person").fetchone()[0]}
    except (PermissionError, InterruptedError, EOFError, OSError, ValueError, httpx.HTTPError) as e:
        con.close()
        with contextlib.suppress(FileNotFoundError):
            part.unlink()
        if isinstance(e, PermissionError) and e.args and isinstance(e.args[0], int):
            return error_of("err.imdbdump.http", code=e.args[0])
        return error_of("err.mbdump.stopped", why="stopped" if isinstance(e, InterruptedError) else type(e).__name__)
    finally:
        with contextlib.suppress(Exception):
            con.close()
    os.replace(part, DB_PATH)
    return kept


def _episode_rows(lib: set, progress: dict, stop, max_bytes):
    """title.episode keyed on the PARENT column: (episode, series, season, number)."""
    from src.services.mb_offline import _Body
    with httpx.stream("GET", f"{BASE}/title.episode.tsv.gz", headers={"User-Agent": USER_AGENT},
                      timeout=120, verify=tls_context(), follow_redirects=True) as resp:
        if resp.status_code != 200:
            raise PermissionError(resp.status_code)
        progress.update(file="title.episode", total=int(resp.headers.get("content-length") or 0) or None)
        body = _Body(resp.iter_bytes(1 << 20),
                     lambda: stop() or bool(max_bytes and body.read_bytes >= max_bytes))
        progress["body"] = body
        with gzip.GzipFile(fileobj=io.BufferedReader(body, 1 << 20)) as f:
            next(f, None)
            for line in f:
                cols = line.rstrip(b"\r\n").split(b"\t")
                if len(cols) == 4 and cols[1] in lib and cols[2] != b"\\N":
                    yield cols[0].decode(), cols[1].decode(), int(cols[2]), cols[3]


def _seasons(episodes: dict) -> list:
    """(series, season, vote-weighted rating, votes, episodes rated) from title.ratings."""
    from src.services.imdb_ratings import RATINGS_DB_PATH
    if not episodes or not RATINGS_DB_PATH.exists():
        return []
    acc: dict = defaultdict(lambda: [0.0, 0, 0])
    with contextlib.closing(sqlite_connect(RATINGS_DB_PATH)) as con:
        ids = list(episodes)
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for tc, rating, votes in con.execute(
                    f"SELECT tconst, rating, votes FROM imdb_ratings WHERE tconst IN ({','.join('?' * len(chunk))})",  # nosec B608 - placeholders only
                    chunk):
                a = acc[episodes[tc]]
                a[0] += rating * votes
                a[1] += votes
                a[2] += 1
    return [(p, s, round(w / v, 2), v, n) for (p, s), (w, v, n) in acc.items() if v]


def _gaming() -> bool:
    from src.services.discogs_offline import _gaming as gaming
    return gaming()


async def refresh(task=None, force: bool = False, max_bytes: int = None) -> dict:
    """The weekly build, or the file's removal when the switch is off."""
    if not enabled():
        return {"skipped": "off", "removed": await asyncio.to_thread(remove)}
    if not force and max_bytes is None and await asyncio.to_thread(_fresh):
        return {"skipped": "fresh"}
    lib = await asyncio.to_thread(_library)
    if not lib:
        return error_of("err.imdbdump.no_titles")
    progress: dict = {"file": "", "total": None}
    t0 = time.time()
    job = asyncio.ensure_future(asyncio.to_thread(_build, lib, progress, _gaming, max_bytes))
    while not job.done():
        await asyncio.wait({job}, timeout=5)
        _report(task, progress)
    result = job.result()
    result["seconds"] = round(time.time() - t0)
    logger.info("[imdb-details] %s", result)
    return result


def _report(task, progress: dict) -> None:
    if task is None or "body" not in progress:
        return
    try:
        from src.services.task_monitor import task_monitor
        read, total = progress["body"].read_bytes >> 20, (progress["total"] or 0) >> 20
        task_monitor.update(task, processed=read, total=total,
                            message=spec("task.imdbdump.streaming", file=progress["file"],
                                         mb=num(read), total=num(total)))
    except Exception:  # noqa: BLE001 - progress card only
        pass


# ── lookups (blocking) ───────────────────────────────────────────────────────

def details(imdb_id) -> Optional[dict]:
    """{"years", "runtime", "genres", "crew": {label: [names]}, "roles": ["A as B"],
    "seasons": [(n, rating, votes)]} for one title, None when off or unknown."""
    tc = str(imdb_id or "").strip()
    if not enabled() or not tc.startswith("tt") or not DB_PATH.exists():
        return None
    try:
        with contextlib.closing(sqlite_connect(DB_PATH)) as con:
            t = con.execute("SELECT type, start_year, end_year, runtime, genres FROM title WHERE tconst=?",
                            (tc,)).fetchone()
            people = con.execute("SELECT category, name, roles FROM person WHERE tconst=? ORDER BY ord",
                                 (tc,)).fetchall()
            seasons = con.execute("SELECT season, rating, votes FROM season WHERE parent=? AND season > 0 "
                                  "ORDER BY season", (tc,)).fetchall()
    except sqlite3.Error as e:
        logger.debug("[imdb-details] lookup failed: %s", e)
        return None
    if not t and not people:
        return None
    crew: dict = {}
    cast: dict = {}                      # a series lists one person once per credited role
    for cat, name, rj in people:
        if cat == "actor":
            chars = cast.setdefault(name, [])
            chars.extend(c for c in (json.loads(rj) if rj and rj.startswith("[") else []) if c not in chars)
        elif cat in CREW and name not in crew.get(CREW[cat], []):
            crew.setdefault(CREW[cat], []).append(name)
    roles = [f"{n} as {' / '.join(c)}" if c else n for n, c in cast.items()]
    out: dict = {"crew": {k: crew[k] for k in CREW.values() if k in crew}, "roles": roles[:MAX_CAST],
                 "seasons": [tuple(s) for s in seasons]}
    if t:
        typ, start, end, runtime, genres = t
        series = typ in ("tvSeries", "tvMiniSeries")
        out["years"] = (f"{start}-{end}" if end else f"since {start}" if series else str(start)) if start else ""
        out["runtime"] = runtime
        out["genres"] = genres.split(",") if genres else []
    return out
