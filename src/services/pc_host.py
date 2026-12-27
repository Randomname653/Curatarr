"""What Curatarr knows about the gaming PC (NAS move phase 2).

Curatarr on the NAS polls the PC agent (src/pc_agent.py) every POLL_S
seconds. The PC counts as AVAILABLE after one good answer, and as gone after
MISSES_DOWN missed ones in a row: one dropped packet must not flip the
routing, a powered-off PC must not hold work for the 5-10 minutes an HTTP
timeout would. A shutdown notice (the agent's goodbye, or ``shutting_down``
in a status) takes it away at once - DRAINING until it answers again
without the flag.

process_monitor reads ``snapshot()`` for game detection: the PC's processes
and GPU instead of the NAS's own. Without PC_AGENT_URL nothing here runs and
Curatarr reads its own machine, as before.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from src.services import node_pace

logger = logging.getLogger(__name__)

POLL_S = 5
MISSES_DOWN = 2
TIMEOUT_S = 3.0

_state: dict = {"available": False, "draining": False, "misses": 0, "busy": False,
                "off_hours": False, "paused": False, "paused_until": None,
                "busy_reason": "", "snapshot": None, "seen_at": 0.0, "changed_at": 0.0,
                "generation": 0,
                "reason": "never polled"}


def _settings():
    from src.config import settings
    return settings


def token() -> str:
    t = getattr(_settings(), "PC_AGENT_TOKEN", None)
    t = t.get_secret_value() if hasattr(t, "get_secret_value") else (t or "")
    return str(t).strip()


def configured() -> bool:
    """A PC agent is set up: its URL and the shared token."""
    return bool((getattr(_settings(), "PC_AGENT_URL", "") or "").strip() and token())


def available() -> bool:
    return bool(_state["available"])


def busy() -> bool:
    """A game runs on the PC or something else holds its card (judged on
    the NAS from the PC's report, every poll - process_monitor.pc_busy)."""
    return bool(_state["busy"])


def gone_key() -> str:
    """What a chat turn says when it moves to the server."""
    return "chat.status.node_slow" if node_pace.holding() else "chat.status.node_gone"


def off_hours() -> bool:
    """Outside the node's working hours (services/node_schedule), or paused
    from its tray ("Stop working")."""
    return bool(_state["off_hours"])


def paused() -> bool:
    """The node's tray says "Stop working" (its last report)."""
    return bool(_state["paused"])


def apply_hours(allowed: bool) -> None:
    """The working-hours verdict plus the tray's pause: either one keeps
    work off the card."""
    set_off_hours(_state["paused"] or not allowed)


def _taking_work() -> bool:
    return bool(_state["available"] and not _state["draining"] and not _state["busy"]
                and not _state["off_hours"])


def generation() -> int:
    """Counts the times the PC STOPPED taking work (gone, draining, busy).
    A call on the PC that sees it change was cut off (services/pc_guard)."""
    return int(_state["generation"])


def _note_lost(was_taking: bool) -> None:
    if was_taking and not _taking_work():
        _state["generation"] += 1


def set_busy(value: bool, reason: str = "") -> None:
    was = _taking_work()
    if bool(value) != _state["busy"]:
        logger.info("[node] %s %s", node_name(), f"busy ({reason}) - no new work for its card"
                    if value else "free again")
    _state.update(busy=bool(value), busy_reason=reason if value else "")
    _note_lost(was)


def set_off_hours(value: bool) -> None:
    """The working hours closed (or opened): like a game starting, the node
    takes no new work and a call running on it is cut off (the generation
    moves on, services/pc_guard)."""
    was = _taking_work()
    if bool(value) != _state["off_hours"]:
        logger.info("[node] %s %s", node_name(),
                    ("paused from its tray" if _state["paused"] else "outside its working hours")
                    + " - no work for its card" if value else "taking work again")
    _state["off_hours"] = bool(value)
    _note_lost(was)


def snapshot() -> Optional[dict]:
    """The PC's last report while it is available, else None."""
    return _state["snapshot"] if _state["available"] else None


def build() -> Optional[dict]:
    """The PC checkout's update state from its last report (src/self_update):
    {"head", "latest", "behind", "can_update", "reason"}, or None (an older
    agent, or the PC is not available)."""
    snap = snapshot()
    b = (snap or {}).get("build")
    return b if isinstance(b, dict) else None


# ── the node's name ────────────────────────────────────────────
# Not "the gaming PC": a node, named like a Tdarr node. It reports a name of
# its own (PC_AGENT_NAME on the node, else its computer name), and the owner
# can rename it here for good. Both are kept in app_state, so the name shows
# while the node is away and after a restart.
NAME_MAX = 40
_CUSTOM_KEY = "node_name"
_REPORTED_KEY = "node_name_reported"
DEFAULT_NAME = "the node"
_names: dict = {"custom": "", "reported": "", "loaded": False, "dirty": False}


def clean_name(name) -> str:
    """A name as stored: printable, single-spaced, at most NAME_MAX long."""
    s = " ".join(str(name or "").split())
    return "".join(ch for ch in s if ch.isprintable())[:NAME_MAX].strip()


def node_name(cap: bool = False) -> str:
    """What the UI and the log call the node: the owner's name for it, else
    the one it reports, else "the node" ("The node" with ``cap``)."""
    name = _names["custom"] or _names["reported"]
    if name:
        return name
    return DEFAULT_NAME.capitalize() if cap else DEFAULT_NAME


async def load_names() -> None:
    """Read the stored names once (the first poll does it, off the loop)."""
    if _names["loaded"]:
        return
    from src.services.app_state import aget_state
    try:
        _names["custom"] = clean_name(await aget_state(_CUSTOM_KEY))
        _names["reported"] = clean_name(await aget_state(_REPORTED_KEY))
        _names["loaded"] = True
    except Exception as e:  # noqa: BLE001 - a name is cosmetic; the next poll retries
        logger.debug("[node] stored names unreadable: %s", e)


async def set_custom_name(name) -> str:
    """Rename the node; an empty name goes back to the reported one."""
    from src.services.app_state import aset_state
    value = clean_name(name)
    await aset_state(_CUSTOM_KEY, value)
    _names["custom"] = value
    _names["loaded"] = True
    logger.info("[node] renamed to %s", value or f"its own name ({node_name()})")
    return node_name()


def _note_reported(report: dict) -> None:
    node = report.get("node") if isinstance(report.get("node"), dict) else {}
    name = clean_name(node.get("name"))
    if name and name != _names["reported"]:
        _names["reported"] = name
        _names["dirty"] = True


# ── when the node last took work ────────────────────────────────
# Deletion runs wait for the node (ollama_hosts.PC_ONLY), but not forever:
# once it has not been free for JUDGE_FALLBACK_HOURS the server judges with
# its own model. The moment is kept in app_state, so a restart of the server
# does not reset the clock; written at most every FREE_WRITE_S.
_FREE_KEY = "node_last_free"
FREE_WRITE_S = 600
_free: dict = {"at": 0.0, "stored": 0.0, "loaded": False, "start": time.time()}


def last_free() -> float:
    """When the node last took work (epoch seconds). Before it was ever
    seen: when this server started, so a node that never answers counts as
    away since then."""
    return _free["at"] or _free["start"]


async def _load_free() -> None:
    if _free["loaded"]:
        return
    from src.services.app_state import aget_state
    try:
        stored = float(await aget_state(_FREE_KEY) or 0)
    except (TypeError, ValueError):
        stored = 0.0
    except Exception as e:  # noqa: BLE001 - unreadable: the clock starts now
        logger.debug("[node] last-free time not read: %s", e)
        stored = 0.0
    _free.update(at=max(_free["at"], stored), stored=stored, loaded=True)


async def _note_free() -> None:
    """The node takes work now: move the clock, store it now and then."""
    now = time.time()
    _free["at"] = now
    if now - _free["stored"] < FREE_WRITE_S:
        return
    from src.services.app_state import aset_state
    try:
        await aset_state(_FREE_KEY, str(int(now)))
        _free["stored"] = now
    except Exception as e:  # noqa: BLE001 - kept in memory, written next time
        logger.debug("[node] last-free time not stored: %s", e)


# The node's card size from its last report, kept like the clock above:
# Settings shows the bench's advice for the node while it is away too.
_VRAM_KEY = "node_vram_mb"
# Its system RAM the same way (newer agents report it; an older
# agent leaves it 0 = unknown, and the node's advice skips the RAM check).
_RAM_KEY = "node_ram_mb"
# How fast its card usually answers (services/node_pace).
_PACE_KEY = "node_pace"
_card: dict = {"vram_mb": 0, "stored": 0, "ram_mb": 0, "ram_stored": 0, "loaded": False}


def last_vram_mb() -> int:
    """The total memory of the node's card as it last reported it (0: never)."""
    return int(_card["vram_mb"])


def last_ram_mb() -> int:
    """The node's total system RAM as it last reported it (0: never)."""
    return int(_card["ram_mb"])


async def _load_card() -> None:
    if _card["loaded"]:
        return
    from src.services.app_state import aget_state
    try:
        _card["stored"] = _card["vram_mb"] = int(float(await aget_state(_VRAM_KEY) or 0))
        _card["ram_stored"] = _card["ram_mb"] = int(float(await aget_state(_RAM_KEY) or 0))
    except Exception as e:  # noqa: BLE001 - unreadable: the next report sets it
        logger.debug("[node] card size not read: %s", e)
    try:
        node_pace.restore(await aget_state(_PACE_KEY))
    except Exception as e:  # noqa: BLE001 - unreadable: it is learned anew
        logger.debug("[node] pace not read: %s", e)
    _card["loaded"] = True


async def _note_card(report: dict) -> None:
    from src.services.app_state import aset_state
    await _note_ram(report)
    pace = node_pace.unsaved()
    if pace is not None:
        try:
            await aset_state(_PACE_KEY, pace)
            node_pace.saved()
        except Exception as e:  # noqa: BLE001 - kept in memory, written next time
            logger.debug("[node] pace not stored: %s", e)
    gpu = report.get("gpu") if isinstance(report, dict) else None
    if not (isinstance(gpu, (list, tuple)) and len(gpu) >= 2):
        return
    try:
        total = int(float(gpu[1]))
    except (TypeError, ValueError):
        return
    if total <= 0:
        return
    _card["vram_mb"] = total
    if total != _card["stored"]:
        try:
            await aset_state(_VRAM_KEY, str(total))
            _card["stored"] = total
        except Exception as e:  # noqa: BLE001 - kept in memory, written next time
            logger.debug("[node] card size not stored: %s", e)


async def _note_ram(report: dict) -> None:
    from src.services.app_state import aset_state
    try:
        ram = int(float((report or {}).get("ram_mb") or 0)) if isinstance(report, dict) else 0
    except (TypeError, ValueError):
        return
    if ram <= 0:
        return
    _card["ram_mb"] = ram
    if ram != _card["ram_stored"]:
        try:
            await aset_state(_RAM_KEY, str(ram))
            _card["ram_stored"] = ram
        except Exception as e:  # noqa: BLE001 - kept in memory, written next time
            logger.debug("[node] RAM size not stored: %s", e)


def status() -> dict:
    """For the UI and the logs: available / draining / since when / why."""
    return {k: _state[k] for k in ("available", "draining", "busy", "busy_reason", "off_hours",
                                   "paused", "paused_until", "seen_at",
                                   "changed_at", "reason")} | {"last_free": last_free()} | {
        "configured": configured(), "build": build(), "name": node_name(),
        "name_custom": _names["custom"], "name_reported": _names["reported"]}


async def request_update(target: Optional[str] = None, post=None) -> "tuple[int, dict]":
    """Ask the agent to move its checkout to ``target`` - this server's
    commit (node_match), forward or back - and restart (POST /update).
    Without a target (a server that does not know its commit) the agent
    fast-forwards to its origin/main, as before. (HTTP status, body); the
    agent decides whether it can: it only moves along its own main.
    ``post(url, token, body)`` is injectable for tests."""
    url = _settings().PC_AGENT_URL.rstrip("/") + "/update"
    return await (post or _post_update)(url, token(), {"target": target} if target else {})


async def _post_update(url: str, tok: str, body: Optional[dict] = None) -> "tuple[int, dict]":
    import httpx
    from src.pc_agent import TOKEN_HEADER
    from src.services.http_client import tls_context
    # A fetch plus a fast-forward: seconds, not the poll's 3 s.
    async with httpx.AsyncClient(verify=tls_context(), timeout=120) as client:
        r = await client.post(url, headers={TOKEN_HEADER: tok}, json=body or {})
    try:
        body = r.json()
    except ValueError:
        body = {}
    return r.status_code, body if isinstance(body, dict) else {}


def _set(available: bool, reason: str, *, draining: bool = False) -> None:
    was = _taking_work()
    if available != _state["available"] or draining != _state["draining"]:
        _state["changed_at"] = time.time()
        logger.info("[node] %s %s (%s)", node_name(), "available" if available
                    else ("draining - no new work" if draining else "unavailable"), reason)
    _state.update(available=available, draining=draining, reason=reason)
    _note_lost(was)
    if not available:
        _state["snapshot"] = None


def record(report: Optional[dict], error: str = "") -> None:
    """One poll's outcome: the agent's report, or None with what went wrong."""
    if report is not None and isinstance(report, dict):
        _state["misses"] = 0
        _state["seen_at"] = time.time()
        if report.get("shutting_down"):
            _set(False, "shutting down", draining=True)
            return
        _state["snapshot"] = report
        until = report.get("paused_until")
        _state.update(paused=bool(report.get("paused")),
                      paused_until=until if isinstance(until, (int, float)) else None)
        _note_reported(report)
        _set(True, "agent answered")
        return
    _state["misses"] += 1
    if _state["available"] and _state["misses"] >= MISSES_DOWN:
        _set(False, f"{_state['misses']} polls unanswered ({error or 'no answer'})")
    elif not _state["available"] and not _state["draining"]:
        _state["reason"] = error or "no answer"


def goodbye(reason: str = "shutdown") -> None:
    """The agent's shutdown notice: stop sending work to the PC now."""
    _set(False, f"said goodbye ({reason})", draining=True)


async def poll_once(fetch=None) -> None:
    """One poll. ``fetch(url, token) -> dict`` is injectable for tests."""
    if not configured():
        return
    await load_names()
    await _load_free()
    await _load_card()
    url = _settings().PC_AGENT_URL.rstrip("/") + "/status"
    try:
        # One deadline for the whole call: httpx's timeout is per phase
        # (connect, read, ...), so a PC half away took 6-9 s, longer than
        # the POLL_S tick, and the scheduler skipped the next poll with a
        # warning.
        async with asyncio.timeout(TIMEOUT_S + 0.5):
            report = await (fetch or _fetch)(url, token())
    except asyncio.CancelledError:
        # The app is stopping (the scheduler cancels the poll in flight): no
        # missed poll, and no ERROR traceback in every shutdown's log.
        return
    except Exception as e:  # noqa: BLE001 - every failure is one missed poll
        record(None, f"{type(e).__name__}: {e}"[:200])
        # Away long enough, the server judges itself: a queued Analyze
        # starts then, without the node.
        await _kick_queue()
        return
    record(report)
    await _note_card(report)
    if _names["dirty"]:
        from src.services.app_state import aset_state
        try:
            await aset_state(_REPORTED_KEY, _names["reported"])
            _names["dirty"] = False
        except Exception as e:  # noqa: BLE001 - kept in memory, written next poll
            logger.debug("[node] reported name not stored: %s", e)
    # Split install: is the PC gaming? Judged here, every poll, so a game
    # that starts takes the PC out of the routing within seconds.
    from src.services.ollama_hosts import split
    if available() and split():
        from src.services.process_monitor import pc_busy
        try:
            value, why = await asyncio.to_thread(pc_busy, report)
        except Exception as e:  # noqa: BLE001 - fails closed: no verdict, no work for the PC
            logger.warning("[node] %s busy check failed: %s", node_name(), e)
            value, why = True, "busy check failed"
        set_busy(value, why)
    # The node's working hours (services/node_schedule), every poll: a
    # window that closes takes the node out within seconds, like a game.
    from src.services import node_schedule
    try:
        apply_hours(await asyncio.to_thread(node_schedule.allowed))
    except Exception as e:  # noqa: BLE001 - the last verdict stands until the next poll
        logger.warning("[node] %s working-hours check failed: %s", node_name(), e)
    # Same code, same bakes (services/node_match): re-checked here, so the
    # gate holds whether or not anyone looks at the bell.
    from src.services import node_match
    try:
        node_match.on_poll()
    except Exception as e:  # noqa: BLE001 - a missed check keeps the last answer
        logger.warning("[node] match check failed: %s", e)
    # The clock the deletion run's fallback reads: a node on other code or
    # with drifting bakes takes no work, so it is not "free" either.
    if _taking_work() and node_match.fit():
        await _note_free()
    # An Analyze queued while the node was away starts now (deletion_queue
    # asks judge_ready: the node free, or away long enough).
    await _kick_queue()


async def _kick_queue() -> None:
    from src.services import deletion_queue
    try:
        await deletion_queue.kick()
    except Exception as e:  # noqa: BLE001 - the next poll tries again
        logger.warning("[node] queued analysis not started: %s", e)


def card_working() -> bool:
    """Curatarr has a model call on the node's card right now (its lane in
    llm_priority): each poll tells the agent, whose tray shows it."""
    try:
        from src.services.llm_priority import lane
        from src.services.ollama_hosts import pc_host as pc_ollama
        h = pc_ollama()
        return bool(h and lane(h.url).active)
    except Exception:  # noqa: BLE001 - a tray colour; never a reason to miss a poll
        return False


async def _fetch(url: str, tok: str) -> dict:
    import httpx
    from src.pc_agent import SERVER_HEADER, TOKEN_HEADER, WORKING_HEADER
    from src.services.http_client import tls_context
    from src.services.node_match import server_sha
    headers = {TOKEN_HEADER: tok, WORKING_HEADER: "1" if card_working() else "0"}
    sha = server_sha()
    if sha:   # the agent answers whether it runs the same code (node_match)
        headers[SERVER_HEADER] = sha
    async with httpx.AsyncClient(verify=tls_context(), timeout=TIMEOUT_S) as client:
        r = await client.get(url, headers=headers)
    r.raise_for_status()
    return r.json()
