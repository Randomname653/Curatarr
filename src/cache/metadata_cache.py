"""
ARR Suite LLM - Metadata Cache (Phase A)

SQLite cache for metadata API responses to avoid rate limit issues.
"""

import os
import sqlite3
import json
import threading
from typing import Optional, Dict, Any
from datetime import datetime, timedelta
from pathlib import Path
import logging

from src.config import settings
from src.database.loop_guard import sqlite_connect

logger = logging.getLogger(__name__)

# Bump this when title-match logic, response shape, or any other "what does
# the cached value mean" assumption changes. Old entries become effectively
# invisible (cache miss → fresh fetch) — they don't get physically deleted
# (Pass 48 removed ``cleanup_expired``), but ``get_cache`` filters by
# ``expires_at`` at read time, so stale rows are functionally inert. Without
# this version key, the cache served stale "Spirit Film EL" results for "It"
# queries even after _titles_close_enough was tightened in Pass 14.4 — the
# cache key was unchanged, so the new logic never ran.
_CACHE_VERSION = "v2"


def write_fields(cache, cache_key: str, raw: Dict[str, Any],
                 updates: Dict[str, Any], *, drop: tuple = (), days: int = 7):
    """Persist only the fields a walker owns.

    The one line every top-up should use instead of handing ``set_cache`` a
    dict it read minutes ago. Falls back to a whole-row write when there is no
    live row to patch, which is the correct behaviour for a first write.
    """
    if cache.patch_cache(cache_key, updates, drop=drop, days=days):
        return
    raw.update(updates)
    for field in drop:
        raw.pop(field, None)
    cache.set_cache(cache_key, raw, days=days)


# ── Connections ──────────────────────────────────────────────────────────────
#
# One connection per (thread, cache file), reused by every MetadataCache made
# on that thread. Constructing a MetadataCache used to open a fresh sqlite3
# connection and run four PRAGMAs plus CREATE TABLE/INDEX IF NOT EXISTS and a
# commit — per call site, and some call sites run once per candidate (the
# deletion scorer's rating lookup: hundreds per category). Call sites that
# skipped close() on an exception leaked the handle until GC.
#
# Now the connection, its PRAGMAs and the schema check happen once per thread
# per file. A MetadataCache is a cheap handle: close() (or leaving a ``with``
# block) only rolls back what the handle left uncommitted once the thread's
# last open handle is released; the connection itself stays for the next one.
# A thread's connection closes with the thread.
#
# ``conn`` resolves to the CALLING thread's connection, so a handle created on
# the event loop and used inside ``asyncio.to_thread`` never shares one sqlite3
# connection between two threads at once.
_local = threading.local()


class _Slot:
    __slots__ = ("conn", "ident", "refs")

    def __init__(self, conn: sqlite3.Connection, ident):
        self.conn = conn
        self.ident = ident
        self.refs = 0


def _file_ident(path: Path):
    """(device, inode) of the cache file, or None when it does not exist. A
    connection opened on a file that was since deleted or replaced (a test's
    temp dir, a restored backup) points at the old inode — reopen then."""
    try:
        st = os.stat(path)
        return (st.st_dev, st.st_ino)
    except OSError:
        return None


# The same 15 s as the main database (src/database/connection.py). It was
# 60 s while cache calls ran on the event loop. Every writer of this file
# (top-ups, the walkers, the out-of-process scripts) commits per call, so
# the lock is held for milliseconds; the weekly VACUUM holds it for minutes,
# which no timeout here would ride out (it is postponed while long jobs run).
BUSY_TIMEOUT_S = 15


def _open(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Pass 29: the cache connection used to be created with all-default
    # pragmas — no WAL, no busy_timeout. Under concurrent enrichment this
    # surfaced as "database is locked" on every collision, because the
    # default busy_timeout is 0 ("fail immediately"). Match the pragma profile
    # the main DB uses in src/database/connection.py.
    conn = sqlite_connect(
        path,
        check_same_thread=False,
        timeout=float(BUSY_TIMEOUT_S),   # python-side wait when SQLite reports BUSY
    )
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_S * 1000}")
        cur.execute("PRAGMA wal_autocheckpoint=1000")
        cur.close()
    except Exception as e:
        logger.warning("[metadata_cache] PRAGMA setup failed: %s", e)
    _init_schema(conn)
    return conn


