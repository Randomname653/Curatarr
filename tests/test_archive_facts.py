"""The two sources behind the archive pillar: Wikidata facts and reception.

    python tests/test_archive_facts.py

Offline — no network, no model. The live behaviour of both was verified by
hand against real titles; what is frozen here is the shape.

The reception check exists because one exit from build_reception returned two
values where every other returned four. The caller unpacked four, so every
film and show raised — and the exception was logged at debug level, which
made a total failure look like a slow walker for months. An arity mismatch
inside one function is invisible to the eye and trivial to assert.
"""
from _harness import check  # noqa: I001 - first: temp stores

import ast
from pathlib import Path

from tests.frontend_files import everything as _frontend_everything  # index.html + js/app.js

ROOT = Path(__file__).resolve().parents[1]


# ── every exit from build_reception must agree on how many values it returns ──

tree = ast.parse((ROOT / "src/services/reception.py").read_text(encoding="utf-8"))
fn = next(n for n in ast.walk(tree)
          if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
          and n.name == "build_reception")
arities = set()
for node in ast.walk(fn):
    if isinstance(node, ast.Return) and node.value is not None:
        # nested helpers defined inside would skew this; there are none today
        arities.add(len(node.value.elts) if isinstance(node.value, ast.Tuple) else 1)
check(f"build_reception returns one arity everywhere (found {sorted(arities)})",
      len(arities) == 1)
check("...and it is the four the caller unpacks", arities == {4})

src = (ROOT / "src/services/reception.py").read_text(encoding="utf-8")
check("the caller still unpacks four", "rec, rels, staff, finale = await build_reception" in src)

# ── Wikidata: shaping facts for a judge ─────────────────────────────────────

from src.services.wikidata import (
    _LOGIC_VERSION, _QUERY, _is_major, format_wikidata_line)

check("major awards are recognised",
      _is_major("Academy Award for Best Picture") and _is_major("Palme d'Or")
      and _is_major("Primetime Emmy Award for Outstanding Drama Series"))
check("a local festival prize is not",
      not _is_major("Fantasporto Audience Award")
      and not _is_major("Best Newcomer, Someplace Film Week"))
check("nothing is claimed about an empty award", not _is_major(""))

check("an adaptation reads as one",
      format_wikidata_line({"source_author": "Person AC",
                            "source_work": "Film AZ"})
      == "adapted from Film AZ by Person AC")
check("a known author without a named work still reads",
      "by Person AN" in format_wikidata_line({"source_author": "Person AN"}))
check("awards are named, not counted",
      format_wikidata_line({"awards": ["Palme d'Or", "Academy Award for Best Sound"]})
      == "won Palme d'Or, Academy Award for Best Sound")
check("a title with only minor awards reports the count honestly",
      format_wikidata_line({"award_count": 4}) == "4 recorded awards (none major)")
check("both halves combine",
      format_wikidata_line({"source_author": "Writer Z", "source_work": "Film X",
                            "awards": ["Academy Award for Best Picture"]})
      == "adapted from Film X by Writer Z; won Academy Award for Best Picture")
check("nothing known -> no line", format_wikidata_line({}) == "")

check("the query version is derived from the query itself",
      _LOGIC_VERSION == __import__("hashlib").sha1(
          _QUERY.encode("utf-8")).hexdigest()[:8])
check("the query asks for the source and its author",
      "wdt:P144" in _QUERY and "wdt:P50" in _QUERY and "wdt:P166" in _QUERY)

# ── wiring ──────────────────────────────────────────────────────────────────

me = (ROOT / "src/services/media_enricher.py").read_text(encoding="utf-8")
check("the facts reach the judge as their own line, beside the distilled prose",
      'add("On record"' in me and '"wikidata":             raw.get("wikidata")' in me)

re_ = (ROOT / "src/services/recommendations_engine.py").read_text(encoding="utf-8")
check("and are warmed before the verdict with the other two sources",
      "topup_wikidata" in re_ and "topup_reception" in re_
      and "topup_significance" in re_)

check("a standalone runner exists to clear the backlog",
      (ROOT / "scripts/facts_speedrunner.py").exists())

# -- the backfill offer, and when it stops being one -----------------------
# A fresh install has none of this data and the daily tick fills it at a pace
# suited to a library that is already running. The panel offers the walkers
# on demand and removes itself once a source is covered, because a button for
# a finished job is clutter.

