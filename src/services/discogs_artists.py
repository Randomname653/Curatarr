"""
Curatarr — Discogs artist profiles from the monthly CC0 artists dump.

Runs after the masters dump (discogs_offline) in the same custodian job:
the masters say which Discogs artist ids belong to the library, this file
(~500 MB gz) gives those artists' profile text, real name, aliases (other
projects of the same people), groups and members. Read by verified_data
as a bio when no other source has one, and for the line-up and projects.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import sqlite3
import zlib
from collections import Counter
from typing import Optional

import httpx

from src.database.loop_guard import sqlite_connect
from src.services.discogs_offline import DATA_INDEX, STYLES_DB_PATH, UA, _gaming, _norm, _unescape
from src.services.http_client import tls_context
from src.services.i18n import error_of, num, spec

logger = logging.getLogger(__name__)

_ARTIST_RE = re.compile(rb"<artist><id>(\d+)</id>(.*?)</artist>", re.S)
_FIELD_RE = {k: re.compile(rb"<%s>(.*?)</%s>" % (k.encode(), k.encode()), re.S)
             for k in ("name", "realname", "profile", "aliases", "groups", "members")}
_NAMES_RE = re.compile(rb"<name[^>]*>([^<]*)</name>")
PROFILE_MAX = 1500


def clean_profile(text: str) -> str:
    """Discogs markup to plain text: [a=Name] -> Name, [url=..]x[/url] -> x,
    bare [a123]/[r123] references and [b]/[i] tags dropped."""
    text = re.sub(r"\[(?:a|l|m|r)=([^\]]+)\]", r"\1", text)
    text = re.sub(r"\[url=[^\]]*\](.*?)\[/url\]", r"\1", text, flags=re.S)
    text = re.sub(r"\[/?[a-z]+\d*\]", "", text)
    text = re.sub(r"\s+(\(\d+\))", "", text)           # "Band H (12)" homonym suffixes
    return re.sub(r"[ \t]+", " ", text).strip()


def parse(block: bytes) -> dict:
    """One <artist> body as {name, realname, profile, aliases, groups, members}."""
    out: dict = {}
    for key, rx in _FIELD_RE.items():
        m = rx.search(block)
        if not m:
            continue
        if key in ("aliases", "groups", "members"):
            out[key] = [re.sub(r"\s+\(\d+\)$", "", _unescape(n)) for n in _NAMES_RE.findall(m.group(1))][:12]
        else:
            out[key] = _unescape(m.group(1))
    if out.get("profile"):
        out["profile"] = clean_profile(out["profile"])[:PROFILE_MAX]
    return out


class _Scan:
    """Feeds gzip chunks in order and keeps the wanted artist ids' rows."""

    def __init__(self, ids: dict):
        self.ids, self.rows = ids, []
        self._z, self._buf = zlib.decompressobj(wbits=31), b""

    def feed(self, chunk: bytes) -> Optional[str]:
        """None, or why the stream must stop. Runs on a worker thread."""
        if _gaming():
            return "game"
        try:
            self._buf += self._z.decompress(chunk)
        except zlib.error:
            return "zlib"
        last = 0
        for m in _ARTIST_RE.finditer(self._buf):
            last = m.end()
            aid = int(m.group(1))
            if aid in self.ids:
                d = parse(m.group(2))
                a_norm, n_masters = self.ids[aid]
                self.rows.append((aid, a_norm, n_masters, d.get("name", ""), d.get("realname", ""),
                                  d.get("profile", ""), json.dumps(d.get("aliases") or []),
                                  json.dumps(d.get("groups") or []), json.dumps(d.get("members") or [])))
        if last:
            self._buf = self._buf[last:]
        if len(self._buf) > 8 << 20:
            self._buf = self._buf[-(4 << 20):]
        return None


