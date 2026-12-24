"""What a chat turn is doing right now, sent to the client as it happens.

A turn runs in steps before its first word: building the context (the
discussion, the title, the library, taste, memories), the Reconsider check,
waiting for the GPU, loading the model, reading the prompt. Each step is a
frame on the stream the moment it starts or changes, never a burst at the end:

    {"step": "queue", "state": "wait", "status": "<plain words>", "t": 12.4}

``step`` is one of STEPS. ``state`` is "run" (working), "wait" (blocked on
something named in ``status``), "done" or "fail". ``t`` is seconds since the
turn began, so the client can show how long a step has been going. ``status``
is plain words in the user's UI language; the client shows nothing else to
a normal user. ``dev`` (token counts, model, timings) only rides along when
the install runs with CURATARR_DEV_DETAILS=1.

The frames go through a queue: the context is built in a task while the
stream already runs, and code deep in the services (chat_discuss, the scan)
reports through ``step()`` without being handed anything. Outside a turn
``step()`` does nothing.
"""
from __future__ import annotations

import asyncio
import time
from contextvars import ContextVar
from typing import Callable, Optional

# The GPU computes THIS prompt only in "read" and "write": the client's red
# mark belongs to those two and to nothing else.
STEPS = ("context", "scan", "queue", "load", "read", "write")
GPU_STEPS = ("read", "write")
STATES = ("run", "wait", "done", "fail")


class TurnProgress:
    def __init__(self, say: Callable[..., str], *, dev: bool = False):
        self.say = say
        self.dev = dev
        self.queue: asyncio.Queue = asyncio.Queue()
        self.t0 = time.monotonic()

    def frame(self, step: str, state: str, status: str = "", **dev) -> dict:
        assert step in STEPS and state in STATES, (step, state)
        out = {"step": step, "state": state, "status": status,
               "t": round(time.monotonic() - self.t0, 1)}
        if self.dev and dev:
            out["dev"] = dev
        return out

    def emit(self, step: str, state: str, status: str = "", **dev) -> None:
        self.queue.put_nowait(self.frame(step, state, status, **dev))


current: ContextVar[Optional[TurnProgress]] = ContextVar("turn_progress", default=None)


def step(step_id: str, state: str, key: str | None = None, *, text: str = "",
         dev: dict | None = None, **values) -> None:
    """Report a step of the running turn: ``key`` is an i18n key said in the
    user's language with ``values``, or ``text`` is already said. No-op
    outside a turn."""
    p = current.get()
    if p is None:
        return
    p.emit(step_id, state, p.say(key, **values) if key else text, **(dev or {}))


def dev_details() -> bool:
    """CURATARR_DEV_DETAILS=1: the owner's development install shows token
    counts, the model and timings, and keeps the score log (score_log). Off
    for everyone who downloads the image."""
    from src.config import settings
    return settings.CURATARR_DEV_DETAILS.strip().lower() in ("1", "true", "yes", "on")