from src.services import archive_backfill as ab

from src.services.i18n import dictionary  # noqa: E402
check("every source has a completeness test, and its label and blurb in both dictionaries",
      all("done" in spec for spec in ab.SOURCES.values())
      and all(f"kb.source.{k}.{part}" in dictionary(lang) for k in ab.SOURCES
              for part in ("label", "blurb") for lang in ("en", "de")))
check("every archive source is covered",
      set(ab.SOURCES) == {"external_ids", "significance", "reception",
                          "wikidata", "omdb"})

# A title with no IMDb id can never gain OMDb or Wikidata; counting it as
# outstanding would pin coverage below the threshold and leave a button that
# cannot finish its own job.
check("a title that cannot be looked up counts as settled",
      ab.SOURCES["omdb"]["done"]({"title": "x"})
      and ab.SOURCES["wikidata"]["done"]({"title": "x"}))
check("...but one that CAN be looked up and has not been does not",
      not ab.SOURCES["omdb"]["done"]({"title": "x", "imdb_id": "tt1"})
      and not ab.SOURCES["wikidata"]["done"]({"title": "x", "imdb_id": "tt1"}))

check("the threshold is a real ceiling, not 100%", 50 < ab.THRESHOLD_PCT < 100)

_router = (ROOT / "src/routers/enrichment.py").read_text(encoding="utf-8")
for route in ("/backfill-status", "/backfill/{source}", "/backfill/{source}/stop"):
    check(f"endpoint {route} exists", f'"{route}"' in _router)
check("starting a backfill is admin-only",
      "def start_backfill(" in _router and "require_admin" in _router)
check("a running backfill can be asked to stop mid-run",
      "should_stop=lambda: _backfill_running.get(source) is not token" in _router)

_html = _frontend_everything()
check("the panel exists and is refreshed with the page",
      'id="backfill-panel"' in _html and "loadBackfillPanel();" in _html)
check("it removes itself when nothing is worth offering",
      "if (!d || !d.any_offer)" in _html)

from src.services import app_context
check("the curator knows the panel disappears on purpose",
      "Finish the backfill" in app_context.APP_MAP_BLOCK
      and "disappears on its own" in app_context.APP_MAP_BLOCK)

_cust = (ROOT / "src/services/data_custodian.py").read_text(encoding="utf-8")
check("a daily tick carries the remainder for the new source",
      "custodian_wikidata" in _cust)

# -- ids the *arr already had ---------------------------------------------
# OMDb and Wikidata both key on the IMDb id, and a quarter of the library had
# none: anime is enriched from AniList and never touches TMDB. Sonarr knew the
# id for most of those titles all along. Matching is timid on purpose - a
# wrong id is not a gap, it is a confident statement about another work.

from src.services.external_ids import _index, _norm, _unprefixed

check("punctuation is not identity", _norm("Anime ZC:ZERO") == _norm("Anime ZC ZERO"))
check("nothing is normalised out of nothing", _norm("") == "" and _norm(None) == "")

one = _index([{"title": "Series L", "imdbId": "tt1", "tvdbId": 7}])
check("a single library entry is claimed", one[_norm("Series L")]["imdb_id"] == "tt1")

alt = _index([{"title": "Anime A Romaji", "imdbId": "tt2",
               "alternateTitles": [{"title": "Anime A"}]}])
check("alternate titles are indexed too — anime is filed under romanisations",
      _norm("Anime A") in alt)

clash = _index([{"title": "Twins", "imdbId": "tt3"}, {"title": "Twins", "imdbId": "tt4"}])
check("two entries sharing a name are refused, not guessed",
      _norm("Twins") not in clash)

same = _index([{"title": "Series L", "imdbId": "tt1"},
               {"title": "series  l!", "imdbId": "tt1"}])
check("...but the same work listed twice is still claimed",
      same.get(_norm("Series L"), {}).get("imdb_id") == "tt1")

check("an entry with no ids at all contributes nothing",
      _index([{"title": "Nameless"}]) == {})

check("the stored key is unprefixed before writing back",
      _unprefixed("v2:raw:anime:x") == "raw:anime:x"
      and _unprefixed("raw:anime:x") == "raw:anime:x")