def _write(rows: list) -> None:
    """Swap in the new profile table in one transaction; the old one stays on failure."""
    with contextlib.closing(sqlite_connect(STYLES_DB_PATH, isolation_level=None)) as con:
        con.execute("BEGIN")
        try:
            con.execute("DROP TABLE IF EXISTS artist_profile_new")
            con.execute("""CREATE TABLE artist_profile_new (artist_id INTEGER PRIMARY KEY,
                artist_norm TEXT, masters INTEGER, name TEXT, realname TEXT, profile TEXT,
                aliases TEXT, groups_ TEXT, members TEXT)""")
            con.executemany("INSERT OR REPLACE INTO artist_profile_new VALUES (?,?,?,?,?,?,?,?,?)", rows)
            con.execute("DROP TABLE IF EXISTS artist_profile")
            con.execute("ALTER TABLE artist_profile_new RENAME TO artist_profile")
            con.execute("CREATE INDEX idx_ap_norm ON artist_profile(artist_norm)")
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise


async def refresh(key: str, matched: Counter, task=None) -> dict:
    """Stream the artists file and keep the artists the masters matched.
    ``matched`` counts masters per (artist_norm, discogs id)."""
    ids = {aid: (a_norm, n) for (a_norm, aid), n in matched.items()}
    if not ids:
        return {"kept": 0}
    scan, read, stopped = _Scan(ids), 0, None
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=120, headers=UA,
                                     follow_redirects=True) as client:
            async with client.stream("GET", f"{DATA_INDEX}?download={key}") as resp:
                if resp.status_code != 200:
                    return error_of("err.discogs.http", code=resp.status_code)
                total = int(resp.headers.get("content-length") or 0)
                async for chunk in resp.aiter_bytes(1 << 19):
                    stopped = await asyncio.to_thread(scan.feed, chunk)
                    if stopped:
                        break
                    read += len(chunk)
                    if task is not None and read % (32 << 20) < (1 << 19):
                        _progress(task, read, total, len(scan.rows))
    except (httpx.HTTPError, OSError) as e:
        return error_of("err.discogs.stopped", why=type(e).__name__)
    if stopped:
        return error_of("err.discogs.stopped", why=stopped)
    rows = scan.rows
    await asyncio.to_thread(_write, rows)
    logger.info("[discogs] artist profiles rebuilt: %d of %d artists", len(rows), len(ids))
    return {"kept": len(rows)}


def _progress(task, read: int, total: int, kept: int) -> None:
    try:
        from src.services.task_monitor import task_monitor
        task_monitor.update(task, processed=read >> 20, total=total >> 20,
                            message=spec("task.discogs.artists", mb=num(read >> 20),
                                         total=num(total >> 20), n=num(kept)))
    except Exception:  # noqa: BLE001 - progress card only
        pass


def profile_for(artist: str, discogs_id=None) -> Optional[dict]:
    """The Discogs profile for an artist: by its Discogs id when known (from
    MusicBrainz's links), else the same-named artist with the most masters."""
    if not STYLES_DB_PATH.exists() or not (artist or discogs_id):
        return None
    try:
        with contextlib.closing(sqlite_connect(STYLES_DB_PATH)) as con:
            con.row_factory = sqlite3.Row
            row = None
            if str(discogs_id or "").isdigit():
                row = con.execute("SELECT * FROM artist_profile WHERE artist_id=?",
                                  (int(discogs_id),)).fetchone()
            if row is None and artist:
                row = con.execute("SELECT * FROM artist_profile WHERE artist_norm=? "
                                  "ORDER BY masters DESC LIMIT 1", (_norm(artist),)).fetchone()
    except sqlite3.Error as e:
        logger.debug("[discogs] artist profile unreadable: %s", e)
        return None
    if row is None:
        return None
    return {"profile": row["profile"], "realname": row["realname"],
            "aliases": json.loads(row["aliases"]), "groups": json.loads(row["groups_"]),
            "members": json.loads(row["members"])}

