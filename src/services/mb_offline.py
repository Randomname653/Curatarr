"""
Curatarr — MusicBrainz artists from the weekly JSON dump ("Lighten API load").

MusicBrainz answers one request a second. With the switch on, the artist
dump (data.metabrainz.org, ~1.8 GB xz, 18 GB of JSON lines) is streamed
once a week, never stored whole: every artist whose name, sort name or
alias is one of the library's artists (or whose id Lidarr holds) is kept in
a small SQLite with what the live lookup reads (type, country, genres and
tags with their counts, rating, aliases, members) and what it does not
(life span, area, links to Wikidata/Discogs/...). music_metadata
asks it before the API; an artist it does not hold is asked live as before.

A broken or paused stream never replaces a complete file: the new one is
written beside it and moved over at the end. Switched off, the file goes.
Core data CC0; tags and ratings CC BY-NC-SA 3.0 (external_services).
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import re
import tarfile
import time
from typing import Optional

import httpx

from src.database.loop_guard import sqlite_connect
from src.paths import ROOT as _REPO_ROOT
from src.services.http_client import USER_AGENT, tls_context
from src.services.i18n import error_of, num, spec

logger = logging.getLogger(__name__)

DUMP_BASE = "https://data.metabrainz.org/pub/musicbrainz/data/json-dumps"
DB_PATH = _REPO_ROOT / "data" / "cache" / "musicbrainz_artists.db"
MAX_AGE_DAYS = 7
# Raised when the kept fields change: a file built by older code is rebuilt
# on the next run instead of waiting out its week.
SCHEMA = 2
_MEMBER = "member of band"
# Other artist-to-artist links worth a line: who it worked with, founded,
# split into, or performs as.
_RELATED = {"collaboration", "founder", "subgroup", "is person"}
# A list an album is on counts; one it was only nominated for does not.
_NOMINEES = re.compile(r"nominee|nominat|shortlist|longlist", re.I)
# A series counts as a list when it ranks or awards: compilation lines, label series, sessions,
# charts and sales certifications are series too, and say nothing about acclaim.
_RANKED = re.compile(r"\b(?:best|besten?|greatest|worst|top \d+|of all time|of the year|must hear|"
                     r"you should|\d+ albums)\b|\b(?:award|prize|prix|grammy|hall of fame)\b", re.I)
_NOT_LISTS = re.compile(r"chart|certif", re.I)


def is_list(series: str) -> bool:
    """True for a critics' list or a prize an album won, not a nomination or a compilation line."""
    return bool(series and _RANKED.search(series) and not _NOMINEES.search(series)
                and not _NOT_LISTS.search(series))
_KEEP = ("id", "name", "sort-name", "type", "country", "disambiguation",
         "life-span", "genres", "tags", "rating")


def enabled() -> bool:
    from src.config import settings
    return bool(getattr(settings, "LIGHTEN_API_LOAD", False))


def _fold(text: str) -> str:
    from src.services.music_metadata import _fold as fold
    return fold(text)


def available() -> bool:
    """Switched on and built: lookups may answer from it."""
    return enabled() and DB_PATH.exists()


def _fresh() -> bool:
    if not DB_PATH.exists():
        return False
    try:
        with _connect() as con:
            if con.execute("PRAGMA user_version").fetchone()[0] < SCHEMA:
                return False
    except Exception as e:  # noqa: BLE001 - an unreadable file is rebuilt
        logger.debug("[mb-dump] version read failed: %s", e)
        return False
    return time.time() - DB_PATH.stat().st_mtime < MAX_AGE_DAYS * 86400


def remove() -> bool:
    """Switched off: the file goes. True when there was one."""
    gone = False
    for p in (DB_PATH, DB_PATH.with_suffix(".db.part")):
        with contextlib.suppress(FileNotFoundError):
            p.unlink()
            gone = True
    return gone


# ── what to keep ─────────────────────────────────────────────────────────────

