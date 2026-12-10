"""Adult-genre merge guard (a community-edited genre list poisoning a profile).

TVDB/arr genre lists are community-editable: 'Hentai' can arrive on an
ordinary series (Series A) via Sonarr's genre list, survive the raw
merge, and a curator could confabulate an explicit profile from that
one word. An adult
GENRE now survives _merge_raw_metadata only when an anime-database
source lists it itself or the content rating (Rx/Hentai) confirms it.

    python tests/test_adult_genre_guard.py
"""
from _harness import check  # noqa: I001 - first: temp stores


from src.services.media_enricher import _merge_raw_metadata

# 1) The Series A shape: TMDB primary whose genre list got polluted by the
#    arr merge — no anime-DB source, no Rx rating → Hentai dropped.
m = _merge_raw_metadata(
    {"source": "tmdb", "title": "Series A",
     "genres": ["Animation", "Action & Adventure", "Sci-Fi & Fantasy", "Hentai"],
     "overview": "A teenage hero in a cyberpunk future."})
check("unconfirmed 'Hentai' from a non-anime source is dropped",
      "Hentai" not in m["genres"] and "Animation" in m["genres"])

# 2) AniList itself lists the genre → kept (real hentai stays real).
m = _merge_raw_metadata(
    {"source": "anilist", "title": "Anime D",
     "genres": ["Hentai", "Drama"], "overview": "x" * 50})
check("AniList-listed 'Hentai' survives", "Hentai" in m["genres"])

# 3) Supplement anime-DB confirmation also counts.
m = _merge_raw_metadata(
    {"source": "tmdb", "title": "X", "genres": ["Animation", "Hentai"],
     "overview": "y" * 50},
    {"source": "jikan", "genres": ["Hentai"], "synopsis": "z" * 50})
check("Jikan supplement confirms the genre", "Hentai" in m["genres"])

# 4) An Rx content rating confirms even without an anime-DB genre list.
m = _merge_raw_metadata(
    {"source": "tmdb", "title": "Y", "genres": ["Hentai"], "overview": "p" * 50},
    {"source": "jikan", "rating": "Rx - Hentai", "synopsis": "q" * 50})
check("Rx content rating confirms", "Hentai" in m["genres"])

# 5) Ecchi is deliberately NOT guarded (mild, common, low poison risk).
m = _merge_raw_metadata(
    {"source": "tmdb", "title": "Z", "genres": ["Ecchi", "Comedy"],
     "overview": "r" * 50})
check("'Ecchi' passes unguarded", "Ecchi" in m["genres"])

check.done()
