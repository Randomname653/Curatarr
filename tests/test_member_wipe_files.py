"""Delete data also deletes the member's uploaded history files.

An imported Spotify or Netflix file stays in ``data/imports/*/imported/``
after the import, and docs/PRIVACY.md says Delete data removes everything
Curatarr stored about the member. Each import now keeps its files in a
folder per member, a Netflix export that holds several profiles split into
one copy per member, and the wipe removes the member's folders.

    python tests/test_member_wipe_files.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import csv
import json
import sqlite3
import tempfile
from pathlib import Path

connection = app_db()
from src.database.models import User  # noqa: E402
from src.routers import users as users_router  # noqa: E402
from src.services import netflix_import as ni  # noqa: E402
from src.services import score_log  # noqa: E402
from src.services import spotify_import as si  # noqa: E402

get_db_session = connection.get_db_session
tmp = Path(tempfile.mkdtemp())
si.IMPORT_DIR = tmp / "spotify"
ni.IMPORT_DIR = tmp / "netflix"

with get_db_session() as db:
    admin = User(plex_user_id="p-admin", plex_username="Admin", is_admin=True, is_active=True)
    guest = User(plex_user_id="p-guest", plex_username="Guest", is_active=True)
    other = User(plex_user_id="p-other", plex_username="Person PB", is_active=True)
    db.add_all([admin, guest, other])
    db.commit()
    ADMIN, GUEST, OTHER = admin.id, guest.id, other.id


def spotify_file(track):
    return json.dumps([{"ts": "2026-10-01T20:00:00Z", "ms_played": 200_000, "reason_end": "trackdone",
                        "master_metadata_track_name": track,
                        "master_metadata_album_artist_name": "Artist Q"}]).encode()


# Both members' exports carry the same file name, as Spotify names them.
for uid, track in ((GUEST, "Song G"), (OTHER, "Song O")):
    si.save_upload("Streaming_History_Audio_2026.json", spotify_file(track))
    stats = si.run_import(uid)
    check(f"spotify import for user {uid}", stats.get("imported") == 1, stats)
check("each Spotify import keeps its file in the member's own folder",
      {p.relative_to(si.IMPORT_DIR / "imported").as_posix() for p in si.imported_files()}
      == {f"{GUEST}/Streaming_History_Audio_2026.json", f"{OTHER}/Streaming_History_Audio_2026.json"})

FULL = """Profile Name,Start Time,Duration,Attributes,Title,Supplemental Video Type,Device Type,Bookmark,Latest Bookmark,Country
Guest,2026-10-10 20:00:00,00:50:00,,Film G,,Smart TV,00:50:00,00:50:00,DE (Germany)
Person PB,2026-10-11 20:00:00,00:50:00,,Film O,,iPhone,00:50:00,00:50:00,DE (Germany)
Visitor,2026-10-12 20:00:00,00:50:00,,Film V,,Laptop,00:50:00,00:50:00,DE (Germany)
"""
ni.save_upload("ViewingActivity.csv", FULL.encode())


async def no_find(kind, name):
    return None


def stored_titles(folder: Path) -> set:
    """The titles in every stored history file under ``folder``, parsed."""
    titles = set()
    for p in folder.rglob("*.csv"):
        with p.open(encoding="utf-8", newline="") as fh:
            titles |= {r["Title"] for r in csv.DictReader(fh)}
    for p in folder.rglob("*.json"):
        with p.open(encoding="utf-8") as fh:
            titles |= {e["master_metadata_track_name"] for e in json.load(fh)}
    return titles


stats = asyncio.run(ni.run_import({"Guest": GUEST, "Person PB": OTHER}, find=no_find))
check("netflix import of two profiles", stats.get("imported") == 2, stats)
nf_done = ni.IMPORT_DIR / "imported"
check("a full Netflix export is kept as one copy per member, with only their rows",
      stored_titles(nf_done / str(GUEST)) == {"Film G"} and stored_titles(nf_done / str(OTHER)) == {"Film O"})
check("...and a copy still reads as a Netflix export",
      [f["profiles"] for f in ni.pending_files(nf_done / str(OTHER))] == [{"Person PB": 1}])
check("rows of a profile nobody was assigned to are not kept", "Film V" not in stored_titles(nf_done))

with get_db_session() as db:
    res = users_router.delete_user_data(GUEST, db.get(User, ADMIN), db)
check("Delete data says how many files went", res["deleted"].get("import_files") == 2, res)
left = {p.relative_to(tmp).as_posix() for p in tmp.rglob("*") if p.is_file()}
check("nothing of Guest's histories is left in any stored file",
      not stored_titles(tmp) & {"Song G", "Film G"}, stored_titles(tmp))
check("Person PB's files stay",
      f"spotify/imported/{OTHER}/Streaming_History_Audio_2026.json" in left
      and any(p.startswith(f"netflix/imported/{OTHER}/") for p in left), left)

with get_db_session() as db:
    res = users_router.delete_user_data(GUEST, db.get(User, ADMIN), db)
check("running it again is harmless", res["ok"] and "import_files" not in res["deleted"], res)

# A score log that cannot be read: Delete data reports it, but only after the files are gone.
si.save_upload("Streaming_History_Audio_2026.json", spotify_file("Song O2"))
si.run_import(OTHER)
score_log.LOG_PATH = tmp / "score_log.db"
score_log.LOG_PATH.write_bytes(b"not a database " * 100)
with get_db_session() as db:
    try:
        users_router.delete_user_data(OTHER, db.get(User, ADMIN), db)
        failed = False
    except sqlite3.DatabaseError:
        failed = True
check("an unreadable score log is not passed over in silence", failed)
check("...and the member's files are gone all the same", not stored_titles(tmp), stored_titles(tmp))

check.done()