# -- and the year, which decides which of two same-named works it is -------
# Audited against an independent anidb->tvdb mapping, the name step agreed on
# all but a handful of the checkable anime. The one true error was a cached
# entry dated to a later CGI film claiming the id of an older series of the
# same name.
# Both records carried a year; nothing looked at it.

from src.services.external_ids import FAMILIES, _by_id, _match, _year_ok

check("a year can only veto, never invent agreement",
      _year_ok(None, 1990) and _year_ok(2010, None) and _year_ok(None, None))
check("a season straddling New Year still matches", _year_ok(2010, 2011))
check("twenty years apart is a different work", not _year_ok(2010, 1990))

_SERIES = [{"title": "Series M", "year": 1990,
            "tvdbId": 900001, "imdbId": "tt0000001"}]
_FILMS = [{"title": "Series M", "year": 2010,
           "tmdbId": 900002, "imdbId": "tt0000002"}]


def _idx(series, films):
    return {"tv": {"by_name": _index(series), "by_id": _by_id(series)},
            "movie": {"by_name": _index(films), "by_id": _by_id(films)}}


BOTH, TV_ONLY = _idx(_SERIES, _FILMS), _idx(_SERIES, [])

check("anime is looked for in Radarr as well as Sonarr — anime films live there",
      FAMILIES["anime"] == ("tv", "movie") and FAMILIES["show"] == ("tv",))

rec, how = _match({"title": "Series M", "year": 2010},
                  BOTH, FAMILIES["anime"])
check("the film's year picks the film, not the same-named series",
      how == "title" and rec["imdb_id"] == "tt0000002")

rec, how = _match({"title": "Series M", "year": 1990},
                  BOTH, FAMILIES["anime"])
check("...and the series' year picks the series", rec["imdb_id"] == "tt0000001")

rec, how = _match({"title": "Series M", "year": 2010},
                  TV_ONLY, FAMILIES["anime"])
check("with only the wrong-year work on offer, nothing is claimed",
      rec is None and how is None)

rec, how = _match({"title": "Series M"},
                  TV_ONLY, FAMILIES["anime"])
check("an entry with no year of its own is still matched by name",
      how == "title" and rec["imdb_id"] == "tt0000001")

# SERIES K: the series is 1990 and the first film is 1991, so the film
# survives the one-year slack and both candidates stand. An exact year is the
# stronger claim and takes it.
_TV_A = [{"title": "SERIES K", "year": 1990, "tvdbId": 900003,
           "imdbId": "tt0000101"}]
_FILM_A = [{"title": "SERIES K", "year": 1991, "tmdbId": 900004,
             "imdbId": "tt0000102"}]
rec, how = _match({"title": "SERIES K", "year": 1990},
                  _idx(_TV_A, _FILM_A), FAMILIES["anime"])
check("an exact year beats a neighbour that only survived the slack",
      how == "title" and rec["imdb_id"] == "tt0000101")

# Series N is a 1988 series AND a 1988 film. Nothing separates
# them, so nothing is claimed.
_SAME = [{"title": "Series N", "year": 1988, "tvdbId": 900005,
          "imdbId": "tt9900001"}]
_SAME_F = [{"title": "Series N", "year": 1988, "tmdbId": 1,
            "imdbId": "tt9900002"}]
rec, how = _match({"title": "Series N", "year": 1988},
                  _idx(_SAME, _SAME_F), FAMILIES["anime"])
check("two works of the same name AND the same year stay refused",
      rec is None and how is None)

rec, how = _match({"title": "A Name Nobody Files It Under", "tvdb_id": 900001},
                  BOTH, FAMILIES["anime"])
check("an id join needs no title at all, and is reported as exact",
      how == "tvdb" and rec["imdb_id"] == "tt0000001")

check("an id two works claim identifies nothing",
      _by_id([{"title": "A", "tvdbId": 5, "imdbId": "tt1"},
              {"title": "B", "tvdbId": 5, "imdbId": "tt2"}]) == {})

check("how the match was made is recorded, not merely that it was",
      'fields["ids_from_arr"] = how' in
      (ROOT / "src/services/external_ids.py").read_text(encoding="utf-8"))
check("claims made under the older, looser rule are re-judged",
      "def _recheck" in
      (ROOT / "src/services/external_ids.py").read_text(encoding="utf-8"))

