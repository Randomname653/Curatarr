"""Crunchyroll's anime and film of the year: Wikidata names the ceremony, not
the category, so the winners are read from Wikipedia's two tables and matched
by title, kind and year. Invented titles.
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

app_db()

import asyncio

from src.cache.metadata_cache import MetadataCache
from src.services import anime_awards as aa, title_rank, verified_data as vd
from src.services.name_script import name_key

SERIES = """Intro with a [[link]].
{| class="wikitable"
! Year
|-
! rowspan="3" | [[2016 in anime|2016]]<br/><small>([[1st Crunchyroll Anime Awards|1st]])</small><ref>{{cite web|title=x}}</ref>
|- style="background:#FAEB86"
| '''''[[Show A]]'''''
| '''[[Studio S]]'''
|-
| ''[[Show Loser]]''
| Studio T
|-
! rowspan="3" | 2017–2018<br/><small>([[2nd Crunchyroll Anime Awards|2nd]])</small>
|- style="background:#faeb86"
| '''''[[Show B (TV series)|Show B: The Last Season]]'' ([[Show B season 4|season 4]])'''
| Studio T
|-
! [[2018 in anime|2018]]<br/><small>([[3rd Crunchyroll Anime Awards|3rd]])</small>
|- style="background:#FAEB86"
| '''''Show C'' ([[Show C season 2|season 2]])'''
| Studio T
|}"""
FILM = SERIES.replace("Show", "Film").replace("TV series", "2018 film")

won = aa.winners(SERIES)
check("only the marked rows win, each with its ceremony's year",
      [w["year"] for w in won] == [2016, 2017, 2018], won)
check("a winner goes by the article's name and the name shown, never by a season",
      [set(w["names"]) for w in won] == [{name_key(n) for n in names} for names in (["Show A"], ["Show B", "Show B The Last Season"], ["Show C"])], won)
check("a page without the table has none", aa.winners("nothing here") == [] and aa.winners("") == [])

TABLE = {"series": won, "film": aa.winners(FILM)}
ANIME, FILM_OF = "Crunchyroll Anime Award for Anime of the Year", "Crunchyroll Anime Award for Film of the Year"
check.table("whose prize it is", [
    ("the series", ("Show A", 2016, False), [ANIME]),
    ("a series that began years before its winning season", ("Show B", 2013, False), [ANIME]),
    ("other punctuation", ("Show-A!", 2016, False), [ANIME]),
    ("a later series of the same name", ("Show A", 2023, False), []),
    ("a film of a winning series' name", ("Show A", 2016, True), []),
    ("the film", ("Film A", 2015, True), [FILM_OF]),
    ("another film of that name", ("Film A", 1998, True), []),
    ("a nominee", ("Show Loser", 2016, False), []),
    ("no year on record", ("Show A", None, False), []),
], lambda work: aa.prizes_of(TABLE, [work[0]], work[1], film=work[2]))

# ── the refresh ─────────────────────────────────────────────────────────────
pages = {aa.PAGES["series"]: SERIES, aa.PAGES["film"]: FILM}
asked = []


async def page(name):
    asked.append(name)
    return pages.get(name)
aa._page = page
cache = MetadataCache()
check("the winners are fetched and kept", asyncio.run(aa.refresh()) is True
      and len(asked) == 2 and aa.stored(cache) == TABLE, aa.stored(cache))
asked.clear()
check("...and not asked again within the month", asyncio.run(aa.refresh()) is False and asked == [])
pages[aa.PAGES["film"]] = None
check("a page that did not answer or lost its table changes nothing",
      asyncio.run(aa.refresh(force=True)) is False and aa.stored(cache) == TABLE)
pages[aa.PAGES["film"]] = "the table moved"
check("...also an unreadable one", asyncio.run(aa.refresh(force=True)) is False and aa.stored(cache) == TABLE)

# ── in a title's record ─────────────────────────────────────────────────────
cache.set_cache("raw:show:7", {"title": "Show A", "year": 2016})
cache.set_cache("raw:movie:8", {"title": "Film A", "year": 2016})
show, film = vd.build_verified_data("Show A", "show", tvdb_id=7), vd.build_verified_data("Film A", "movie", tmdb_id=8)
check("it is a highest prize, for series and film",
      title_rank.standing(show, "show").prize == ANIME and title_rank.standing(film, "movie").prize == FILM_OF,
      (show.get("anime_prizes"), film.get("anime_prizes")))
check("the curator can name it", "won " + ANIME in vd.format_verified_block(show), vd.format_verified_block(show))

check.done()
