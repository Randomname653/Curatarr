"""Which MusicBrainz artist a played name is (services/artist_ids,
music_metadata.mb_pick_artist / mbid_fits).

2026-12-01: an artist chapter in the owner's Wrap-Up showed another band's
picture. The plays carried a German dance trio's MusicBrainz id: the name
search had taken the first artist of that name. 148 of 3,638 artists the
media server has an id for disagreed with it - an author under a rapper, a
tribute band under the artist. Now:

* the name search does not guess between namesakes;
* the library's own id wins where MusicBrainz knows it by the played name;
* an id MusicBrainz does not know by that name is dropped;
* the genres the wrong id brought go with it.

All names here are made up.

    python tests/test_artist_ids.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime

app_db()

from src.database.connection import get_db_session  # noqa: E402
from src.database.models import User, WatchHistoryEntry as W  # noqa: E402
from src.services import artist_ids, music_metadata as mm  # noqa: E402

# ── the name search: no guess between namesakes ─────────────────────────────
three = [{"id": "es", "name": "Lanterna", "aliases": []},
         {"id": "ee", "name": "LANTERNA", "aliases": []},
         {"id": "gb", "name": "lanterna", "aliases": []},
         {"id": "de", "name": "Mr. Lanterna", "aliases": [{"name": "Mr Lanterna"}]}]
check("three artists of the same name: none is guessed", mm.mb_pick_artist(three, "Lanterna") is None)
check("one of that name: it is taken", mm.mb_pick_artist(three[:1] + three[3:], "Lanterna")["id"] == "es")
check("a name only as an alias, once: taken (a renamed artist)",
      mm.mb_pick_artist([{"id": "ye", "name": "Quill", "aliases": [{"name": "Old Quill Name"}]}], "Old Quill Name")["id"] == "ye")
check("an artist's own name beats another's alias of it",
      mm.mb_pick_artist([{"id": "tb", "name": "Tribute to Kestrel", "aliases": [{"name": "Kestrel"}]},
                         {"id": "k", "name": "Kestrel", "aliases": []}], "Kestrel")["id"] == "k")
check("a rejected id is not counted as a namesake",
      mm.mb_pick_artist(three[:2], "Lanterna", rejected={"ee"})["id"] == "es")

# ── does an id go by the name? ──────────────────────────────────────────────
NAMES = {"lib-ok": ["Kestrel"], "lib-renamed": ["Quill", "Quill", "Kestrel Old"], "author": ["Paul Kestrel", "Kestrel, Paul"],
         "lib-wrong": ["Other DJ"], "gone": [], "away": None}
calls: list = []


async def fake_names(mbid):
    calls.append(mbid)
    return NAMES.get(mbid, [])


mm.artist_names = fake_names
fits = lambda n, i: asyncio.run(mm.mbid_fits(n, i))  # noqa: E731
check("an id goes by the name when its name matches", fits("Kestrel", "lib-ok") is True)
check("...or one of its aliases (a renamed artist)", fits("Kestrel Old", "lib-renamed") is True)
check("an author of a similar name does not", fits("Kestrel", "author") is False)
check("an id MusicBrainz does not have does not", fits("Kestrel", "gone") is False)
check("MusicBrainz away: unknown, not a no", fits("Kestrel", "away") is None)

# ── the repair, on a member's plays ─────────────────────────────────────────
with get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="jane", is_admin=True, is_active=True))
    db.flush()
    rows = [("Kestrel", "author", "literary,crime", 40), ("Lanterna", "lanterna-own", "", 30),
            ("Halyard", "lib-ok", "rock", 20), ("Tidewater", "away", "", 10), ("Fogbank", None, "", 5)]
    for name, mbid, genres, n in rows:
        for i in range(n):
            db.add(W(user_id=1, plex_user_id="1", plex_item_id=f"sp:{name}:{i}", media_type="music", title=f"{name} song {i % 3}",
                     series_title=name, artist_mbid=mbid, genres=genres, source="spotify",
                     viewed_at=datetime(2026, 11, 1 + i % 28)))
    db.commit()

LIB = {"Kestrel": "lib-ok", "Lanterna": "lib-wrong", "Halyard": "lib-ok", "Fogbank": "lib-renamed"}
artist_ids.library_mbids = lambda names: {n: LIB[n] for n in names if n in LIB}
NAMES.update({"lib-ok": ["Kestrel", "Halyard"], "lib-renamed": ["Fogbank"], "lanterna-own": ["Lanterna"]})
GENRES = {"author": "literary,crime", "lib-ok": "metalcore", "lib-wrong": "", "lib-renamed": "trance"}


async def fake_genres(name, mbid):
    return GENRES.get(mbid, "") if mbid else ""


artist_ids._genres = fake_genres
cache: dict = {}
mm._cache_get = lambda k: {"response": cache[k]} if k in cache else None
mm._cache_set = lambda k, v, days: cache.__setitem__(k, v)


def ids(name):
    with get_db_session() as db:
        return {(m, g) for m, g in db.query(W.artist_mbid, W.genres).filter(W.series_title == name)}


res = asyncio.run(artist_ids.repair(1, budget=10))
check("the library's id replaces another artist's on every play, and the genres the wrong one brought",
      ids("Kestrel") == {("lib-ok", "metalcore")})
check("a library id MusicBrainz knows by another name is not taken; the plays' own id is checked and kept",
      ids("Lanterna") == {("lanterna-own", "")} and res["fixed"] == 2)
check("an id that already is the library's is left as it is", ids("Halyard") == {("lib-ok", "rock")})
check("a name without an id gets the library's when it fits", ids("Fogbank") == {("lib-renamed", "")})
check("MusicBrainz away for one name: that name waits, the run goes on",
      ids("Tidewater") == {("away", "")} and res["checked"] == 5)
calls.clear()
again = asyncio.run(artist_ids.repair(1, budget=10))
check("a name and id once checked are not asked again", "author" not in calls and again["fixed"] == 0)

# an id that is plainly another artist, with no library id: dropped
with get_db_session() as db:
    for i in range(6):
        db.add(W(user_id=1, plex_user_id="1", plex_item_id=f"sp:p:{i}", media_type="music", title=f"x{i}", series_title="Plover",
                 artist_mbid="author", genres="literary,crime", source="spotify", viewed_at=datetime(2026, 11, 2)))
    db.commit()
asyncio.run(artist_ids.repair(1, budget=10))
check("an id MusicBrainz does not know by the name is dropped, with its genres, for the name search to redo",
      ids("Plover") == {(None, "")})

check("the budget holds: a run asks MusicBrainz at most that many times",
      asyncio.run(artist_ids.repair(1, budget=0))["checked"] == 0)

check.done()