check("the id harvest is offered before the sources that need it",
      list(ab.SOURCES).index("external_ids") < list(ab.SOURCES).index("omdb")
      and list(ab.SOURCES).index("external_ids") < list(ab.SOURCES).index("wikidata"))

# -- addressing a title, rather than guessing where it lives ----------------
# Raw entries are filed under the LIBRARY's title while the stored "title" is
# the enriched one, so "Series P: Extra" holds a row titled
# "Series P", and "Series Q" one titled "SERIES Q". Every top-up
# rebuilt its lookup key from title[:40], missed, found no row to write, and
# returned "nothing to do" — so the walker reported success and the title
# stayed outstanding for ever. Most pending Wikidata titles were
# unreachable that way; carrying the key the row was READ from fixes it.

import inspect
from src.services.media_enricher import topup_omdb, topup_significance
from src.services.reception import topup_reception
from src.services.wikidata import topup_wikidata

check("the key a row was read from survives into the walker's work list",
      '"cache_id": raw.get("_cache_id")' in
      (ROOT / "src/services/archive_backfill.py").read_text(encoding="utf-8"))

for fn in (topup_significance, topup_omdb, topup_reception, topup_wikidata):
    check(f"{fn.__name__} accepts it",
          "cache_id" in inspect.signature(fn).parameters)

_ab = (ROOT / "src/services/archive_backfill.py").read_text(encoding="utf-8")
for mod in ("src/services/media_enricher.py", "src/services/reception.py",
            "src/services/wikidata.py"):
    src_ = (ROOT / mod).read_text(encoding="utf-8")
    check(f"{Path(mod).name} tries it FIRST, before any rebuilt key",
          "(cache_id, anilist_id" in src_)

# Titles carry colons — "Artist BQ: Album MI" — so the split
# that recovers the key tail has to be bounded.
check("a key tail survives colons in the title",
      ab._key_tail("v2:raw:anime:Artist BQ: Album MI")
      == "Artist BQ: Album MI")
check("...with or without the cache-version prefix",
      ab._key_tail("raw:movie:Film A") == "Film A")
check("a malformed key yields nothing rather than a wrong address",
      ab._key_tail("raw:movie") == "" and ab._key_tail("nonsense") == "")

# -- silence is not emptiness ----------------------------------------------
# A TMDB 429 and "this film has no reviews" both arrived as an empty list, and
# an outage was stamped as a permanent "no community data": about a quarter of the
# checked titles carried nothing at all, indistinguishably. OMDb had the
# INVERSE bug: "Movie not found!" (definitive) was treated as transient, so
# the title stayed pending for ever and was re-queried on every walk.

from src.services.reception import (
    RECEPTION_LOGIC_V, TransientSourceError, _reception_settled)

check("a checked entry with content is settled",
      _reception_settled({"reception_checked": True, "reception": "x"}))
check("a checked-but-empty entry from before the distinction is re-offered",
      not _reception_settled({"reception_checked": True}))
check("...but only once — the version stamp settles it",
      _reception_settled({"reception_checked": True,
                          "reception_v": RECEPTION_LOGIC_V}))
check("an unchecked entry is simply open", not _reception_settled({}))
check("the backfill's done-test IS the settled-test",
      ab.SOURCES["reception"]["done"] is ab._has_reception
      and not ab.SOURCES["reception"]["done"]({"reception_checked": True}))

_rc = (ROOT / "src/services/reception.py").read_text(encoding="utf-8")
check("a source that did not answer raises instead of returning emptiness",
      _rc.count("raise TransientSourceError") >= 3)
check("...and the top-up does not stamp on it",
      "except TransientSourceError" in _rc)
check("the condenser being busy is not an answer either",
      'TransientSourceError("condenser did not answer")' in _rc)
check("every stamp now carries the logic version",
      '"reception_v": RECEPTION_LOGIC_V' in _rc)

_me3 = (ROOT / "src/services/media_enricher.py").read_text(encoding="utf-8")
check("OMDb 'not found' is definitive and gets stamped",
      '"not found" in err' in _me3)
check("OMDb quota exhaustion is transient and does not",
      "return None            # transient — quota, bad key, anything else" in _me3)
check("the top-up distinguishes None from {}",
      "if omdb is None:" in _me3)

check.done()