def _init_schema(conn: sqlite3.Connection) -> None:
    """Pass 48: ``media_items`` table + ``idx_media_hash`` / ``idx_expiration``
    indices were removed. Nothing in src/ ever read from media_items —
    ``get_media`` / ``set_media`` / ``get_all`` / ``get_all_unenriched``
    had no callers, and the parallel ``api_cache`` table covered the
    actual cache needs. Existing DBs keep the orphaned table (no
    destructive migration), but new installs don't create it.
    """
    cursor = conn.cursor()
    # API response cache — the only cache surface this class actually serves.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS api_cache (
            cache_key TEXT PRIMARY KEY,
            response TEXT,
            created_at TEXT,
            expires_at TEXT
        )
    """)
    # Performance optimization: Covering index for queries that filter by expires_at
    # and optionally cache_key (e.g. live_key_set, _live_raw_entries, count_raw_with_marker).
    # Without this, expires_at checks cause full table scans.
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_api_cache_expires
        ON api_cache(expires_at, cache_key)
    """)
    conn.commit()
    cursor.close()


def _thread_slot(path: Path) -> _Slot:
    """This thread's connection to ``path``, opened (or reopened) on demand."""
    slots = getattr(_local, "slots", None)
    if slots is None:
        slots = _local.slots = {}
    key = str(path)
    ident = _file_ident(path)
    slot = slots.get(key)
    if slot is not None and (ident is None or slot.ident != ident):
        try:
            slot.conn.close()
        except Exception:  # noqa: BLE001 - dropping a stale handle; a fresh one opens below
            pass
        slot = None
    if slot is None:
        conn = _open(path)
        slot = slots[key] = _Slot(conn, _file_ident(path))
    return slot


