"""LLM gating: priority, preemption, quiet windows, pre-gates and runner
options — the rules that keep the interactive user from waiting on
background work or on a model reload.

No Ollama, no network: eviction and /api/ps are stubbed.

    python tests/test_llm_gating.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import pathlib
_ROOT = pathlib.Path(__file__).resolve().parents[1]

import src.services.llm_priority as lp                   # noqa: E402
from src.config import settings                          # noqa: E402


def _src(rel: str) -> str:
    return (_ROOT / rel).read_text(encoding="utf-8")


def _fresh():
    lp._reset_lanes()
    lp._last_interactive = float("-inf")


async def _no_evict(target, url=None):
    return None


def run(coro_fn):
    """asyncio.run with eviction stubbed and the idle-evict timer reaped."""
    async def wrapper():
        _fresh()
        orig = lp.evict_others
        lp.evict_others = _no_evict
        try:
            return await coro_fn()
        finally:
            lp.evict_others = orig
            for ln in lp.lanes():
                if ln.evict_task:
                    ln.evict_task.cancel()
    return asyncio.run(wrapper())


# ── 1. the gate serves interactive waiters first ────────────────────────────
print("priority gate")


async def _priority_order():
    order = []
    await lp.curator_start("holder")                        # background holder

    async def waiter(name, prio):
        await lp.curator_start(name, priority=prio)
        order.append(name)
        lp.curator_done()

    bg1 = asyncio.create_task(waiter("bg1", lp.BACKGROUND))
    bg2 = asyncio.create_task(waiter("bg2", lp.BACKGROUND))
    await asyncio.sleep(0)
    chat = asyncio.create_task(waiter("chat", lp.INTERACTIVE))
    await asyncio.sleep(0)
    lp.curator_done()                                       # holder leaves
    await asyncio.gather(bg1, bg2, chat)
    return order


order = run(_priority_order)
check("an interactive turn queued LAST is served FIRST", order == ["chat", "bg1", "bg2"], order)
check("...and background waiters keep their arrival order", order[1:] == ["bg1", "bg2"], order)


async def _cancelled_waiter_leaks_nothing():
    await lp.curator_start("holder")
    t = asyncio.create_task(lp.curator_start("gone", priority=lp.INTERACTIVE))
    await asyncio.sleep(0)
    t.cancel()
    await asyncio.sleep(0)
    lp.curator_done()
    free = not lp.curator_busy()
    await asyncio.wait_for(lp.curator_start("next"), timeout=1.0)
    lp.curator_done()
    return free


check("a waiter cancelled in the queue leaves the slot free",
      run(_cancelled_waiter_leaks_nothing))


# ── 2. preemption ───────────────────────────────────────────────────────────
print("preemption")
# The back-off behind a preempting turn is 5 s in the app; what the checks
# below pin is that it happens, not its length (each case used to wait it out).
check("a preempted call backs off 5 s behind the turn", lp.PREEMPT_BACKOFF_S == 5.0)
lp.PREEMPT_BACKOFF_S = 0.2


async def _preempt():
    runs = []
    started = asyncio.Event()

    async def call():
        runs.append("start")
        started.set()
        await asyncio.sleep(5)          # a long background decode
        runs.append("finished")
        return "done"

    async def call_fast():
        runs.append("rerun")
        return "done"

    calls = iter([call, call_fast])
    bg = asyncio.create_task(lp.background_curator_call(
        "proactive", lambda: next(calls)(), max_preempts=2))
    await started.wait()
    await lp.curator_start("chat", priority=lp.INTERACTIVE)
    chat_got_slot = True
    lp.curator_done()
    # the re-run waits out the 5 s back-off quiet window: shorten it
    lp._last_interactive = float("-inf")
    result = await asyncio.wait_for(bg, timeout=10)
    return runs, chat_got_slot, result


runs, chat_got, result = run(_preempt)
check("an interactive turn aborts the in-flight background request",
      runs[0] == "start" and "finished" not in runs, runs)
check("...gets the slot straight away", chat_got)
check("...and the background call re-runs afterwards and returns",
      runs[-1] == "rerun" and result == "done", (runs, result))


async def _preempt_with_skip(leave):
    """Quiet windows asked for by a call whose ``skip`` a leaving user sets."""
    left, started, windows, runs = asyncio.Event(), asyncio.Event(), [], []
    real = lp.wait_quiet

    async def quiet(quiet_s=45.0, max_wait=900.0, skip=None):
        windows.append((quiet_s, skip is not None))

    async def call():
        runs.append(1)
        started.set()
        if len(runs) == 1:
            await asyncio.sleep(5)
        return "done"

    lp.wait_quiet = quiet
    try:
        bg = asyncio.create_task(lp.background_curator_call("keep", call, quiet_s=240, skip=left))
        await started.wait()
        if leave:
            left.set()
        await lp.curator_start("chat", priority=lp.INTERACTIVE)
        lp.curator_done()
        await asyncio.wait_for(bg, timeout=5)
    finally:
        lp.wait_quiet = real
    return windows


check("interrupted while the talk goes on, it waits the whole window again",
      run(lambda: _preempt_with_skip(False)) == [(240, True), (240, True)])
check("interrupted after the user left, it only backs off behind the turn",
      run(lambda: _preempt_with_skip(True)) == [(240, True), (lp.PREEMPT_BACKOFF_S, False)])


async def _not_preemptible_by_background():
    hit = []

    async def call():
        await asyncio.sleep(0.05)
        hit.append("ok")
        return 1

    bg = asyncio.create_task(lp.background_curator_call("a", call))
    await asyncio.sleep(0)
    await lp.curator_start("b")                 # BACKGROUND: waits, no abort
    lp.curator_done()
    return await bg, hit


res, hit = run(_not_preemptible_by_background)
check("a background arrival never preempts another background call", res == 1 and hit == ["ok"])


async def _preempt_budget():
    async def call():
        await asyncio.sleep(5)

    async def chatter(bg):
        while not bg.done():
            if lp.lane().preemptible:
                await lp.curator_start("chat", priority=lp.INTERACTIVE)
                lp.curator_done()
                lp._last_interactive = float("-inf")
            await asyncio.sleep(0.01)

    bg = asyncio.create_task(lp.background_curator_call("x", call, max_preempts=1))
    await chatter(bg)
    try:
        bg.result()
    except lp.Preempted:
        return True
    return False


check("past its preemption budget a background call raises Preempted", run(_preempt_budget))


# ── 3. the quiet window ─────────────────────────────────────────────────────
print("quiet window")


async def _quiet():
    lp.touch_interactive()
    t0 = asyncio.get_running_loop().time()
    await lp.wait_quiet(0.6)
    waited = asyncio.get_running_loop().time() - t0

    # an interactive HOLDER keeps background work waiting past the window
    await lp.curator_start("chat", priority=lp.INTERACTIVE)
    lp._last_interactive = float("-inf")
    w = asyncio.create_task(lp.wait_quiet(0.2))
    await asyncio.sleep(1.2)
    held = not w.done()
    lp.curator_done()            # ends the turn → the window restarts
    await asyncio.wait_for(w, timeout=3)
    return waited, held


waited, held = run(_quiet)
check("wait_quiet waits out the window after a sign of the user", waited >= 0.55, waited)
check("...and never returns while an interactive turn holds the slot", held)
check("curator_done() releases bare and still knows the turn was interactive",
      lp.lane().holder_prios == [] and lp.seconds_since_interactive() < 5)


async def _make_room():
    evicted = []

    async def fake_evict(model, url=None):
        evicted.append(model)

    orig = lp.evict_if_resident
    lp.evict_if_resident = fake_evict
    try:
        await lp.make_room_for_summarizer(0)          # nothing ran: no probe
        before = list(evicted)
        await lp.curator_start("chat", priority=lp.INTERACTIVE)
        lp.curator_done()
        lp._last_interactive = float("-inf")
        await lp.make_room_for_summarizer(0)
        return before, evicted, lp.lane().warm
    finally:
        lp.evict_if_resident = orig


before, evicted, warm = run(_make_room)
check("make_room skips the /api/ps probe when no curator ever ran", before == [])
check("...and evicts the idle curator before the 8B loads after a turn",
      evicted == [settings.CURATOR_MODEL or settings.BASE_CURATOR_MODEL], evicted)
check("...once", warm is False)


async def _make_room_keeps():
    import src.services.llm_utils as lu
    evicted = []

    async def fake_evict(model, url=None):
        evicted.append(model)

    orig, orig_keep = lp.evict_if_resident, lu.CURATOR_IDLE_KEEP_S
    lp.evict_if_resident, lu.CURATOR_IDLE_KEEP_S = fake_evict, 0.6
    try:
        await lp.curator_start("chat", priority=lp.INTERACTIVE)
        lp.curator_done()                     # a turn just ended: the user is reading
        t0 = asyncio.get_running_loop().time()
        await lp.make_room_for_summarizer(0)
        return asyncio.get_running_loop().time() - t0, evicted
    finally:
        lp.evict_if_resident, lu.CURATOR_IDLE_KEEP_S = orig, orig_keep


waited, evicted = run(_make_room_keeps)
check("right after a turn the warm curator stays until the user has been away "
      "CURATOR_IDLE_KEEP_S, then goes", waited >= 0.5 and len(evicted) == 1, (waited, evicted))


# ── 4. lexical pre-gates ────────────────────────────────────────────────────
print("pre-gates")
import src.services.episodic_memory as em      # noqa: E402

for msg, anchor, want in [
    ("thanks!", "Friends", False),
    ("lol that's fair", None, False),
    ("what year did it come out?", "Friends", False),
    ("I liked the first season", None, False),
    ("keep it", "Friends", True),
    ("we're keeping this show", None, True),
    ("don't delete Series AW", None, True),
    ("nicht löschen bitte", None, True),
    ("das behalten wir", None, True),
    ("yes", "Friends", True),
    ("yes", None, False),
    ("it stays.", "Friends", True),
    # German verb-second order and emphatic forms
    ("Lösch den Film nicht!", None, True),
    ("auf keinen Fall löschen", None, True),
    ("Finger weg von Duskwood", None, True),
    ("bitte nicht entfernen", None, True),
    ("hands off that one", None, True),
    ("was läuft heute?", None, False),
]:
    check(f"protection pre-gate: {msg!r} (anchor={anchor!r}) -> {want}",
          em.protection_worth_checking(msg, anchor) is want)

for msg, want in [
    ("what else is on tonight?", False),
    ("ok thanks", False),
    ("I love the soundtrack because it's moody", True),
    ("honestly kind of boring after episode 3", True),
    ("das war langweilig", True),
    ("Der Film gefällt mir richtig", True),
    ("einfach genial", True),
    ("ein Meisterwerk", True),
    ("not really my thing", True),
    ("was läuft heute?", False),
]:
    check(f"memory pre-gate: {msg!r} -> {want}", bool(em._PREF_CUES.search(msg)) is want)

# The discussion context builder lives in services/chat_discuss; the router
# and it are read as one.
chat_src = "\n".join(_src(p) for p in (
    "src/routers/chat.py", "src/services/chat_discuss.py", "src/services/chat_context.py"))
post = chat_src[chat_src.index("def _schedule_post_turn("):chat_src.index("async def send_message(")]
check("the post-turn scheduler gates the protection task before creating it",
      post.index("protection_gate(") < post.index("_check_protection_intent_bg("))
check("the protection pre-gate is log-only for now",
      em.PROTECTION_PREGATE_ENFORCED is False
      and em.protection_gate("thanks!", "Friends", log=False) is True
      and em.protection_worth_checking("thanks!", "Friends") is False)


# ── 5. one runner, one keep_alive for every curator call ────────────────────
print("runner options")
import src.services.llm_utils as lu             # noqa: E402

p = lu.curator_payload([{"role": "user", "content": "x"}], temperature=0.0,
                       num_predict=10, fmt={"type": "object"}, seed=7)
check("curator_payload pins the shared window, residency and placement",
      p["options"]["num_ctx"] == lu.CURATOR_NUM_CTX and p["keep_alive"] == lu.CURATOR_KEEP_ALIVE
      and p["options"]["seed"] == 7 and p["format"] == {"type": "object"}
      and "num_thread" not in p["options"])
check("options_for keeps the summariser on its own bake window",
      lu.options_for(settings.SUMMARIZER_MODEL)["options"]["num_ctx"] == lu.SUMMARIZER_NUM_CTX
      and lu.options_for(settings.CURATOR_MODEL)["options"]["num_ctx"] == lu.CURATOR_NUM_CTX)

for rel in ("src/services/pillars.py", "src/services/curator_principles.py"):
    s = _src(rel)
    check(f"{rel}: no hand-built curator keep_alive left", '"keep_alive": "10m"' not in s)

cp = _src("src/services/curator_principles.py")
check("principle calls go through the gate, not past it",
      "background_curator_call(" in cp and "await wait_for_curator()" not in cp)
ps = _src("src/services/taste_context.py")
check("the taste summary's curator attempts go through the gate",
      "background_curator_call(\"taste summary\"" in ps and "options_for(model" in ps)

# ── 6. no summariser on the chat pre-stream ─────────────────────────────────
print("chat pre-stream")
check("every chat verified-data lookup skips the summariser steps",
      chat_src.count("await _verified_for_chat(") == 4
      and "allow_summarizer=False" in chat_src)
# Entity extraction on the curator, never queueing: tests/test_chat_entity.py.
check("the chat turn takes the gate as INTERACTIVE",
      'curator_start("chat", priority=INTERACTIVE)' in chat_src)
check("the warm-up loads with the shared curator payload",
      "curator_payload([], temperature=0.7, num_predict=1, host=host)" in chat_src)

check.done()
