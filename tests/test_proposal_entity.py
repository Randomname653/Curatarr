"""Deletion-proposal card entity resolution.

Radarr can hold BOTH of two same-named films (two different years).
The (title, category) item_map let the second entry overwrite the first, so
the first film's proposal card shipped with the OTHER film's synopsis and
genres, and the pitch (which correctly described the first) read as a
hallucination. Same failure class as a movie-vs-band title collision, one
level deeper: WITHIN one service and category, only the arr_id
disambiguates.

    python tests/test_proposal_entity.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
from pathlib import Path


import src.services.deletion_candidates as dc

film_one = {"title": "Film B", "category": "movie", "service": "radarr",
            "arr_id": 31001, "tmdb_id": 900001, "year": 2011,
            "genres": "Drama", "overview": "plot one"}
film_two = {"title": "Film B", "category": "movie", "service": "radarr",
            "arr_id": 31002, "tmdb_id": 900002, "year": 2014,
            "genres": "Comedy, Romance", "overview": "plot two"}
imap = dc.build_proposal_item_map([film_one, film_two])

check("map carries an id key per item PLUS the legacy title key",
      ("id", "radarr", "31001") in imap and ("id", "radarr", "31002") in imap
      and ("Film B", "movie") in imap)

seen = {}


async def _fake_tmdb(title, category, tmdb_id=None, year=None,
                     tvdb_id=None, mbid=None):
    seen["tmdb_id"] = tmdb_id
    return None, f"synopsis-of-{tmdb_id}"

_real_fetch = dc._fetch_tmdb
dc._fetch_tmdb = _fake_tmdb
try:
    p = {"title": "Film B", "category": "movie", "service": "radarr",
         "arr_id": 31001, "pitch": "pitch tropes", "confidence": 0.8}
    out = asyncio.run(dc._enrich_proposal(p, imap, "movie"))
    check("same-title same-service twins resolve by arr_id "
          "(the first proposal fetches the first tmdb id)",
          seen["tmdb_id"] == 900001 and out["genres"] == "Drama"
          and out["synopsis"] == "synopsis-of-900001")

    p2 = {**p, "arr_id": 31002}
    out2 = asyncio.run(dc._enrich_proposal(p2, imap, "movie"))
    check("the twin gets ITS own id and genres",
          seen["tmdb_id"] == 900002
          and out2["genres"].startswith("Comedy"))

    p3 = {"title": "Film B", "category": "movie"}
    out3 = asyncio.run(dc._enrich_proposal(p3, imap, "movie"))
    check("proposal without arr_id still resolves via the legacy title key",
          seen["tmdb_id"] in (900001, 900002) and out3["synopsis"])
finally:
    dc._fetch_tmdb = _real_fetch

# The scheduler path must use the same builder — a hand-rolled dict there
# would silently reintroduce the collision.
sch = (Path(__file__).resolve().parents[1] / "src/services/scheduler.py").read_text(encoding="utf-8")
check("scheduler builds its item map via build_proposal_item_map",
      "build_proposal_item_map(cat_items)" in sch)

check.done()