def _library() -> tuple[set, set]:
    """(folded names and the names inside them, MBIDs) of the library's
    artists: Lidarr, Plex and the listening history."""
    from src.services.music_metadata import mb_name_variants
    names: set = set()
    ids: set = set()

    def _add(name, mbid=None):
        for v in mb_name_variants(name or ""):
            f = _fold(v)
            if f:
                names.add(f)
        if mbid:
            ids.add(str(mbid))

    try:
        from src.services.lidarr_discography import cached_lidarr_artists
        for a in cached_lidarr_artists() or []:
            _add(a.get("artistName"), a.get("foreignArtistId"))
    except Exception as e:  # noqa: BLE001 - one source missing still leaves the others
        logger.warning("[mb-dump] Lidarr artists not read: %s", e)
    try:
        from src.services.lyrics import plex_artists
        for a in plex_artists():
            _add(a.get("name"), a.get("mbid"))
    except Exception as e:  # noqa: BLE001 - one source missing still leaves the others
        logger.warning("[mb-dump] Plex artists not read: %s", e)
    try:
        from sqlalchemy import distinct

        from src.database.connection import get_db_session
        from src.database.models import WatchHistoryEntry as W
        with get_db_session() as db:
            for (n,) in db.query(distinct(W.series_title)).filter(W.media_type == "music").all():
                _add(n)
    except Exception as e:  # noqa: BLE001 - one source missing still leaves the others
        logger.warning("[mb-dump] history artists not read: %s", e)
    return names, ids


def _names_of(doc: dict) -> list:
    return [n for n in [doc.get("name"), doc.get("sort-name")]
            + [a.get("name") for a in doc.get("aliases") or []] if n]


def slim(doc: dict) -> dict:
    """What is kept of one artist: the fields the live lookup reads, its
    aliases, its members and the bands it was in, its links elsewhere."""
    out = {k: doc.get(k) for k in _KEEP if doc.get(k) not in (None, "", [])}
    out["aliases"] = [{"name": a["name"]} for a in doc.get("aliases") or [] if a.get("name")]
    if (doc.get("area") or {}).get("name"):
        out["area"] = doc["area"]["name"]
    rels, urls = [], {}
    for r in doc.get("relations") or []:
        if r.get("type") in _RELATED and r.get("target-type") == "artist":
            rels.append({"type": r["type"], "direction": r.get("direction"),
                         "artist": {"name": (r.get("artist") or {}).get("name")}})
        elif r.get("type") == _MEMBER and r.get("target-type") == "artist":
            rels.append({k: r.get(k) for k in ("type", "direction", "attributes", "begin", "end",
                                               "ended", "target-type", "artist")})
        elif r.get("target-type") == "url" and (r.get("url") or {}).get("resource"):
            urls.setdefault(r.get("type") or "link", []).append(r["url"]["resource"])
    out["relations"] = rels
    if urls:
        out["urls"] = urls
    return out


# ── the stream ───────────────────────────────────────────────────────────────

class _Body(io.RawIOBase):
    """A streamed HTTP body as a file for tarfile, counting what was read."""

    def __init__(self, chunks, stop):
        self._it, self._buf, self.read_bytes, self._stop = chunks, b"", 0, stop

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while not self._buf:
            if self._stop():
                raise InterruptedError("stopped")
            try:
                self._buf = next(self._it)
            except StopIteration:
                return 0
            self.read_bytes += len(self._buf)
        n = min(len(b), len(self._buf))
        b[:n], self._buf = self._buf[:n], self._buf[n:]
        return n


def _latest() -> Optional[str]:
    r = httpx.get(f"{DUMP_BASE}/LATEST", headers={"User-Agent": USER_AGENT},
                  timeout=30, verify=tls_context())
    tag = r.text.strip() if r.status_code == 200 else ""
    return tag if tag and "/" not in tag and len(tag) < 40 else None


def _scan(lines, names: set, ids: set, con, progress: dict) -> int:
    """Keep the matching artists of the JSON lines in ``con``; how many."""
    from src.services.music_metadata import _fold as fold
    kept = 0
    for ln in lines:
        progress["seen"] += 1
        doc = json.loads(ln)
        mine = doc.get("id") in ids or any(fold(n) in names for n in _names_of(doc))
        if not mine:
            continue
        s = slim(doc)
        con.execute("INSERT OR REPLACE INTO artist VALUES (?,?)", (s["id"], json.dumps(s)))
        con.executemany("INSERT OR IGNORE INTO name VALUES (?,?)",
                        {(f, s["id"]) for f in map(fold, _names_of(s)) if f})
        kept += 1
        progress["kept"] = kept
    return kept


def _stream(url: str, member: str, on_lines, progress: dict, stop, max_bytes=None) -> int:
    """Stream one dump file and hand its JSON lines to ``on_lines``; its count.
    Raises on a cut or stopped stream; LookupError when the member is missing."""
    with httpx.stream("GET", url, headers={"User-Agent": USER_AGENT}, timeout=120,
                      verify=tls_context(), follow_redirects=True) as resp:
        if resp.status_code != 200:
            raise PermissionError(resp.status_code)
        progress["total"] = int(resp.headers.get("content-length") or 0) or None
        body = _Body(resp.iter_bytes(1 << 20),
                     lambda: stop() or bool(max_bytes and body.read_bytes >= max_bytes))
        progress["body"] = body
        with tarfile.open(fileobj=io.BufferedReader(body, 1 << 20), mode="r|xz") as tar:
            for m in tar:
                if m.name.endswith(member):
                    return on_lines(tar.extractfile(m))
    raise LookupError(member)


