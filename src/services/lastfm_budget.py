"""Every Last.fm call goes through here: at most two a second, at most a month's
budget a month.

Last.fm's API terms (last.fm/api/tos, read 2026-12-01) cap an
application at an average of two requests a second and 50,000 a month, and
ask for the API to be used dynamically instead of keeping copies. The matcher
used to run at four a second with no monthly count. ``LASTFM_MONTHLY_BUDGET``
(default 45,000, headroom under the 50,000) is counted in app_state, like
OMDb's daily one; when it is spent the call raises ``LastfmBudgetSpent``, which
every caller already handles as "Last.fm did not answer" (a transient miss:
nothing is stamped, the work stays queued for next month).
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Optional

import httpx

from src.config import settings
from src.database.runner import run_read, run_write

logger = logging.getLogger(__name__)

BASE = "https://ws.audioscrobbler.com/2.0/"
MIN_GAP_S = 0.5                       # two a second, over any five minutes
_gate: Optional[asyncio.Lock] = None
_gate_loop = None
_last_at = 0.0


class LastfmBudgetSpent(Exception):
    """This month's Last.fm budget is used up."""


def _month() -> str:
    return datetime.utcnow().strftime("%Y-%m")


def _limit() -> int:
    return int(getattr(settings, "LASTFM_MONTHLY_BUDGET", 45000) or 0)


def calls_this_month() -> int:
    """Calls spent this month; an unreadable counter reads as spent, so a
    broken app_state cannot hand out calls past the budget."""
    from src.services.app_state import get_state
    try:
        return int(get_state(f"lastfm_calls:{_month()}") or 0)
    except Exception as e:  # noqa: BLE001 - fail closed, said once per call
        if "no such table" in str(e).lower():
            return 0   # a fresh DB with no app_state yet
        logger.warning("[lastfm] call counter unreadable, counting the month as spent: %s", e)
        return 10 ** 9


def _spend() -> None:
    from src.services.app_state import get_state, set_state
    key = f"lastfm_calls:{_month()}"
    set_state(key, str(int(get_state(key) or 0) + 1))


async def get(client: httpx.AsyncClient, params: dict) -> httpx.Response:
    """``client.get`` of the Last.fm API: waits its turn (two a second across
    the whole app), counts the call, raises ``LastfmBudgetSpent`` past the
    budget. A limit of 0 turns the budget off."""
    global _gate, _gate_loop, _last_at
    limit = _limit()
    if limit > 0 and await run_read(calls_this_month) >= limit:
        raise LastfmBudgetSpent(f"Last.fm: this month's {limit} calls are spent")
    loop = asyncio.get_running_loop()
    if _gate is None or _gate_loop is not loop:   # a lock belongs to one loop
        _gate, _gate_loop = asyncio.Lock(), loop
    async with _gate:
        wait = MIN_GAP_S - (time.monotonic() - _last_at)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_at = time.monotonic()
    try:
        await run_write(_spend)
    except Exception as e:  # noqa: BLE001 - an uncounted call is budget the next check does not see
        logger.warning("[lastfm] budget note failed: %s", e)
    return await client.get(BASE, params=params)
