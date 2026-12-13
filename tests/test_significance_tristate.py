"""Significance walker: transient failures must not stamp 'checked'.

The catch: significance_checked=True with
NO text on a well-known film — fetch_significance returned None for
BOTH 'nothing documented' and 'Wikipedia/summarizer failed', and
topup_significance stamped either as checked forever. Thousands of
raw entries could sit in that state (most of them music, the rest movies,
anime and shows); they have to be unstamped for a re-check.

Contract now: str = significance, "" = DEFINITIVE nothing (stamp),
None = TRANSIENT (do NOT stamp — walker retries).

    python tests/test_significance_tristate.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio


import src.services.media_enricher as me


class FakeCache:
    def __init__(self):
        self.store = {"raw:movie:900001": {"response": {"title": "Film B"}}}
        self.writes = []
        self.dropped = []

    def get_cache(self, key):
        return self.store.get(key)

    def set_cache(self, key, value, days=None):
        self.writes.append((key, dict(value)))

    # Walkers write only the fields they own, so a concurrent walker's work is
    # not discarded. The double has to model that or the code under test takes
    # a path production never takes.
    def patch_cache(self, key, updates, drop=(), days=None):
        row = self.store.get(key)
        if not row:
            return False
        row["response"].update(updates)
        for field in drop:
            row["response"].pop(field, None)
        self.writes.append((key, dict(updates)))
        self.dropped.append(tuple(drop))
        return True

    def close(self):
        pass


def _run(sig_value):
    cache = FakeCache()
    real = me.fetch_significance

    async def _fake(title, media_type, year=None, also_known_as=(), imdb_id=None):
        return sig_value
    me.fetch_significance = _fake
    try:
        added = asyncio.run(me.topup_significance(
            "Film B", "movie", tmdb_id=900001, cache=cache))
    finally:
        me.fetch_significance = real
    return added, cache.writes, cache.dropped


added, writes, dropped = _run(None)
check("TRANSIENT (None): nothing stamped, nothing written",
      added is False and writes == [])

added, writes, dropped = _run("")
check("DEFINITIVE nothing (''): stamped checked, no significance text",
      added is False and len(writes) == 1
      and writes[0][1].get("significance_checked") is True
      and "significance" not in writes[0][1])
check("...and any text a previous version left is explicitly removed",
      dropped == [("significance",)])

added, writes, dropped = _run("Nominated for two Saturn Awards.")
check("real significance: stamped AND stored",
      added is True and writes[0][1].get("significance") ==
      "Nominated for two Saturn Awards.")

# ── which names of the work the fetcher is given ────────────────────────────
def _names(cache_id, media_type="anime", title="Romanised AA"):
    cache = FakeCache()
    cache.store = {f"raw:{media_type}:{cache_id}": {"response": {
        "title": title, "similar_titles": ["Other Work"], "imdb_id": "tt0900002"}}}
    seen = {}
    real = me.fetch_significance

    async def _fake(title, media_type, year=None, also_known_as=(), imdb_id=None):
        seen.update(aka=also_known_as, imdb=imdb_id)
        return ""
    me.fetch_significance = _fake
    try:
        asyncio.run(me.topup_significance(title, media_type, cache_id=cache_id, cache=cache))
    finally:
        me.fetch_significance = real
    return seen


got = _names("Anime AA")
check("the library's title is handed over as another name of the work",
      got.get("aka") == ("Anime AA",), got)
check("...never the titles of other works the entry recommends",
      "Other Work" not in got.get("aka", ()), got)
check("...and the raw entry's IMDb id rides along", got.get("imdb") == "tt0900002", got)
check.table("an id is not a name", [
    ("a numeric cache id", 900001, ()),
    ("...as text", "900001", ()),
    ("an *arr key", "sonarr:42", ()),
    ("a streaming key", "spotify:album:x", ()),
], lambda cid: _names(cid).get("aka"))

# ── fetch_significance itself: which failures are transient ────────────────
import httpx  # noqa: E402

from src.services import wikidata  # noqa: E402
from src.services import wikipedia_client as wc  # noqa: E402


class _Resp:
    def __init__(self, body, status=200):
        self._b, self.status_code, self.headers = body, status, {}

    def json(self):
        return self._b


class _Wiki:
    search = 200          # status of every search call
    hits: list = []
    extract = 404         # status of the extracts call on a matched hit

    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    async def get(self, url, params=None):
        if params.get("list") == "search":
            return _Resp({"query": {"search": [{"title": t} for t in _Wiki.hits]}}, _Wiki.search)
        if params["titles"] in _Wiki.hits:
            return _Resp({"query": {"pages": {"1": {"extract": "Short."}}}}, _Wiki.extract)
        return _Resp({"query": {"pages": {"1": {"extract": "Film B may refer to: a list"}}}})


async def _no_id(imdb_id, **k):
    return ""

httpx.AsyncClient = _Wiki
wikidata.resolve_enwiki_article = _no_id


def sig():
    return asyncio.run(wc.fetch_significance("Film B", "movie"))


_Wiki.search, _Wiki.hits = 404, []
check("no search attempt succeeded -> transient (None)", sig() is None)
_Wiki.search, _Wiki.hits = 200, ["Film B (album)", "Other Film"]
check("the search worked and nothing matches -> definitive ('')", sig() == "")
_Wiki.hits, _Wiki.extract = ["Film B (film)"], 404
check("the matched article's text did not come -> transient (None)", sig() is None)
_Wiki.extract = 200
check("the matched article has no substance -> definitive ('')", sig() == "")

check.done()