class MetadataCache:
    """
    SQLite cache for metadata API responses.

    Stores:
    - TMDB movie/series data
    - OMDb data
    - AniDB data
    - Media hashes for deduplication

    Features:
    - Cache expiration (7 days default)
    - Hash-based deduplication
    - Automatic cleanup of old entries

    A cheap handle on the calling thread's shared connection (see the
    connection notes above). Prefer ``with MetadataCache() as cache:``; a
    bare ``close()`` still works, and a handle dropped without either is
    released when it is garbage-collected.
    """

    def __init__(self, cache_path: Path = None):
        """
        Initialize metadata cache.

        Args:
            cache_path: Path to cache database (default:
                settings.ENRICHMENT_CACHE → data/cache/enrichment.db; the
                'metadata.db' name in old docs was a dead artifact; empty
                files by that name are safe to delete)
        """
        self.cache_path = Path(cache_path or settings.ENRICHMENT_CACHE)
        self._owner = threading.get_ident()
        self._slot = _thread_slot(self.cache_path)
        self._slot.refs += 1
        self._closed = False

    @property
    def conn(self) -> sqlite3.Connection:
        if threading.get_ident() == self._owner and not self._closed:
            return self._slot.conn
        return _thread_slot(self.cache_path).conn

    def __enter__(self) -> "MetadataCache":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:  # noqa: BLE001 - finalizer; raising here is only noise
            pass

    def _expires_at(self, days: int = 7) -> str:
        """Calculate expiration date."""
        return (datetime.utcnow() + timedelta(days=days)).isoformat()

    def get_cache(self, cache_key: str) -> Optional[Dict[str, Any]]:
        """
        Get cached API response.

        Args:
            cache_key: Cache key (e.g., "tmdb:movie:123") — gets prefixed
                       with ``_CACHE_VERSION`` so old-schema entries become
                       invisible after a logic bump.

        Returns:
            Cached response or None

        Pass 95: read-only fallback to un-versioned key. When the cache
        version was bumped (currently ``v2``), every existing entry
        became invisible by design — the assumption being that callers
        would re-fetch. That assumption broke for anime: thousands of
        ``enriched:anime:*`` entries were written under v1 and never
        re-fetched because the Pre-filter (enrichment.py) skips items
        already marked ``EnrichmentStatus.enriched=True``. Result: the
        taste-engine looked up the watch-history anime plex_item_ids,
        none had a v2 entry, and the resulting anime taste vector was
        built with zero enrichment context — the curator lost its anime
        edge entirely.

        This fallback serves the v1 entry when v2 doesn't exist. The v1
        schema is a subset of v2 (genres/themes/mood/title — enough to
        build a meaningful embedding text). When an item is genuinely
        re-enriched later, the producer writes a richer v2 entry that
        wins the lookup. We do NOT write-back v1 → v2 here on read,
        because that would silently pollute the v2 namespace with the
        leaner v1 data — actual re-enrichment is the right path for
        full v2 quality.
        """
        versioned_key = f"{_CACHE_VERSION}:{cache_key}"
        now_iso = datetime.utcnow().isoformat()
        cursor = self.conn.cursor()
        cursor.execute(
            "SELECT * FROM api_cache WHERE cache_key = ? AND expires_at > ?",
            (versioned_key, now_iso),
        )

        row = cursor.fetchone()
        if row:
            return {
                "response": json.loads(row['response']),
                "created_at": row['created_at'],
                "expires_at": row['expires_at'],
            }

        # Pass 95: fallback to un-versioned key (pre-v2 schema).
        cursor.execute(
            "SELECT * FROM api_cache WHERE cache_key = ? AND expires_at > ?",
            (cache_key, now_iso),
        )
        row = cursor.fetchone()
        if row:
            return {
                "response": json.loads(row['response']),
                "created_at": row['created_at'],
                "expires_at": row['expires_at'],
            }
        return None

    def get_cache_many(self, cache_keys) -> Dict[str, Dict[str, Any]]:
        """``get_cache`` for many keys at once: {key: entry} for every key
        with a live row (same versioned-then-v1 precedence), absent keys
        left out. One indexed ``IN`` query per 500 keys instead of two point
        lookups per key — the deletion scorer and taste rebuild look up
        hundreds to thousands of titles per run."""
        keys = list(dict.fromkeys(k for k in cache_keys if k))
        if not keys:
            return {}
        now_iso = datetime.utcnow().isoformat()
        vpre = f"{_CACHE_VERSION}:"
        found_v1: Dict[str, Dict[str, Any]] = {}
        found_v2: Dict[str, Dict[str, Any]] = {}
        cur = self.conn.cursor()
        try:
            for i in range(0, len(keys), 500):
                chunk = keys[i:i + 500]
                lookup = chunk + [vpre + k for k in chunk]
                marks = ",".join("?" * len(lookup))
                cur.execute(
                    f"SELECT cache_key, response, created_at, expires_at FROM api_cache "  # nosec B608 - only '?' placeholders are interpolated
                    f"WHERE cache_key IN ({marks}) AND expires_at > ?",
                    (*lookup, now_iso),
                )
                for row in cur.fetchall():
                    k = row["cache_key"]
                    try:
                        entry = {"response": json.loads(row["response"]),
                                 "created_at": row["created_at"],
                                 "expires_at": row["expires_at"]}
                    except (TypeError, ValueError):
                        continue
                    if k.startswith(vpre):
                        found_v2[k[len(vpre):]] = entry
                    else:
                        found_v1[k] = entry
        finally:
            cur.close()
        # Pass 95 precedence: a v2 row wins; the v1 row is only a fallback.
        return {**found_v1, **found_v2}

    def live_key_set(self, prefix: str) -> set:
        """All NON-EXPIRED cache keys starting with ``prefix`` (version prefix
        stripped; un-versioned v1 keys included, matching get_cache's read
        fallback). One query instead of thousands of point lookups — used by
        the enrichment pre-filter to detect 'flag says enriched but the cache
        entry is dead' items in bulk."""
        cur = self.conn.cursor()
        cur.execute(
            """
            SELECT cache_key FROM api_cache
            WHERE (cache_key LIKE ? OR cache_key LIKE ?)
              AND expires_at > ?
            """,
            (f"{_CACHE_VERSION}:{prefix}%", f"{prefix}%",
             datetime.utcnow().isoformat()),
        )
        out = set()
        vpre = f"{_CACHE_VERSION}:"
        for (k,) in cur.fetchall():
            out.add(k[len(vpre):] if k.startswith(vpre) else k)
        cur.close()
        return out

    def count_raw_with_marker(self, category: str, marker: str) -> int:
        """Count LIVE raw:{category}:* rows whose response contains ``marker``
        (e.g. '"significance"' / '"omdb_checked"') — powers the KB overview's
        Wikipedia/OMDb coverage columns with ONE scan instead of N reads."""
        cur = self.conn.cursor()
        cur.execute(
            """
            SELECT COUNT(*) FROM api_cache
            WHERE (cache_key LIKE ? OR cache_key LIKE ?)
              AND expires_at > ?
              AND response LIKE ?
            """,
            (f"{_CACHE_VERSION}:raw:{category}:%", f"raw:{category}:%",
             datetime.utcnow().isoformat(), f"%{marker}%"),
        )
        n = cur.fetchone()[0]
        cur.close()
        return int(n or 0)

    def set_cache(self, cache_key: str, response: Dict[str, Any], days: int = 7):
        """
        Cache API response.

        Args:
            cache_key: Cache key (auto-prefixed with ``_CACHE_VERSION``)
            response: API response dict
            days: Cache expiration in days
        """
        versioned_key = f"{_CACHE_VERSION}:{cache_key}"
        cursor = self.conn.cursor()

        # Pass 29: single atomic INSERT OR REPLACE eliminates the
        # SELECT-then-INSERT/UPDATE TOCTOU race that caused
        #   UNIQUE constraint failed: api_cache.cache_key
        # when two enrichment tasks raced to cache the same lookup
        # (TMDB/AniList batch-fetch a single popular title from
        # multiple producers). Also halves the round-trip cost: one
        # statement instead of SELECT + branch + INSERT/UPDATE.
        # ``created_at`` uses the existing column's value via COALESCE
        # so a REPLACE doesn't lose the original creation timestamp.
        cursor.execute(
            """
            INSERT INTO api_cache (cache_key, response, created_at, expires_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                response   = excluded.response,
                expires_at = excluded.expires_at
            """,
            (
                versioned_key,
                json.dumps(response, default=str),
                datetime.utcnow().isoformat(),
                self._expires_at(days),
            ),
        )

        self.conn.commit()

    def set_cache_many(self, entries: Dict[str, Dict[str, Any]], days: int = 7):
        """``set_cache`` for many keys in one transaction."""
        from src.services.clock import utc_now
        now, until = utc_now().isoformat(), self._expires_at(days)
        with self.conn:
            self.conn.executemany(
                """
                INSERT INTO api_cache (cache_key, response, created_at, expires_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    response   = excluded.response,
                    expires_at = excluded.expires_at
                """,
                [(f"{_CACHE_VERSION}:{k}", json.dumps(v, default=str), now, until)
                 for k, v in entries.items()])

    def patch_cache(self, cache_key: str, updates: Dict[str, Any], *,
                    drop: tuple = (), days: int = 7) -> bool:
        """Apply a partial update to a cached response, atomically.

        ``set_cache`` replaces the whole row. Every top-up walker reads an
        entire raw entry, spends seconds (HTTP) to minutes (the summariser) in
        an ``await``, then writes the entire entry back — so two walkers
        working on the same title at once means the later write silently
        discards the earlier one's field. Both callers see success; the loser's
        ``*_checked`` marker vanishes along with its value, so the work is
        repeated rather than lost for good — but a backfill with four walkers
        running at once can spend a large share of its API calls and GPU time
        on results that are thrown away.

        This writes only the keys the caller owns, in a single statement, so
        there is no window in which to lose anything. The chained
        ``json_patch`` is what gives replace-not-merge semantics: the first
        patch removes each key (RFC 7386 reads null as a deletion), the second
        sets the new value. Without it a nested dict would merge with its
        predecessor and resurrect sub-keys the new answer dropped.

        Returns False when there is no live row to patch — the caller should
        fall back to ``set_cache``, which is the right thing for a first write.
        """
        versioned_key = f"{_CACHE_VERSION}:{cache_key}"
        clear = {k: None for k in list(updates) + list(drop)}
        cursor = self.conn.cursor()
        cursor.execute(
            """
            UPDATE api_cache
               SET response   = json_patch(json_patch(response, ?), ?),
                   expires_at = ?
             WHERE cache_key = ? AND expires_at > ?
            """,
            (
                json.dumps(clear),
                json.dumps(updates, default=str),
                self._expires_at(days),
                versioned_key,
                datetime.utcnow().isoformat(),
            ),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def prune_expired(self) -> int:
        """Delete rows past their expiry. Returns how many went.

        Every read path — the versioned lookup, the un-versioned v1 fallback,
        live_key_set and count_raw_with_marker — already filters on
        expires_at, so these rows are unreachable, not merely stale. Leaving
        them was harmless per-row and not harmless in bulk: two hot paths
        (archive_backfill._live_raw_entries and the external-id harvest) scan
        every raw:* row, and a share of rows could stay dead for months.

        Pass 48 removed the previous cleanup because nothing called it. The
        lesson taken was to delete the method; the lesson available was to
        call it — so this one is wired into the daily custodian tick.
        """
        cur = self.conn.cursor()
        cur.execute("DELETE FROM api_cache WHERE expires_at <= ?",
                    (datetime.utcnow().isoformat(),))
        removed = cur.rowcount or 0
        self.conn.commit()
        cur.close()
        return removed

    def delete_cache(self, cache_key: str) -> bool:
        """Remove one entry (versioned key). True when it was there."""
        cur = self.conn.cursor()
        cur.execute("DELETE FROM api_cache WHERE cache_key = ?", (f"{_CACHE_VERSION}:{cache_key}",))
        gone = bool(cur.rowcount)
        self.conn.commit()
        cur.close()
        return gone

    # Pass 48: removed methods (had zero callers in src/):
    #   - ``_generate_hash`` (only used internally by set_media)
    #   - ``get_media`` / ``set_media`` (media_items dead, see _init_db)
    #   - ``get_all`` / ``get_all_unenriched`` (media_items dead)
    #   - ``cleanup_expired`` (no scheduler job invoked it; weekly DB
    #     vacuum reclaims pages, and api_cache filters expired rows at
    #     read time anyway, so old rows are functionally invisible)

    def close(self):
        """Release this handle. The thread's connection stays open for the
        next handle; once no handle on it is left, whatever a caller left
        uncommitted is rolled back — the same outcome closing a private
        connection had, without leaving a write lock behind."""
        if getattr(self, "_closed", True):
            return
        self._closed = True
        slot = self._slot
        slot.refs -= 1
        if slot.refs <= 0:
            slot.refs = 0
            try:
                if slot.conn.in_transaction:
                    slot.conn.rollback()
            except Exception as e:
                # The rollback is what releases a write lock left behind.
                logger.warning("[cache] rollback on release failed - a write "
                               "lock may linger: %s", e)


# ── From a coroutine ────────────────────────────────────────────────────────
# Each call opens a handle on a worker thread (connections are per thread),
# so the event loop never waits on the cache file's lock.

def _with_cache(method: str, *args, **kwargs):
    with MetadataCache() as cache:
        return getattr(cache, method)(*args, **kwargs)


async def acache_get(cache_key: str) -> Optional[Dict[str, Any]]:
    import asyncio
    return await asyncio.to_thread(_with_cache, "get_cache", cache_key)


async def acache_set(cache_key: str, response: Dict[str, Any], days: int = 7):
    import asyncio
    return await asyncio.to_thread(_with_cache, "set_cache", cache_key, response, days)


