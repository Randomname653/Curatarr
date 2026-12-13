"""The IMDb id -> English Wikipedia article join (wikidata.resolve_enwiki_article),
called directly over a fake Wikidata API. Every id, entity and title invented.

    python tests/test_wikidata_sitelink.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import httpx

from src.services import wikidata as wd

_Real = httpx.AsyncClient
calls: list = []
# What the fake answers: the entity the search finds per id, and per entity
# its P345 claims and enwiki sitelink. "fail" names a step that answers 500,
# or "drop" for a connection that never answers.
api = {"hits": {}, "entities": {}, "fail": None}


def route(request: httpx.Request) -> httpx.Response:
    p = dict(request.url.params)
    step = "search" if p.get("list") == "search" else "entity"
    calls.append(step)
    if api["fail"] == step:
        return httpx.Response(500, json={})
    if api["fail"] == "drop":
        raise httpx.ConnectError("connection dropped", request=request)
    if step == "search":
        imdb = p["srsearch"].split("P345=", 1)[1]
        hit = api["hits"].get(imdb)
        return httpx.Response(200, json={"query": {"search": [{"title": hit}] if hit else []}})
    ent = api["entities"].get(p["ids"], {})
    body = {"claims": {"P345": [{"mainsnak": {"datavalue": {"value": v}}}
                                for v in ent.get("claims", ())]},
            "sitelinks": {"enwiki": {"title": ent["enwiki"]}} if ent.get("enwiki") else {}}
    return httpx.Response(200, json={"entities": {p["ids"]: body}})


class _Mocked(_Real):
    def __init__(self, *a, **k):
        k.pop("verify", None)
        super().__init__(*a, transport=httpx.MockTransport(route), **k)

httpx.AsyncClient = _Mocked


def resolve(imdb_id, **answers):
    api.update(hits={}, entities={}, fail=None)
    api.update(answers)
    calls.clear()
    wd._pause_until = 0.0
    return asyncio.run(wd.resolve_enwiki_article(imdb_id))


FILM = {"tt0900101": "Q900101"}
check("the id names the entity and the entity names its article",
      resolve("tt0900101", hits=FILM,
              entities={"Q900101": {"claims": ["tt0900101"], "enwiki": "Film LA (2024 film)"}})
      == "Film LA (2024 film)" and calls == ["search", "entity"], calls)
check("an entity whose claims do not carry the id is not the work, whatever search found",
      resolve("tt0900101", hits=FILM,
              entities={"Q900101": {"claims": ["tt0900199"], "enwiki": "Film LB"}}) == "")
check("...nor one with no IMDb claim at all",
      resolve("tt0900101", hits=FILM, entities={"Q900101": {"enwiki": "Film LB"}}) == "")
check("an entity without an English article is definitive nothing",
      resolve("tt0900101", hits=FILM, entities={"Q900101": {"claims": ["tt0900101"]}}) == "")
check("no entity carries the id: definitive nothing, one call",
      resolve("tt0900102") == "" and calls == ["search"], calls)
check("a search hit that is not an item is not an entity",
      resolve("tt0900101", hits={"tt0900101": "Property:P345"}) == "" and calls == ["search"],
      calls)

# tt0000000 exists on Wikidata as a placeholder attached to a real film, so
# an all-zero id must join nothing and ask nobody.
for zero in ("tt0000000", "tt0", "0000000"):
    check("an all-zero placeholder id joins nothing: " + zero,
          resolve(zero, hits={zero: "Q1"}, entities={"Q1": {"claims": [zero], "enwiki": "Film LC"}})
          == "" and calls == [], calls)
check("no id asks nobody", resolve("") == "" and calls == [])

check("a search that fails is transient, not nothing",
      resolve("tt0900101", hits=FILM, fail="search") is None)
check("...and so is an entity read that fails",
      resolve("tt0900101", hits=FILM, fail="entity",
              entities={"Q900101": {"claims": ["tt0900101"], "enwiki": "Film LA"}}) is None)
check("...and so is a connection that drops", resolve("tt0900101", hits=FILM, fail="drop") is None)

httpx.AsyncClient = _Real
check.done()
