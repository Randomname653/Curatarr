"""Delete data leaves nothing readable behind.

Two leftovers of a wiped member: the text of deleted rows, which stays in the
database file's free pages where the SQLite build does not overwrite them
(secure_delete is a compile-time default, on in Debian's library and off in
others), and the taste follow-up's play marks in app_state.

    python tests/test_member_wipe_leftovers.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from pathlib import Path

from sqlalchemy import event  # noqa: E402

connection = app_db()
from src.database.models import EpisodicMemory, User  # noqa: E402
from src.services import data_custodian as dc  # noqa: E402
from src.services import keep_aspects as ka  # noqa: E402
from src.services import member_wipe  # noqa: E402
from src.services.app_state import get_state, set_state  # noqa: E402


def _library_without_secure_delete(dbapi_conn, _record):
    dbapi_conn.execute("PRAGMA secure_delete=OFF")


# Before the app's own connect hook, as a build with the default off would be.
event.listen(connection.engine, "connect", _library_without_secure_delete, insert=True)
connection.engine.dispose()   # the next connections get the listener

MARK = "wipe-marker-guest"
TOKEN = "wipe-token-guest"
KEPT = "wipe-marker-other"
with connection.get_db_session() as db:
    guest = User(plex_user_id="p-guest", plex_username="Guest", is_active=True, plex_token=TOKEN)
    other = User(plex_user_id="p-other", plex_username="Other", is_active=True)
    db.add_all([guest, other])
    db.commit()
    GUEST, OTHER = guest.id, other.id
    for i in range(50):
        db.add(EpisodicMemory(user_id=GUEST, memory_type="feedback", content=f"{MARK} {i} " + "x" * 300))
        db.add(EpisodicMemory(user_id=OTHER, memory_type="feedback", content=f"{KEPT} {i} " + "x" * 300))
    db.commit()
for uid in (GUEST, OTHER):
    set_state(dc._MARKS_KEY.format(uid), json.dumps({"movie": [3, 3]}))


def in_file(needle: str) -> int:
    with connection.engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        path = conn.exec_driver_sql("PRAGMA database_list").first()[2]
    return Path(path).read_bytes().count(needle.encode())


check("seeded: the member's text and token are in the file", in_file(MARK) >= 50 and in_file(TOKEN) >= 1)

for uid in (GUEST, OTHER):
    ka._breadth[ka._breadth_key(uid, "movie")] = {"genre:drama"}
with connection.get_db_session() as db:
    member_wipe.wipe_member(db, GUEST)
    db.commit()

check("the deleted rows' text is gone from the file, not just unlinked", in_file(MARK) == 0, in_file(MARK))
check("...the server token too", in_file(TOKEN) == 0, in_file(TOKEN))
check("another member's rows stay", in_file(KEPT) >= 50, in_file(KEPT))
check("the taste follow-up's play marks are gone, another member's stay",
      get_state(dc._MARKS_KEY.format(GUEST)) is None and get_state(dc._MARKS_KEY.format(OTHER)) is not None,
      get_state(dc._MARKS_KEY.format(GUEST)))

asyncio.run(ka.store_breadth(GUEST, "movie"))
check("the reasons found too broad are not written back from memory, another member's stay",
      get_state(ka._breadth_key(GUEST, "movie")) is None and ka._too_broad(OTHER, "movie") == {"genre:drama"},
      get_state(ka._breadth_key(GUEST, "movie")))

check.done()