def _build(url: str, names: set, ids: set, progress: dict, stop, max_bytes=None) -> dict:
    """Stream the artist dump, then the release groups of the artists kept,
    into a new file and move it over the old one. Blocking, for a worker thread."""
    part = DB_PATH.with_suffix(".db.part")
    part.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        part.unlink()
    con = sqlite_connect(part)
    try:
        con.executescript("CREATE TABLE artist (mbid TEXT PRIMARY KEY, doc TEXT);"
                          "CREATE TABLE name (fold TEXT, mbid TEXT, PRIMARY KEY (fold, mbid));"
                          "CREATE TABLE album (rgid TEXT PRIMARY KEY, doc TEXT);"
                          "CREATE TABLE album_artist (mbid TEXT, rgid TEXT, fold TEXT,"
                          " PRIMARY KEY (mbid, rgid));")
        progress["file"] = "artist"
        kept = _stream(url, "mbdump/artist", lambda f: _scan(f, names, ids, con, progress),
                       progress, stop, max_bytes)
        artists = {m for m, doc in con.execute("SELECT mbid, doc FROM artist") if not _placeholder(json.loads(doc))}
        progress.update(file="release-group", seen=0, kept=0)
        albums = _stream(url.replace("/artist.tar.xz", "/release-group.tar.xz"), "mbdump/release-group",
                         lambda f: _scan_albums(f, artists, con, progress), progress, stop, max_bytes)
        _add_wikidata(con)
        con.execute(f"PRAGMA user_version = {SCHEMA}")
        con.commit()
    except (PermissionError, LookupError, InterruptedError, EOFError, tarfile.TarError,
            OSError, ValueError, httpx.HTTPError) as e:
        con.close()
        with contextlib.suppress(FileNotFoundError):
            part.unlink()
        if isinstance(e, PermissionError) and e.args and isinstance(e.args[0], int):
            return error_of("err.mbdump.http", code=e.args[0])
        if isinstance(e, LookupError):
            return error_of("err.mbdump.no_artists_file")
        why = "stopped" if isinstance(e, InterruptedError) else type(e).__name__
        return error_of("err.mbdump.stopped", why=why)
    finally:
        with contextlib.suppress(Exception):
            con.close()
    os.replace(part, DB_PATH)
    return {"kept": kept, "albums": albums}


def _add_wikidata(con) -> None:
    """The Wikidata ids of the artists and their studio albums in a table of
    their own, so the prize run need not read every album's document."""
    from src.services.music_metadata import link_id
    con.execute("CREATE TABLE wikidata (mbid TEXT, album INTEGER, qid TEXT,"
                " PRIMARY KEY (mbid, album, qid)) WITHOUT ROWID")
    con.executemany("INSERT OR IGNORE INTO wikidata VALUES (?, 0, ?)", (
        (mbid, qid) for mbid, urls in con.execute("SELECT mbid, json_extract(doc, '$.urls') FROM artist"
                                                  " WHERE doc LIKE '%wikidata.org/wiki/%'").fetchall()
        if (qid := link_id(json.loads(urls or "{}"), "wikidata"))))
    # The same albums studio_albums names.
    con.execute("INSERT OR IGNORE INTO wikidata SELECT x.mbid, 1, json_extract(a.doc, '$.wikidata')"
                " FROM album a JOIN album_artist x ON x.rgid = a.rgid"
                " WHERE json_extract(a.doc, '$.wikidata') IS NOT NULL"
                " AND json_extract(a.doc, '$.\"primary-type\"') = 'Album'"
                " AND COALESCE(json_array_length(a.doc, '$.\"secondary-types\"'), 0) = 0")


# Albums and EPs; singles would triple the file for little the curator reads.
_ALBUM_TYPES = {"Album", "EP"}


def _placeholder(doc: dict) -> bool:
    """MusicBrainz's special purpose artists ("Various Artists", "[unknown]"):
    credited on hundreds of thousands of records, none of them an artist's own."""
    name = doc.get("name") or ""
    return name.startswith("[") or (doc.get("type") == "Other" and name.lower() == "various artists")


