"""Spotify plays an earlier import stored without their details.

Earlier imports kept no album, listening time, end reason or skips. The
one-time re-read fills them from the files in ``imported/`` - but where
those files are gone it used to mark itself done having read nothing, and
a re-uploaded export only counted the stored plays as duplicates. Now the
re-read stays open without files, and uploading the export again fills
the stored plays in and brings the skips.

    python tests/test_spotify_refill.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import tempfile
from datetime import datetime
from pathlib import Path

connection = app_db()
from src.database.models import MusicSkip, User, WatchHistoryEntry as W  # noqa: E402
from src.services import spotify_import as si  # noqa: E402
from src.services.app_state import get_state  # noqa: E402

get_db_session = connection.get_db_session
si.IMPORT_DIR = Path(tempfile.mkdtemp()) / "spotify"

with get_db_session() as db:
    u = User(plex_user_id="p-1", plex_username="Owner", is_admin=True, is_active=True)
    db.add(u)
    db.commit()
    UID = u.id
    # two plays as an old import stored them: no album, no end reason
    for ts, track in (("2026-03-01T20:00:00", "Song A"), ("2026-03-01T20:05:00", "Song B")):
        db.add(W(user_id=UID, plex_user_id="p-1", plex_item_id="spotify:track:" + track[-1],
                 spotify_uri="spotify:track:" + track[-1], title=track, series_title="Artist A",
                 media_type="music", viewed_at=datetime.fromisoformat(ts), source="spotify",
                 completed=True))
    db.commit()

# ── the re-read without files ────────────────────────────────────────────────
check("the re-read with no files to read does not call itself done",
      asyncio.run(si.reread_imported()) is True and get_state(si.REREAD_KEY) != "1")

# ── the export uploaded again ────────────────────────────────────────────────
EXPORT = [
    {"ts": "2026-03-01T20:00:00Z", "ms_played": 200_000, "reason_end": "trackdone",
     "master_metadata_track_name": "Song A", "master_metadata_album_artist_name": "Artist A",
     "master_metadata_album_album_name": "Album A", "spotify_track_uri": "spotify:track:A",
     "platform": "android", "shuffle": False},
    {"ts": "2026-03-01T20:05:00Z", "ms_played": 90_000, "reason_end": "fwdbtn", "skipped": True,
     "master_metadata_track_name": "Song B", "master_metadata_album_artist_name": "Artist A",
     "master_metadata_album_album_name": "Album A", "spotify_track_uri": "spotify:track:B",
     "platform": "android", "shuffle": True},
    {"ts": "2026-03-01T20:07:00Z", "ms_played": 4_000, "reason_end": "fwdbtn", "skipped": True,
     "master_metadata_track_name": "Song C", "master_metadata_album_artist_name": "Artist A",
     "spotify_track_uri": "spotify:track:C"},
    {"ts": "2026-03-02T20:00:00Z", "ms_played": 180_000, "reason_end": "trackdone",
     "master_metadata_track_name": "Song D", "master_metadata_album_artist_name": "Artist A",
     "master_metadata_album_album_name": "Album A", "spotify_track_uri": "spotify:track:D"},
]
si.save_upload("Streaming_History_Audio_2026.json", json.dumps(EXPORT).encode())
stats = si.run_import(UID)
check("the new play is imported, the two stored ones are filled, the skip comes in",
      (stats["imported"], stats["filled"], stats["duplicates"], stats["skips"]) == (1, 2, 2, 1), stats)

with get_db_session() as db:
    rows = {r.title: (r.album, r.listened_ms, r.reason_end, r.platform, r.shuffle, r.completed)
            for r in db.query(W).filter(W.user_id == UID).all()}
    skips = db.query(MusicSkip).filter(MusicSkip.user_id == UID).count()
check("a stored play now carries album, listening time, end reason, platform and shuffle",
      rows["Song B"][:5] == ("Album A", 90_000, "fwdbtn", "android", True), rows.get("Song B"))
check("filling leaves the play itself as it was (no second row, completion untouched)",
      len(rows) == 3 and rows["Song A"][5] is True)
check("the skip is in music_skips", skips == 1)

# ── uploading it a third time changes nothing ────────────────────────────────
si.save_upload("Streaming_History_Audio_2026.json", json.dumps(EXPORT).encode())
again = si.run_import(UID)
check("a filled play is not filled again, nothing is imported twice",
      (again["imported"], again["filled"], again["skips"]) == (0, 0, 0), again)

# ── the re-read with the files back ──────────────────────────────────────────
check("with files in imported/ the re-read runs and then calls itself done",
      asyncio.run(si.reread_imported()) is True and get_state(si.REREAD_KEY) == "1")

check.done()
