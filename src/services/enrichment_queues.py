"""
Curatarr - Enrichment queues

The titles a run has fetched, on their way to the summariser: one queue per
category, emptied in turn, by one consumer or by two that share the work.
"""

import asyncio
from typing import Awaitable, Callable, Iterable

# Queue depth per category: deep enough that the fetch lanes stay well ahead
# of the summariser, so a short stall there (a model reload) does not stop
# them.
_PREFETCH_DEPTH = 500
# Titles taken from one category before the next one has its turn.
_CONSUME_BATCH = 10


def _always() -> bool:
    return True


class FetchedItems:
    """One run's fetched titles. A queue per category, because in a shared one
    the lane with the fastest answers (raw-cache hits) fills it, and the other
    categories neither get summarised nor fetched."""

    def __init__(self, categories: Iterable[str]):
        self._turns = list(categories)
        self._queues: dict[str, asyncio.Queue] = {
            c: asyncio.Queue(maxsize=_PREFETCH_DEPTH) for c in self._turns}
        self._lanes_done: set = set()

    async def put(self, cat: str, item: dict, raw: dict) -> None:
        """Waits while the category's queue is full."""
        await self._queues[cat].put((item, raw))

    def lane_done(self, cat: str) -> None:
        """Nothing more comes for ``cat``."""
        self._lanes_done.add(cat)

    def _all_fetched(self) -> bool:
        return len(self._lanes_done) >= len(self._turns)

    def _finished(self) -> bool:
        return self._all_fetched() and all(q.empty() for q in self._queues.values())

    def discard(self) -> None:
        """Drop what still waits. Call it once no drain is left: after a
        cancel a fetch can be waiting in ``put`` for room that nobody would
        make again, and the run would wait for it forever."""
        for q in self._queues.values():
            while not q.empty():
                q.get_nowait()

    async def drain(self, consume: Callable[[dict, dict, str], Awaitable[None]], *,
                    stopped: Callable[[], bool],
                    may_take: Callable[[], bool] = _always) -> None:
        """Hand ``consume`` one title after the other, a few per category in
        turn, until all lanes are done and nothing is left. ``stopped`` ends
        it before the next round. ``may_take`` is asked before every title;
        while it says no the titles stay for another drain on the same
        queues, which takes the next one whenever it is done with its last."""
        while True:
            if stopped():
                break
            if not may_take():
                if self._finished():
                    break
                await asyncio.sleep(5)
                continue
            progressed = False
            for cat in self._turns:
                q = self._queues[cat]
                for _ in range(_CONSUME_BATCH):
                    if not may_take():
                        break
                    try:
                        item, raw = q.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    progressed = True
                    await consume(item, raw, cat)
            if not progressed:
                if self._all_fetched():
                    break
                await asyncio.sleep(0.25)
