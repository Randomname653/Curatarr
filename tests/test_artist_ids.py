"""Which MusicBrainz artist a played name is (services/artist_ids,
music_metadata.mb_pick_artist / mbid_fits).

An artist chapter could show another band's picture: the plays carried the
MusicBrainz id of a namesake, because the name search had taken the first
artist of that name. Some ids the media server has disagreed with the
played name - an author under a rapper, a tribute band under the artist. Now:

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
three = [{"id": "es", "name": "Artist DM", "aliases": []},
         {"id": "ee", "name": "ARTIST DM", "aliases": []},
         {"id": "gb", "name": "artist dm", "aliases": []},
         {"id": "de", "name": "Mr. Artist DM", "aliases": [{"name": "Mr Artist DM"}]}]
check("three artists of the same name: none is guessed", mm.mb_pick_artist(three, "Artist DM") is None)
check("one of that name: it is taken", mm.mb_pick_artist(three[:1] + three[3:], "Artist DM")["id"] == "es")
check("a name only as an alias, once: taken (a renamed artist)",
      mm.mb_pick_artist([{"id": "ye", "name": "Artist NK", "aliases": [{"name": "Artist KE"}]}], "Artist KE")["id"] == "ye")
check("an artist's own name beats another's alias of it",
      mm.mb_pick_artist([{"id": "tb", "name": "Tribute to Artist EE", "aliases": [{"name": "Artist EE"}]},
                         {"id": "k", "name": "Artist EE", "aliases": []}], "Artist EE")["id"] == "k")
check("a rejected id is not counted as a namesake",
      mm.mb_pick_artist(three[:2], "Artist DM", rejected={"ee"})["id"] == "es")

# ── does an id go by the name? ──────────────────────────────────────────────
NAMES = {"lib-ok": ["Artist EE"], "lib-renamed": ["Artist NK", "Artist NK", "Artist EE Old"], "author": ["Person AY", "Artist EE, Person NG"],
         "lib-wrong": ["Other DJ"], "gone": [], "away": None}
calls: list = []


async def fake_names(mbid):
    calls.append(mbid)
    return NAMES.get(mbid, [])


mm.artist_names = fake_names
fits = lambda n, i: asyncio.run(mm.mbid_fits(n, i))  # noqa: E731
check("an id goes by the name when its name matches", fits("Artist EE", "lib-ok") is True)
check("...or one of its aliases (a renamed artist)", fits("Artist EE Old", "lib-renamed") is True)
check("an author of a similar name does not", fits("Artist EE", "author") is False)
check("an id MusicBrainz does not have does not", fits("Artist EE", "gone") is False)
check("MusicBrainz away: unknown, not a no", fits("Artist EE", "away") is None)

# ── the repair, on a member's plays ─────────────────────────────────────────
with get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="jane", is_admin=True, is_active=True))
    db.flush()
    rows = [("Artist EE", "author", "literary,crime", 40), ("Artist DM", "artist dm-own", "", 30),
            ("Artist GE", "lib-ok", "rock", 20), ("Artist DB", "away", "", 10), ("Artist FV", None, "", 5)]
    for name, mbid, genres, n in rows:
        for i in range(n):
            db.add(W(user_id=1, plex_user_id="1", plex_item_id=f"sp:{name}:{i}", media_type="music", title=f"{name} song {i % 3}",
                     series_title=name, artist_mbid=mbid, genres=genres, source="spotify",
                     viewed_at=datetime(2026, 11, 1 + i % 28)))
    db.commit()

LIB = {"Artist EE": "lib-ok", "Artist DM": "lib-wrong", "Artist GE": "lib-ok", "Artist FV": "lib-renamed"}
artist_ids.library_mbids = lambda names: {n: LIB[n] for n in names if n in LIB}
NAMES.update({"lib-ok": ["Artist EE", "Artist GE"], "lib-renamed": ["Artist FV"], "artist dm-own": ["Artist DM"]})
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
      ids("Artist EE") == {("lib-ok", "metalcore")})
check("a library id MusicBrainz knows by another name is not taken; the plays' own id is checked and kept",
      ids("Artist DM") == {("artist dm-own", "")} and res["fixed"] == 2)
check("an id that already is the library's is left as it is", ids("Artist GE") == {("lib-ok", "rock")})
check("a name without an id gets the library's when it fits", ids("Artist FV") == {("lib-renamed", "")})
check("MusicBrainz away for one name: that name waits, the run goes on",
      ids("Artist DB") == {("away", "")} and res["checked"] == 5)
calls.clear()
again = asyncio.run(artist_ids.repair(1, budget=10))
check("a name and id once checked are not asked again", "author" not in calls and again["fixed"] == 0)

# an id that is plainly another artist, with no library id: dropped
with get_db_session() as db:
    for i in range(6):
        db.add(W(user_id=1, plex_user_id="1", plex_item_id=f"sp:p:{i}", media_type="music", title=f"x{i}", series_title="Artist HZ",
                 artist_mbid="author", genres="literary,crime", source="spotify", viewed_at=datetime(2026, 11, 2)))
    db.commit()
asyncio.run(artist_ids.repair(1, budget=10))
check("an id MusicBrainz does not know by the name is dropped, with its genres, for the name search to redo",
      ids("Artist HZ") == {(None, "")})

check("the budget holds: a run asks MusicBrainz at most that many times",
      asyncio.run(artist_ids.repair(1, budget=0))["checked"] == 0)

check.done()
