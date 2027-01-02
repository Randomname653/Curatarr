"""IMDb details ("Lighten API load"): four dataset files, invented here,
streamed through the real gzip/TSV reader; only the library's titles are
kept; the crew behind the look and sound, the roles and each season's
rating reach the curator's verified block; a cut stream keeps the old file.

    python tests/test_imdb_details.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import gzip
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

app_db()

import src.services.imdb_details as idt  # noqa: E402
import src.services.imdb_ratings as ir  # noqa: E402
from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.config import settings  # noqa: E402
from src.services import verified_data as vd  # noqa: E402

TMP = Path(tempfile.mkdtemp())
idt.DB_PATH = TMP / "imdb_details.db"
ir.RATINGS_DB_PATH = TMP / "imdb_ratings.db"
with sqlite3.connect(ir.RATINGS_DB_PATH) as con:
    con.execute("CREATE TABLE imdb_ratings (tconst TEXT PRIMARY KEY, rating REAL, votes INTEGER)")
    con.executemany("INSERT INTO imdb_ratings VALUES (?,?,?)",
                    [("tt0000011", 9.0, 100), ("tt0000012", 8.0, 100), ("tt0000021", 6.0, 300)])


def _tsv(header, rows):
    return gzip.compress(("\t".join(header) + "\n" + "".join("\t".join(r) + "\n" for r in rows)).encode())


FILES = {
    "title.episode": _tsv(["tconst", "parentTconst", "seasonNumber", "episodeNumber"], [
        ["tt0000011", "tt0000001", "1", "1"], ["tt0000012", "tt0000001", "1", "2"],
        ["tt0000021", "tt0000001", "2", "1"], ["tt0000099", "tt0000098", "1", "1"]]),
    "title.basics": _tsv(["tconst", "titleType", "primaryTitle", "originalTitle", "isAdult", "startYear",
                          "endYear", "runtimeMinutes", "genres"], [
        ["tt0000001", "tvSeries", "Show C", "Show C", "0", "2010", "\\N", "45", "Drama,Mystery"],
        ["tt0000002", "movie", "Film R", "Film R", "0", "1999", "\\N", "122", "Drama"],
        ["tt0000098", "movie", "Not Ours", "Not Ours", "0", "2001", "\\N", "90", "Comedy"]]),
    "title.principals": _tsv(["tconst", "ordering", "nconst", "category", "job", "characters"], [
        ["tt0000002", "1", "nm0000001", "actress", "\\N", '["Person X"]'],
        ["tt0000002", "2", "nm0000002", "actor", "\\N", '["Person Y","Person Z"]'],
        ["tt0000002", "3", "nm0000003", "cinematographer", "director of photography", "\\N"],
        ["tt0000002", "4", "nm0000004", "composer", "\\N", "\\N"],
        ["tt0000002", "5", "nm0000005", "producer", "producer", "\\N"],
        ["tt0000002", "6", "nm0000001", "actress", "\\N", '["Person X2"]'],
        ["tt0000098", "1", "nm0000009", "actor", "\\N", '["Q"]']]),
    "name.basics": _tsv(["nconst", "primaryName", "birthYear", "deathYear", "primaryProfession", "knownForTitles"], [
        ["nm0000001", "Actor A", "\\N", "\\N", "actress", "tt0000002"],
        ["nm0000002", "Actor B", "\\N", "\\N", "actor", "tt0000002"],
        ["nm0000003", "Person C", "1950", "2020", "cinematographer", "tt0000002"],
        ["nm0000004", "Composer D", "\\N", "\\N", "composer", "tt0000002"],
        ["nm0000009", "Stranger S", "\\N", "\\N", "actor", "tt0000098"]]),
}


class _Resp:
    status_code = 200

    def __init__(self, data):
        self._data, self.headers = data, {"content-length": str(len(data))}

    def iter_bytes(self, n):
        for i in range(0, len(self._data), 50):
            yield self._data[i:i + 50]


def _serving(files):
    @contextmanager
    def stream(method, url, **k):
        yield _Resp(files[url.rsplit("/", 1)[1].removesuffix(".tsv.gz")])
    return stream


_mc = MetadataCache()
_mc.set_cache("arr_library:radarr", {"items_raw": [{"imdbId": "tt0000002"}, {"imdbId": ""}], "at": 0})
_mc.set_cache("arr_library:sonarr", {"items_raw": [{"imdbId": "tt0000001"}], "at": 0})
_mc.close()
check("the library's ids come from the cached Radarr and Sonarr lists",
      {b"tt0000001", b"tt0000002"} <= idt._library(), idt._library())
LIB = {b"tt0000001", b"tt0000002"}
idt.httpx.stream = _serving(FILES)
got = idt._build(LIB, {}, lambda: False)
check("only the library's titles and their people are kept", got == {"titles": 2, "people": 5}, got)

settings.LIGHTEN_API_LOAD = True
film = idt.details("tt0000002")
check("the crew behind the look and sound, the cast with roles once per person; no producers",
      film["crew"] == {"Cinematography": ["Person C"], "Music": ["Composer D"]}
      and film["roles"] == ["Actor A as Person X / Person X2", "Actor B as Person Y / Person Z"]
      and film["runtime"] == 122, film)
show = idt.details("tt0000001")
check("a series: years on air and each season's vote-weighted rating",
      show["years"] == "since 2010" and show["seasons"] == [(1, 8.5, 200), (2, 6.0, 300)], show)

c = MetadataCache()
c.set_cache("raw:movie:101", {"title": "Film R", "imdb_id": "tt0000002"})
c.set_cache("raw:show:202", {"title": "Show C", "imdb_id": "tt0000001", "media_type": "show"})
block = vd.format_verified_block(vd.build_verified_data("Film R", "movie", tmdb_id=101, cache=c))
check("the film's block: look and sound, roles",
      "Look and sound (IMDb): Cinematography: Person C; Music: Composer D" in block
      and "Roles (IMDb): Actor A as Person X" in block, block)
film_vd = vd.build_verified_data("Film R", "movie", tmdb_id=101, cache=c)
check("IMDb's own genres are in the record, for the limits by genre", film_vd["imdb_genres"] == ["Drama"], film_vd["imdb_genres"])
check("the judge's block leaves the roles out, the crew in",
      "Roles (IMDb)" not in vd.format_verified_block(film_vd, judge=True)
      and "Look and sound (IMDb)" in vd.format_verified_block(film_vd, judge=True))
block = vd.format_verified_block(vd.build_verified_data("Show C", "show", tmdb_id=202, cache=c))
check("the series' block: on air and by season",
      "On air: since 2010" in block and "IMDb by season: S1 8.5, S2 6.0" in block, block)

before = idt.DB_PATH.stat().st_mtime_ns
idt.httpx.stream = _serving({**FILES, "title.principals": FILES["title.principals"][:60]})
got = idt._build(LIB, {}, lambda: False)
check("a cut stream is an error and the built file stays",
      "error" in got and idt.DB_PATH.stat().st_mtime_ns == before and idt.details("tt0000002"), got)

settings.LIGHTEN_API_LOAD = False
check("off: nothing is read", idt.details("tt0000002") is None)
got = asyncio.run(idt.refresh())
check("off: the custodian run deletes the file", got == {"skipped": "off", "removed": True}
      and not idt.DB_PATH.exists(), got)
c.close()
