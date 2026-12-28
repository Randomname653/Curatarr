"""The chat turn's slot on the GPU, on the real gate: queueing for it,
leaving the queue, the look at the card and handing it back. Only what would
reach Ollama is faked.

    python tests/test_chat_slot.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import logging
from contextlib import aclosing

import src.services.chat_slot as chat_slot
import src.services.llm_priority as lp
from src.services.chat_slot import ChatSlot

BEAT = 0.02
SPILL = {"message": "40 %", "severity": "severe", "cpu_pct": 40}
logs = []
asked = []
finding = {"value": SPILL}


async def no_eviction(*a, **k):
    return None


async def health(model, url=None):
    asked.append((model, url))
    if isinstance(finding["value"], Exception):
        raise finding["value"]
    return finding["value"]


lp.evict_others = no_eviction
lp.check_curator_vram_health = health
chat_slot._PROBE_AFTER_S = 0.05
_grab = logging.Handler(logging.WARNING)
_grab.emit = lambda record: logs.append(record.getMessage())
chat_slot.logger.addHandler(_grab)


def run(scenario):
    """One scenario on a fresh gate, with its own loop."""
    async def main():
        lp._reset_lanes()
        try:
            return await asyncio.wait_for(scenario(), 10)
        finally:
            task = lp.lane().evict_task
            if task and not task.done():
                task.cancel()
    asked.clear()
    logs.clear()
    return asyncio.run(main())


async def take(slot, each=lambda n: None):
    """Queue to the end; how many beats that took."""
    n = 0
    async with aclosing(slot.queue(BEAT)) as beats:
        async for _ in beats:
            n += 1
            each(n)
    return n


async def free_gate():
    slot = ChatSlot()
    beats = await take(slot)
    return (beats, slot.url == lp.lane().url, lp.curator_busy(), lp.gate_owner(), lp.interactive_active(),
            slot.release(), lp.curator_busy())


check("a free card: no beat, the chat holds it as a user's turn until it lets go",
      run(free_gate) == (0, True, True, "chat", True, None, False))


async def taken():
    holder = await lp.curator_start("scan")
    slot = ChatSlot()
    beats = await take(slot, lambda n: lp.curator_done(lane=holder) if n == 3 else None)
    return beats, lp.gate_owner()


check("a taken card: a beat each interval until it is handed over", run(taken) == (3, "chat"))


async def before_background():
    holder = await lp.curator_start("scan")
    order = []

    async def background():
        ln = await lp.curator_start("recs")
        order.append("recs")
        lp.curator_done(lane=ln)
    waiting = asyncio.create_task(background())
    await asyncio.sleep(BEAT)
    slot = ChatSlot()
    await take(slot, lambda n: lp.curator_done(lane=holder) if n == 1 else None)
    order.append("chat")
    slot.release()
    await waiting
    return order


check("a chat is served before the background job that queued first", run(before_background) == ["chat", "recs"])


async def closed_in_the_queue():
    holder = await lp.curator_start("scan")
    slot = ChatSlot()
    async with aclosing(slot.queue(BEAT)) as beats:
        async for _ in beats:
            break
    await asyncio.sleep(BEAT)
    waiters = lp.lane().waiters
    slot.release()
    still = lp.gate_owner()
    lp.curator_done(lane=holder)
    return waiters, still, lp.curator_busy()


check("closed while queued: nobody waits any more, the holder keeps its slot",
      run(closed_in_the_queue) == (0, "scan", False))


async def cancelled_in_the_queue():
    holder = await lp.curator_start("scan")
    slot = ChatSlot()
    turn = asyncio.create_task(take(slot))
    await asyncio.sleep(BEAT * 2.5)
    turn.cancel()
    result = (await asyncio.gather(turn, return_exceptions=True))[0]
    await asyncio.sleep(BEAT)
    waiters = lp.lane().waiters
    lp.curator_done(lane=holder)
    return type(result), waiters, lp.curator_busy()


check("cancelled while queued: the cancel goes through, nobody waits any more",
      run(cancelled_in_the_queue) == (asyncio.CancelledError, 0, False))


async def handed_over_as_it_closes():
    holder = await lp.curator_start("scan")
    slot = ChatSlot()
    async with aclosing(slot.queue(BEAT)) as beats:
        async for _ in beats:
            lp.curator_done(lane=holder)
            await asyncio.sleep(BEAT)
            got = lp.gate_owner()
            break
    after = lp.curator_busy()
    slot.release()
    return got, after


check("closed with the slot just handed over: it goes back", run(handed_over_as_it_closes) == ("chat", False))


async def ends_as_it_closes(error):
    """The queueing itself ends without a slot while the stream closes."""
    async def ends(*a, **k):
        await asyncio.sleep(BEAT * 1.5)
        raise error
    saved, lp.curator_start = lp.curator_start, ends
    try:
        async with aclosing(ChatSlot().queue(BEAT)) as beats:
            async for _ in beats:
                await asyncio.sleep(BEAT * 2)
                break
        return "closed"
    except BaseException as e:  # noqa: BLE001 - the check names what came out
        return repr(e)
    finally:
        lp.curator_start = saved


for error in (RuntimeError("no card"), asyncio.CancelledError()):
    check(f"closed as the queueing ends with {type(error).__name__}: closed quietly",
          run(lambda: ends_as_it_closes(error)) == "closed")


async def let_go_twice():
    slot = ChatSlot()
    await take(slot)
    slot.release()
    await lp.curator_start("next")
    slot.release()
    return lp.gate_owner()


check("letting go twice does not free the next holder's slot", run(let_go_twice) == "next")


async def refused():
    async def fail(*a, **k):
        raise RuntimeError("no card")
    saved, lp.curator_start = lp.curator_start, fail
    try:
        await take(ChatSlot())
    except RuntimeError as e:
        return str(e)
    finally:
        lp.curator_start = saved


check("a failure to get the slot reaches the turn", run(refused) == "no card")


# ── the look at the card ────────────────────────────────────────────────────

def look(value, wait=0.12, watch=True):
    """(what the turn hears asked twice, who was asked, the log)."""
    finding["value"] = value

    async def scenario():
        slot = ChatSlot()
        await take(slot)
        if watch:
            slot.watch("curator-x")
        await asyncio.sleep(wait)
        heard = [slot.spill(), slot.spill()]
        url = slot.url
        slot.release()
        await asyncio.sleep(0.08)
        return heard, asked == [("curator-x", url)], list(asked)
    return (*run(scenario), list(logs))


heard, right, _, log = look(SPILL)
check("part of the model on the CPU: told once, with its share in the log",
      (heard, right, log) == ([SPILL, None], True, ["[chat] VRAM fallback detected: 40% on CPU"]), (heard, log))
heard, right, _, log = look({"message": None, "severity": "ok", "cpu_pct": 0})
check("all of it on the card: nothing to tell", (heard, right, log) == ([None, None], True, []), (heard, log))
for name, value in (("fails", ValueError("fake outage")), ("answers nonsense", None)):
    heard, right, _, log = look(value)
    check(f"a look that {name}: nothing to tell, no error", (heard, right, log) == ([None, None], True, []),
          (heard, log))
heard, _, who, _ = look(SPILL, wait=0)
check("let go before the look: nothing told, the card is never asked", (heard, who) == ([None, None], []), who)
heard, _, who, _ = look(SPILL, watch=False)
check("never watched: nothing told", (heard, who) == ([None, None], []), who)

check.done()
