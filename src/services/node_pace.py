"""How fast the node's card usually answers, and when it has slowed to a crawl.

A card that is a little too full still answers: Windows swaps the model in and
out, Ollama reports it as fully on the GPU, and the memory in use reads the
same as on a good day. Only the speed tells, so it is measured against the
node's own usual pace, per model and window.

services/pc_guard feeds every model call on the node through here. A call that
took far too long, or does not come back in time, holds the node: it counts as
busy (process_monitor.pc_busy), new work goes to the server, and the game
watcher unloads its models. It is tried again after a quarter of an hour, and
after twice as long each time it is still slow.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)

SLOW = 4                 # this many times slower than usual is an overflow
LOST_S = 30.0            # and this much time lost: fetching an idle model back takes ~20 s
MIN_CALLS = 5            # no verdict before this many measured calls
KEEP_CALLS = 30
MIN_READ, MIN_WRITE = 200, 20       # tokens; fewer say nothing about the pace
MIN_WAIT_S = 60.0        # every call gets this long
LOAD_S = 20.0            # on top of reading and writing: loading the model
TIMEOUT_SHARE = 0.75     # of the call's own timeout, so there is time to move
HOLD_S = 15 * 60
MAX_HOLD_S = 2 * 3600
FORGET_AFTER = 4         # holds in a row: this pace is the new normal
REASON = "replies far slower than usual, its card is probably too full"

_pace: dict = {}         # "model|window|layers" -> {"read": [tok/s], "write": [tok/s]}
_hold: dict = {"until": 0.0, "row": 0}
_changed: dict = {"dirty": False}


def reset() -> None:
    """Forget everything (tests)."""
    _pace.clear()
    _hold.update(until=0.0, row=0)
    _changed["dirty"] = False


def _key(payload: dict) -> str:
    o = payload.get("options") or {}
    return f"{payload.get('model')}|{o.get('num_ctx')}|{o.get('num_gpu')}"


def _usual(key: str, what: str) -> Optional[float]:
    """The usual tokens per second: the upper quartile, so a few slow calls
    do not lower it. None until enough calls were measured."""
    seen = (_pace.get(key) or {}).get(what) or []
    return sorted(seen)[len(seen) * 3 // 4] if len(seen) >= MIN_CALLS else None


def holding(now: Optional[float] = None) -> bool:
    """The node is left alone because its card crawled."""
    return (time.time() if now is None else now) < _hold["until"]


def hold(payload: dict, now: Optional[float] = None) -> float:
    """Leave the node alone for a while; returns the seconds."""
    now = time.time() if now is None else now
    _hold["row"] += 1
    seconds = min(HOLD_S * 2 ** (_hold["row"] - 1), MAX_HOLD_S)
    _hold["until"] = now + seconds
    if _hold["row"] >= FORGET_AFTER:
        _pace.pop(_key(payload), None)
        _hold["row"] = 0
        _changed["dirty"] = True
    logger.warning("[node] %s: no work for it for %d min", REASON, seconds // 60)
    return seconds


def note(payload: dict, done: dict, now: Optional[float] = None) -> bool:
    """A finished call with Ollama's own timing. True: it crawled, and the
    node is now held."""
    key, lost, healthy, rates = _key(payload), 0.0, True, {}
    for what, count, took, least in (("read", "prompt_eval_count", "prompt_eval_duration", MIN_READ),
                                     ("write", "eval_count", "eval_duration", MIN_WRITE)):
        n, ns = done.get(count) or 0, done.get(took) or 0
        if n < least or ns <= 0:
            continue
        rates[what] = n / ns * 1e9
        usual = _usual(key, what)
        if usual is not None and rates[what] < usual / SLOW:
            healthy = False
            lost += ns / 1e9 - n / usual
    if lost > LOST_S:
        hold(payload, now)
        return True
    if not healthy:
        return False
    for what, rate in rates.items():
        seen = _pace.setdefault(key, {}).setdefault(what, [])
        seen.append(round(rate, 1))
        del seen[:-KEEP_CALLS]
        _changed["dirty"] = True
        _hold["row"] = 0
    return False


def wait_limit(payload: dict, timeout: Optional[float]) -> Optional[float]:
    """Seconds until Ollama must have started to answer: the first word of a
    streamed reply, the whole of any other. None while the pace is unknown."""
    key = _key(payload)
    read, write = _usual(key, "read"), _usual(key, "write")
    if read is None or write is None:
        return None
    chars = sum(len(str(m.get("content") or "")) for m in payload.get("messages") or [])
    need = LOAD_S + chars / 3 / (read / SLOW)
    if payload.get("stream", True) is False:
        predict = int((payload.get("options") or {}).get("num_predict") or 0)
        if predict <= 0:
            return None         # open-ended: no telling how long it writes
        need += predict / (write / SLOW)
    need = max(MIN_WAIT_S, need)
    return min(need, timeout * TIMEOUT_SHARE) if timeout else need


def restore(text: Optional[str]) -> None:
    """The pace as pc_host stored it before the restart."""
    for key, seen in json.loads(text or "{}").items():
        _pace.setdefault(key, {w: list(seen.get(w) or []) for w in ("read", "write")})


def unsaved() -> Optional[str]:
    """What to store, or None when nothing changed; ``saved`` confirms it."""
    return json.dumps(_pace) if _changed["dirty"] else None


def saved() -> None:
    _changed["dirty"] = False
