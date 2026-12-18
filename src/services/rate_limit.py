"""
Curatarr — per-user request budgets for the endpoints that turn ONE HTTP
request into LLM time or external-API spend.

The app is a household server on a LAN with one GPU. Every logged-in
member may chat, search and refresh their recommendations — that is the
product — but a script with a member token (or a stolen one) could queue
hundreds of curator generations, hammer the summarizer with search parses,
or stack recommendation refreshes for the same user. The global curator
gate serialises the GPU; it does not stop one caller from owning the queue.

Two small primitives, both in-process (one worker, one loop):

  * ``enforce(scope, key, limit, window_s)`` — sliding-window budget per
    (scope, key); raises 429 with a Retry-After header when exhausted.
  * ``InFlight`` — "one at a time per key" guard for long-running work
    (a chat generation, a recommendation refresh) so a second call returns
    409 instead of stacking.

Both fail OPEN on internal errors (a limiter bug must never lock the owner
out of their own server) and forget keys once their window expires.
"""
from __future__ import annotations

import itertools
import logging
import threading
import time
from typing import Hashable, Optional

from fastapi import HTTPException

from src.services.i18n import UserError

logger = logging.getLogger(__name__)

_BUCKETS: dict[tuple[str, str], list[float]] = {}
_LOCK = threading.Lock()
_MAX_KEYS = 5000
_FAIL_OPEN_WARN_S = 60.0
_fail_open_warned_at: Optional[float] = None   # None until the first warning

# Budgets. Generous for a human, tight for a script. Owner-tunable later via
# settings if a household ever hits them in earnest.
CHAT_MESSAGES_PER_5MIN = 30
SEARCH_PARSES_PER_MIN = 20
ARR_LOOKUPS_PER_MIN = 30
RECS_REFRESH_PER_10MIN = 2
MEMORY_FLUSHES_PER_MIN = 20
MUSIC_STARTS_PER_10MIN = 2
SYNC_TRIGGERS_PER_10MIN = 3
TASTE_RECOMPUTES_PER_10MIN = 3
ARR_REFRESHES_PER_10MIN = 3        # member-forced live arr pulls (Lidarr's takes minutes)
ANCHOR_CORRECTIONS_PER_10MIN = 5   # each drops a SHARED enrichment row → a re-fetch cascade
MEMBER_WISHES_PER_HOUR = 20        # each one is work for the owner in SoulSync
MEMBER_OPEN_WISHES = 50            # open wishes one member may hold at once
WRAPUP_GENERATIONS_PER_10MIN = 10  # each one is a facts build plus curator calls


def enforce(scope: str, key: Hashable, limit: int, window_s: float,
            refusal: str = "err.rate.too_many", **values) -> None:
    """Count one hit for (scope, key); raise 429 when more than ``limit``
    landed inside the last ``window_s`` seconds. ``refusal``: the dictionary
    key the user reads (services/i18n.UserError; ``retry`` is the seconds
    to wait)."""
    now = time.time()
    k = (scope, str(key))
    try:
        with _LOCK:
            hits = [t for t in _BUCKETS.get(k, ()) if now - t < window_s]
            if len(hits) >= limit:
                _BUCKETS[k] = hits
                retry = max(1, int(window_s - (now - hits[0])) + 1)
                raise UserError(429, refusal, headers={"Retry-After": str(retry)},
                                retry=retry, **values)
            hits.append(now)
            _BUCKETS[k] = hits
            if len(_BUCKETS) > _MAX_KEYS:
                for stale in [kk for kk, v in _BUCKETS.items() if not v or now - v[-1] > window_s]:
                    _BUCKETS.pop(stale, None)
    except HTTPException:
        raise
    except Exception:
        # Open on purpose (module docstring), never quietly: while this fires
        # the setup-code brute-force limit and every per-user budget are off.
        # Rate-limited - enforce() sits on hot request paths.
        global _fail_open_warned_at
        if _fail_open_warned_at is None or now - _fail_open_warned_at > _FAIL_OPEN_WARN_S:
            _fail_open_warned_at = now
            logger.warning("[rate_limit] limiter error on %r - request let through, "
                           "budgets NOT enforced", scope, exc_info=True)
        return   # fail open


def remaining(scope: str, key: Hashable, limit: int, window_s: float) -> int:
    """How many hits (scope, key) has left in the current window — for tests
    and status lines; never raises."""
    now = time.time()
    hits = [t for t in _BUCKETS.get((scope, str(key)), ()) if now - t < window_s]
    return max(0, limit - len(hits))


def reset(scope: Optional[str] = None) -> None:
    """Forget every bucket (or one scope) — tests and admin resets."""
    with _LOCK:
        if scope is None:
            _BUCKETS.clear()
        else:
            for k in [k for k in _BUCKETS if k[0] == scope]:
                _BUCKETS.pop(k, None)


class InFlight:
    """One long-running job per key at a time. ``try_enter`` returns False
    while the key is busy; always ``leave`` in a ``finally``.

    Entries expire after ``ttl_s`` on their own: a streaming generator that
    is never iterated (client gone before the first chunk) would otherwise
    hold the key for ever and lock that user out with 409s until a restart.

    Entering hands out a token; ``leave(key, token)`` clears the entry only
    while it is still that caller's. Without it, a job that outlived the TTL
    cleared the entry of the run let in after it, and a third ran beside
    the second. ``leave(key)`` with no token clears whatever holds the key."""

    def __init__(self, name: str, ttl_s: float = 900.0, refusal: str = "err.busy.job"):
        self.name = name
        self.refusal = refusal   # the dictionary key of the 409 (services/i18n)
        self.ttl_s = ttl_s
        self._active: dict[str, tuple[float, int]] = {}   # key -> (entered at, token)
        self._lock = threading.Lock()
        self._tokens = itertools.count(1)

    def try_enter(self, key: Hashable) -> Optional[int]:
        """The caller's token (truthy), or None while the key is busy."""
        with self._lock:
            k = str(key)
            now = time.time()
            held = self._active.get(k)
            if held is not None and now - held[0] < self.ttl_s:
                return None
            token = next(self._tokens)
            self._active[k] = (now, token)
            return token

    def leave(self, key: Hashable, token: Optional[int] = None) -> None:
        with self._lock:
            k = str(key)
            held = self._active.get(k)
            if held is not None and (token is None or held[1] == token):
                del self._active[k]

    def busy(self, key: Hashable) -> bool:
        held = self._active.get(str(key))
        return held is not None and time.time() - held[0] < self.ttl_s

    def enter_or_409(self, key: Hashable, refusal: Optional[str] = None) -> int:
        token = self.try_enter(key)
        if not token:
            raise UserError(409, refusal or self.refusal)
        return token


# Shared guards (module singletons; one process, one loop).
CHAT_IN_FLIGHT = InFlight("chat", refusal="err.busy.chat")
RECS_REFRESH_IN_FLIGHT = InFlight("recs-refresh", refusal="err.busy.recs")
TASTE_RECOMPUTE_IN_FLIGHT = InFlight("taste-recompute", refusal="err.busy.taste")
