"""The re-attach step of the lyrics profiles reads the cache in batches.

Every run compares each stored profile with the artist's raw entries. It used
to read them one key at a time, so the statements grew with the library. They
may grow by one per batch now, and what ends up in the cache stays the same.

    python tests/test_lyrics_reattach_batch.py
"""
from _harness import app_db, check  # first: temp stores

import asyncio
import json
import tempfile
from datetime import datetime
from pathlib import Path

app_db()

import src.cache.metadata_cache as mc  # noqa: E402
from src.services import lyrics as ly  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="curatarr-lyrics-reattach-"))
_V = ly._LYRICS_PROMPT_VERSION
_NOW = datetime(2026, 1, 1)
_reads: list = []
_connect = mc.sqlite_connect


def _traced(*a, **k):
    con = _connect(*a, **k)
    con.set_trace_callback(lambda s: _reads.append(s) if s.lstrip().startswith("SELECT") and "api_cache" in s else None)
    return con


mc.sqlite_connect = _traced


def _profile(word):
    return {"lyrical_profile": f"Songs about {word}.", "themes": [word, "rivers"]}


def _run(name, profiles, raws):
    """(reads of the cache, the raw entries after the run, the run's answer)."""
    db = _TMP / f"{name}.db"
    for key, artist, word in profiles:
        ly._store_profile({"artist_key": key, "artist": artist}, _profile(word), {"tracks": 3}, db, _NOW)
    cache = mc.MetadataCache(str(_TMP / f"{name}-cache.db"))
    for key, raw in raws.items():
        cache.set_cache(key, raw)
    _reads.clear()
    done = asyncio.run(ly.run_lyrics_profiles(db_path=db, cache=cache, budget=0, now=_NOW))
    reads = len(_reads)
    after = {k: (cache.get_cache(k) or {}).get("response") for k in raws}
    return reads, after, done


def _attached(word):
    return {"lyrics": {**_profile(word), "based_on": {"tracks": 3}}, "lyrics_v": _V}


def _library(n):
    profiles = [(f"k{i}", f"Artist {i:04}", f"word {i}") for i in range(n)]
    raws = {f"raw:music:Artist {i:04}": {"name": f"Artist {i:04}", **(_attached(f"word {i}") if i % 2 else {})}
            for i in range(n)}
    return profiles, raws


few, after, done = _run("few", *_library(10))
many, after_many, _ = _run("many", *_library(250))
check("the run finishes", done is True)
check("ten profiles need one read of the cache", few == 1, few)
check("250 profiles need one read per batch of 100", many == 3, many)
check("every entry carries its own profile, across the batches",
      all(after_many[f"raw:music:Artist {i:04}"] == {"name": f"Artist {i:04}", **_attached(f"word {i}")}
          for i in range(250)))

LONG = "A Very Long Artist Name That Goes On Past Forty Characters"
_, after, _ = _run(
    "edges",
    [("7", "Artist A", "trains"),        # an entry by key and one by name
     ("8", "Artist B", "snow"),          # no raw entry at all
     ("9", LONG, "harbours"),            # the name is cut at 40
     ("10", "Artist C", "old words"),    # an older prompt version on the entry
     ("", "Artist D", "gardens"),        # no Plex key
     ("11", "Artist E", "first"), ("12", "Artist E", "second"),  # one name, two artists
     ("13", "", "nobody")],              # no name
    {"raw:music:7": {"name": "Artist A"}, "raw:music:Artist A": {"name": "Artist A", "bio": "kept"},
     f"raw:music:{LONG[:40]}": {"name": LONG},
     "raw:music:Artist C": {"name": "Artist C", **_attached("old words"), "lyrics_v": "older"},
     "raw:music:Artist D": {"name": "Artist D"},
     "raw:music:Artist E": {"name": "Artist E", **_attached("second")}})
check("the entry by key and the entry by name both get the profile",
      after["raw:music:7"] == {"name": "Artist A", **_attached("trains")}
      and after["raw:music:Artist A"] == {"name": "Artist A", "bio": "kept", **_attached("trains")})
check("a long name finds its entry", after[f"raw:music:{LONG[:40]}"] == {"name": LONG, **_attached("harbours")})
check("an older version is replaced", after["raw:music:Artist C"]["lyrics_v"] == _V)
check("a profile without a Plex key attaches by name", after["raw:music:Artist D"].get("lyrics_v") == _V)
check("two artists of one name: the last profile stays, as it did one by one",
      after["raw:music:Artist E"] == {"name": "Artist E", **_attached("second")},
      json.dumps(after["raw:music:Artist E"]))

_, after, _ = _run("empty", [], {})
check("no profiles, nothing to do", after == {})

check.done()
