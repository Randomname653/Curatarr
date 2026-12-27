"""A deletion talk's line on the day the title came into the library: there
for an owner who asks, with the note that it argues nothing.

    python tests/test_library_date_line.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

conn = app_db()

import asyncio  # noqa: E402
from datetime import datetime  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from src.database.models import LibraryItem  # noqa: E402
from src.services import chat_discuss as cd  # noqa: E402

with conn.get_db_session() as db:
    for key, kind, tmdb, tvdb, added, gone in [
        ("1", "show", 11, 101, datetime(2025, 3, 9), None),
        ("2", "movie", 11, None, datetime(2024, 5, 9), None),
        ("3", "movie", 21, None, None, None),
        ("4", "movie", 31, None, datetime(2024, 5, 9), datetime(2030, 1, 1)),
    ]:
        db.add(LibraryItem(plex_rating_key=key, media_type=kind, title="Title A",
                           tmdb_id=tmdb, tvdb_id=tvdb, added_at=added, gone_at=gone))
    db.commit()


def _day(category, tmdb_id=None, tvdb_id=None):
    p = SimpleNamespace(title="Title A", category=category, tmdb_id=tmdb_id, tvdb_id=tvdb_id)
    line = next((ln for ln in asyncio.run(cd._stored_title_lines(p)).splitlines()
                 if ln.startswith("ADDED TO THE LIBRARY: ")), "")
    if line:
        check("the line is for a question only and argues nothing",
              "Only for a question about it" in line and "nothing for or against" in line, line)
    return line.partition(": ")[2].partition(".")[0]


check.table("the day the title was added", [
    ("a series by either id", ("show", None, 101), "9 Mar 2025"),
    ("a series and a film may share a TMDB id", ("show", 11, 101), "9 Mar 2025"),
    ("...the film has its own day", ("movie", 11), "9 May 2024"),
    ("no day on record", ("movie", 21), ""),
    ("the entry left the library", ("movie", 31), ""),
    ("no id at all", ("movie",), ""),
    ("music", ("music", 11), ""),
], lambda a: _day(*a))

check.done()
