"""Model updates (admin): is there new weights for a model in use, test old
against new, keep the pin or take the update. Logic: services/model_updates."""
import logging
from typing import Literal

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from src.database.models import User
from src.routers.auth import require_admin
from src.services.i18n import UserError, spec

logger = logging.getLogger(__name__)
router = APIRouter()

# Single-worker app: an in-process flag is enough and resets on reload,
# like the OMDb backfill guard (routers/enrichment.py).
# ``kind`` says what runs ("test" = pull + both sides + review, "review"
# = the review alone), so the bell and Maintenance can say which.
_running: dict = {"role": None, "kind": None, "since": None}


def _start(role: str, kind: str) -> None:
    from datetime import datetime, timezone
    _running.update(role=role, kind=kind, since=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def _stop() -> None:
    _running.update(role=None, kind=None, since=None)


def _running_view() -> dict | None:
    return dict(_running) if _running["role"] else None


@router.get("")
def status():
    from src.services import model_updates as mu
    return {"models": mu.public_view(mu.load_state()), "running": _running_view()}


@router.post("/check")
async def check():
    from src.services import model_updates as mu
    await mu.check_updates()
    return {"models": mu.public_view(mu.load_state()), "running": _running_view()}


def _note_eval_error(role: str, e: Exception) -> None:
    from src.services import model_updates as mu
    state = mu.load_state()
    if role in state:
        state[role]["eval_error"] = f"{type(e).__name__}: {e}"[:300]
        mu.save_state(state)


async def _compare_bg(role: str, user_id: int) -> None:
    from src.services import model_updates as mu
    from src.services.task_monitor import task_monitor
    task = task_monitor.create(name=spec("task.model_test.name", role=role), category="models")
    task_monitor.start(task)
    try:
        res = await mu.run_comparison(role, user_id, task=task)
        s = res["summary"]
        rec = None
        try:
            ev = await mu.run_evaluation(role, user_id, task=task)
            rec = spec("task.model_test.recommends", recommendation=ev["recommendation"])
        except Exception as e:   # the comparison stands even if the review fails
            logger.warning("[model update] %s review failed: %s", role, e)
            _note_eval_error(role, e)
            rec = spec("task.model_test.review_failed")
        task_monitor.done(task, [spec("task.model_test.done", same=s["verdicts_same"],
                                      compared=s["verdicts_compared"],
                                      pct=s["wording_similarity_pct"]), rec])
    except Exception as e:
        logger.warning("[model update] %s comparison failed: %s", role, e)
        state = mu.load_state()
        state.setdefault(role, {})["compare_error"] = str(e)
        mu.save_state(state)
        task_monitor.done(task, spec("task.model_test.failed", error=str(e)))
    finally:
        _stop()


@router.post("/{role}/compare")
async def compare(role: Literal["curator", "pitcher"], fresh: bool = False,
                  user: User = Depends(require_admin)):
    """Start the old-vs-new test. ``fresh``: a result exists and the owner
    wants the whole thing again — the result moves to the history and the
    new run draws titles the earlier ones did not use."""
    from src.services import model_updates as mu
    if _running["role"]:
        raise UserError(409, "err.modelupd.running", kind=_running['kind'], role=_running['role'])
    row = mu.load_state().get(role) or {}
    if row.get("status") != "update":
        raise UserError(409, "err.modelupd.none_pending")
    if row.get("comparison") and not fresh:
        raise UserError(409, "err.modelupd.has_result")
    state = mu.load_state()
    if fresh:
        mu.archive_comparison(state[role])
    state[role].pop("compare_error", None)
    state[role].pop("eval_error", None)
    # Saved BEFORE the running flag is set: a save that raised used to leave
    # _running set with no task behind it, so every action got 409 until a
    # restart. Tracked, so the shutdown drain cancels it and its rollback runs.
    mu.save_state(state)
    _launch(role, "test", _compare_bg(role, user.id))
    return {"started": True}


def _launch(role: str, kind: str, coro) -> None:
    from src.services.bg_tasks import track_task
    _start(role, kind)
    try:
        track_task(coro, name=f"model_update_{kind}_{role}")
    except BaseException:
        coro.close()
        _stop()
        raise


async def _evaluate_bg(role: str, user_id: int) -> None:
    from src.services import model_updates as mu
    from src.services.task_monitor import task_monitor
    task = task_monitor.create(name=spec("task.model_review.name", role=role), category="models")
    task_monitor.start(task)
    try:
        ev = await mu.run_evaluation(role, user_id, task=task)
        task_monitor.done(task, spec("task.model_review.done", recommendation=ev["recommendation"]))
    except Exception as e:
        logger.warning("[model update] %s review failed: %s", role, e)
        _note_eval_error(role, e)
        task_monitor.done(task, spec("task.model_review.failed", error=str(e)))
    finally:
        _stop()


@router.post("/{role}/evaluate")
async def evaluate(role: Literal["curator", "pitcher"], user: User = Depends(require_admin)):
    """Review an existing comparison again (or for the first time, for a
    result from before the review existed)."""
    from src.services import model_updates as mu
    if _running["role"]:
        raise UserError(409, "err.modelupd.running", kind=_running['kind'], role=_running['role'])
    if not (mu.load_state().get(role) or {}).get("comparison"):
        raise UserError(409, "err.modelupd.compare_first")
    state = mu.load_state()
    state[role].pop("eval_error", None)
    mu.save_state(state)
    _launch(role, "review", _evaluate_bg(role, user.id))
    return {"started": True}


class DecideRequest(BaseModel):
    action: Literal["update", "stay"]


@router.post("/{role}/decide")
async def decide(role: Literal["curator", "pitcher", "summarizer"], req: DecideRequest):
    from src.services import model_updates as mu
    if _running["role"]:
        raise UserError(409, "err.modelupd.wait")
    try:
        await mu.decide(role, req.action)
    except ValueError as e:
        raise UserError.of(409, e, "err.modelupd.refused")
    except (RuntimeError, httpx.HTTPError) as e:
        # A failed rebake (or Ollama unreachable) is not a success: 502 with
        # the reason, the pin kept — the toast used to say "Updated".
        logger.warning("[model update] %s decide(%s) failed: %s", role, req.action, e)
        raise UserError.of(502, e, "err.modelupd.failed")
    return {"models": mu.public_view(mu.load_state())}
