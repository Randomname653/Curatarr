"""A node whose card has overflowed answers, but at a crawl: work moves to
the server as it does when a game starts, judged by the node's own usual pace.

Real HTTP: a local server plays the node's Ollama.

    python tests/test_node_pace.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from src.config import settings  # noqa: E402
from src.services import node_pace, pc_guard, pc_host, process_monitor  # noqa: E402

HANG = [0.0]
SPEED = [1000.0, 40.0]      # tokens per second, reading and writing


class Ollama(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        time.sleep(HANG[0])
        body = json.dumps({
            "message": {"content": "whole answer"}, "done": True,
            "prompt_eval_count": 2000, "prompt_eval_duration": int(2000 / SPEED[0] * 1e9),
            "eval_count": 100, "eval_duration": int(100 / SPEED[1] * 1e9)}).encode() + b"\n"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def log_message(self, *a):
        return


srv = ThreadingHTTPServer(("127.0.0.1", 0), Ollama)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
PC = f"http://127.0.0.1:{srv.server_address[1]}"
PAYLOAD = {"model": "m", "messages": [{"role": "user", "content": "x" * 8000}], "stream": False,
           "options": {"num_ctx": 16384, "num_predict": 100}}
saved = (settings.OLLAMA_PC_ENDPOINT, settings.PC_AGENT_URL, settings.PC_AGENT_TOKEN,
         node_pace.MIN_WAIT_S, node_pace.LOAD_S)
settings.OLLAMA_PC_ENDPOINT, settings.PC_AGENT_URL, settings.PC_AGENT_TOKEN = PC, "http://agent", "t" * 24


def fresh():
    node_pace.reset()
    pc_host._state.update(available=True, draining=False, busy=False, off_hours=False, misses=0)
    HANG[0] = 0.0
    SPEED[:] = [1000.0, 40.0]


async def call(payload=PAYLOAD, read=30):
    async with pc_guard.ollama_client(timeout=read) as c:
        return (await c.post(f"{PC}/api/chat", json=payload)).json()


async def learn(n=node_pace.MIN_CALLS):
    for _ in range(n):
        await call()


async def outcome(**kw):
    t0 = time.perf_counter()
    try:
        out = await call(**kw)
    except Exception as e:  # noqa: BLE001 - the test looks at it
        out = e
    return out, time.perf_counter() - t0


try:
    # ── a finished call far below the usual pace ────────────────────────────
    fresh()
    asyncio.run(learn())
    check("calls at the usual pace keep the node", not pc_host.busy() and not node_pace.holding())
    SPEED[:] = [600.0, 20.0]
    asyncio.run(call())
    check("half the usual pace is no overflow", not pc_host.busy())
    SPEED[:] = [150.0, 40.0]
    asyncio.run(call())
    check("a model Windows first had to fetch back stalls for seconds: no overflow", not pc_host.busy())
    SPEED[:] = [30.0, 0.7]
    g = pc_host.generation()
    out = asyncio.run(call())
    check("a crawling call still delivers its whole answer",
          out["message"]["content"] == "whole answer")
    check("and takes the node out of the routing", pc_host.busy() and pc_host.generation() == g + 1)
    busy, why = process_monitor.pc_busy({"processes": [], "gpu": [1000, 24000, 0]})
    check(f"the next poll keeps it out ({why})", busy and "slower" in why)
    check("the chat says why it moved", pc_host.gone_key() == "chat.status.node_slow")

    # ── a call that does not come back ──────────────────────────────────────
    fresh()
    asyncio.run(learn())
    node_pace.MIN_WAIT_S, node_pace.LOAD_S = 0.5, 0.2
    HANG[0] = 25.0
    out, s = asyncio.run(outcome(payload={**PAYLOAD, "stream": True, "messages": [{"role": "user", "content": "x"}]}))
    check(f"a hanging call is cut off after {s:.1f} s", isinstance(out, pc_guard.PcLost) and s < 5)
    check("and the node is held", node_pace.holding() and pc_host.busy())

    fresh()
    HANG[0] = 1.5
    out, s = asyncio.run(outcome())
    check("without a known pace nothing is cut off", isinstance(out, dict))
    node_pace.MIN_WAIT_S, node_pace.LOAD_S = saved[3], saved[4]

    # ── how long a call may take ────────────────────────────────────────────
    fresh()
    asyncio.run(learn())
    short = node_pace.wait_limit({**PAYLOAD, "stream": True}, 600)
    check(f"a streamed reply gets a minute for its first word ({short:.0f} s)", short == node_pace.MIN_WAIT_S)
    long = node_pace.wait_limit({**PAYLOAD, "options": {"num_ctx": 16384, "num_predict": 4000}}, 600)
    check(f"a long unstreamed answer gets time to be written ({long:.0f} s)", long > 4000 / 40)
    check("the limit stays inside the call's own timeout",
          node_pace.wait_limit({**PAYLOAD, "options": {"num_ctx": 16384, "num_predict": 4000}}, 120) < 120)
    check("another window size has a pace of its own",
          node_pace.wait_limit({**PAYLOAD, "options": {"num_ctx": 4096, "num_predict": 100}}, 600) is None)

    # ── back to the node ────────────────────────────────────────────────────
    now = time.time()
    fresh()
    asyncio.run(learn())
    first = node_pace.hold(PAYLOAD, now=now)
    check("held for a quarter of an hour", node_pace.holding(now + first - 1)
          and not node_pace.holding(now + first + 1) and first == 15 * 60)
    check("still slow afterwards: held twice as long", node_pace.hold(PAYLOAD, now=now + first + 60) == 30 * 60)
    later = now + 3 * 3600
    node_pace.note(PAYLOAD, {"prompt_eval_count": 2000, "prompt_eval_duration": 2e9,
                             "eval_count": 100, "eval_duration": 2.5e9}, now=later)
    check("a normal call starts the count again", node_pace.hold(PAYLOAD, now=later) == 15 * 60)
    fresh()
    asyncio.run(learn())
    for i in range(node_pace.FORGET_AFTER):
        node_pace.hold(PAYLOAD, now=now + i * 9000)
    check("slow every time: the pace is learned anew (a bigger model, another card)",
          node_pace.wait_limit(PAYLOAD, 600) is None)

    # ── kept over a restart ─────────────────────────────────────────────────
    fresh()
    asyncio.run(learn())

    from src.database.connection import engine
    from src.database.models import Base
    Base.metadata.create_all(engine)

    async def restart():
        await pc_host._note_card({"gpu": [1000, 24000, 0]})
        node_pace.reset()
        pc_host._card["loaded"] = False
        await pc_host._load_card()
    asyncio.run(restart())
    check("the pace survives a restart", node_pace.wait_limit(PAYLOAD, 600) is not None)

    # ── the re-check of a deletion moves too ────────────────────────────────
    from src.services import pillars, scan_verdict as sv
    from src.services.ollama_hosts import OllamaHost, pc_host as pc_ollama
    fresh()
    server = OllamaHost(url="http://server", profile="large", num_ctx=16384, gpu={}, runner={})
    asked = []

    async def item(p):
        return {}

    async def evidence(i, u, c, host=None):
        return {"facts": f"facts for {host.url}"}

    async def signals(facts, *, host=None):
        asked.append(host.url)
        if host.url == PC:
            pc_host.set_busy(True, "slow")
            raise sv.ScanFailed("offline")
        return {}
    keep = (sv.judge_item, pillars.build_evidence, sv.scan_signals, sv.host_for)
    sv.judge_item, pillars.build_evidence, sv.scan_signals = item, evidence, signals
    sv.host_for = lambda role: server if pc_host.busy() else pc_ollama()

    class P:
        category, user_id, title = "movie", 1, "Film A"
    try:
        out = asyncio.run(sv.scan_result(P()))
        check("cut off on the node, the re-check runs on the server",
              asked == [PC, "http://server"] and sv.is_verdict(out))
        asked.clear()

        async def broken(facts, *, host=None):
            asked.append(host.url)
            raise sv.ScanFailed("unreadable")
        sv.scan_signals = broken
        out = asyncio.run(sv.scan_result(P()))
        check("a failure on the server is not asked twice", asked == ["http://server"])
    finally:
        sv.judge_item, pillars.build_evidence, sv.scan_signals, sv.host_for = keep
finally:
    (settings.OLLAMA_PC_ENDPOINT, settings.PC_AGENT_URL, settings.PC_AGENT_TOKEN,
     node_pace.MIN_WAIT_S, node_pace.LOAD_S) = saved
    srv.shutdown()

check.done()
