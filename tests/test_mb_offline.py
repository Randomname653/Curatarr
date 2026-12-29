""""Lighten API load": the MusicBrainz artist dump answers artist lookups.

A tiny dump built here (invented artists) is streamed through the real
tar/xz reader: only the library's artists are kept, with tags, ratings,
members and links; a broken stream keeps the old file; the switch off
deletes it; music_metadata reads the dump before the API.

    python tests/test_mb_offline.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import io
import json
import lzma
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

app_db()

import src.services.mb_offline as mo  # noqa: E402
import src.services.music_metadata as mm  # noqa: E402
from src.config import settings  # noqa: E402

TMP = Path(tempfile.mkdtemp())
mo.DB_PATH = TMP / "mb.db"

A = "11111111-1111-1111-1111-111111111111"
B = "22222222-2222-2222-2222-222222222222"
C = "33333333-3333-3333-3333-333333333333"
M = "44444444-4444-4444-4444-444444444444"
V = "55555555-5555-5555-5555-555555555555"
DOCS = [
    {"id": A, "name": "Àrtist A", "sort-name": "A, Artist", "type": "Person", "country": "DE",
     "disambiguation": "", "gender": "Female", "life-span": {"begin": "1980"}, "area": {"name": "Germany"},
     "genres": [{"name": "shoegaze", "count": 3}], "tags": [{"name": "dream pop", "count": 5}],
     "rating": {"value": 4.2, "votes-count": 9}, "aliases": [{"name": "A. Artist"}],
     "relations": [{"type": "composer", "target-type": "work", "work": {"title": "x"}},
                   {"type": "wikidata", "target-type": "url", "url": {"resource": "https://www.wikidata.org/wiki/Q1"}}]},
    {"id": B, "name": "Band B", "sort-name": "Band B", "type": "Group", "country": "GB",
     "genres": [], "tags": [{"name": "post-rock", "count": 2}], "rating": {"value": None},
     "aliases": [], "relations": [
         {"type": "member of band", "direction": "backward", "target-type": "artist",
          "attributes": ["guitar"], "begin": "2001", "end": None, "ended": False,
          "artist": {"id": M, "name": "Member M", "type": "Person"}}]},
    {"id": V, "name": "Various Artists", "sort-name": "Various Artists", "type": "Other", "aliases": [], "relations": []},
    {"id": C, "name": "Stranger C", "sort-name": "Stranger C", "type": "Person", "aliases": [], "relations": []},
]


RG = [
    {"id": "rg-1", "title": "Album Z", "primary-type": "Album", "secondary-types": [],
     "first-release-date": "1999-05-01", "genres": [{"name": "post-rock", "count": 4}],
     "tags": [{"name": "instrumental", "count": 2}, {"name": "x", "count": 0}],
     "rating": {"value": 4.5, "votes-count": 6},
     "artist-credit": [{"artist": {"id": B, "name": "Band B"}}],
     "relations": [{"url": {"resource": "https://www.discogs.com/master/777"}}]},
    {"id": "rg-2", "title": "Live Y", "primary-type": "Album", "secondary-types": ["Live"],
     "first-release-date": "2003", "artist-credit": [{"artist": {"id": B}}]},
    {"id": "rg-3", "title": "Other", "primary-type": "Album", "artist-credit": [{"artist": {"id": C}}]},
    {"id": "rg-4", "title": "Single S", "primary-type": "Single", "artist-credit": [{"artist": {"id": B}}]},
    {"id": "rg-5", "title": "Mix M", "primary-type": "Album", "artist-credit": [{"artist": {"id": V}}]},
]


def _dump(docs, cut: int = 0, member: str = "mbdump/artist") -> bytes:
    body = "".join(json.dumps(d) + "\n" for d in docs).encode()
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in (("TIMESTAMP", b"x"), (member, body)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    xz = lzma.compress(raw.getvalue())
    return xz[:cut] if cut else xz


class _Resp:
    def __init__(self, data):
        self.status_code, self._data = 200, data
        self.headers = {"content-length": str(len(data))}

    def iter_bytes(self, n):
        for i in range(0, len(self._data), 64):
            yield self._data[i:i + 64]


def _serving(data, albums=None):
    albums = albums if albums is not None else _dump(RG, member="mbdump/release-group")

    @contextmanager
    def stream(method, url, **k):
        yield _Resp(albums if url.endswith("release-group.tar.xz") else data)
    return stream


LIB = ({mm._fold("Artist A"), mm._fold("Band B"), mm._fold("Various Artists")}, set())

# ── the build ────────────────────────────────────────────────────────────────
mo.httpx.stream = _serving(_dump(DOCS))
progress = {"seen": 0, "kept": 0, "total": None}
got = mo._build("https://example.invalid/artist.tar.xz", *LIB, progress, lambda: False)
check("the library's artists are kept, a stranger is not, and their albums and EPs: "
      "no singles, nothing through Various Artists",
      got == {"kept": 3, "albums": 2} and mo.DB_PATH.exists(), got)

settings.LIGHTEN_API_LOAD = True
a = mo.by_mbid(A)
check("tags, genres, rating, area, life span and links are kept; work relations are not",
      a["tags"][0]["name"] == "dream pop" and a["genres"][0]["count"] == 3 and a["rating"]["value"] == 4.2
      and a["area"] == "Germany" and a["life-span"] == {"begin": "1980"}
      and a["urls"] == {"wikidata": ["https://www.wikidata.org/wiki/Q1"]} and a["relations"] == [], a)
check("a name finds its artist by name, accents folded, and by alias",
      [d["id"] for d in mo.by_name("Artist A")] == [A] and [d["id"] for d in mo.by_name("A. Artist")] == [A])
check("an artist outside the dump is no answer", mo.by_name("Nobody N") == [] and mo.by_mbid(C) is None)
z = mo.albums_of(B, "album z")
check("an album by title: genres, tags with a count, rating, its Discogs master",
      len(z) == 1 and z[0]["genres"][0]["name"] == "post-rock" and [t["name"] for t in z[0]["tags"]] == ["instrumental"]
      and z[0]["rating"]["value"] == 4.5 and z[0]["discogs_master"] == "777", z)
check("the discography lists studio albums only, with year and genre",
      mo.discography(B) == ["Album Z (1999; post-rock)"], mo.discography(B))
from src.services.album_dossier import mb_album_line  # noqa: E402
check("the album dossier line", mb_album_line(z[0]) == "MusicBrainz: genres post-rock; tags instrumental; "
      "rating 4.5/5 (6 votes); first released 1999-05-01", mb_album_line(z[0]))

# ── a file built by older code is rebuilt, not kept for its week
import contextlib  # noqa: E402
import sqlite3  # noqa: E402
check("a fresh build counts as fresh", mo._fresh())
with contextlib.closing(sqlite3.connect(mo.DB_PATH)) as _con:
    _con.execute("PRAGMA user_version = 1")
check("a file from an older schema is due again", not mo._fresh())
with contextlib.closing(sqlite3.connect(mo.DB_PATH)) as _con:
    _con.execute(f"PRAGMA user_version = {mo.SCHEMA}")

# ── the Wikidata ids of many artists in one go ──────────────────────────────
NONE = {"artist": "", "albums": []}
with contextlib.closing(sqlite3.connect(mo.DB_PATH)) as _con, _con:
    _con.execute("DROP TABLE wikidata")             # a file built before the table
    for rgid, kind, more, qid in (("w-1", "Album", [], "Q901"), ("w-2", "Album", None, "Q902"),
                                  ("w-3", "Album", ["Live"], "Q903"), ("w-4", "EP", [], "Q904"),
                                  ("w-5", "Album", [], None)):
        doc = {"id": rgid, "title": rgid, "primary-type": kind, "secondary-types": more}
        _con.execute("INSERT INTO album VALUES (?,?)", (rgid, json.dumps({**doc, "wikidata": qid} if qid else doc)))
        _con.execute("INSERT INTO album_artist VALUES (?,?,?)", (B, rgid, rgid))
age = mo.DB_PATH.stat().st_mtime_ns
opened, _open = [], mo.sqlite_connect
mo.sqlite_connect = lambda *a, **k: opened.append(1) or _open(*a, **k)
ids = mo.wikidata_ids([A, B, C])
check("each artist's own id and the ids of the studio albums, the same ones studio_albums names",
      ids.get(A) == {"artist": "Q1", "albums": []} and ids.get(B, NONE)["artist"] == ""
      and ids[B]["albums"] == sorted(a["wikidata"] for a in mo.studio_albums(B) if a.get("wikidata"))
      == ["Q901", "Q902"] and C not in ids, ids)
opened.clear()
mo.wikidata_ids([A, B] + [f"none-{i}" for i in range(2000)])
check("many artists open the file once", len(opened) == 1, len(opened))
mo.sqlite_connect = _open
check("adding the table to an older file does not make the file look new",
      abs(mo.DB_PATH.stat().st_mtime_ns - age) < 10 ** 7)

# ── a broken stream keeps the old file ──────────────────────────────────────
before = mo.DB_PATH.stat().st_mtime_ns
mo.httpx.stream = _serving(_dump(DOCS), albums=_dump(RG, cut=300, member="mbdump/release-group"))
got = mo._build("https://example.invalid/artist.tar.xz", *LIB, {"seen": 0, "kept": 0, "total": None}, lambda: False)
check("a cut album stream is an error and the built file stays",
      "error" in got and mo.DB_PATH.stat().st_mtime_ns == before and mo.by_mbid(A), got)
mo.httpx.stream = _serving(_dump(DOCS))
got = mo._build("https://example.invalid/artist.tar.xz", *LIB, {"seen": 0, "kept": 0, "total": None}, lambda: True)
check("a stop (a game started) is an error and the built file stays", "error" in got and mo.by_mbid(A), got)

# ── music_metadata reads the dump first ─────────────────────────────────────


async def _no_live(*a, **k):
    raise AssertionError("asked the API")

mm._live_artist = _no_live
rec = asyncio.run(mm.fetch_musicbrainz_artist("Band B"))
check("a band from the dump: its members and tags, no API call",
      rec["mbid"] == B and rec["tags"] == ["post-rock"] and rec["members"]
      and rec["members"][0]["name"] == "Member M", rec)
rec = asyncio.run(mm.fetch_musicbrainz_artist("Artist A", mbid=A))
check("by id: genres, rating and the harvested area and links",
      rec["genres"] == ["shoegaze"] and rec["rating"] == 4.2 and rec["area"] == "Germany"
      and rec["links"]["wikidata"], rec)
check("names of an id come from the dump", asyncio.run(mm.artist_names(A)) == ["Àrtist A", "A, Artist", "A. Artist"])

# ── switched off: nothing is read, the file goes ────────────────────────────
settings.LIGHTEN_API_LOAD = False
check("off: no ids either", mo.wikidata_ids([A]) == {})
check("off: the dump answers nothing", mo.by_mbid(A) is None and mo.by_name("Artist A") is None)
got = asyncio.run(mo.refresh())
check("off: the custodian run deletes the file", got == {"skipped": "off", "removed": True}
      and not mo.DB_PATH.exists(), got)