def slim_album(doc: dict) -> dict:
    """What the curator reads of a release group: title, year, type, genres,
    tags, rating, its Discogs master and Wikidata ids, the lists it is on."""
    out = {k: doc.get(k) for k in ("id", "title", "primary-type", "secondary-types",
                                   "first-release-date", "genres", "tags", "rating")}
    out["genres"] = [{"name": g["name"], "count": g.get("count", 0)} for g in doc.get("genres") or []]
    out["tags"] = [{"name": t["name"], "count": t.get("count", 0)}
                   for t in doc.get("tags") or [] if t.get("count", 0) > 0]
    lists = []
    for rel in doc.get("relations") or []:
        series = (rel.get("series") or {}).get("name") or ""
        if rel.get("type") == "part of" and is_list(series):
            lists.append(series)
        url = (rel.get("url") or {}).get("resource") or ""
        m = re.search(r"discogs\.com/master/(\d+)", url) or re.search(r"wikidata\.org/wiki/(Q\d+)", url)
        if m:
            out["discogs_master" if "discogs" in url else "wikidata"] = m.group(1)
    if lists:
        out["lists"] = lists
    return out


def _scan_albums(lines, artists: set, con, progress: dict) -> int:
    """Keep the release groups credited to a kept artist; how many."""
    from src.services.music_metadata import _fold as fold
    kept = 0
    for ln in lines:
        progress["seen"] += 1
        doc = json.loads(ln)
        if doc.get("primary-type") not in _ALBUM_TYPES:
            continue
        mine = {(c.get("artist") or {}).get("id") for c in doc.get("artist-credit") or []} & artists
        if not mine:
            continue
        a = slim_album(doc)
        con.execute("INSERT OR REPLACE INTO album VALUES (?,?)", (a["id"], json.dumps(a)))
        con.executemany("INSERT OR IGNORE INTO album_artist VALUES (?,?,?)",
                        [(m, a["id"], fold(a.get("title") or "")) for m in mine])
        kept += 1
        progress["kept"] = kept
    return kept


def _gaming() -> bool:
    from src.services.discogs_offline import _gaming as gaming
    return gaming()


async def refresh(task=None, force: bool = False, max_bytes: int = None) -> dict:
    """The weekly build, or the file's removal when the switch is off."""
    if not enabled():
        return {"skipped": "off", "removed": await asyncio.to_thread(remove)}
    if not force and max_bytes is None and await asyncio.to_thread(_fresh):
        return {"skipped": "fresh"}
    tag = await asyncio.to_thread(_latest)
    if not tag:
        return error_of("err.mbdump.no_index")
    names, ids = await asyncio.to_thread(_library)
    if not names and not ids:
        return error_of("err.mbdump.no_artists")
    url = f"{DUMP_BASE}/{tag}/artist.tar.xz"
    logger.info("[mb-dump] streaming %s for %d library names", url, len(names))
    progress: dict = {"seen": 0, "kept": 0, "total": None}
    t0 = time.time()
    job = asyncio.ensure_future(asyncio.to_thread(
        _build, url, names, ids, progress, _gaming, max_bytes))
    while not job.done():
        await asyncio.wait({job}, timeout=5)
        _report(task, progress)
    result = job.result()
    result["seconds"] = round(time.time() - t0)
    logger.info("[mb-dump] %s", result)
    return result


def _report(task, progress: dict) -> None:
    if task is None or "body" not in progress:
        return
    try:
        from src.services.task_monitor import task_monitor
        read, total = progress["body"].read_bytes >> 20, (progress["total"] or 0) >> 20
        task_monitor.update(task, processed=read, total=total,
                            message=spec("task.mbdump.streaming_albums" if progress.get("file") == "release-group"
                                         else "task.mbdump.streaming", mb=num(read), total=num(total),
                                         n=num(progress["kept"])))
    except Exception:  # noqa: BLE001 - progress card only; the stream is unaffected
        pass


# ── lookups (blocking: call from a worker thread) ────────────────────────────

def _connect():
    return contextlib.closing(sqlite_connect(DB_PATH))


def by_mbid(mbid: str) -> Optional[dict]:
    """The artist ``mbid`` as the dump has it, None when it is not kept."""
    if not available() or not mbid:
        return None
    try:
        with _connect() as con:
            row = con.execute("SELECT doc FROM artist WHERE mbid = ?", (mbid,)).fetchone()
    except Exception as e:  # noqa: BLE001 - the live API answers instead
        logger.warning("[mb-dump] lookup failed: %s", e)
        return None
    return json.loads(row[0]) if row else None


