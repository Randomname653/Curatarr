"""Plays from Plex libraries Curatarr has no category for
(services/orphan_repair, the Health item "orphan sections").

The check counts only plays Curatarr does not hold yet: a stored play of
the same title at the same stamp, an hour or two later (local time written
as UTC) or a song's length apart is the same play. A section the owner left
out stays out; one Plex still has is mapped like any library; one Plex no
longer has is read once, its plays without an item id matched through the
track index or the stored plays, the rest counted and left out. The Health
item goes with the repair, not a week later.

A temp app database, a fake Plex, a temp track index, invented titles only.

    python tests/test_orphan_sections.py
"""
from _harness import TMP, app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import sqlite3
from datetime import datetime

import httpx

from _checks import with_users

connection = app_db()
with_users(connection.engine, 1, 2)

import src.services.music_rekey as mr  # noqa: E402
import src.services.orphan_repair as orph  # noqa: E402
import src.services.plex_sync as ps  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.models import LibraryConfig, WatchHistoryEntry  # noqa: E402
from src.services import notifications as nf  # noqa: E402
from src.services.app_state import get_state, set_state  # noqa: E402

settings.PLEX_URL, settings.PLEX_TOKEN, settings.PLEX_AUTH_TOKEN = "http://plex.test", None, "t"

# ── the track index and what Curatarr already holds ─────────────────────────
index = TMP / "orphan_plex_music.db"
con = sqlite3.connect(index)
con.execute("create table track_lyrics (plex_rating_key text, artist text, title text, album text, "
            "duration_ms integer, album_year integer, gone integer not null default 0)")
con.executemany("insert into track_lyrics values (?,?,?,?,?,?,?)", [
    ("900011", "Quiet Engines", "Tin Kettles", "Harbour", 180_000, 2019, 0),
    ("900012", "Quiet Engines", "Tin Kettles", "Harbour (Live)", 260_000, 2022, 0),
])
con.commit()
con.close()
mr._index_path = lambda: index

T0 = int(datetime(2026, 3, 1, 20, 0).timestamp())


def utc(ts):
    return datetime.utcfromtimestamp(ts)


with connection.get_db_session() as db:
    db.add(LibraryConfig(plex_section_key="14", plex_section_title="Music",
                         plex_section_type="artist", media_category="music"))
    db.add_all([
        # written on a machine running Central European time: an hour later
        WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id="500001", title="Paper Moons",
                          series_title="Quiet Engines", media_type="music", viewed_at=utc(T0 + 3600)),
        WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id="700001", title="Ep One",
                          series_title="Harbour Lights", season=1, episode=1, media_type="show",
                          viewed_at=utc(T0 - 30 * 86400)),
        WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id="600001", title="Mild Weather",
                          media_type="movie", viewed_at=utc(T0 + 700)),
    ])
    db.commit()

HIST = [
    {"librarySectionID": 5, "type": "track", "title": "Paper Moons", "grandparentTitle": "Quiet Engines",
     "viewedAt": T0, "accountID": 1},                                         # held, an hour later
    {"librarySectionID": 5, "type": "track", "title": "Tin Kettles", "grandparentTitle": "Quiet Engines",
     "parentTitle": "Harbour (Live)", "viewedAt": T0 + 100, "accountID": 1},  # the index knows it
    {"librarySectionID": 5, "type": "track", "title": "Empty Pier", "grandparentTitle": "Quiet Engines",
     "viewedAt": T0 + 200, "accountID": 1},                                   # nothing knows it
    {"librarySectionID": 5, "type": "track", "title": "Window Seat", "grandparentTitle": "Mild Weather",
     "ratingKey": "900013", "viewedAt": T0 + 300, "accountID": 1},            # still has its id
    {"librarySectionID": 6, "type": "episode", "title": "Ep One", "grandparentTitle": "Harbour Lights",
     "parentIndex": 1, "index": 1, "viewedAt": T0 + 400, "accountID": 222},   # a member's rewatch
    {"librarySectionID": 7, "type": "movie", "title": "Mild Weather", "viewedAt": T0 + 700,
     "accountID": 1},                                                         # held: nothing missing
    {"librarySectionID": 14, "type": "track", "title": "Paper Moons", "grandparentTitle": "Quiet Engines",
     "ratingKey": "900010", "viewedAt": T0 + 900, "accountID": 1},            # a mapped library
    {"librarySectionID": 20, "type": "episode", "title": "Pilot", "grandparentTitle": "Tin Kettles",
     "ratingKey": "800001", "viewedAt": T0 + 500, "accountID": 1},            # Plex has it, unmapped
    {"librarySectionID": 21, "type": "movie", "title": "Garden Tape", "ratingKey": "810001",
     "viewedAt": T0 + 600, "accountID": 1},
]
SECTIONS = [{"key": "14", "title": "Music", "type": "artist"},
            {"key": "20", "title": "Concerts", "type": "show"},
            {"key": "21", "title": "Home Videos", "type": "movie"}]


