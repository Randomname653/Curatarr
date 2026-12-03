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


# ── reading an answer ────────────────────────────────────────────────────────
# Last.fm puts the verdict in the body's ``error`` code, and the HTTP status
# around it is not reliable: "not found" (6) arrives as 404 or as 200, a rate
# limit (29) as 429 or as 200. Reading the status alone kept every unknown
# artist "unavailable" for good, and froze a throttled 200 into a week-long
# "not found" (API audit, 2026-12-03).
MISS_CODES = frozenset({6})                      # no such artist / track / album
CONFIG_CODES = frozenset({4, 9, 10, 13, 26})     # auth, session, key, signature, suspended key
# 33 "Pro Required": the key works, but its owner has no Last.fm Pro. Not in
# Last.fm's published list; seen live on 2026-12-03 on every call, where it
# was read as an outage and kept every music profile due for good.
PLAN_CODES = frozenset({33})
# A refused or plan-less key sits out this long, then one call asks again.
PAUSE_S = 24 * 3600


class LastfmTransient(Exception):
    """Last.fm gave no verdict: throttled, down, or an answer we cannot read.
    The work stays due."""


class LastfmConfigError(LastfmTransient):
    """The key or the account is refused. No verdict either; said once as a
    warning, so the owner sees it."""


_said: set = set()


def read(resp: httpx.Response) -> Optional[dict]:
    """The answer's JSON, or None when Last.fm says the thing does not exist
    (error 6). Raises LastfmTransient (LastfmConfigError for a refused key)
    for every other error, a 5xx, and a body that is not a JSON object."""
    try:
        data = resp.json()
    except ValueError:
        raise LastfmTransient(f"HTTP {resp.status_code}, not JSON") from None
    if not isinstance(data, dict):
        raise LastfmTransient(f"HTTP {resp.status_code}, unexpected answer")
    err = data.get("error")
    if err is None:
        if resp.status_code >= 400:
            raise LastfmTransient(f"HTTP {resp.status_code}")
        note_accepted()
        return data
    try:
        code = int(err)
    except (TypeError, ValueError):
        code = -1
    if code in MISS_CODES:
        return None
    msg = f"Last.fm error {code}: {str(data.get('message') or '')[:120]}"
    if code not in _said:            # the first of each code per process, so the log shows what Last.fm says
        _said.add(code)
        (logger.warning if code in CONFIG_CODES else logger.info)("[lastfm] %s (HTTP %s)", msg, resp.status_code)
    if code in PLAN_CODES or code in CONFIG_CODES:
        _pause()
        _note_refused(msg, "plan" if code in PLAN_CODES else "")
        raise LastfmConfigError(msg)
    raise LastfmTransient(msg)


def _pause() -> None:
    """Hold Last.fm back (settings.lastfm_key reads "") until PAUSE_S is up
    or the key changes: the rest of the run goes on without it instead of
    every artist waiting on a call that cannot succeed."""
    from src.config import pause_service, settings
    key = settings._key("lastfm", settings.LASTFM_API_KEY, even_paused=True)
    if key:
        pause_service("lastfm", key, PAUSE_S)
        logger.warning("[lastfm] paused for %d h: Last.fm will not serve this key", PAUSE_S // 3600)


def _note_refused(msg: str, why: str = "") -> None:
    """The bell's "Last.fm refuses Curatarr's key" (key_health). ``read`` is
    sync and runs on the event loop: the note is written in the background."""
    from src.services import key_health
    if str(key_health._mem.get("lastfm") or "").startswith("refused"):
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        key_health.refused_sync("lastfm", msg, why)
        return
    from src.services.bg_tasks import track_task     # kept until done: a bare task can be collected
    track_task(key_health.refused("lastfm", msg, why), name="lastfm_key_refused")


def note_accepted() -> None:
    """A Last.fm answer without an error: clears a refused-key notice."""
    from src.services import key_health
    if key_health._mem.get("lastfm") == "ok":
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        key_health.accepted_sync("lastfm")
        return
    from src.services.bg_tasks import track_task
    track_task(key_health.accepted("lastfm"), name="lastfm_key_accepted")


def as_list(value) -> list:
    """A Last.fm list field: one entry arrives as a bare dict, none as "" or
    a missing key."""
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    return [value] if isinstance(value, dict) else []


def names(container, key: str) -> list:
    """``{"tag": [...]}``-style lists (tags, similar artists): the names, in
    order, whatever shape the container came in."""
    if not isinstance(container, dict):
        return []
    return [n for n in (e.get("name") for e in as_list(container.get(key))) if n]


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
    from src.services.http_client import UA
    return await client.get(BASE, params=params, headers=UA)