def by_name(name: str) -> Optional[list]:
    """Every kept artist going by one of ``name``'s variants (name, sort
    name or alias); None when the dump cannot answer (off, not built)."""
    if not available():
        return None
    from src.services.music_metadata import mb_name_variants
    folds = sorted({_fold(v) for v in mb_name_variants(name)} - {""})
    if not folds:
        return []
    try:
        with _connect() as con:
            marks = ",".join("?" * len(folds))
            rows = con.execute(
                f"SELECT DISTINCT a.doc FROM name n JOIN artist a ON a.mbid = n.mbid "  # nosec B608 - only '?' placeholders are interpolated
                f"WHERE n.fold IN ({marks})", folds).fetchall()
    except Exception as e:  # noqa: BLE001 - the live API answers instead
        logger.warning("[mb-dump] lookup failed: %s", e)
        return None
    return [json.loads(r[0]) for r in rows]


def albums_of(mbid: str, title: str = "") -> list:
    """An artist's release groups from the dump ([] when off, unbuilt or
    unknown); with ``title`` only the ones going by that title."""
    if not available() or not mbid:
        return []
    try:
        with _connect() as con:
            sql = "SELECT a.doc FROM album_artist x JOIN album a ON a.rgid = x.rgid WHERE x.mbid = ?"
            args = [mbid] + ([_fold(title)] if title else [])
            rows = con.execute(sql + (" AND x.fold = ?" if title else ""), args).fetchall()
    except Exception as e:  # noqa: BLE001 - a missing line, not a failed answer
        logger.debug("[mb-dump] album lookup failed: %s", e)
        return []
    return [json.loads(r[0]) for r in rows]


def wikidata_ids(mbids) -> dict:
    """{mbid: {"artist": its Wikidata id or "", "albums": [its studio albums' ids]}}
    for the artists that have any, over one connection; {} when the dump cannot answer."""
    if not available():
        return {}
    out: dict = {}
    mbids = list(dict.fromkeys(mbids))
    try:
        with _connect() as con:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'wikidata'").fetchone():
                # Built before this table. The age stays the dump's: it decides the next build.
                st = DB_PATH.stat()
                with con:
                    con.execute("BEGIN")
                    _add_wikidata(con)
                os.utime(DB_PATH, ns=(st.st_atime_ns, st.st_mtime_ns))
            for i in range(0, len(mbids), 500):
                some = mbids[i:i + 500]
                for mbid, album, qid in con.execute(
                        "SELECT mbid, album, qid FROM wikidata WHERE mbid IN "  # nosec B608 - only '?' placeholders are interpolated
                        f"({','.join('?' * len(some))}) ORDER BY mbid, album, qid", some):
                    one = out.setdefault(mbid, {"artist": "", "albums": []})
                    if album:
                        one["albums"].append(qid)
                    else:
                        one["artist"] = qid
    except Exception as e:  # noqa: BLE001 - asked again on the next run
        logger.warning("[mb-dump] Wikidata ids not read: %s", e)
        return {}
    return out


def discography(mbid: str, limit: int = 10) -> list:
    """An artist's studio albums, oldest first, as "Title (1994; shoegaze)"."""
    out = []
    for a in albums_of(mbid):
        if a.get("primary-type") != "Album" or a.get("secondary-types"):
            continue
        year = (a.get("first-release-date") or "")[:4]
        top = sorted(a.get("genres") or a.get("tags") or [], key=lambda g: -g.get("count", 0))[:2]
        what = "; ".join(filter(None, [year, " / ".join(g["name"] for g in top)]))
        out.append((year or "9999", f"{a.get('title')} ({what})" if what else a.get("title")))
    return [s for _y, s in sorted(out)][:limit]


def studio_albums(mbid: str) -> list:
    """An artist's studio albums from the dump, oldest first."""
    out = [a for a in albums_of(mbid) if a.get("primary-type") == "Album" and not a.get("secondary-types")]
    return sorted(out, key=lambda a: a.get("first-release-date") or "9999")


def album_lists(mbid: str, limit: int = 8) -> list:
    """The critics' lists and prizes an artist's albums are on, as "List (Album)",
    most listed album first. Filtered on read too: a dump built before the filter keeps them all."""
    listed = [(a, [n for n in a.get("lists") or [] if is_list(n)]) for a in albums_of(mbid)]
    listed = sorted((x for x in listed if x[1]), key=lambda x: -len(x[1]))
    return [f"{name} ({a.get('title')})" for a, names in listed for name in names][:limit]


def status() -> dict:
    """For the Settings card: on, built when, how many artists."""
    out: dict = {"on": enabled(), "built": None, "artists": 0}
    if DB_PATH.exists():
        from src.services.clock import utc_from_timestamp
        out["built"] = utc_from_timestamp(DB_PATH.stat().st_mtime).isoformat(timespec="seconds")
        with contextlib.suppress(Exception), _connect() as con:
            out["artists"] = con.execute("SELECT COUNT(*) FROM artist").fetchone()[0]
    return out
