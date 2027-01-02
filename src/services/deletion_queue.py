"""An Analyze that waits for the node.

On a split install the deletion run judges on the node only - never on the
server's smaller model. "Run analysis" while the node is off, busy or
playing used to answer "run it again later", and nothing reminded anyone.
Now the request is kept (one per install: the run judges every category the
request names) and started by itself on the first poll that finds the node
free (pc_host.poll_once calls ``kick``). It survives a restart in app_state
and expires after MAX_AGE_S, so a node that stays away for a week does not
fire a stale analysis. A run that could not look at a single title (the arrs
gave no listing, another analysis was running) keeps the request and tries
again after RETRY_S.

The scheduled scan (scheduler's ARR sync) needs none of this: it stays due
and retries every tick on its own.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Optional, Union

from src.services.i18n import spec

logger = logging.getLogger(__name__)

STATE_KEY = "deletion_run_queued"
MAX_AGE_S = 7 * 86400
RETRY_S = 600

_mem: dict = {"loaded": False, "req": None, "task": None, "not_before": 0.0}

# The answers of an analysis that looked at no title, and what the banner
# says while the request waits for another try.
_NOT_RUN = {"msg.del.arr_unread": "msg.del.queued_arr",
            "del.activity_unavailable": "msg.del.queued_arr",
            "msg.del.running": "msg.del.queued_running"}


def _parse(raw) -> Optional[dict]:
    try:
        req = json.loads(raw or "null")
    except (TypeError, ValueError):
        return None
    return req if isinstance(req, dict) and req.get("user_id") else None


async def _load() -> None:
    if _mem["loaded"]:
        return
    from src.services.app_state import aget_state
    _mem["req"] = _parse(await aget_state(STATE_KEY))
    _mem["loaded"] = True


async def _store(req: dict) -> None:
    from src.services.app_state import aset_state
    await aset_state(STATE_KEY, json.dumps(req))
    _mem["req"] = req


async def queue(user_id: int, category: Optional[str], recent_only: bool, recent_days: int) -> dict:
    """Keep the request; a newer one replaces the older (the last click wins)."""
    req = {"user_id": int(user_id), "category": category or None,
           "recent_only": bool(recent_only), "recent_days": int(recent_days),
           "at": time.time()}
    await _store(req)
    _mem.update(loaded=True, not_before=0.0)
    logger.info("[deletions] analysis queued (%s) until the node is free", category or "all")
    return req


async def pending() -> Optional[dict]:
    """The queued request, if any (expired ones are dropped)."""
    await _load()
    req = _mem["req"]
    if req and time.time() - float(req.get("at") or 0) > MAX_AGE_S:
        await _clear()
        logger.info("[deletions] the queued analysis expired unrun")
        return None
    return req


async def _clear() -> None:
    from src.services.app_state import aset_state
    await aset_state(STATE_KEY, "")
    _mem["req"] = None


def _waits_for(out: dict) -> Optional[dict]:
    """The banner text when ``out`` (the analysis's answer) says that no
    title was looked at, else None."""
    said = out.get("message_i18n") or {}
    key = _NOT_RUN.get(said.get("i18n") or "")
    if not key:
        return None
    names = said.get("vars") or {}
    return spec(key, arrs=names.get("arrs") or names.get("names") or "", n=RETRY_S // 60)


async def _keep(req: dict, waits: dict) -> None:
    """Back into the queue, as old as it was; a newer request stays."""
    if await pending():
        return
    await _store({**req, "waits": waits})
    _mem["not_before"] = time.monotonic() + RETRY_S


def note(req: Optional[dict]) -> Union[str, dict, None]:
    """The banner text for a queued request (a spec where it waits for
    something other than the node)."""
    if not req:
        return None
    import time
    from src.services.ollama_hosts import fallback_hours, judge_ready
    if req.get("waits") and judge_ready():
        return req["waits"]
    from src.services.pc_host import last_free, node_name
    what = req.get("category") or "all categories"
    hours = fallback_hours()
    # Not forever: past JUDGE_FALLBACK_HOURS the server judges itself.
    left = hours * 3600 - (time.time() - last_free()) if hours >= 0 else None
    later = ("" if left is None else
             f" If it is still away in {_span(left)}, this server judges with its own model."
             if left > 0 else "")
    return (f"Analysis of {what} is queued: it starts by itself as soon as {node_name()} "
            f"is free.{later} The proposals below stay until then.")


def _span(seconds: float) -> str:
    h = max(1, round(seconds / 3600))
    return f"{h} hour{'s' if h != 1 else ''}" if h < 48 else f"{round(h / 24)} days"


async def kick() -> bool:
    """Start the queued analysis when the node can take it. Called every
    poll; cheap while nothing is queued. True when a run was started."""
    if _mem["loaded"] and _mem["req"] is None:
        return False
    t = _mem["task"]
    if t is not None and not t.done():
        return False
    if time.monotonic() < _mem["not_before"]:
        return False
    from src.services.ollama_hosts import judge_ready
    if not judge_ready():
        return False
    req = await pending()
    if not req:
        return False
    await _clear()
    from src.services.bg_tasks import track_task
    _mem["task"] = track_task(_run(req), name="deletion_run_queued")
    logger.info("[deletions] the node is free - starting the queued analysis (%s)",
                req.get("category") or "all")
    return True


async def _run(req: dict) -> None:
    from src.database.connection import get_db_session
    from src.database.models import User
    from src.database.runner import run_read
    from src.routers.recommendations import get_deletion_proposals

    def _user():
        with get_db_session() as db:
            u = db.query(User).filter(User.id == req["user_id"]).first()
            if u is not None:
                db.expunge(u)
            return u

    user = await run_read(_user)
    if user is None or not user.is_admin:
        logger.info("[deletions] the queued analysis's user is gone or no admin - dropped")
        return
    try:
        out = await get_deletion_proposals(category=req.get("category"), refresh=True,
                                           recent_only=bool(req.get("recent_only")),
                                           recent_days=int(req.get("recent_days") or 7),
                                           user=user)
        waits = _waits_for(out)
        if waits:
            await _keep(req, waits)
            logger.info("[deletions] queued analysis not run, kept for another try: %s", out.get("message"))
            return
        logger.info("[deletions] queued analysis done: %s",
                    out.get("message") or f"{len(out.get('proposals') or [])} proposals")
    except Exception as e:  # noqa: BLE001 - a background run; the log and the run banner say why
        logger.warning("[deletions] queued analysis failed: %s", e, exc_info=True)
