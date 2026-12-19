"""A media-server switch's restore point does not keep every token forever.

The switch copies the whole database, members' plex.tv tokens included,
into backups/rebind-*/curatarr.db. The nightly backup prunes that copy 30
days after the switch finished (or was undone). The manifest beside it
stays: the undo and the way back to Plex read only the manifest. A switch
that never finished keeps its copy, the one thing to restore it from.

    python tests/test_rebind_restore_prune.py
"""
from _harness import check, TMP  # noqa: I001 - first: temp stores

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import src.services.scheduler as sched
from src.config import settings
from src.services.media_server import rebind

TOKEN = "zQ7synthTokenRestore42"

live = TMP / "prune" / "curatarr.db"
live.parent.mkdir(parents=True)
c = sqlite3.connect(live)
c.execute("create table users (id integer primary key, plex_token text)")
c.execute("insert into users (plex_token) values (?)", (TOKEN,))
c.commit()
c.close()
settings.DATABASE_URL = "sqlite:///" + str(live)
from _checks import real_state  # noqa: E402
real_state().clear()
bdir = live.parent / "backups"
bdir.mkdir()


def restore_point(name: str, status: str, days_ago: float, **extra) -> Path:
    folder = bdir / f"rebind-{name}"
    folder.mkdir()
    (folder / "curatarr.db").write_bytes(live.read_bytes())
    when = (datetime.utcnow() - timedelta(days=days_ago)).isoformat()
    man = {"status": status, "from": "plex", "to": "jellyfin", "created": when,
           "backup": str(folder / "curatarr.db"), "pairs": {}, "users": {}, "libraries": {}}
    if status in ("completed", "undone"):
        man["finished"] = when
    man.update(extra)
    (folder / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    return folder


old_done = restore_point("20260101-000000", "completed", 45)
old_undone = restore_point("20260102-000000", "undone", 50,
                           undone=(datetime.utcnow() - timedelta(days=40)).isoformat())
undone_lately = restore_point("20260103-000000", "undone", 50,
                              undone=(datetime.utcnow() - timedelta(days=3)).isoformat())
fresh = restore_point("20260104-000000", "completed", 5)
stuck = restore_point("20260105-000000", "running", 90)
broken = bdir / "rebind-20260106-000000"
broken.mkdir()
(broken / "curatarr.db").write_bytes(b"x")
(broken / "manifest.json").write_text("{not json", encoding="utf-8")

res = asyncio.run(sched.job_db_backup())
check("the nightly backup still succeeds", res is not False)
check("a switch finished 45 days ago: its database copy (with the tokens) is gone",
      not (old_done / "curatarr.db").exists())
check("...its manifest stays, the undo reads it",
      (old_done / "manifest.json").exists())
check("...and still says completed, so the undo button and the way back find it",
      json.loads((old_done / "manifest.json").read_text())["status"] == "completed")
check("a switch undone 40 days ago: copy gone", not (old_undone / "curatarr.db").exists())
check("undone 3 days ago (switched 50 days ago): copy kept",
      (undone_lately / "curatarr.db").exists())
check("a switch finished 5 days ago: copy kept", (fresh / "curatarr.db").exists())
check("an unfinished switch keeps its copy, however old", (stuck / "curatarr.db").exists())
check("an unreadable manifest: nothing is deleted", (broken / "curatarr.db").exists())

check("the switch's undo target is still the newest completed manifest",
      rebind._last_switch_to("jellyfin", bdir) is not None)
left = b"".join(p.read_bytes() for p in bdir.rglob("*") if p.is_file()
                and p.parent in (old_done, old_undone))
check("no copy of the token is left in a pruned restore point", TOKEN.encode() not in left)

check("a second night removes nothing more", rebind.prune_restore_points(bdir) == 0)

check.done()
