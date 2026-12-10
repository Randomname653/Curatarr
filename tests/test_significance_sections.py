"""The significance answers read from a whole collection article, found and
handed back (services/significance_sections).

A series whose article is a redirect onto one section of an anthology had the
whole anthology read for its significance, so the other entries' awards could
be stored as its own. The read cuts to the section now; this
walker finds the answers stored before that. Invented titles, a fake
Wikidata and Wikipedia.

    python tests/test_significance_sections.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

from src.cache.metadata_cache import MetadataCache
from src.services import media_enricher as me
from src.services import significance_sections as ss
from src.services import wikidata

V = me._SIG_PROMPT_VERSION
SIG = {"significance_checked": True, "significance_v": V, "significance": "Won a prize."}
ROWS = {
    "raw:anime:101": {"title": "Series BV", "imdb_id": "tt0000101", **SIG},       # id -> section redirect
    "raw:movie:102": {"title": "Plain Film", "imdb_id": "tt0000102", **SIG},       # id -> its own article
    "raw:music:Track EQ": {"title": "Track EQ", **SIG},                     # name -> section redirect
    "raw:music:Artist KF": {"title": "Artist KF", **SIG},                         # name -> plain article
    "raw:show:103": {"title": "Old Rules", "imdb_id": "tt0000103",
                     "significance_checked": True, "significance_v": "0ld", "significance": "x"},
}
with MetadataCache() as mc:
    for k, v in ROWS.items():
        mc.set_cache(k, v, days=30)

asked = {"wd": [], "wp": []}


async def _articles(ids, **k):
    asked["wd"].append(sorted(ids))
    return {"tt0000101": "Series AX: Series BV", "tt0000102": "Plain Film"}


class _Resp:
    status_code = 200

    def __init__(self, body): self._b = body
    def json(self): return self._b


async def _wiki_get(client, params, **k):
    titles = params["titles"].split("|")
    asked["wp"].append(titles)
    return _Resp({"query": {
        "normalized": [{"from": "Series AX: Series BV", "to": "Series BV tales"}],
        "redirects": [{"from": "Series BV tales", "to": "Series AX", "tofragment": "Series BV"},
                      {"from": "Track EQ", "to": "Series AQ", "tofragment": "Track EQ"},
                      {"from": "Artist KF", "to": "Artist KF (band)"}]}})


wikidata.enwiki_articles = _articles
me._wiki_get = _wiki_get

r = asyncio.run(ss.run_section_recheck())
check("the rows read under today's rules are checked, the stale one is the walker's anyway",
      r == {"checked": 4, "affected": 2, "remaining": 0}, r)
check("one Wikidata query and one Wikipedia query for the whole batch",
      len(asked["wd"]) == 1 and len(asked["wp"]) == 1, asked)
check("a row with an IMDb id is looked up by its article, not by its name",
      "Series AX: Series BV" in asked["wp"][0] and "Series BV" not in asked["wp"][0], asked["wp"])

with MetadataCache() as mc:
    got = {k: mc.get_cache(k)["response"] for k in ROWS}
check("a section redirect (through Wikipedia's spelling) hands the answer back: text and stamp gone",
      "significance_v" not in got["raw:anime:101"] and "significance" not in got["raw:anime:101"],
      got["raw:anime:101"])
check("...by name too, for a row without an id", "significance_v" not in got["raw:music:Track EQ"])
check("an ordinary redirect or article keeps its answer and is marked done",
      all(got[k].get("significance") == "Won a prize." and got[k].get(ss.MARK) == 1
          for k in ("raw:movie:102", "raw:music:Artist KF")), got)
check("a row under older rules is left to the significance walker untouched",
      got["raw:show:103"].get("significance_v") == "0ld" and ss.MARK not in got["raw:show:103"])

asked["wd"].clear()
check("the next run has nothing to look at: the walk ends by itself",
      asyncio.run(ss.run_section_recheck()) == {"checked": 0, "affected": 0, "remaining": 0}
      and asked["wd"] == [])


async def _down(ids, **k):
    return None

with MetadataCache() as mc:
    mc.set_cache("raw:movie:104", {"title": "Late Film", "imdb_id": "tt0000104", **SIG}, days=30)
wikidata.enwiki_articles = _down
r = asyncio.run(ss.run_section_recheck())
with MetadataCache() as mc:
    late = mc.get_cache("raw:movie:104")["response"]
check("Wikidata not answering leaves the row due, nothing written",
      r["remaining"] == 1 and ss.MARK not in late and late.get("significance_v") == V, (r, late))

check.done()