def _plex(req):
    if req.url.path == "/library/sections":
        return httpx.Response(200, json={"MediaContainer": {"Directory": SECTIONS}})
    if req.url.path == "/status/sessions/history/all":
        return httpx.Response(200, json={"MediaContainer": {"Metadata": HIST}})
    return httpx.Response(200, json={"MediaContainer": {}})


_RealClient = httpx.AsyncClient


def _client(*a, **kw):
    kw.pop("transport", None)
    return _RealClient(*a, transport=httpx.MockTransport(_plex), **kw)


async def _accounts(url, headers, users):
    by = {u.id: u for u in users}
    return {"1": by[1], "222": by[2]}


orph.httpx.AsyncClient = _client
ps._fetch_account_to_user_map = _accounts
run = asyncio.run

# ── 1. the check counts what is missing ─────────────────────────────────────
found = {o["section_id"]: o for o in run(orph.detect_orphaned_sections())}
check("only plays Curatarr does not hold are counted (the shifted stamp is the same play)",
      found.get("5", {}).get("count") == 3, found.get("5"))
check("a section whose plays are all held is not named", "7" not in found, sorted(found))
check("a mapped library is not named", "14" not in found)
check("a section Plex still has says so, with its name",
      found.get("20", {}).get("live") is True and found["20"]["title"] == "Concerts", found.get("20"))
check("...one it no longer has too", found.get("6", {}).get("live") is False, found.get("6"))
run(orph.refresh_orphan_state())
check("Health shows the sections left", len(nf._orphan_section_items()) == 1
      and json.loads(get_state(nf.ORPHAN_STATE_KEY))[0]["section_id"] == "5")

# ── 2. resolving a play Plex lists without an id (pure) ─────────────────────
tracks = mr.load_index(index)[1]
check("a song: the track index, its album deciding",
      orph.resolve_key(HIST[1], tracks, {}, {}) == "900012")
check("an episode: by its show, season and number",
      orph.resolve_key(HIST[4], {}, {}, {("harbour lights", 1, 1): "700001"}) == "700001")
check("anything else: a stored play of the same title",
      orph.resolve_key({"type": "movie", "title": "Garden Tape"}, {}, {("", "garden tape"): "810009"}, {})
      == "810009")
check("a play without a title names nothing", orph.resolve_key({"type": "track", "title": ""}, tracks, {}, {}) is None)

# ── 3. the owner's choice ───────────────────────────────────────────────────
set_state("last_sync_at", "2026-12-01T00:00:00")
MAP = [{"section_id": "5", "category": "music", "title": "x"},
       {"section_id": "6", "category": "show", "title": "x"},
       {"section_id": "20", "category": "show", "title": "x"},
       {"section_id": "21", "category": "ignore", "title": "x"}]
out = run(orph.apply_orphan_mapping(MAP))
with connection.get_db_session() as db:
    rows = {(r.plex_item_id, r.title): (r.user_id, r.media_type)
            for r in db.query(WatchHistoryEntry).filter(WatchHistoryEntry.viewed_at >= utc(T0)).all()}
    cfg = {c.plex_section_key: (c.plex_section_title, c.plex_section_type, c.media_category)
           for c in db.query(LibraryConfig).all()}
check("a deleted library's plays come in: matched, with an id, or by the stored episode",
      rows.get(("900012", "Tin Kettles")) == (1, "music") and rows.get(("900013", "Window Seat")) == (1, "music")
      and rows.get(("700001", "Ep One")) == (2, "show"), rows)
check("...a play already held is not added again",
      [k for k, t in rows if t == "Paper Moons"] == ["500001"], rows)
check("...one that names nothing is counted, not stored",
      out.get("unresolved") == 1 and not any(t == "Empty Pier" for _, t in rows), out)
check("a library Plex still has is mapped like the library settings do, not read from the history",
      cfg.get("20") == ("Concerts", "show", "show") and ("800001", "Pilot") not in rows, cfg)
check("...and the next sync reads its whole history", "20" in ps._new_sections())
check("the result names each part", (out.get("synced"), out.get("configured"), out.get("ignored"), out.get("saved"))
      == (3, 1, 1, 3), out)
check("a left-out section and a read one are remembered",
      orph.settled() == {"5": "imported", "6": "imported", "21": "ignore"}, orph.settled())
check("the Health item goes with the repair, not a week later",
      get_state(nf.ORPHAN_STATE_KEY) == "" and nf._orphan_section_items() == [])
check("the next check finds nothing", run(orph.detect_orphaned_sections()) == [])
_reads = []
_fetch = orph._plex_history_and_sections


async def _counted():
    _reads.append(1)
    return await _fetch()


orph._plex_history_and_sections = _counted

out2 = run(orph.apply_orphan_mapping(MAP[:2]))
check("a repeat adds nothing", out2.get("synced") == 0, out2)
check("...and reads the history once, the check after it included", _reads == [1], _reads)
orph._plex_history_and_sections = _fetch

# ── 4. a broken stored choice ───────────────────────────────────────────────
set_state(orph.SETTLED_KEY, "{broken")
check("a broken stored choice reads as none", orph.settled() == {})

orph.httpx.AsyncClient = _RealClient
check.done()
