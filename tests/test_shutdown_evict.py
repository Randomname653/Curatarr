"""Closing the app cancels the curator's idle-evict timer and evicts at once.

A pending idle-evict task left to the loop's teardown dies unrun, and the
curator stays in VRAM until Ollama's own keep_alive expires. ``shutdown_evict``
cancels every lane's timer and evicts the curator (and pitcher) on each card
that ran one; the lifespan teardown calls it. Driven through the real lifespan
with only the Ollama eviction call faked.
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import src.main as app_main
from src.config import settings
from src.services import llm_priority as lp
from src.services import sync_guard

PC = "http://pc.test:11434"
evicted = []
fail = {"on": False}


async def _fake_evict(model_name, timeout=8.0, url=None):
    evicted.append((model_name, url))
    if fail["on"]:
        raise RuntimeError("ollama down")
    return True


_saved = (lp._evict_model, settings.CURATOR_MODEL, settings.PITCHER_MODEL,
          sync_guard.enable, sync_guard.disable)
lp._evict_model = _fake_evict
# The lifespan's Syncthing guard edits a .stignore above data/: keep it off a
# machine that runs the suite inside a synced folder.
sync_guard.enable = sync_guard.disable = lambda: None
settings.CURATOR_MODEL = "curator-test:1"
MAIN = lp._key(lp.ollama_for("curator"))


def _lanes_with_timers():
    """Main lane with a pending timer; a warm PC lane with a pending timer;
    a cold lane whose timer already finished."""
    lp._reset_lanes()
    timers = []
    for url, warm in ((MAIN, False), (PC, True)):
        ln = lp.lane(url)
        ln.warm = warm
        ln.evict_task = asyncio.create_task(asyncio.sleep(3600))
        timers.append(ln.evict_task)
    cold = lp.lane("http://cold.test:11434")
    return timers, cold


# ── shutdown_evict on its own ───────────────────────────────────────────────
async def direct(pitcher):
    settings.PITCHER_MODEL = pitcher
    evicted.clear()
    timers, cold = _lanes_with_timers()
    done = asyncio.create_task(asyncio.sleep(0))
    await done
    cold.evict_task = done
    await lp.shutdown_evict()
    await asyncio.sleep(0)
    # Read inside the loop: asyncio.run cancels whatever is left when it ends.
    cancelled = all(t.cancelled() for t in timers)
    for t in timers:
        t.cancel()
    return cancelled, [ln.evict_task for ln in lp.lanes()], list(evicted)


cancelled, left, calls = asyncio.run(direct("  "))
check("every pending idle-evict timer is cancelled", cancelled)
check("no lane keeps a timer reference, a finished one included", left == [None, None, None])
check("the curator is evicted on this install's card and on every warm card",
      calls == [("curator-test:1", MAIN), ("curator-test:1", PC)])
check("a blank PITCHER_MODEL is not sent to Ollama", all(m != "" for m, _ in calls))

cancelled, left, calls = asyncio.run(direct("pitcher-test"))
check("a configured pitcher is evicted too, card by card",
      calls == [("curator-test:1", MAIN), ("pitcher-test", MAIN),
                ("curator-test:1", PC), ("pitcher-test", PC)])

fail["on"] = True
try:
    cancelled, left, calls = asyncio.run(direct("pitcher-test"))
    raised = None
except Exception as e:  # noqa: BLE001 - the check reports it
    raised = e
check("an Ollama outage does not break the shutdown, and every eviction is still tried",
      raised is None and len(calls) == 4 and cancelled)
fail["on"] = False


# ── the lifespan teardown runs it ───────────────────────────────────────────
async def boot():
    settings.PITCHER_MODEL = ""
    evicted.clear()
    async with app_main.lifespan(app_main.app):
        timers, _ = _lanes_with_timers()
        during = list(evicted)
    await asyncio.sleep(0)
    cancelled = all(t.cancelled() for t in timers)
    for t in timers:
        t.cancel()
    return cancelled, during, list(evicted)


try:
    cancelled, during, calls = asyncio.run(boot())
    check("nothing is evicted while the app is serving", during == [])
    check("stopping the app cancels the idle-evict timers", cancelled)
    check("...and evicts the curator on the way out",
          ("curator-test:1", MAIN) in calls and ("curator-test:1", PC) in calls)
finally:
    (lp._evict_model, settings.CURATOR_MODEL, settings.PITCHER_MODEL,
     sync_guard.enable, sync_guard.disable) = _saved
    lp._reset_lanes()

check.done()
