"""Backup retention and the free-space guard (2026-10 lifecycle audit).

update_db.py wrote a full pre-migrate copy next to the live database on
every run and never removed one: a copy per release, for good. The daily
snapshot rotated, but was written onto a nearly full disk regardless,
taking the space the live database needs for its WAL and the vacuum.

    python tests/test_backup_retention.py
"""
import asyncio
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import _harness  # noqa: E402,F401  (first: temp stores and .env, never the live data/)
import src.services.scheduler as sched
import update_db
from src.config import settings

from _checks import check  # noqa: E402


tmp = Path(tempfile.mkdtemp(prefix="curatarr_bak_"))

# ── 1. pre-migrate rotation ──────────────────────────────────────────────────
db = tmp / "curatarr.db"
db.write_bytes(b"")
stamps = ["20260101_000000", "20260201_000000", "20260301_000000",
          "20260401_000000", "20260501_000000"]
for s in stamps:
    (tmp / f"curatarr.pre-migrate-{s}.db").write_bytes(b"x")
(tmp / "other.pre-migrate-20250101_000000.db").write_bytes(b"x")   # another DB's
dropped = update_db._rotate_pre_migrate(db)
left = sorted(p.name for p in tmp.glob("curatarr.pre-migrate-*.db"))
check("the newest three pre-migrate copies are kept",
      left == [f"curatarr.pre-migrate-{s}.db" for s in stamps[-3:]] and dropped == 2)
check("another database's copies are not touched",
      (tmp / "other.pre-migrate-20250101_000000.db").exists())
check("the live database is not touched", db.exists())
check("a second run removes nothing", update_db._rotate_pre_migrate(db) == 0)
src = (Path(__file__).resolve().parents[1] / "update_db.py").read_text(encoding="utf-8")
check("update_database rotates right after a verified backup",
      src.index("backup = _backup()") < src.index("_rotate_pre_migrate(Path(")
      < src.index("init_db()\n"))

# ── 2. daily backup: free-space guard ────────────────────────────────────────
live = tmp / "live" / "curatarr.db"
live.parent.mkdir()
c = sqlite3.connect(live)
c.execute("CREATE TABLE t (b BLOB)")
c.executemany("INSERT INTO t VALUES (?)", [(b"x" * 4000,) for _ in range(50)])
c.commit()
c.close()
size = live.stat().st_size
bdir = live.parent / "backups"
bdir.mkdir()
for i in range(7):
    (bdir / f"curatarr_2026010{i}_000000.db").write_bytes(b"x" * 10)

settings.DATABASE_URL = "sqlite:///" + str(live)
from _checks import real_state  # noqa: E402
real_state().clear()            # the real app_state table, empty
_real_free = sched._free_bytes

free = {"bytes": 0}
sched._free_bytes = lambda path: free["bytes"]
res = asyncio.run(sched.job_db_backup())
snaps = sorted(p.name for p in bdir.glob("curatarr_*.db"))
check("too little room: no snapshot written, the task stays due (False)",
      res is False and all(n.startswith("curatarr_2026010") for n in snaps))
check("... after the oldest snapshot made way (KEEP-1 left)",
      len(snaps) == 6 and "curatarr_20260100_000000.db" not in snaps)

free["bytes"] = 2 * size + 1
res = asyncio.run(sched.job_db_backup())
snaps = sorted(p.name for p in bdir.glob("curatarr_*.db"))
check("room for the snapshot plus as much again: backup taken",
      res is not False and any(not n.startswith("curatarr_2026010") for n in snaps))
check("rotation keeps seven", len(snaps) == 7)
import os as _os  # noqa: E402
import stat as _stat  # noqa: E402
if _os.name == "posix":
    newest = max(bdir.glob("curatarr_*.db"), key=lambda p: p.stat().st_mtime)
    check("a new snapshot is 0600 by default, like the database",
          _stat.S_IMODE(newest.stat().st_mode) == 0o600, oct(_stat.S_IMODE(newest.stat().st_mode)))

# Short at first, enough once the oldest made way: the backup still happens.
calls = []


def freed_by_prune(path):
    calls.append(path)
    return 0 if len(calls) == 1 else 2 * size + 1


sched._free_bytes = freed_by_prune
# The snapshot above is named after this very second; date it back instead
# of sleeping into the next one, so the next snapshot gets a name of its own.
for p in bdir.glob("curatarr_*.db"):
    if not p.name.startswith("curatarr_2026010"):
        p.rename(bdir / "curatarr_20260109_000000.db")
before = set(p.name for p in bdir.glob("curatarr_*.db"))
res = asyncio.run(sched.job_db_backup())
after = set(p.name for p in bdir.glob("curatarr_*.db"))
check("making way for today's snapshot is enough when it frees the room",
      res is not False and len(after - before) == 1 and len(after) == 7)
sched._free_bytes = _real_free
check("the real free-space probe answers", sched._free_bytes(str(tmp)) > 0)

# ── 3. the score log beside it ───────────────────────────────────────────────
import src.services.score_log as score_log  # noqa: E402


def log_copies():
    return sorted(p.name for p in bdir.glob("score_log_*.db"))


score_log.LOG_PATH = live.parent / "score_log.db"
asyncio.run(sched.job_db_backup())
check("no score log, no copy of one", log_copies() == [])

score_log._save("recs", 1, "movie", "library", [(1, 1, "k", "Film A", 2001, None, None, None, None, None)])
for i in range(7):
    (bdir / f"score_log_2026010{i}_000000.db").write_bytes(b"x")
res = asyncio.run(sched.job_db_backup())
newest = bdir / log_copies()[-1]
con = sqlite3.connect(newest)
kept_rows = con.execute("SELECT title FROM items").fetchall()
con.close()
check("the score log is copied with the database", res is not False and kept_rows == [("Film A",)])
check("its copies rotate to seven as well",
      len(log_copies()) == 7 and "score_log_20260100_000000.db" not in log_copies())
check("... without touching the database's own", len(list(bdir.glob("curatarr_*.db"))) == 7)
check("a copy is one file", not list(bdir.glob("*-wal")) and not list(bdir.glob("*-shm")))
if _os.name == "posix":
    check("a copy of the log is 0600 by default too", _stat.S_IMODE(newest.stat().st_mode) == 0o600)

score_log.LOG_PATH.write_bytes(b"not a database, but long enough to be read as one" * 100)
have = log_copies()
res = asyncio.run(sched.job_db_backup())
check("an unreadable log fails neither the backup nor its older copies",
      res is not False and log_copies() == have)

check.done()
