"""
Curatarr — Discogs styles from the monthly CC0 data dump (no API, no token).

Discogs' API requires an auth token and is rate-limited, but the full
database ships monthly as CC0 dumps (data.discogs.com). We only need the
MASTERS file (~590 MB gz — the werk-level records carrying the precise
STYLE vocabulary: Shoegaze, Ambient, Post-Rock… where Last.fm
tags stay coarse) — never the 10.4 GB releases file.

Strategy: stream the gzip, regex-scan <master> blocks incrementally (fixed,
years-stable schema), keep ONLY masters whose artist is in the owner's
music world (Lidarr artists ∪ listening-history artists, dash-folded), and
persist a compact SQLite (per-master rows + per-artist aggregated styles).
One run a month via the custodian; the download endpoint itself 429s eager
clients, so this module never retries aggressively.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import sqlite3
import time
import zlib
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Optional

import httpx

from src.services.clock import household_now
from src.services.i18n import error_of, num, spec
from src.services.http_client import USER_AGENT

logger = logging.getLogger(__name__)

DATA_INDEX = "https://data.discogs.com/"
UA = {"User-Agent": USER_AGENT}
# repo-root-anchored — background/standalone runners don't share the app CWD
from src.paths import ROOT as _REPO_ROOT
from src.database.loop_guard import sqlite_connect
from src.services.http_client import tls_context
STYLES_DB_PATH = _REPO_ROOT / "data" / "cache" / "discogs_styles.db"
MAX_AGE_DAYS = 30

_MASTER_RE = re.compile(rb"<master id=\"(\d+)\">(.*?)</master>", re.S)
_TITLE_RE = re.compile(rb"<title>([^<]*)</title>")
_YEAR_RE = re.compile(rb"<year>(\d{4})</year>")
_ARTIST_NAME_RE = re.compile(rb"<artist><id>(\d+)</id><name>([^<]*)</name>")
_GENRE_RE = re.compile(rb"<genre>([^<]*)</genre>")
_STYLE_RE = re.compile(rb"<style>([^<]*)</style>")

_DASHES = str.maketrans({c: "-" for c in "‐‑‒–—−"})


def _norm(s: str) -> str:
    # Discogs disambiguates homonyms with a trailing "(N)" — "Band H (12)" IS
    # Band H. Strip it so the real act matches the library name;
    # the family anchor + style boost + stranger-drop handle the homonyms
    # this deliberately lets in.
    s = re.sub(r"\s*\(\d+\)\s*$", "", s or "")
    return re.sub(r"[^a-z0-9]+", " ", s.lower().translate(_DASHES)).strip()


def _unescape(b: bytes) -> str:
    s = b.decode("utf-8", "replace")
    return (s.replace("&amp;", "&").replace("&lt;", "<")
             .replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'"))


# Discogs main-genre families vs the owner's Last.fm-style tags. Same-name
# artists are COMMON in the dump (an ambient act "Artist E" can happily
# absorb a Pop/Disco act of the same name) — a
# master whose Discogs genre family contradicts what we KNOW the artist is
# gets dropped. Unknown-family artists are matched unfiltered (no anchor).
# The families live in services/genre_families (the curator's messages
# compare genres by family too).
from src.services.genre_families import families_for_tags as _families_for_tags  # noqa: E402


def _library_artists() -> dict[str, tuple[set[str], set[str]]]:
    """The owner's music world: {norm_name: (genre FAMILIES, raw tag TOKENS)}
    from Lidarr ∪ listening history ∪ the enrichment cache (Last.fm genres).
    Families anchor against cross-family same-name collisions; the tag
    tokens boost the artist's REAL styles during aggregation (within-family
    collisions like ambient-Artist E vs Electronic-Disco-Artist E)."""
    names: dict[str, tuple[set, set]] = {}

    def _add(name: str, tags=None):
        n = _norm(name)
        if not n:
            return
        fams = _families_for_tags(tags) if tags else set()
        toks = set()
        for t in tags or []:
            toks.update(re.split(r"[^a-z]+", str(t).lower()))
        toks.discard("")
        cur = names.setdefault(n, (set(), set()))
        cur[0].update(fams)
        cur[1].update(toks)

    try:
        from src.config import settings
        base = (settings.LIDARR_URL or "").rstrip("/")
        if base and settings.LIDARR_API_KEY:
            # The Library Manager's cached list first; the live list (a
            # couple of minutes on a big Lidarr) only when there is none.
            from src.services.lidarr_discography import cached_lidarr_artists
            artists = cached_lidarr_artists()
            if artists is None:
                from src.services.arr_client import listing_timeout
                r = httpx.get(f"{base}/api/v1/artist",
                              headers={"X-Api-Key": settings.LIDARR_API_KEY},
                              timeout=httpx.Timeout(listing_timeout(), connect=10.0))
                artists = r.json() if r.status_code == 200 else []
            for a in artists:
                _add(a.get("artistName") or "", a.get("genres"))
    except (httpx.HTTPError, ValueError) as e:
        logger.debug("[discogs] lidarr artist list failed: %s", e)
    except Exception as e:
        logger.warning("[discogs] lidarr artist list failed: %r", e, exc_info=True)
    try:
        from src.services.lyrics import plex_artists
        for a in plex_artists():
            _add(a.get("name") or "")
    except Exception as e:
        # a local sqlite read, not a network call
        logger.warning("[discogs] plex artist list failed: %s", e)
    try:
        from src.database.connection import get_db_session
        from src.database.models import WatchHistoryEntry as W
        from sqlalchemy import distinct
        with get_db_session() as db:
            for (n,) in (db.query(distinct(W.series_title))
                         .filter(W.media_type == "music").all()):
                _add(n or "")
    except Exception as e:
        logger.warning("[discogs] history artist list failed: %s", e)
    try:
        # richest anchor: Last.fm genres on the raw music docs. Resolve the
        # cache path against the repo root — standalone scripts/background
        # runners don't share the app's CWD and silently found NOTHING.
        from src.config import settings as _s
        p = Path(str(_s.ENRICHMENT_CACHE))
        if not p.is_absolute():
            p = _REPO_ROOT / p
        with contextlib.closing(sqlite_connect(str(p))) as con:
            for (resp,) in con.execute(
                    "SELECT response FROM api_cache WHERE cache_key LIKE '%raw:music:%'"):
                try:
                    d = json.loads(resp)
                except (ValueError, TypeError):
                    continue
                if isinstance(d, dict) and (d.get("name") or d.get("title")):
                    _add(d.get("name") or d.get("title"),
                         (d.get("genres") or []) + (d.get("tags") or []))
    except Exception as e:
        logger.warning("[discogs] cache genre anchor failed: %s", e)
    return names


def _latest_masters_key() -> Optional[str]:
    """Newest masters key via the index page — with a DETERMINISTIC fallback
    (dumps are always data/YYYY/discogs_YYYYMM01_masters.xml.gz), because the
    index endpoint 429s eager IPs for hours and we don't actually need it."""
    try:
        r = httpx.get(DATA_INDEX, params={"prefix": f"data/{household_now().year}/"},
                      timeout=30, headers=UA)
        if r.status_code == 200:
            keys = re.findall(r'\?download=([^"]*masters\.xml\.gz)', r.text)
            if keys:
                return keys[-1]
    except httpx.HTTPError as e:
        # the index 429s for hours; the deterministic key below is the norm
        logger.debug("[discogs] index fetch failed: %s", e)
    except Exception as e:
        logger.warning("[discogs] index fetch failed: %r", e, exc_info=True)
    now = household_now()
    first = now.replace(day=1)
    prev = (first - timedelta(days=1)).replace(day=1)
    # current month's dump when it exists yet, else last month's
    return (f"data%2F{first.year}%2Fdiscogs_{first:%Y%m%d}_masters.xml.gz"
            if now.day > 3 else
            f"data%2F{prev.year}%2Fdiscogs_{prev:%Y%m%d}_masters.xml.gz")


