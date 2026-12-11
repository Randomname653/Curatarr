"""OMDb's answer is read into one fixed shape: the core fields that let OMDb
stand in for TMDB, the supplement fields, and "N/A" read as absent.

Fake service over a stub client; every title and id invented.

    python tests/test_omdb_fields.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import httpx

from src.config import settings  # noqa: E402
from src.services import media_enricher as me  # noqa: E402

from _checks import real_state  # noqa: E402
real_state()

body = {"value": {}}


class _Resp:
    status_code = 200

    def json(self):
        return body["value"]


class _Client:
    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, params=None, **kw):
        return _Resp()


def ask(answer, imdb_id="tt0000201"):
    body["value"] = answer
    return asyncio.run(me.fetch_omdb_data(imdb_id))


_saved = (httpx.AsyncClient, settings.OMDB_API_KEY, settings.OMDB_DAILY_LIMIT)
httpx.AsyncClient = _Client
settings.OMDB_API_KEY, settings.OMDB_DAILY_LIMIT = "test-key", 0
try:
    full = ask({
        "Response": "True", "Title": "Film Q", "Year": "2011–2014", "Type": "series",
        "Genre": "Drama, Mystery,  ", "Plot": "A keeper of lighthouses.",
        "Director": "N/A", "Actors": "Ann Example, Bo Sample", "Runtime": "58 min",
        "imdbRating": "7.9", "imdbVotes": "12,345", "imdbID": "tt0000201",
        "Awards": "2 wins.", "Metascore": "71", "BoxOffice": "N/A",
        "Writer": "Cy Placeholder", "Country": "Norway", "Language": "Norwegian",
        "Rated": "TV-14",
        "Ratings": [{"Source": "Internet Movie Database", "Value": "7.9/10"},
                    {"Source": "Rotten Tomatoes", "Value": "88%"},
                    {"Source": "Metacritic", "Value": "71/100"}],
    })
    check("every field is read into the fixed shape", full == {
        "source": "omdb",
        "title": "Film Q", "year": 2011, "media_type": "tv",
        "genres": ["Drama", "Mystery"], "overview": "A keeper of lighthouses.",
        "director": "", "cast": ["Ann Example", "Bo Sample"],
        "runtime_min": 58, "rating": 7.9, "vote_count": 12345,
        "imdb_id": "tt0000201",
        "plot_full": "A keeper of lighthouses.", "awards": "2 wins.",
        "ratings": {"rt": "88%", "metacritic": "71"}, "metacritic": "71",
        "box_office": "N/A", "writer": "Cy Placeholder", "country": "Norway",
        "language": "Norwegian", "content_rating": "TV-14",
    })

    sparse = ask({"Response": "True", "Type": "movie", "Year": "N/A", "Title": "N/A",
                  "Runtime": "N/A", "imdbRating": "N/A", "imdbVotes": "N/A",
                  "Rated": "N/A", "Plot": "N/A"})
    check("a movie with N/A everywhere reads as absent, not as text",
          sparse["media_type"] == "movie" and sparse["title"] is None
          and sparse["year"] is None and sparse["runtime_min"] is None
          and sparse["rating"] is None and sparse["vote_count"] is None
          and sparse["content_rating"] is None and sparse["overview"] == ""
          and sparse["genres"] == [] and sparse["cast"] == [] and sparse["ratings"] == {})

    settings.OMDB_API_KEY = ""
    check("no key -> None", ask({"Response": "True"}) is None)
    settings.OMDB_API_KEY = "test-key"
    check("no imdb id -> None", ask({"Response": "True"}, imdb_id="") is None)
    check("a body that is not an object -> None", ask(["not", "a", "dict"]) is None)
    check("OMDb 'not found' is definitive ({}, stamped by the top-up)",
          ask({"Response": "False", "Error": "Movie not found!"}) == {})
    check("OMDb quota exhaustion is transient (None, never stamped)",
          ask({"Response": "False", "Error": "Request limit reached!"}) is None)
finally:
    httpx.AsyncClient, settings.OMDB_API_KEY, settings.OMDB_DAILY_LIMIT = _saved

check.done()
