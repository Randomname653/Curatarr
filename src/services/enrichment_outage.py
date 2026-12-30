"""
Curatarr - Enrichment outage guard

When a run stops asking for a category: too many of its last titles got no
data, or several in a row got no answer at all. Both mean a source is down,
not that the titles are unknown. The rest of the category stays due, and the
not-found attempts the run counted there are taken back.
"""

import asyncio
import logging
from collections import deque
from typing import Iterable

from src.database.runner import run_write
from src.services import music_metadata
from src.services.enrichment_write import _rollback_attempts
from src.services.i18n import spec
from src.services.task_monitor import task_monitor

logger = logging.getLogger(__name__)

# A category stops when this share of its last _WINDOW titles got no data.
# Without it one outage writes thousands of titles down as not found.
_WINDOW = 50
_MISS_SHARE = 0.5
# ... or after this many titles in a row that no source answered.
_STREAK = 5


def _counts_toward_abort(te) -> bool:
    """Whether a transient failure counts toward the lane's abort streak.

    The streak is for an outage: an upstream answering 429/5xx or not at
    all. A fallback that is down while another source answered with a miss
    is not one (e.g. Jikan unreachable, AniList answering) — the item
    still stays due, but the lane goes on with the items the other source
    can serve, instead of five such items ending it for the run."""
    sources = getattr(te, "sources", None)
    if not sources:
        return True
    statuses = [st.get("status") for k, st in sources.items()
                if not str(k).startswith("_") and isinstance(st, dict)]
    return all(s in ("transient", "skipped") for s in statuses)


def _abort_reason(pcat: str, ratio: float, window: int) -> tuple[str, dict]:
    """Why the outage breaker stopped a category: (log line, task-card spec).
    A busy MusicBrainz is named as such: its 503s look like misses here, and
    "not found" sent the owner looking for a fault on our side."""
    pct = int(ratio * 100)
    share = f"{pct}% of the last {window} {pcat} items got no data"
    cat = spec(f"bell.cat.{pcat}")
    if pcat == "music":
        if music_metadata.mb_shed_recently():
            return (f"MusicBrainz is busy (it answered HTTP 503) — {share}; "
                    f"music stops for this run and is retried on the next",
                    spec("task.enrich.abort_mb_busy", cat=cat, pct=pct, n=window))
    return (f"{share} from any source — a source is likely down; "
            f"{pcat} stops for this run and is retried on the next",
            spec("task.enrich.abort_no_source", cat=cat, pct=pct, n=window))


class OutageGuard:
    """One run's guard, shared by all lanes; each category counts for itself.
    ``card`` is the run's task card, which says why a category stopped."""

    def __init__(self, card, categories: Iterable[str]):
        self._card = card
        self._recent: dict[str, deque] = {c: deque(maxlen=_WINDOW) for c in categories}
        self._streak: dict[str, int] = {c: 0 for c in categories}
        self._counted: dict[str, set] = {c: set() for c in categories}
        self._stopped: dict[str, str] = {}

    def stopped(self, cat: str) -> bool:
        return cat in self._stopped

    def answered(self, cat: str) -> None:
        """A title with data."""
        self._recent[cat].append("ok")
        self._streak[cat] = 0

    def missed(self, cat: str, key: str, *, counted: bool, expected: bool) -> None:
        """A title without data. ``counted``: the miss cost it an attempt.
        ``expected``: the miss says nothing about an outage, so it fills the
        window without weighing against the category and keeps its attempt."""
        if counted and not expected:
            self._counted[cat].add(key)
        recent = self._recent[cat]
        recent.append("answered" if expected else "not_found")
        if len(recent) < _WINDOW:
            return
        ratio = sum(1 for x in recent if x == "not_found") / len(recent)
        if ratio >= _MISS_SHARE and not self.stopped(cat):
            reason, card = _abort_reason(cat, ratio, _WINDOW)
            self._stopped[cat] = reason
            logger.warning(
                "[enrichment][%s] PRODUCER ABORT: %s. "
                "Remaining items stay at enriched=False; "
                "next run will retry them.", cat, reason,
            )
            task_monitor.log(self._card, card, level="warn")

    async def no_answer(self, cat: str, title: str, te) -> None:
        """A title whose fetch raised ``te`` (a TMDBTransientError): wait as
        long as the source asks. The streak is read after the wait, so an
        answer another worker got meanwhile keeps the category going."""
        if not _counts_toward_abort(te):
            logger.info(
                "[enrichment][%s] '%s' skipped, stays due: %s, another "
                "source answered with a miss", cat, title,
                te.body_snippet[:80])
            return
        self._streak[cat] += 1
        logger.warning(
            "[enrichment][%s] no source answered (HTTP %d) on '%s' — "
            "sleeping %.1fs then skipping (streak=%d). Body: %s",
            cat, te.status_code, title, te.retry_after_s,
            self._streak[cat], te.body_snippet[:80],
        )
        await asyncio.sleep(te.retry_after_s)
        if self._streak[cat] >= _STREAK and not self.stopped(cat):
            reason = (
                "5 titles in a row without an answer — backing "
                "off this category for the rest of the run"
            )
            self._stopped[cat] = reason
            logger.warning("[enrichment][%s] PRODUCER ABORT: %s", cat, reason)
            task_monitor.log(self._card, spec("task.enrich.abort_streak",
                                              cat=spec(f"bell.cat.{cat}")),
                             level="warn")

    async def take_back(self) -> None:
        """Give the titles of every stopped category the attempt back this
        run counted, so an outage does not eat their retry budget. Call it
        once no worker is left."""
        for cat, reason in self._stopped.items():
            keys = self._counted[cat]
            if not keys:
                continue
            try:
                n = await run_write(_rollback_attempts, keys)
                logger.warning(
                    "[enrichment][%s] rolled back %d not-found attempts after "
                    "the abort: %s", cat, n, reason)
            except Exception as e:
                logger.warning("[enrichment][%s] attempt rollback failed: %s", cat, e)
