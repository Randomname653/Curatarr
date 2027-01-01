"""
Curatarr - Enrichment lanes

A run's titles fetched side by side: every category in a lane of its own,
with as many workers as its source takes.
"""

import asyncio
import logging
from typing import Awaitable, Callable

from src.services.enrichment_queues import _CONSUME_BATCH, _PREFETCH_DEPTH

logger = logging.getLogger(__name__)

# Workers per category. Few on purpose: the summariser is the slower half of
# a run, and a source asked too fast answers 429 until the outage guard stops
# its category.
_LANE_WORKERS = {
    "movie": 4,   # OMDb first, TMDB only adds to it
    "show":  2,   # as for films
    "anime": 1,   # AniList takes one request at a time
    "music": 1,   # MusicBrainz takes one request a second
}
_OTHER_WORKERS = 4


async def fetch_in_lanes(items: list, fetch: Callable[[dict], Awaitable[None]], *,
                         stopped: Callable[[], bool],
                         lane_done: Callable[[str], None]) -> None:
    """Call ``fetch`` with every title, and return once no worker is left.
    One pool of workers for all would end up waiting for the slowest source,
    so each category has its own. ``stopped`` is asked before every title;
    ``lane_done`` is told each category whose last worker is through."""
    by_cat: dict[str, list] = {}
    for item in items:
        by_cat.setdefault(item["media_type"], []).append(item)

    async def _lane(cat: str, lane_items: list, n_workers: int) -> None:
        inbox: asyncio.Queue = asyncio.Queue()
        for item in lane_items:
            inbox.put_nowait(item)

        async def _worker() -> None:
            while True:
                if stopped():
                    return
                try:
                    item = inbox.get_nowait()
                except asyncio.QueueEmpty:
                    return
                await fetch(item)

        workers = [asyncio.create_task(_worker()) for _ in range(n_workers)]
        await asyncio.gather(*workers, return_exceptions=True)
        lane_done(cat)

    lanes = []
    for cat, lane_items in by_cat.items():
        n = _LANE_WORKERS.get(cat, _OTHER_WORKERS)
        logger.info("[enrichment] lane '%s': %d items, %d workers", cat, len(lane_items), n)
        lanes.append(asyncio.create_task(_lane(cat, lane_items, n)))

    logger.info(
        "[enrichment] Producer lanes started (%d categories, %d items total, "
        "per-cat output queue depth %d, round-robin consumer batch=%d). "
        "Consumer is the ceiling at ~16/min.",
        len(lanes), len(items), _PREFETCH_DEPTH, _CONSUME_BATCH,
    )
    await asyncio.gather(*lanes, return_exceptions=True)
