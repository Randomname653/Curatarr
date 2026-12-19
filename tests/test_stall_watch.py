"""The stall watcher: a worker pool that stops answering is caught with
the stacks of the threads running our code, once per gap, and the end of
the stall is logged with its length."""
import _harness  # noqa: F401,I001 - first: temp stores

import asyncio
import logging
import threading
import time

from src.services import stall_watch as sw

STARTUP_STATE = sw._state["last_dump"]   # before any test touches it


class _Logs(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def _capture():
    h = _Logs()
    sw.logger.addHandler(h)
    return h


def test_a_quick_probe_is_quiet():
    h = _capture()
    try:
        took = asyncio.run(sw.watch_once(probe=lambda: None, stall_s=1))
    finally:
        sw.logger.removeHandler(h)
    assert took is None and h.lines == []


def test_a_stalled_probe_dumps_the_stacks_once_and_logs_the_end():
    sw._state["last_dump"] = float("-inf")
    real_ours = sw._OURS
    sw._OURS = real_ours + ("test_stall_watch",)   # the probe below lives in this file
    h = _capture()

    def slow():
        time.sleep(0.3)

    try:
        first = asyncio.run(sw.watch_once(probe=slow, stall_s=0.05))
        second = asyncio.run(sw.watch_once(probe=slow, stall_s=0.05))
    finally:
        sw.logger.removeHandler(h)
        sw._OURS = real_ours
    dumps = [m for m in h.lines if "has not come back" in m]
    ends = [m for m in h.lines if "answered again" in m]
    assert first and first >= 0.25 and second and second >= 0.25   # Windows clock steps
    assert len(dumps) == 1, h.lines          # the gap holds the second dump back
    assert len(ends) == 2
    assert "--- thread" in dumps[0], dumps[0]   # the probe's own thread runs our code


def test_the_dump_shows_threads_in_our_code_and_only_counts_the_rest():
    stop = threading.Event()
    t = threading.Thread(target=stop.wait, name="idle-lib-thread")
    t.start()
    try:
        text = sw.thread_stacks()
    finally:
        stop.set()
        t.join()
    assert "idle-lib-thread" not in text
    assert "other thread(s) idle or outside Curatarr code" in text


def test_the_first_dump_is_not_held_back_by_a_fresh_boot():
    # monotonic() counts from boot: a host up for two minutes reads ~120.
    real = sw.time.monotonic
    boot = real() - 120.0
    sw._state["last_dump"] = STARTUP_STATE
    sw.time.monotonic = lambda: real() - boot
    h = _capture()
    try:
        asyncio.run(sw.watch_once(probe=lambda: time.sleep(0.3), stall_s=0.05))
    finally:
        sw.logger.removeHandler(h)
        sw.time.monotonic = real
    assert any("has not come back" in m for m in h.lines), h.lines


def _held_request(middleware, release_after_s):
    """One request through the middleware whose handler waits on a lock."""
    async def app(scope, receive, send):
        await asyncio.sleep(release_after_s)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def send(message):
        pass

    scope = {"type": "http", "method": "GET", "path": "/api/home/tonight"}
    asyncio.run(middleware.SlowRequestLogMiddleware(app)(scope, None, send))


def test_a_request_still_waiting_dumps_the_stacks_while_it_waits():
    from src import middleware
    real = middleware.REQUEST_STALL_S
    middleware.REQUEST_STALL_S = 0.05
    sw._state["last_dump"] = float("-inf")
    h = _capture()
    try:
        _held_request(middleware, 0.3)
        first = list(h.lines)
        _held_request(middleware, 0.3)      # inside the dump gap: no second dump
        _held_request(middleware, 0.0)      # answered at once: never dumps
    finally:
        sw.logger.removeHandler(h)
        middleware.REQUEST_STALL_S = real
    assert len(first) == 1 and "GET /api/home/tonight has waited" in first[0], first
    assert "Threads running Curatarr code" in first[0]
    assert len(h.lines) == 1, h.lines
