"""Facet backfill progress on the custodian's Activity card, run for real.

The backfill reports through ``task_monitor.update`` only. Its progress is
relative to the slice this tick works on (a resumed cursor must not count
titles done in earlier ticks, or the rate and ETA lie), the overall cursor
position goes into the message, and a long page reports every 25 titles
so the bar moves while it is written.

    python tests/test_facet_backfill_progress.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import src.services.facet_index as fi
import src.services.app_state as ast
import src.services.embed_service as es
import src.vector_store.chromadb_wrapper as cw
from src.services.task_monitor import task_monitor


class FakeChroma:
    def __init__(self, total, pages):
        self.total = total
        self.pages = pages          # offset -> number of titles on that page

    def get_count(self):
        return self.total

    def facets_count(self):
        return 0

    @property
    def collection(self):
        fake = self

        class _C:
            def get(self, include=None, limit=500, offset=0):
                n = fake.pages.get(offset, 0)
                return {"ids": [f"t{offset + i}" for i in range(n)],
                        "metadatas": [{"title": f"T{offset + i}", "domain": "movie",
                                       "genres": "", "themes": "alpha"}
                                      for i in range(n)]}
        return _C()


STATE = {}
ast.get_state = lambda k: STATE.get(k)
ast.set_state = lambda k, v: STATE.__setitem__(k, v)


async def _embed(texts, profile=None):
    return [[1.0, 0.0] for _ in texts]


es.embed_documents = _embed


async def _write(doc_id, title, domain, genres, themes, vec_map=None):
    return 1


fi._write_facets = _write

UPDATES = []


def _update(task, processed=None, total=None, message=None, level="info"):
    UPDATES.append((task, processed, total, message))
    return task


task_monitor.update = _update


class Card:
    """Records any attribute the backfill sets on the card itself."""

    def __init__(self):
        object.__setattr__(self, "direct", [])

    def __setattr__(self, name, value):
        self.direct.append(name)
        object.__setattr__(self, name, value)


def run(total, pages, cursor=None, task=None):
    STATE.clear()
    UPDATES.clear()
    if cursor is not None:
        STATE[fi._BACKFILL_CURSOR_KEY] = str(cursor)
    cw.get_chroma_db = lambda: FakeChroma(total, pages)
    return asyncio.run(fi.run_facet_backfill(task=task))


# ── a fresh run: one 60-title page ──────────────────────────────────────────

card = Card()
done = run(60, {0: 60}, task=card)
check("a small library completes in one tick", done is True)
check("every progress line goes through task_monitor.update on the card",
      UPDATES and all(u[0] is card for u in UPDATES))
check("nothing is written onto the card directly", card.direct == [])
check("the bar starts at 0 of this tick's slice",
      UPDATES[0][1:] == (0, 60, "0/60 titles indexed overall"))
check("a page reports every 25 titles while it is written",
      [u[1] for u in UPDATES if u[3] and "+" in u[3]] == [25, 50, 60])
check("the in-page lines carry the facet points written so far",
      [u[3] for u in UPDATES if u[1] in (25, 50)]
      == ["25/60 titles indexed overall (+25 facet points)",
          "50/60 titles indexed overall (+50 facet points)"])
check("the finished page lands at its full slice",
      UPDATES[-1][1:3] == (60, 60))

# ── a resumed run: the cursor already stands at 1,000 ────────────────────────

card = Card()
done = run(1060, {1000: 60}, cursor=1000, task=card)
processed = [u[1] for u in UPDATES]
check("a resumed tick counts only its own slice (starts at 0, not 1,000)",
      processed[0] == 0 and max(processed) == 60)
check("...against this tick's slice as the total",
      {u[2] for u in UPDATES} == {60})
check("the overall position goes into the message",
      UPDATES[0][3] == "1,000/1,060 titles indexed overall"
      and UPDATES[-1][3].startswith("1,060/1,060 titles indexed overall"))
check("in-page progress is relative to the slice too",
      [u[1] for u in UPDATES if u[3] and "(+" in u[3]] == [25, 50, 60])

# ── a big library: the slice is six pages, not the rest of the library ──────

run(100_000, {0: 500}, task=Card())
check("the slice total is this tick's six-page budget",
      UPDATES[0][1:] == (0, 3000, "0/100,000 titles indexed overall"))

# ── no card ──────────────────────────────────────────────────────────────────

check("without a card the backfill still runs and reports nothing",
      run(60, {0: 60}) is True and UPDATES == [])

check.done()
