"""A deletion talk's line on other library entries with the proposal's title:
the curator reads it instead of claiming a search it cannot run.

    python tests/test_same_title_in_library.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

conn = app_db()

import asyncio  # noqa: E402
from datetime import datetime  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from src.database.models import LibraryItem  # noqa: E402
from src.services import chat_discuss as cd  # noqa: E402


def _line(title, category, **ids):
    p = SimpleNamespace(title=title, category=category,
                        tmdb_id=ids.get("tmdb_id"), tvdb_id=ids.get("tvdb_id"))
    return asyncio.run(cd._stored_title_lines(p))


check("an empty library record says nothing", "SAME TITLE" not in _line("Series A", "show", tvdb_id=1))

with conn.get_db_session() as db:
    for key, kind, title, tmdb, tvdb, gone in [
        ("1", "show", "Series A (2017)", 11, 101, None),
        ("2", "anime", "Series A", 12, 102, None),
        ("3", "anime", "Series A Second Stage", 13, 103, None),
        ("4", "movie", "Film B", 21, None, None),
        ("5", "movie", "Film B", 22, None, None),
        ("6", "show", "Series C", 31, 301, None),
        ("7", "anime", "Series C", 32, 302, datetime(2030, 1, 1)),
        ("8", "anime", "Film B", 21, 401, None),
    ]:
        db.add(LibraryItem(plex_rating_key=key, media_type=kind, title=title,
                           tmdb_id=tmdb, tvdb_id=tvdb, gone_at=gone))
    db.commit()

line = _line("Series A (2017)", "show", tmdb_id=11, tvdb_id=101)
check("the anime of the same name is named, a longer title is not",
      "Series A [anime]" in line and "Second Stage" not in line)
check("the proposal's own entry is not listed", "[show]" not in line)
check("...also when only one of its ids is known",
      "[show]" not in _line("Series A (2017)", "show", tvdb_id=101))
check("another film with the same name is named once; a film id says nothing about a series",
      "Film B [anime], Film B [movie]" in _line("Film B", "movie", tmdb_id=21))
line = _line("Series C", "show", tvdb_id=301)
check("an entry that left the library does not count: none is stated plainly",
      "none" in line and "[anime]" not in line)
check("the line says who looked", "you cannot search the library yourself" in line)

def _listing(*items):
    async def get(category=None):
        return list(items)
    return get


saved = cd.fetch_arr_candidates
cd.fetch_arr_candidates = _listing(
    {"category": "movie", "tmdb_id": 21, "year": 1997}, {"category": "movie", "tmdb_id": 22, "year": 1962},
    {"category": "anime", "tmdb_id": 21, "tvdb_id": 401, "year": 2011})
line = _line("Film B", "movie", tmdb_id=21)
check("each namesake is named with its year, so two versions can be told apart",
      "Film B (1962) [movie]" in line and "Film B (2011) [anime]" in line and "1997" not in line, line)


async def _down(category=None):
    raise OSError("fake outage")


cd.fetch_arr_candidates = _down
line = _line("Film B", "movie", tmdb_id=21)
check("without the arr listing the namesakes are still named", "Film B [movie]" in line, line)
cd.fetch_arr_candidates = saved
check("music has no such line", "SAME TITLE" not in _line("Series A", "music"))

check.done()
