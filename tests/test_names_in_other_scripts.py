"""Names without a Latin letter keep an identity of their own
(services/name_script).

The name keys kept only a-z and 0-9, so a Cyrillic, Japanese or symbol-only
name became "". A MusicBrainz id was then "another artist's" even under the
identical name and was dropped from the plays, and two such titles counted
as the same one. All names here are made up.

    python tests/test_names_in_other_scripts.py
"""
from _harness import TMP, app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime
from types import SimpleNamespace as NS

import httpx

app_db()

from src.database.connection import get_db_session  # noqa: E402
from src.database.models import User, WatchHistoryEntry as W  # noqa: E402
from src.services import artist_ids, chat_discuss, lyrics, music_metadata as mm  # noqa: E402
from src.services.plex_watchlist import pick_discover_match  # noqa: E402
from src.services.shoko_sync import CurrentCopies  # noqa: E402

CYR, CYR2, JAP, SYM = "Пример Один", "Пример Два", "例の楽団。", "$¥$"
NAMES = {"cyr": [CYR], "cyr2": [CYR2], "jap": ["例の楽団", "Rei no Gakudan"], "sym": [SYM], "lat": ["Artist A"]}
real_names = mm.artist_names


async def _names(mbid):
    return NAMES.get(mbid, [])


mm.artist_names = _names
fits = lambda n, i: asyncio.run(mm.mbid_fits(n, i))  # noqa: E731

# ── MusicBrainz ─────────────────────────────────────────────────────────────
check("an id goes by the identical Cyrillic name", fits(CYR, "cyr") is True)
check("...in other case too", fits(CYR.upper(), "cyr") is True)
check("...and not by another Cyrillic name", fits(CYR, "cyr2") is False)
check("a Japanese name matches without its full stop", fits(JAP, "jap") is True)
check("a name of symbols only matches itself", fits(SYM, "sym") is True)
check("...and nothing else", fits(SYM, "cyr") is False and fits("!!!", "sym") is False)
check("Latin names fold as before", mm._fold("Àrtist-A!") == "artist a" and fits("artist a", "lat") is True)
check("a number is not all that is left of a name", mm._fold("Пример 2") != mm._fold("例 2")
      and mm._fold("1234") == "1234")
check("a mixed name keeps its Latin key", mm._fold("Artist A (例)") == "artist a")
check("a blank name fits nothing", fits(" ", "cyr") is False and mm._fold(" ") == "")
hits = [{"id": "cyr", "name": CYR, "aliases": []}, {"id": "cyr2", "name": CYR2, "aliases": []}]
check("the name search takes the one hit of that name", (mm.mb_pick_artist(hits, CYR) or {}).get("id") == "cyr")

lyrics.plex_artists = lambda: [{"name": CYR2, "mbid": "cyr2"}]
check("the library's id of another such artist is not handed out", artist_ids.library_mbids([CYR, JAP]) == {})
check("...its own is", artist_ids.library_mbids([CYR2.lower()]) == {CYR2.lower(): "cyr2"})
check("two such names under one id are checked apart",
      artist_ids._checked_key(CYR, "x") != artist_ids._checked_key(CYR2, "x"))

with get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="jane", is_admin=True, is_active=True))
    db.flush()
    for name, mbid in ((CYR, "cyr"), (JAP, "jap"), (SYM, "sym"), ("Artist B", "cyr2")):
        db.add(W(user_id=1, plex_user_id="1", plex_item_id=f"sp:{mbid}", media_type="music", title="song",
                 series_title=name, artist_mbid=mbid, genres="", source="spotify", viewed_at=datetime(2026, 11, 2)))
    db.commit()


async def _no_genres(name, mbid):
    return ""


artist_ids._genres = _no_genres
mm._cache_get = lambda k: None
mm._cache_set = lambda k, v, days: None
res = asyncio.run(artist_ids.repair(1, budget=10))
with get_db_session() as db:
    left = dict(db.query(W.series_title, W.artist_mbid).all())
check("the repair keeps the right ids and still drops a wrong one",
      left == {CYR: "cyr", JAP: "jap", SYM: "sym", "Artist B": None} and res["dropped"] == 1, left)

# ── the Plex watchlist ──────────────────────────────────────────────────────
other = [{"title": "見本の映画", "year": 1990, "type": "movie"}]
check("another film in another script is not the match",
      pick_discover_match(other, "Пример Фильма", 2001, "movie") is None)
