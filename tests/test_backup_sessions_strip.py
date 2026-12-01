"""A backup of a database that still holds sign-in session rows.

``sessions.access_token`` / ``refresh_token`` are NOT NULL in the app's real
schema, so blanking them to NULL in the backup copy raised IntegrityError and
the nightly backup failed every night for as long as one row existed
(older installs keep rows from before sessions moved to JWTs). The strip
must leave the copy token-free and still checking.

    python tests/test_backup_sessions_strip.py
"""
from _harness import app_db, check, TMP  # noqa: I001 - first: temp stores

import sqlite3

from src.services import scheduler as sched

TOKEN = "aT0kenAccessSecret99"
REFRESH = "rT0kenRefreshSecret77"

db = app_db()
with db.engine.begin() as conn:
    conn.exec_driver_sql("INSERT INTO users (plex_user_id, plex_username, plex_token) VALUES ('u1', 'owner', 'plexsecret123')")
    uid = conn.exec_driver_sql("SELECT id FROM users").scalar()
    conn.exec_driver_sql(
        "INSERT INTO sessions (user_id, access_token, refresh_token, expires_at) "
        "VALUES (?, ?, ?, '2030-01-01 00:00:00')", (uid, TOKEN, REFRESH))

src_db = db.engine.url.database
dest = TMP / "backup_sessions.db"
check("snapshot of the real schema is made", sched._snapshot_sqlite(str(src_db), str(dest)))
try:
    ok = sched._strip_secrets(str(dest))
    err = ""
except Exception as e:  # noqa: BLE001 - the failure under test
    ok, err = False, f"{type(e).__name__}: {e}"
check(f"the strip succeeds with a session row present {err}", ok)
raw = dest.read_bytes()
check("neither session token's bytes remain in the backup file",
      TOKEN.encode() not in raw and REFRESH.encode() not in raw)
check("the Plex token is gone too", b"plexsecret123" not in raw)
c = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
check("no session row can be replayed from the backup",
      c.execute("select count(*) from sessions where access_token = ?", (TOKEN,)).fetchone()[0] == 0)
c.close()
check.done()