def _fresh() -> bool:
    if not STYLES_DB_PATH.exists():
        return False
    age = timedelta(seconds=time.time() - STYLES_DB_PATH.stat().st_mtime)
    if age >= timedelta(days=MAX_AGE_DAYS):
        return False
    try:
        with contextlib.closing(sqlite_connect(STYLES_DB_PATH)) as con:
            n = con.execute("SELECT COUNT(*) FROM artist_styles").fetchone()[0]
        return n > 0
    except sqlite3.Error as e:
        # corrupt file / dropped table: not fresh, so the next tick rebuilds it
        logger.debug("[discogs] styles snapshot unreadable, treating as stale: %s", e)
        return False


def _gaming() -> bool:
    # Fails closed: an unreadable flag counts as a game (app_state.game_active).
    from src.services.app_state import game_active
    return game_active()


async def refresh_discogs_styles(max_bytes: int = None, force: bool = False,
                                 task=None) -> dict:
    """Stream the newest masters dump, filter to the owner's artists, and
    rebuild the styles DB. ``max_bytes`` caps the compressed read (test
    windows); production runs read the whole ~590 MB once a month. ``task``
    = the custodian's Activity card (MB progress for the long stream)."""
    if await asyncio.to_thread(_fresh) and not force and max_bytes is None:
        return {"skipped": "fresh"}
    # Both are blocking (a synchronous httpx GET each, 30 s and up to the
    # arr listing budget): run on the event loop they froze every request
    # and SSE stream of the server while they waited.
    key = await asyncio.to_thread(_latest_masters_key)
    if not key:
        return error_of("err.discogs.no_key")
    wanted = await asyncio.to_thread(_library_artists)
    if not wanted:
        return error_of("err.discogs.no_artists")
    url = f"{DATA_INDEX}?download={key}"
    logger.info("[discogs] streaming %s for %d library artists", key, len(wanted))

    def _prog(read_b: int, total_b: int, n_masters: int):
        if task is None:
            return
        try:
            from src.services.task_monitor import task_monitor
            task_monitor.update(
                task, processed=read_b >> 20,
                total=(total_b >> 20) if total_b else 0,
                message=spec("task.discogs.streaming_of" if total_b else "task.discogs.streaming",
                             mb=num(read_b >> 20), total=num(total_b >> 20), n=num(n_masters)))
        except Exception:  # noqa: BLE001 - progress card only; the stream is unaffected
            pass

    decomp = zlib.decompressobj(wbits=31)
    buf = b""
    read_c = 0
    _next_report = 0
    masters: list[tuple] = []
    t0 = time.time()
    stopped = None

    def _consume(chunk: bytes):
        """Decompress one chunk and scan the complete <master> blocks it
        finishes; None, or why the stream must stop. On a worker thread: the
        whole dump is ~590 MB compressed, gigabytes of XML through these
        regexes, and on the loop each chunk stalled every request. Chunks
        are consumed strictly in order, one at a time."""
        nonlocal buf
        if _gaming():                   # app_state, read here off the loop
            return "game"
        try:
            buf += decomp.decompress(chunk)
        except zlib.error:
            return "zlib"
        # scan complete <master> blocks; carry the tail over
        last_end = 0
        for m in _MASTER_RE.finditer(buf):
            last_end = m.end()
            block = m.group(2)
            am = _ARTIST_NAME_RE.search(block)
            if not am:
                continue
            a_norm = _norm(_unescape(am.group(2)))
            if a_norm not in wanted:
                continue
            tm = _TITLE_RE.search(block)
            ym = _YEAR_RE.search(block)
            styles = [_unescape(x) for x in _STYLE_RE.findall(block)]
            genres = [_unescape(x) for x in _GENRE_RE.findall(block)]
            # collision anchor: when we KNOW the artist's family and
            # the master's Discogs genres name a DIFFERENT family,
            # this is a same-name stranger — drop it
            known_fams, _known_toks = wanted[a_norm]
            if known_fams and genres:
                m_fams = {g.lower() for g in genres}
                if not (m_fams & known_fams):
                    continue
            masters.append((
                a_norm, _unescape(am.group(2)),
                _unescape(tm.group(1)) if tm else "",
                int(ym.group(1)) if ym else None,
                json.dumps(genres), json.dumps(styles), int(am.group(1))))
        if last_end:
            buf = buf[last_end:]
        if len(buf) > 8 << 20:      # runaway guard
            buf = buf[-(4 << 20):]
        return None

    async with httpx.AsyncClient(verify=tls_context(), timeout=120, headers=UA,
                                 follow_redirects=True) as client:
        async with client.stream("GET", url) as resp:
            if resp.status_code != 200:
                return error_of("err.discogs.http", code=resp.status_code)
            try:
                total_bytes = int(resp.headers.get("content-length") or 0)
            except (ValueError, TypeError):
                total_bytes = 0
            async for chunk in resp.aiter_bytes(1 << 19):
                read_c += len(chunk)
                if read_c >= _next_report:
                    _prog(read_c, total_bytes, len(masters))
                    _next_report = read_c + (16 << 20)   # every ~16 MB
                stopped = await asyncio.to_thread(_consume, chunk)
                if stopped:
                    break
                if max_bytes and read_c >= max_bytes:
                    stopped = "test window"
                    break

    if stopped in ("game", "zlib"):
        # A partial dump must not replace a complete one: the rebuild below
        # DROPs the tables first, and the fresh mtime would then hold the
        # near-empty result for MAX_AGE_DAYS. "error" keeps the task due.
        logger.warning("[discogs] stream stopped (%s) after %.0f MB - existing "
                       "styles DB kept", stopped, read_c / 1e6)
        return {**error_of("err.discogs.stopped", why=str(stopped)), "read_mb": round(read_c / 1e6, 1)}

    def _rebuild() -> None:
        # Drop, refill and index the styles DB: seconds of SQLite and JSON
        # work over every matched master, on a worker thread.
        STYLES_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite_connect(STYLES_DB_PATH)
        try:
            cur = con.cursor()
            cur.executescript("""
                DROP TABLE IF EXISTS master_styles;
                DROP TABLE IF EXISTS artist_styles;
                CREATE TABLE master_styles (
                    artist_norm TEXT, artist TEXT, title TEXT, year INTEGER,
                    genres TEXT, styles TEXT, artist_id INTEGER);
                CREATE TABLE artist_styles (artist_norm TEXT PRIMARY KEY, styles TEXT);
            """)
            cur.executemany("INSERT INTO master_styles VALUES (?,?,?,?,?,?,?)", masters)
            # Aggregation with a KNOWN-STYLE boost: within-family same-name
            # collisions survive the genre anchor (Discogs files Disco under
            # Electronic, so an ambient Artist E still absorbs a Disco act).
            # Styles whose tokens match the artist's own Last.fm tags count 4x,
            # so the artist's real core outranks a stranger's output; unmatched
            # styles also need >=2 masters to make the top list at all.
            agg: dict[str, Counter] = {}
            boosted: dict[str, set] = {}
            for a_norm, _a, _t, _y, _g, styles_json, _id in masters:
                c = agg.setdefault(a_norm, Counter())
                _fams, toks = wanted.get(a_norm, (set(), set()))
                for s in json.loads(styles_json):
                    s_toks = set(re.split(r"[^a-z]+", s.lower())) - {""}
                    if toks and (s_toks & toks):
                        c[s] += 4
                        boosted.setdefault(a_norm, set()).add(s)
                    else:
                        c[s] += 1
            rows_out = []
            for a, c in agg.items():
                _fams, toks = wanted.get(a, (set(), set()))
                if toks and not boosted.get(a):
                    # the artist HAS a known style vocabulary and NONE of the
                    # matched masters fit it -> everything here belongs to a
                    # same-name stranger (the real techno act
                    # has no masters in the dump, only the Disco homonym does).
                    # No line beats a wrong line.
                    continue
                keep = [(s, n) for s, n in c.most_common()
                        if s in boosted.get(a, ()) or n >= 2]
                rows_out.append((a, json.dumps([s for s, _ in keep[:8]])))
            cur.executemany("INSERT INTO artist_styles VALUES (?,?)", rows_out)
            cur.executescript("""
                CREATE INDEX idx_ms_artist ON master_styles(artist_norm);
            """)
            con.commit()
        finally:
            con.close()

    await asyncio.to_thread(_rebuild)
    result = {"read_mb": round(read_c / 1e6, 1),
              **(await _artists_after(key, masters, task) if not stopped else {}),
              "matched_masters": len(masters),
              "artists_with_styles": len({m[0] for m in masters}),
              "seconds": round(time.time() - t0, 1)}
    if stopped:
        result["stopped"] = stopped
    logger.info("[discogs] styles rebuilt: %s", result)
    return result


