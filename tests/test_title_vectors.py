"""Titles' query vectors are embedded once and kept (services/title_vectors).

* the second ask for the same titles embeds nothing and gives the same
  vectors; a changed text, another model or other weights embeds again,
* a title the embedder refuses is None and asked again, not stored,
* a store that cannot be read or written costs time, not vectors,
* the background run covers every library title and says when it is through,
* the deletion scan's memory lookup reads the same store.

    python tests/test_title_vectors.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

import src.services.deletion_candidates as dcand  # noqa: E402
import src.services.embed_service as es  # noqa: E402
import src.services.episodic_memory as epm  # noqa: E402
import src.services.title_vectors as tv  # noqa: E402

PROF = {**es.get_profile(), "model": "model-a", "digest": "d1"}
es.get_profile = lambda: PROF
asked: list = []
refuse: set = set()


async def post(model, inputs, num_ctx, gpu=False):
    asked.extend(inputs)
    return [[] if any(r in t for r in refuse) else [float(len(t)), 1.0 + sum(map(ord, t)) % 97, 0.3]
            for t in inputs]


es._post_embed = post


def ask(texts, **kw):
    asked.clear()
    return asyncio.run(tv.title_vectors(texts, **kw)), len(asked)


texts = [f"Film {i} — Drama — a plot" for i in range(40)]
first, n1 = ask(texts + texts[:2])
again, n2 = ask(texts + texts[:2])
fresh = asyncio.run(es.embed_queries(texts))
check("each distinct title is embedded once", n1 == 40 and n2 == 0, (n1, n2))
check("the stored vectors come back in order, unchanged", again == first or all(
    max(abs(a - b) for a, b in zip(x, y)) < 1e-6 for x, y in zip(again, first)))
check("...and are embed_queries' own", all(
    max(abs(a - b) for a, b in zip(x, y)) < 1e-6 for x, y in zip(again, fresh)))
check("a changed text is embedded again", ask([texts[0] + "!"])[1] == 1)
PROF["digest"] = "d2"
check("other weights under the same name: again", ask(texts[:3])[1] == 3)
PROF["model"] = "model-b"
check("another model: again", ask(texts[:3])[1] == 3)

refuse.add("Film X")
got, _ = ask(["Film X — Drama", "Film Y — Drama"])
check("a refused title is None, the others are not", got[0] is None and got[1] is not None)
refuse.clear()
check("...and is asked again next time, alone", ask(["Film X — Drama", "Film Y — Drama"])[1] == 1)

read, write = tv._read, tv._write


def broken(*_a):
    raise OSError("disk")


tv._read = tv._write = broken
got, n = ask(texts[:5])
check("a broken store: embedded, nothing lost", n == 5 and all(got))
tv._read, tv._write = read, write
got, n = ask([f"Late {i}" for i in range(5)], budget_s=0)
check("no time left: nothing embedded, the vectors stay None", n == 0 and got == [None] * 5)

items = [{"title": f"Series {i}", "genres": ["Drama", "Crime"], "overview": "p" * 400} for i in range(6)]
check("the profile is name, genres and 200 characters of plot",
      tv.title_profile(items[0]) == "Series 0 — Drama, Crime — " + "p" * 200, tv.title_profile(items[0]))


async def fetch(category=None):
    return items


dcand._fetch_arr_candidates = fetch
asked.clear()
check("the background run embeds every library title and is through",
      asyncio.run(tv.run_title_vectors()) is True and len(asked) == 6, len(asked))
asked.clear()
vecs = asyncio.run(epm._embed_queries([tv.title_profile(i) for i in items]))
check("the memory lookup finds them ready", not asked and all(vecs), asked)
refuse.add("Series 9")
items.append({"title": "Series 9"})
check("a title still missing: not through yet", asyncio.run(tv.run_title_vectors()) is False)

check.done()
