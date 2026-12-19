"""One chat message, one query embedding; slow waits say so in the log.

A chat message embedded the same text up to three times (the page help,
the library retrieval, the memory recall), each a round trip to Ollama.
embed_query keeps a query's vector for two minutes and lets a second ask
wait for one still on its way; a failure is never kept. run_chroma logs a
call that waited long for the one Chroma thread, with what ran when it was
queued.

    python tests/test_query_embed_memo.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import logging
import threading


import src.services.embed_service as es
from src.vector_store import chromadb_wrapper as cw

calls: list = []
answer = {"vec": [3.0, 4.0]}


async def fake_post(model, inputs, num_ctx, gpu=False):
    calls.append(list(inputs))
    await asyncio.sleep(0.05)
    return [answer["vec"]] if answer["vec"] else []

es._post_embed = fake_post
prof = {"model": "m", "prefixes": True, "num_ctx": 512}


async def three_at_once():
    return await asyncio.gather(es.embed_query("a question", profile=prof),
                                es.embed_query("a question", profile=prof),
                                es.embed_query("a question", profile=prof))

out = asyncio.run(three_at_once())
check("three asks for the same text at once: one call to Ollama, the same vector",
      len(calls) == 1 and out[0] == out[1] == out[2] == [0.6, 0.8], (calls, out))


async def later_and_other():
    a = await es.embed_query("a question", profile=prof)
    b = await es.embed_query("another question", profile=prof)
    c = await es.embed_query("a question", profile={**prof, "model": "m2"})
    return a, b, c

calls.clear()
es._query_memo.clear()
asyncio.run(three_at_once())
calls.clear()


async def same_loop_twice():
    await es.embed_query("x", profile=prof)
    first = len(calls)
    await es.embed_query("x", profile=prof)
    return first, len(calls)

check("within one loop the second ask is answered from memory", asyncio.run(same_loop_twice()) == (1, 1))
calls.clear()
asyncio.run(later_and_other())
check("another text or another model is embedded on its own", len(calls) == 3, calls)


async def mutate():
    v = await es.embed_query("y", profile=prof)
    v.append(9.9)
    return await es.embed_query("y", profile=prof)

check("a caller changing its vector does not change the kept one", asyncio.run(mutate()) == [0.6, 0.8])

calls.clear()
answer["vec"] = None


async def failing():
    a = await es.embed_query("z", profile=prof)
    answer["vec"] = [3.0, 4.0]
    b = await es.embed_query("z", profile=prof)
    return a, b

a, b = asyncio.run(failing())
check("a failure is never kept: the next ask tries again", a is None and b == [0.6, 0.8] and len(calls) == 2,
      (a, b, calls))

es._query_memo.clear()
calls.clear()


async def expired():
    await es.embed_query("w", profile=prof)
    key = next(iter(es._query_memo))
    t, loop, task = es._query_memo[key]
    es._query_memo[key] = (t - es._QUERY_MEMO_S - 1, loop, task)
    await es.embed_query("w", profile=prof)

asyncio.run(expired())
check("after two minutes the text is embedded again", len(calls) == 2, calls)


async def many():
    for i in range(es._QUERY_MEMO_MAX + 10):
        await es.embed_query(f"q{i}", profile=prof)

asyncio.run(many())
check("the memory stays bounded", len(es._query_memo) <= es._QUERY_MEMO_MAX, len(es._query_memo))

# ── the slow-embed line ──────────────────────────────────────────────────────
records: list = []


class _H(logging.Handler):
    def emit(self, r):
        records.append(r.getMessage())

logging.getLogger("src.services.embed_service").addHandler(_H())
logging.getLogger("src.vector_store.chromadb_wrapper").addHandler(_H())
for name in ("src.services.embed_service", "src.vector_store.chromadb_wrapper"):
    logging.getLogger(name).setLevel(logging.INFO)

es._query_memo.clear()
es._SLOW_EMBED_S = 0.01
asyncio.run(es.embed_query("slow one", profile=prof))
check("a slow query embedding says how long it took",
      any("a query embedding took" in r for r in records), records)

# ── the Chroma thread's wait ─────────────────────────────────────────────────
cw._SLOW_CHROMA_WAIT_S = 0.2
gate = threading.Event()


def bulk_read():
    gate.wait(2)
    return "bulk"


def small_query():
    return "hits"


async def queue_behind():
    first = asyncio.ensure_future(cw.run_chroma(bulk_read))
    await asyncio.sleep(0.05)
    second = asyncio.ensure_future(cw.run_chroma(small_query))
    await asyncio.sleep(0.3)
    gate.set()
    return await first, await second

records.clear()
got = asyncio.run(queue_behind())
check("run_chroma still returns each call's result", got == ("bulk", "hits"), got)
check("a call that waited for the Chroma thread says so, with what ran ahead",
      any("small_query waited" in r and "bulk_read" in r for r in records), records)

records.clear()
asyncio.run(cw.run_chroma(small_query))
check("a call that did not wait logs nothing", not records, records)

check.done()
