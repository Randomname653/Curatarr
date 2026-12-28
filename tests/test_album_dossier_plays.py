"""Whose plays the album dossier of a chat tells, and that a chat finds the
album without Lidarr: the app's own database and a Plex music index.

    python tests/test_album_dossier_plays.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import pathlib
import tempfile
from datetime import datetime

from src.config import settings
from src.database.models import User, WatchHistoryEntry as W
from src.services import album_dossier, lyrics, soulsync_client

connection = app_db()
settings.LIDARR_URL = settings.LIDARR_API_KEY = settings.LASTFM_API_KEY = None
lyrics.LYRICS_DB_PATH = lyrics.PLEX_MUSIC_DB_PATH = pathlib.Path(tempfile.mkdtemp()) / "index.db"


async def nothing(*args, **kwargs):
    return None


soulsync_client.album_info = nothing

OWNER, MEMBER, QUIET = 1, 2, 3
PLAYS = [(OWNER, "Song One", 2), (MEMBER, "Song Two", 5), (MEMBER, "Song One", 1)]
with connection.get_db_session() as db:
    for uid in (OWNER, MEMBER, QUIET):
        db.add(User(id=uid, plex_user_id=str(uid), plex_username=f"User {uid}", is_admin=uid == OWNER))
    db.flush()
    for uid, song, n in PLAYS:
        for i in range(n):
            db.add(W(user_id=uid, plex_user_id=str(uid), plex_item_id=song, title=song, series_title="Artist A",
                     media_type="music", viewed_at=datetime(2026, 3, i + 1), completed=True))
    db.commit()


def track(key, album, title):
    return {"ratingKey": key, "grandparentRatingKey": "a1", "parentRatingKey": "al-" + album,
            "grandparentTitle": "Artist A", "parentTitle": album, "parentYear": 2001, "title": title,
            "duration": 1, "addedAt": 1700000000, "Media": [{"Part": [{"size": 1000, "Stream": []}]}]}


async def tracks(section):
    return [track("1", "Opus One", "Song One"), track("2", "Opus One", "Song Two"),
            track("3", "Opus Two", "Song Three")]


async def artists(section):
    return [{"ratingKey": "a1", "title": "Artist A", "addedAt": 1690000000}]


asyncio.run(lyrics.sync_lyrics([("1", "Music")], tracks, nothing, list_artists=artists,
                               db_path=lyrics.LYRICS_DB_PATH))


def told(user_id, message="Is Opus One any good?", artist="Artist A"):
    """(the block, its lines about plays) in the chat of ``user_id``."""
    text = asyncio.run(album_dossier.named_album_block(user_id, artist, message, owner=user_id == OWNER))
    return text, [x for x in text.splitlines() if "plays" in x.lower()]


text, _ = told(MEMBER)
check("without Lidarr the named album's dossier comes from the Plex index",
      "[ALBUM DOSSIER] 'Opus One' by Artist A (2001)" in text, text)
check("no album named: nothing", told(MEMBER, "Is this artist any good?")[0] == "")
check("an artist Plex does not have: nothing", told(MEMBER, artist="Artist Z")[0] == "")

for name, uid, want in (
        ("a member reads their own plays only", MEMBER,
         ["User's plays: 2/2 tracks played, 6 plays — top: Song Two (5), Song One (1)"]),
        ("a member who never played it is told so, and nothing about the others", QUIET,
         ["User's plays: NONE of the 2 tracks appear in their listening history"]),
        ("the owner reads their own plays, and the other members' as such", OWNER,
         ["User's plays: 1/2 tracks played, 2 plays — top: Song One (2)",
          "Other members' plays: 6 plays of 2/2 tracks"])):
    got = told(uid)[1]
    check(name, got == want, got)
got = told(OWNER, "And Opus Two?")[1]
check("an album nobody played: no line about other members",
      got == ["User's plays: NONE of the 1 tracks appear in their listening history"], got)

check.done()
