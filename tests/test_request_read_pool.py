"""A page's database reads are not queued behind background work.

Background jobs (an enrichment run, a music import, the taste custodian)
fill the default thread pool with to_thread calls. A page's reads queued
behind them: Wrap-Up waited minutes for its first byte while the same
server answered a sync endpoint in under a second (NAS, 2026-12-03). Reads
made while a request is open now use their own pool.

    python tests/test_request_read_pool.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from src.database import runner
from src.middleware import SlowRequestLogMiddleware


def thread_name():
    return threading.current_thread().name


def slow_job():
    time.sleep(1.5)


async def call(app, path="/"):
    """One HTTP request through the ASGI app; returns the body."""
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    await app({"type": "http", "method": "GET", "path": path, "headers": []}, receive, send)
    return b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


later = {}


async def handler(scope, receive, send):
    t0 = time.perf_counter()
    name = await runner.run_read(thread_name)
    took = time.perf_counter() - t0

    async def after_response():
        await asyncio.sleep(0.05)
        later["name"] = await runner.run_read(thread_name)

    later["task"] = asyncio.create_task(after_response())
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": f"{name}|{took:.3f}".encode(), "more_body": True})
    later["stream"] = await runner.run_read(thread_name)   # a stream still reading after its first byte
    await send({"type": "http.response.body", "body": b"", "more_body": False})


async def main():
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=2))
    app = SlowRequestLogMiddleware(handler)

    # Background work fills every default thread, with more waiting.
    background = [asyncio.create_task(runner.run_read(slow_job)) for _ in range(6)]
    await asyncio.sleep(0.05)

    name, took = (await call(app)).decode().split("|")
    check("a request's read runs on the request pool", name.startswith("db-read"), name)
    check("...and does not wait for the busy default pool", float(took) < 0.5, took)
    check("a streaming answer's reads after the first byte stay on the request pool",
          later["stream"].startswith("db-read"), later["stream"])

    await later["task"]
    check("a task the handler started reads on the default pool once the answer is sent",
          not later["name"].startswith("db-read"), later["name"])

    outside = await runner.run_read(thread_name)
    check("a read outside any request uses the default pool", not outside.startswith("db-read"), outside)
    check("the slow-log line can name both pools' queues", "default pool" in runner.pool_stats())

    await asyncio.gather(*background)


asyncio.run(main())


class UvloopLike:
    """A loop that keeps its default pool to itself, as uvloop does."""
    __slots__ = ("got",)

    def set_default_executor(self, ex):
        self.got = ex


async def measured():
    fake = UvloopLike()
    pool = runner.install_default_executor(fake)
    check("the default pool is handed to the loop", fake.got is pool)
    loop = asyncio.get_running_loop()
    jobs = [loop.run_in_executor(pool, slow_job) for _ in range(pool._max_workers + 3)]
    await asyncio.sleep(0.05)
    stats = runner.pool_stats()
    check("a full default pool shows its queue on a loop that hides it (uvloop)",
          f"{pool._max_workers} threads, 3 queued" in stats, stats)
    await asyncio.gather(*jobs)
    pool.shutdown()
    runner._default = None

asyncio.run(measured())
runner.shutdown_writer()
check("shutdown drops the request pool", runner._reader is None)

check.done()
