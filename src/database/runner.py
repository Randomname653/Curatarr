"""Run blocking database work off the event loop.

Every route and scheduler job is a coroutine, so a synchronous SQLAlchemy
call made from one runs on the event-loop thread. When that call waits on
SQLite's write lock (busy_timeout), the whole server waits with it. If the
lock holder is a coroutine suspended on the same loop, it can never resume to
commit, and the wait is a deadlock until the timeout ends it with "database
is locked".

``run_read`` sends a function to a thread pool; WAL lets readers run
concurrently. A read made while an HTTP request is still being answered
goes to the request pool, every other read to the default pool. Background
jobs (an enrichment run, a Spotify import, the taste custodian) queue
hundreds of ``to_thread`` calls on the default pool; a page's reads queued
behind them, and a page could take minutes while every thread was busy.
``run_write`` sends it to ONE dedicated thread, so writes
made through it never contend with each other for the lock; busy_timeout
only arbitrates against other writers. Cancelling the awaiting coroutine does
not abort a write that is already running: its transaction finishes or rolls
back atomically in the thread. Both hand the caller's context variables on.
"""
from __future__ import annotations

import asyncio
import contextvars
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, Callable, TypeVar

T = TypeVar("T")

_writer: ThreadPoolExecutor | None = None
_writer_lock = threading.Lock()

# Threads for reads made while a request is open. The engine's pool keeps
# this many connections spare (connection.py), so a request's read never
# waits for a connection a background job holds.
READ_POOL_SIZE = 8
_reader: ThreadPoolExecutor | None = None


class RequestScope:
    """Open from a request's arrival until its last body byte is sent.

    Tasks a handler starts copy the context and with it this object, not a
    copy of it: closing it moves their later reads back to the default pool,
    so a job a request kicked off never holds a request thread."""

    __slots__ = ("open",)

    def __init__(self) -> None:
        self.open = True


_request: contextvars.ContextVar[RequestScope | None] = contextvars.ContextVar(
    "curatarr_request_scope", default=None)


def open_request_scope() -> RequestScope:
    """Called by the middleware for each HTTP request."""
    scope = RequestScope()
    _request.set(scope)
    return scope


def _get_reader() -> ThreadPoolExecutor:
    global _reader
    with _writer_lock:
        if _reader is None:
            _reader = ThreadPoolExecutor(max_workers=READ_POOL_SIZE, thread_name_prefix="db-read")
        return _reader


# The default pool, installed by us so it can be measured: uvloop (what
# uvicorn runs on Linux) keeps its own out of reach, and the slow-log
# line would otherwise say "default pool idle" while it was full.
_default: ThreadPoolExecutor | None = None


def install_default_executor(loop: asyncio.AbstractEventLoop) -> ThreadPoolExecutor:
    """Give the loop a default pool this module can see. Same size as
    asyncio's own (min(32, cpu + 4)). Called once at startup."""
    global _default
    _default = ThreadPoolExecutor(max_workers=min(32, (os.cpu_count() or 1) + 4),
                                  thread_name_prefix="asyncio-default")
    loop.set_default_executor(_default)
    return _default


def pool_stats() -> str:
    """Queue depth of both read pools, for the slow-request log line."""
    def one(ex) -> str:
        if ex is None:
            return "not started"
        q = getattr(getattr(ex, "_work_queue", None), "qsize", lambda: -1)()
        return f"{len(getattr(ex, '_threads', ()))} threads, {q} queued"
    default = _default
    if default is None:
        try:
            default = getattr(asyncio.get_running_loop(), "_default_executor", None)
        except RuntimeError:
            default = None
    return f"default pool {one(default)}; request pool {one(_reader)}"


def _get_writer() -> ThreadPoolExecutor:
    # Created on first use, so a shutdown (which drops it) never leaves a
    # dead executor behind for a server started again in the same process.
    global _writer
    with _writer_lock:
        if _writer is None:
            _writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db-writer")
        return _writer


async def run_read(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    scope = _request.get()
    if scope is None or not scope.open:
        return await asyncio.to_thread(fn, *args, **kwargs)
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    return await loop.run_in_executor(_get_reader(), partial(ctx.run, fn, *args, **kwargs))


async def run_write(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    return await loop.run_in_executor(_get_writer(), partial(ctx.run, fn, *args, **kwargs))


def shutdown_writer() -> None:
    """Finish every queued write, then drop the writer and request-read
    threads. Called on shutdown before the engine is disposed."""
    global _writer, _reader
    with _writer_lock:
        writer, _writer = _writer, None
        reader, _reader = _reader, None
    if writer is not None:
        writer.shutdown(wait=True)
    if reader is not None:
        reader.shutdown(wait=True)


def in_session(fn, *args, **kwargs):
    """``fn(*args, db=<a session of its own>, **kwargs)``, for run_read /
    run_write: a coroutine that awaits a model or an upstream holds no
    session across those awaits."""
    from src.database.connection import get_db_session
    with get_db_session() as db:
        return fn(*args, db=db, **kwargs)
