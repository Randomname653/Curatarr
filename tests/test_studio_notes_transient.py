"""Studio and director notes: an upstream that did not answer is never
stamped as "no note".

A one-time failure answered as a definitive empty result would be stamped
for a year (_NOTE_CACHE_DAYS): Wikipedia silence read as "no article", a busy
summariser read as "NONE". Wikipedia and the summariser are faked; all names
are invented.

    python tests/test_studio_notes_transient.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
from types import SimpleNamespace

import httpx

import src.services.media_enricher as me
import src.services.studio_notes as sn


LONG = " ".join(["Studio filler sentence about animation work."] * 8)
wiki = {"search": None, "extract": None}     # None = no answer; Exception = raises


async def fake_wiki_get(client, params):
    v = wiki["search"] if params.get("list") == "search" else wiki["extract"]
    if isinstance(v, Exception):
        raise v
    if v is None:
        return None
    return httpx.Response(200, json=v)

me._wiki_get = fake_wiki_get


def lead(fn, name, search, extract=None):
    wiki.update(search=search, extract=extract)
    return asyncio.run(fn(name))


def hits(title):
    return {"query": {"search": [{"title": title}]}}


NO_HITS = {"query": {"search": []}}
for fn, name, kind in ((sn._wiki_studio_lead, "Studio GQ", "studio"),
                       (sn._wiki_person_lead, "Person GQ", "director")):
    check(f"{kind}: Wikipedia never answered -> None (no verdict)",
          lead(fn, name, None) is None)
    check(f"{kind}: a search that raised -> None",
          lead(fn, name, httpx.ConnectError("down")) is None)
    check(f"{kind}: a search that answered with nothing -> '' (no article)",
          lead(fn, name, NO_HITS) == "")
    check(f"{kind}: the article is there but its text did not come -> None",
          lead(fn, name, hits(name)) is None)
    page = {"query": {"pages": {"1": {"extract": f"{name} is a film director. " + LONG}}}}
    check(f"{kind}: an article that came -> its lead",
          (lead(fn, name, hits(name), page) or "").startswith(name))

chat = {"answers": []}     # per model: (status, content) or an Exception


class FakeOllama:
    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None):
        chat["asked"].append(json["model"])
        v = chat["answers"].pop(0)
        if isinstance(v, Exception):
            raise v
        return httpx.Response(v[0], json={"message": {"content": v[1]}})


def condense(*answers):
    chat.update(answers=list(answers), asked=[])
    return asyncio.run(sn._condense("Studio GQ", LONG))


_saved = (sn.ollama_client, sn.settings)
sn.ollama_client = FakeOllama
sn.settings = SimpleNamespace(SUMMARIZER_MODEL="sum-a", BASE_SUMMARIZER_MODEL="sum-b")
NOTE = "Studio GQ is known for hand-drawn period dramas."
try:
    check("condenser: both models down -> None (no verdict)",
          condense((503, ""), httpx.ConnectError("down")) is None
          and chat["asked"] == ["sum-a", "sum-b"])
    check("condenser: the model read it and said NONE -> '' (definitive)",
          condense((200, "NONE")) == "")
    check("condenser: the first model down, the second answers -> its note",
          condense((503, ""), (200, NOTE)) == NOTE)
finally:
    sn.ollama_client, sn.settings = _saved


class StampCache:
    def __init__(self):
        self.writes = []

    def get_cache(self, key):
        return None

    def set_cache(self, key, value, days=7):
        self.writes.append((key, value, days))


def ensure(fn, name, extract, note):
    async def fake_lead(_n):
        return extract

    async def fake_condense(_n, _e, **_k):
        return note

    saved = (sn._wiki_studio_lead, sn._wiki_person_lead, sn._condense)
    sn._wiki_studio_lead = sn._wiki_person_lead = fake_lead
    sn._condense = fake_condense
    cache = StampCache()
    try:
        return asyncio.run(fn(name, cache=cache)), cache.writes
    finally:
        sn._wiki_studio_lead, sn._wiki_person_lead, sn._condense = saved


for fn, name, kind in ((sn.ensure_studio_note, "Studio GR", "studio"),
                       (sn.ensure_director_note, "Person GR", "director")):
    check(f"{kind} note: Wikipedia silent -> None and no stamp",
          ensure(fn, name, None, NOTE) == (None, []))
    check(f"{kind} note: no model answered -> None and no stamp",
          ensure(fn, name, LONG, None) == (None, []))
    got, writes = ensure(fn, name, "", NOTE)
    check(f"{kind} note: no article -> stamped checked, no note",
          got is None and [w[1:] for w in writes] == [({"checked": True, "note": None}, sn._NOTE_CACHE_DAYS)])
    got, writes = ensure(fn, name, LONG, "")
    check(f"{kind} note: the model said NONE -> stamped checked, no note",
          got is None and [w[1:] for w in writes] == [({"checked": True, "note": None}, sn._NOTE_CACHE_DAYS)])
    got, writes = ensure(fn, name, LONG, NOTE)
    check(f"{kind} note: a note -> stamped with it",
          got == NOTE and [w[1:] for w in writes] == [({"checked": True, "note": NOTE}, sn._NOTE_CACHE_DAYS)])

check.done()
