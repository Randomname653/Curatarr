"""The node's working hours: "the 4090 helps only
at night".

One daily window per node, like Plex's maintenance window: "always", or
only from ``start`` to ``end`` (crossing midnight allowed), in this
server's local time (the container's TZ). Outside it the node takes no
work, and a call running on it when the window closes is cut off at once
and retried here, the same as when a game starts (by design; Tdarr,
Unmanic and Plex let the running item finish instead). "Help now" lets the
node work outside its window for two hours and runs out by itself.

The game check (process_monitor.pc_busy) stays on top: inside the window a
running game still takes the node out. pc_host asks ``allowed()`` every
poll; the router writes through ``save()`` / ``help_now()``.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import Optional
from src.services.clock import household_now

_KEY = "node_schedule:pc"
_HELP_KEY = "node_schedule:pc:help_until"
HELP_S = 2 * 3600
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

# The stored schedule, read once and replaced on every write: pc_host asks
# every 5 s, on the event loop.
_cache: dict = {}


def valid_time(s: str) -> bool:
    return bool(_HHMM.match(s or ""))


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def in_window(now: datetime, start: str, end: str) -> bool:
    """``now`` lies in [start, end); a window whose end is earlier than its
    start runs over midnight (23:00-08:00)."""
    s, e, n = _minutes(start), _minutes(end), now.hour * 60 + now.minute
    if s == e:
        return True
    return s <= n < e if s < e else (n >= s or n < e)


def _load() -> dict:
    from src.services.app_state import get_state
    raw = get_state(_KEY) or ""
    try:
        d = json.loads(raw) if raw else {}
    except ValueError:
        d = {}
    sched = {"mode": "always", "start": "23:00", "end": "08:00"}
    if d.get("mode") == "window" and valid_time(d.get("start", "")) and valid_time(d.get("end", "")):
        sched = {"mode": "window", "start": d["start"], "end": d["end"]}
    try:
        until = float(get_state(_HELP_KEY) or 0)
    except ValueError:
        until = 0.0
    return sched | {"help_until": until}


def schedule() -> dict:
    """{"mode": "always"|"window", "start", "end", "help_until": epoch s}."""
    if not _cache:
        _cache.update(_load())
    return dict(_cache)


def forget() -> None:
    _cache.clear()


def save(mode: str, start: str = "", end: str = "") -> dict:
    """Store the node's hours. Raises ValueError on a bad mode or time."""
    from src.services.app_state import set_state
    if mode == "always":
        old = schedule()   # the last window is kept for the next switch back
        value = {"mode": "always", "start": old["start"], "end": old["end"]}
    elif mode == "window":
        if not (valid_time(start) and valid_time(end)) or start == end:
            raise ValueError("window needs two different HH:MM times")
        value = {"mode": "window", "start": start, "end": end}
    else:
        raise ValueError(f"unknown mode: {mode!r}")
    set_state(_KEY, json.dumps(value))
    forget()
    return schedule()


def help_now(on: bool = True, now: Optional[float] = None) -> dict:
    """The two-hour override; ``on=False`` ends it early."""
    from src.services.app_state import set_state
    until = ((now or time.time()) + HELP_S) if on else 0.0
    set_state(_HELP_KEY, str(until))
    forget()
    return schedule()


def allowed(now: Optional[datetime] = None, now_s: Optional[float] = None) -> bool:
    """The node may take work at this time (the game check aside)."""
    s = schedule()
    if s["mode"] != "window":
        return True
    if s["help_until"] > (now_s if now_s is not None else time.time()):
        return True
    return in_window(now or household_now(), s["start"], s["end"])


def view(now: Optional[datetime] = None, now_s: Optional[float] = None) -> dict:
    """For the node card: the schedule, whether it allows work now, the
    override's end and this server's clock (the window is in its time)."""
    now = now or household_now()
    t = now_s if now_s is not None else time.time()
    s = schedule()
    helping = s["mode"] == "window" and s["help_until"] > t
    return {"mode": s["mode"], "start": s["start"], "end": s["end"],
            "allowed": allowed(now, t), "help_until": s["help_until"] if helping else None,
            "server_time": now.strftime("%H:%M")}
