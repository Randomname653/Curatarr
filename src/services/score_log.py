"""Development log: today's scores next to what the research compares them with.

Off unless CURATARR_DEV_DETAILS is on; nothing is computed, created or
written then. On, it keeps what the app itself overwrites, in its own file
``data/score_log.db``:

* ``deletion``: every deletable title of a music or anime run with its score
  and the terms behind it, once in LOG_EVERY per category,
* ``recs``: what each recommendation run offered and what was shown.

Owner only. Nothing reads it back: proposals and suggestions do not change.
No rating is stored (TMDB's may be kept six months at most).
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

from src.database.loop_guard import sqlite_connect
from src.paths import DATA_DIR
from src.services.clock import utc_now

logger = logging.getLogger(__name__)

LOG_PATH: Path = DATA_DIR / "score_log.db"
LOG_EVERY = timedelta(days=28)
DELETION_CATEGORIES = ("music", "anime")
_TERMS = ("taste_src", "mismatch", "size_pts", "feedback_swing", "drop_penalty",
          "play_prot", "plays", "household_taste_pts")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL,
    user_id INTEGER NOT NULL, category TEXT NOT NULL, lane TEXT);
CREATE TABLE IF NOT EXISTS items (run_id INTEGER NOT NULL REFERENCES runs(id), rank INTEGER, shown INTEGER,
    item_key TEXT, title TEXT, year INTEGER, tmdb_id TEXT, tvdb_id TEXT, mbid TEXT, points REAL, terms TEXT);
CREATE INDEX IF NOT EXISTS idx_items_run ON items(run_id);
"""


def enabled() -> bool:
    from src.services.turn_progress import dev_details
    return dev_details()


def _open():
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.touch(mode=0o600)      # sqlite would create it with the umask's mode
    con = sqlite_connect(LOG_PATH, timeout=30)
    con.execute("PRAGMA secure_delete=ON")
    con.executescript(_SCHEMA)
    return con


def deletion_due(user_id: int, category: str) -> bool:
    """Whether this deletion run should be logged. Blocking."""
    if not enabled() or category not in DELETION_CATEGORIES:
        return False
    if not LOG_PATH.exists():
        return True
    try:
        con = _open()
        try:
            last = con.execute("SELECT MAX(at) FROM runs WHERE kind='deletion' AND user_id=? AND category=?",
                               (user_id, category)).fetchone()[0]
        finally:
            con.close()
        return not last or utc_now() - datetime.fromisoformat(last) >= LOG_EVERY
    except Exception as e:  # noqa: BLE001 - a development log never stops a run
        logger.warning("[score-log] unreadable, this run is not logged: %s", e)
        return False


def _save(kind: str, user_id: int, category: str, lane: str | None, rows: list) -> None:
    con = _open()
    try:
        with con:
            run = con.execute("INSERT INTO runs (at, kind, user_id, category, lane) VALUES (?,?,?,?,?)",
                              (utc_now().isoformat(), kind, user_id, category, lane)).lastrowid
            con.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?)", [(run, *r) for r in rows])
    finally:
        con.close()
    logger.info("[score-log] %s/%s: %d titles logged", kind, category, len(rows))


def _row(item: dict, rank: int | None, shown: int | None, points, terms: dict | None) -> tuple:
    def text(v):
        return str(v) if v not in (None, "") else None
    return (rank, shown, text(item.get("plex_rating_key")), item.get("title"), item.get("year"),
            text(item.get("tmdb_id")), text(item.get("tvdb_id")), text(item.get("musicbrainz_id")),
            points, json.dumps(terms, default=float) if terms else None)


def log_deletion(user_id: int, category: str, scored: list | None) -> None:
    """One row per scored title, the most deletable first; nothing to do
    when the run is not logged. Blocking."""
    if not scored:
        return
    try:
        from src.services.deletion_scoring import _judge_order
        from src.services.imdb_ratings import votes_of
        votes = votes_of([c["item"].get("imdb_id") for c in scored])
        rows = []
        for n, c in enumerate(sorted(scored, key=_judge_order, reverse=True), 1):
            terms = {k: c["score_terms"].get(k) for k in _TERMS}
            terms.update(cosine=c.get("cosine"), keep_value=c.get("keep_value_pts"),
                         owner_low=bool(c.get("owner_low")), votes=votes.get(c["item"].get("imdb_id")),
                         added=c["item"].get("added"))
            rows.append(_row(c["item"], n, None, round(c["score"], 3), terms))
        _save("deletion", user_id, category, None, rows)
    except Exception as e:  # noqa: BLE001 - a development log never stops a run
        logger.warning("[score-log] deletion run not logged: %s", e)


def _place_terms(item: dict) -> dict | None:
    """Films: which place it got and its rank by taste and by votes."""
    fit = item.get("_rec_fit") or {}
    return {"slot": fit["slot"], "taste_rank": fit.get("rank"), "known_rank": fit.get("known_rank")} if fit.get("slot") else None


def log_recs(user_id: int, category: str, lane: str, recs: list, pool: list | None) -> None:
    """The shown titles, and for the library lane the ranked pool they were
    picked from. The owner's runs only. Blocking."""
    if not enabled():
        return
    try:
        from src.database.connection import get_db_session
        from src.database.models import User
        with get_db_session() as db:
            if not db.query(User.id).filter(User.id == user_id, User.is_admin.is_(True)).first():
                return
        place = {(r.get("title") or "").lower(): n for n, r in enumerate(recs, 1)}
        rows = [_row(it, n, place.pop((it.get("title") or "").lower(), None), None, _place_terms(it))
                for n, it in enumerate(pool or [], 1)]
        rows += [_row(r, None, place[t], None, None) for r in recs
                 if (t := (r.get("title") or "").lower()) in place]
        _save("recs", user_id, category, lane, rows)
    except Exception as e:  # noqa: BLE001 - a development log never stops a run
        logger.warning("[score-log] recommendations not logged: %s", e)


def backup(bdir: str, stamp: str, keep: int) -> None:
    """Copy the log beside the night's database snapshot, the newest
    ``keep``. The database backup stands without it. Once the log is deleted
    its copies go too, when they are ``keep`` days old. Blocking."""
    if not LOG_PATH.exists():
        for old in Path(bdir).glob("score_log_*.db"):
            try:
                if time.time() - old.stat().st_mtime > keep * 86400:
                    old.unlink()
            except OSError as e:
                logger.warning("[score-log] old copy not removed: %s", e)
        return
    part, dest = Path(bdir) / "score_log.part", Path(bdir) / f"score_log_{stamp}.db"
    try:
        from src.database.connection import backup_modes
        from src.services.cache_snapshot import _snapshot_one
        from src.services.scheduler import _prune_snapshots
        if not _snapshot_one(str(LOG_PATH), str(part)):
            raise RuntimeError("the copy failed its check")
        part.chmod(backup_modes()[0])
        part.replace(dest)
        _prune_snapshots(bdir, keep, "score_log")
    except Exception as e:  # noqa: BLE001 - a development log never stops the backup
        logger.warning("[score-log] not backed up: %s", e)
        part.unlink(missing_ok=True)


def forget(user_id: int) -> None:
    """Delete data for a member who was once the owner."""
    if not LOG_PATH.exists():
        return
    con = _open()
    try:
        with con:
            con.execute("DELETE FROM items WHERE run_id IN (SELECT id FROM runs WHERE user_id=?)", (user_id,))
            con.execute("DELETE FROM runs WHERE user_id=?", (user_id,))
    finally:
        con.close()
