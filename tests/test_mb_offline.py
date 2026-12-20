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
    {"id": C, "name": "Stranger C", "sort-name": "Stranger C", "type": "Person", "aliases": [], "relations": []},
]


def _dump(docs, cut: int = 0) -> bytes:
    body = "".join(json.dumps(d) + "\n" for d in docs).encode()
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in (("TIMESTAMP", b"x"), ("mbdump/artist", body)):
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


def _serving(data):
    @contextmanager
    def stream(*a, **k):
        yield _Resp(data)
    return stream


LIB = ({mm._fold("Artist A"), mm._fold("Band B")}, set())

# ── the build ────────────────────────────────────────────────────────────────
mo.httpx.stream = _serving(_dump(DOCS))
progress = {"seen": 0, "kept": 0, "total": None}
got = mo._build("https://example.invalid/artist.tar.xz", *LIB, progress, lambda: False)
check("the library's artists are kept, a stranger is not",
      got == {"kept": 2, "seen": 3} and mo.DB_PATH.exists(), got)

settings.LIGHTEN_API_LOAD = True
a = mo.by_mbid(A)
check("tags, genres, rating, area, life span and links are kept; work relations are not",
      a["tags"][0]["name"] == "dream pop" and a["genres"][0]["count"] == 3 and a["rating"]["value"] == 4.2
      and a["area"] == "Germany" and a["life-span"] == {"begin": "1980"}
      and a["urls"] == {"wikidata": ["https://www.wikidata.org/wiki/Q1"]} and a["relations"] == [], a)
check("a name finds its artist by name, accents folded, and by alias",
      [d["id"] for d in mo.by_name("Artist A")] == [A] and [d["id"] for d in mo.by_name("A. Artist")] == [A])
check("an artist outside the dump is no answer", mo.by_name("Nobody N") == [] and mo.by_mbid(C) is None)

# ── a broken stream keeps the old file ──────────────────────────────────────
before = mo.DB_PATH.stat().st_mtime_ns
mo.httpx.stream = _serving(_dump(DOCS, cut=300))
got = mo._build("https://example.invalid/artist.tar.xz", *LIB, {"seen": 0, "kept": 0, "total": None}, lambda: False)
check("a cut stream is an error and the built file stays",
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
check("off: the dump answers nothing", mo.by_mbid(A) is None and mo.by_name("Artist A") is None)
got = asyncio.run(mo.refresh())
check("off: the custodian run deletes the file", got == {"skipped": "off", "removed": True}
      and not mo.DB_PATH.exists(), got)
