"""A chat search goes ahead of the taste rebuild.

Everything that reads the vector store runs on one thread, and the rebuild
reads tens of thousands of vectors there: a chat search waited behind it.

- the search is taken between two blocks of a long read and before any
  other queued work, results and errors reach its caller;
- other queued work never runs in the middle of a long read;
- the long reads of the rebuild do let it pass;
- the rebuild after new plays does not start while somebody chats.

    python tests/test_chat_before_taste.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import threading

app_db()

import src.vector_store.chromadb_wrapper as cw  # noqa: E402

order: list = []


async def race():
    started, go = threading.Event(), threading.Event()

    def long_read():
        order.append("block 1")
        started.set()
        go.wait(5)
        cw.let_searches_pass()
        order.append("block 2")

    def search(word):
        order.append(f"search {word}")
        return word.upper(), threading.current_thread().name

    def broken():
        raise ValueError("no such index")

    bulk = asyncio.ensure_future(cw.run_chroma(long_read))
    await asyncio.to_thread(started.wait, 5)
    other = asyncio.ensure_future(cw.run_chroma(order.append, "other work"))
    found = asyncio.ensure_future(cw.run_chroma_first(search, "a"))
    failed = asyncio.ensure_future(cw.run_chroma_first(broken))
    dropped = asyncio.ensure_future(cw.run_chroma_first(search, "cancelled"))
    await asyncio.sleep(0.05)
    dropped.cancel()
    await asyncio.sleep(0)
    go.set()
    res = await found
    try:
        await failed
        err = None
    except ValueError as e:
        err = str(e)
    await asyncio.gather(bulk, other)
    return res, err, await cw.run_chroma_first(search, "b")


print("the vector store's thread")
(word, thread), err, (again, _t) = asyncio.run(race())
check("the search runs between two blocks, other work after the read",
      order == ["block 1", "search a", "block 2", "other work", "search b"], order)
check("...on the store's own thread, with its result", word == "A" and thread.startswith("chroma"), (word, thread))
check("...its error reaches the caller, the read goes on", err == "no such index", err)
check("on an idle thread it just runs", again == "B")
cw._searches.append(("never", None))
cw.let_searches_pass()
check("off that thread nothing is taken", len(cw._searches) == 1)
cw._searches.clear()

print("the long reads")
passes: list = []
real_pass, cw.let_searches_pass = cw.let_searches_pass, lambda: passes.append(1)


class _Coll:
    def get(self, ids=None, include=None, where=None, limit=None, offset=0):
        ids = ids if ids is not None else [str(i) for i in range(offset, min(offset + limit, 5000))]
        return {"ids": ids, "embeddings": [[1.0, 0.0]] * len(ids), "metadatas": [{}] * len(ids)}


w = cw.ChromaDBWrapper.__new__(cw.ChromaDBWrapper)
w.collection, w.collection_name = _Coll(), "invented"
w._phrases_collection = lambda: _Coll()
try:
    got = w._phrase_vectors([str(i) for i in range(1200)])
    n_phrases = len(passes)
    m = w.embeddings_for_domain("movie")
finally:
    cw.let_searches_pass = real_pass
check("theme phrases are read in blocks", len(got) == 1200 and n_phrases >= 2, n_phrases)
check("the vectors of a category too", len(m) == 5000 and len(passes) - n_phrases >= 2, len(passes) - n_phrases)

print("the chat's search")
import src.services.embed_service as es  # noqa: E402
import src.services.semantic_search as ss  # noqa: E402

used: list = []


async def _embed(q):
    return [1.0, 0.0]


async def _first(fn, *a, **k):
    used.append(k.get("n_results"))
    return {"ids": [[]], "documents": [[]], "metadatas": [[]], "distances": [[]]}

saved = (es.embed_query, cw.run_chroma_first, cw.get_chroma_db)
es.embed_query, cw.run_chroma_first, cw.get_chroma_db = _embed, _first, lambda: w
try:
    asyncio.run(ss.semantic_hits("something calm", 5, "movie", 1))
finally:
    es.embed_query, cw.run_chroma_first, cw.get_chroma_db = saved
check("goes first", used == [5], used)

print("the rebuild after new plays")
import src.services.data_custodian as dc  # noqa: E402
import src.services.llm_priority as lp  # noqa: E402
import src.services.scheduler as sched  # noqa: E402
from src.services.app_state import set_state  # noqa: E402

waits: list = []


async def _quiet(quiet_s=0, max_wait=0):
    waits.append((quiet_s, max_wait))

saved = (lp.wait_quiet, sched._gaming)
lp.wait_quiet, sched._gaming = _quiet, lambda: False
try:
    set_state("plex_followup_pending", "0")
    asyncio.run(dc._run_plex_followup())
    idle = list(waits)
    set_state("plex_followup_pending", "2026-01-01T00:00:00")
    asyncio.run(dc._run_plex_followup())
finally:
    lp.wait_quiet, sched._gaming = saved
check("waits for five quiet minutes, a quarter of an hour at most", waits == [(300, 900)], waits)
check("...and not at all without new plays", idle == [])

check.done()
