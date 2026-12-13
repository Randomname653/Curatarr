"""Recommendation posters for titles written with their year
(services/rec_art.poster_query).

The curator writes a discovery pick as "Film B (2026)" and the arr names
some titles "Artist DB (2021)". Searched with the year in it, TMDB found nothing
and the card showed a "?" for every movie discovery and most anime picks.
A music pick names "Artist - Track".

    python tests/test_rec_posters.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

import src.services.rec_art as rec_art  # noqa: E402


q = rec_art.poster_query
check("the year leaves the title and becomes the hint",
      q("Film B (2026)", "movie") == ("Film B", 2026) and q("Artist DB (2021)", "anime") == ("Artist DB", 2021))
check("a title without a year stays as it is",
      q("Film J", "movie") == ("Film J", None) and q("Film R 2100", "movie") == ("Film R 2100", None))
check("a year inside the title is no suffix", q("1917", "movie") == ("1917", None)
      and q("Film AD", "movie") == ("Film AD", None))
check("a music pick is its artist", q("Artist E - Track G", "music") == ("Artist E", None)
      and q("Artist BF", "music") == ("Artist BF", None))
check("a dash in a film title stays", q("Film ZE - Part ZF", "movie") == ("Film ZE - Part ZF", None))

seen = []


async def fake(title, category, **kw):
    seen.append((title, category, kw.get("year")))
    return "poster", "synopsis"


rec_art._fetch_tmdb = fake
asyncio.run(rec_art.fetch_rec_art("Film B (2026)", "movie"))
asyncio.run(rec_art.fetch_rec_art("Film C", "movie", 1977))
check("the lookup gets the bare title and the year", seen == [("Film B", "movie", 2026), ("Film C", "movie", 1977)])

sched = (ROOT / "src/services/scheduler.py").read_text(encoding="utf-8")
check("the cache refresh looks posters up this way",
      'await fetch_rec_art(\n                                rec.get("title", ""), cat, rec.get("year"))' in sched)

check.done()
