"""The review summary is asked with the title's year: reviews of a remake name
the other versions, and without the year the summary took one for the other.

    python tests/test_reception_year.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

from src.services import reception as rc

asked = []


async def _condense(prompt):
    asked.append(prompt)
    return "Viewers like it."


async def _reviews(client, tmdb_id, media_type):
    return [{"author_details": {"rating": 7}, "content": "Better than the 2031 version."}]


async def _media(client, **kw):
    return {"title": {"english": "Anime A"}, "reviews": {"nodes": [{"score": 70, "summary": "s", "body": "b"}]}}


async def _none(*a, **k):
    return None

saved = (rc._condense, rc._tmdb_reviews, rc._anilist_media, rc._finale_reception)
rc._condense, rc._tmdb_reviews, rc._anilist_media, rc._finale_reception = _condense, _reviews, _media, _none
try:
    for kind, title in (("movie", "Film A"), ("show", "Series A"), ("anime", "Anime A")):
        asyncio.run(rc.build_reception(title, kind, year=1992, tmdb_id=1))
        check(f"{kind}: the summary knows which version it is about",
              asked[-1].startswith(f"TITLE: {title} (1992)\n"), asked[-1][:60])
    asyncio.run(rc.build_reception("Film A", "movie", tmdb_id=1))
    check("without a year the title stands alone", asked[-1].startswith("TITLE: Film A\n"), asked[-1][:60])
finally:
    rc._condense, rc._tmdb_reviews, rc._anilist_media, rc._finale_reception = saved

check.done()
