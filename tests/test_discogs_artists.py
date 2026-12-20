"""Discogs artist profiles: the artists dump, filtered to the ids the
masters matched, gives a bio fallback, projects, groups and members; a
Discogs id from MusicBrainz picks that artist's own styles and profile.

    python tests/test_discogs_artists.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import gzip
import json
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path

app_db()

import src.services.discogs_artists as da  # noqa: E402
import src.services.discogs_offline as do  # noqa: E402
from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.services import verified_data as vd  # noqa: E402

TMP = Path(tempfile.mkdtemp())
do.STYLES_DB_PATH = da.STYLES_DB_PATH = TMP / "discogs.db"

check("Discogs markup reads as plain text",
      da.clean_profile("Formed by [a=Person A] and [a=Person B (2)] on [l=Label L]. "
                       "[url=https://example.invalid]Site[/url] [b]bold[/b] [a12345]")
      == "Formed by Person A and Person B on Label L. Site bold", da.clean_profile("[a=Person B (2)]"))

XML = ("<artists>"
       "<artist><id>11</id><name>Band Q</name><realname></realname><profile>A [a=Person A] band.</profile>"
       "<aliases><name id=\"12\">Project P (3)</name></aliases><members><name id=\"1\">Person A</name></members></artist>"
       "<artist><id>99</id><name>Band Q (2)</name><profile>A stranger.</profile></artist>"
       "<artist><id>50</id><name>Stranger S</name><profile>Not ours.</profile></artist>"
       "</artists>").encode()
GZ = gzip.compress(XML)


class _Resp:
    status_code = 200
    headers = {"content-length": str(len(GZ))}

    async def aiter_bytes(self, n):
        for i in range(0, len(GZ), 40):
            yield GZ[i:i + 40]


class _Client:
    def __init__(self, *a, **k): ...
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    def stream(self, *a, **k):
        resp = _Resp()

        class _Ctx:
            async def __aenter__(self): return resp
            async def __aexit__(self, *a): return False
        return _Ctx()


da.httpx.AsyncClient = _Client
da._gaming = lambda: False
matched = Counter({("band q", 11): 5, ("band q", 99): 1})
got = asyncio.run(da.refresh("data%2F2026%2Fdiscogs_20261201_artists.xml.gz", matched))
check("only the artists the masters matched are kept", got == {"kept": 2}, got)
p = da.profile_for("Band Q")
check("by name: the same-named artist with the most masters, its markup cleaned",
      p["profile"] == "A Person A band." and p["aliases"] == ["Project P"] and p["members"] == ["Person A"], p)
check("by Discogs id: exactly that artist", da.profile_for("Band Q", 99)["profile"] == "A stranger.")

# Styles: with an id only that artist's own masters count.
with sqlite3.connect(do.STYLES_DB_PATH) as con:
    con.execute("CREATE TABLE master_styles (artist_norm TEXT, artist TEXT, title TEXT, year INTEGER,"
                " genres TEXT, styles TEXT, artist_id INTEGER)")
    con.execute("CREATE TABLE artist_styles (artist_norm TEXT PRIMARY KEY, styles TEXT)")
    con.executemany("INSERT INTO master_styles VALUES (?,?,?,?,?,?,?)", [
        ("band q", "Band Q", "Album A", 2001, "[]", json.dumps(["Post-Rock"]), 11),
        ("band q", "Band Q", "Album B", 1980, "[]", json.dumps(["Disco"]), 99)])
    con.execute("INSERT INTO artist_styles VALUES ('band q', ?)", (json.dumps(["Post-Rock", "Disco"]),))
check("styles by id leave the namesake's out, by name they are the aggregate",
      do.artist_styles("Band Q", 11) == ["Post-Rock"] and do.artist_styles("Band Q") == ["Post-Rock", "Disco"])

c = MetadataCache()
c.set_cache("raw:music:Band Q", {"media_type": "music", "name": "Band Q", "discogs_artist_id": "11"})
block = vd.format_verified_block(vd.build_verified_data("Band Q", "music", cache=c))
check("no other bio: Discogs' profile, projects and line-up print",
      all(s in block for s in ("Bio (Discogs): A Person A band.", "Other names and projects (Discogs): Project P",
                               "Members: Person A", "Styles (Discogs): Post-Rock")), block)
c.set_cache("raw:music:Band Q", {"media_type": "music", "name": "Band Q", "discogs_artist_id": "11",
                                 "bio": "Band Q are a band."})
block = vd.format_verified_block(vd.build_verified_data("Band Q", "music", cache=c))
check("a bio from elsewhere wins", "Bio (Discogs)" not in block and "Bio: Band Q are a band." in block, block)
c.close()