check("...the same one is", pick_discover_match(other, "見本の映画", 1990, "movie") == other[0])


# ── Shoko: the current copy of an episode ───────────────────────────────────
class _Server:
    async def libraries(self):
        return [NS(kind="show")]

    async def items(self, lib, kinds=()):
        for key, title in (("s1", "見本シリーズ"), ("s2", "別の作品")):
            yield NS(title=title, key=key)

    async def children(self, key):
        if key.startswith("s"):
            return [NS(kind="season", season_number=1, key=f"e{key}")]
        return [NS(kind="episode", episode_number=1, episode_number_end=None, key=key)]


got = asyncio.run(CurrentCopies(_Server()).episodes("見本シリーズ", 1, 1))
check("only the played series' episode is found", [e.key for e in got] == ["es1"], [e.key for e in got])

# ── the discussion's library check ──────────────────────────────────────────
lib = {chat_discuss._title_key(t) for t in ("見本の映画", "Film A")}
check("a relation in another script is in the library only when it is",
      chat_discuss._title_key("Пример Фильма") not in lib and chat_discuss._title_key("見本の映画") in lib)
check("...a Latin one as before", chat_discuss._title_key("Film  A!") in lib)

# ── music facts: artists and albums by name ─────────────────────────────────
from src.services import (album_dossier, credits_index, discogs_offline, episode_context,  # noqa: E402
                          keep_aspects, listenbrainz, soulsync_client as ss, title_actions)
from src.services.chat_entity import _norm_for_match  # noqa: E402

albums = [{"title": "Пример Альбома"}, {"title": "見本アルバム"}, {"title": "Album A"}]
check("an album in another script is found by its own title only",
      album_dossier.find_album(albums, "見本アルバム") is albums[1]
      and album_dossier.find_album(albums, "別のアルバム") is None)
con = lyrics._connect(TMP / "names_lyrics.db")
con.executemany("INSERT INTO plex_artists (artist_key, name, tracks, updated_at) VALUES (?,?,5,'x')",
                [("1", CYR), ("2", JAP)])
con.commit()
con.close()
look = lambda n: (lyrics.plex_artist_lookup(name=n, db_path=TMP / "names_lyrics.db") or {}).get("artist_key")  # noqa: E731
check("the music index gives such an artist, not another one", look(JAP.strip("。")) == "2" and look(CYR2) is None)

for what, fold in (("Lidarr / album", album_dossier._norm), ("lyrics", lyrics._norm),
                   ("ListenBrainz", listenbrainz.norm_album_title), ("Sonarr series", episode_context._norm),
                   ("Discogs", discogs_offline._norm), ("SoulSync", ss.norm_name),
                   ("credits", credits_index.name_key), ("keep reasons", keep_aspects.key)):
    check(f"{what}: two names in other scripts differ, each has a key, Latin ones as before",
          fold(CYR) and fold(JAP) and fold(CYR) != fold(CYR2) and fold(CYR) == fold(CYR.upper())
          and fold("Artist-A!") == "artist a" and fold("") == "", (fold(CYR), fold(CYR2)))
check("Discogs: the number behind a namesake still goes", discogs_offline._norm(CYR + " (2)") == discogs_offline._norm(CYR))
check("SoulSync answers are cached per artist", ss._artist_key(CYR) != ss._artist_key(JAP))


async def _listed(name):
    entries = {"entries": [{"id": 7, "name": CYR}]}
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=entries)),
                                 base_url="http://soulsync.test") as c:
        return (await ss._banned_artist_id(c, name))[0]
ss._root = lambda: "http://soulsync.test"
check("an artist on SoulSync's blocklist does not stand in for another",
      asyncio.run(_listed(CYR)) == 7 and asyncio.run(_listed(JAP)) is None)

# ── the buttons under a chat reply ──────────────────────────────────────────
index = [(_norm_for_match(t), t, "movie") for t in ("見本の映画", "Fílm É", "Film A")]
check("a bold title in another script or with accents gets its buttons",
      title_actions.match(["見本の映画", "Fílm É", "Film A", "別の映画"], index)
      == [(t, "movie") for t in ("見本の映画", "Fílm É", "Film A")], title_actions.match(["見本の映画", "Fílm É"], index))

check.done()