async def _artists_after(masters_key: str, masters: list, task) -> dict:
    """The same month's artists file for the artists the masters matched:
    {"artist_profiles": n} or {"artists_error": key}; a failure keeps the old table."""
    from src.services import discogs_artists
    ids = Counter((m[0], m[6]) for m in masters)
    got = await discogs_artists.refresh(masters_key.replace("_masters.", "_artists."), ids, task=task)
    return ({"artists_error": got["error"]} if "error" in got
            else {"artist_profiles": got.get("kept", 0)})


# None until the first warning: time.monotonic() counts from boot, so a 0.0
# start swallowed the first one on a host up for less than the window.
_styles_warned_at: Optional[float] = None


def artist_styles(artist: str, discogs_id=None) -> list[str]:
    """Sync read: the Discogs styles for one artist ([] if none). With its
    Discogs id (from MusicBrainz's links) only that artist's own masters
    count, so a same-named act cannot add its styles."""
    global _styles_warned_at
    if not (artist or discogs_id) or not STYLES_DB_PATH.exists():
        return []
    try:
        with contextlib.closing(sqlite_connect(STYLES_DB_PATH)) as con:
            if str(discogs_id or "").isdigit():
                own: Counter = Counter()
                # A snapshot from before the artist_id column: the name decides.
                with contextlib.suppress(sqlite3.OperationalError):
                    own.update(s for (js,) in con.execute(
                        "SELECT styles FROM master_styles WHERE artist_id=?", (int(discogs_id),))
                        for s in json.loads(js or "[]"))
                if own:
                    return [s for s, _n in own.most_common(8)]
            row = con.execute("SELECT styles FROM artist_styles WHERE artist_norm=?",
                              (_norm(artist),)).fetchone()
        return json.loads(row[0]) if row else []
    except (ValueError, TypeError):
        return []          # one malformed row
    except sqlite3.Error as e:
        # A broken snapshot reads as "no styles" for every artist; read per
        # title, so at most once a minute.
        now = time.monotonic()
        if _styles_warned_at is None or now - _styles_warned_at > 60:
            _styles_warned_at = now
            logger.warning("[discogs] styles snapshot unreadable: %s", e)
        return []
