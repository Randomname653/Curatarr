"""The curator's slot on the GPU for one chat turn: queued for, watched while
the reply is written, handed back (``ChatSlot``).
"""
import asyncio
import logging
from typing import AsyncGenerator, Optional

from src.services import llm_priority

logger = logging.getLogger(__name__)

# The model is loaded about this long after the request went out; asked
# earlier, Ollama does not list it yet.
_PROBE_AFTER_S = 2.0


class ChatSlot:
    """One turn's slot. ``release`` whatever happened: it frees only what is held."""

    def __init__(self) -> None:
        self._lane: Optional[llm_priority._Lane] = None
        self._probe: Optional[asyncio.Task] = None

    @property
    def url(self) -> str:
        """The Ollama whose card this turn holds."""
        assert self._lane is not None, "no slot held"
        return self._lane.url

    async def queue(self, every: float) -> AsyncGenerator[None, None]:
        """Wait for the slot, with a beat every ``every`` seconds: a deletion
        run can hold the GPU for minutes, and a stream silent that long is
        dropped. The slot is held once this ends; left early (close it, see
        ``aclosing``) nothing is, not even a slot handed over in that tick.

        INTERACTIVE: served before every queued background job, and preempts
        a ``background_curator_call`` that holds the slot."""
        acquire = asyncio.ensure_future(
            llm_priority.curator_start("chat", priority=llm_priority.INTERACTIVE))
        try:
            while not acquire.done():
                await asyncio.wait({acquire}, timeout=every)
                if not acquire.done():
                    yield
            self._lane = acquire.result()
        except BaseException:
            # curator_start undoes its own acquire when it is cancelled.
            if not acquire.done():
                acquire.cancel()
            elif not acquire.cancelled() and acquire.exception() is None:
                llm_priority.curator_done(lane=acquire.result())
            raise

    def watch(self, model: str) -> None:
        """Look, once ``model`` is loaded, whether part of it landed on the CPU."""
        url = self.url

        async def probe() -> dict:
            await asyncio.sleep(_PROBE_AFTER_S)
            return await llm_priority.check_curator_vram_health(model, url=url)
        self._probe = asyncio.create_task(probe())

    def spill(self) -> Optional[dict]:
        """The probe's finding (``message``, ``severity``) when the model runs
        partly on the CPU: told once, None before it is known."""
        if self._probe is None or not self._probe.done():
            return None
        probe, self._probe = self._probe, None
        try:
            health = probe.result()
            if not health.get("message"):
                return None
            logger.warning("[chat] VRAM fallback detected: %s%% on CPU", health.get("cpu_pct"))
            return health
        except Exception:  # noqa: BLE001 - VRAM hint is cosmetic; the reply streams anyway
            return None

    def release(self) -> None:
        """Hand the slot back and stop the probe; nothing when none is held."""
        lane, self._lane = self._lane, None
        if lane is None:
            return
        llm_priority.curator_done(lane=lane)
        if self._probe is not None and not self._probe.done():
            self._probe.cancel()
