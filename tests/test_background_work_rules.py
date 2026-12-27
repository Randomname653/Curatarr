"""Work that leaves the coroutine goes through the shared helpers.

- A task nobody awaits is started with ``bg_tasks.track_task``. It keeps the
  task alive, logs its exception, and shutdown cancels it and waits for its
  ``finally`` blocks. A module that kept such tasks in a set of its own had
  none of that: a model switch went on writing while the database closed.
  (A task nobody keeps at all is ruff's RUF006.)
- Code on a worker thread sees the caller's context variables (the pinned
  host, the turn's clock, the task it belongs to), whichever helper took it
  there. Only the helpers hand work to an executor.

    python tests/test_background_work_rules.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import ast
import asyncio
import contextvars
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

# The two helpers that hold tasks for others, in one set bg_tasks.drain stops.
HOLDERS = {"src/services/bg_tasks.py", "src/services/scheduler.py"}
# Who may hand a function to an executor: the helpers, and the task monitor's
# save from inside its own lock, which reads no context.
EXECUTORS = {"src/database/runner.py", "src/vector_store/chromadb_wrapper.py",
             "src/services/task_monitor.py"}


def own_task_sets(source: str) -> list[int]:
    """Lines with ``<x>.add_done_callback(<set>.discard)``: a module holding
    its background tasks itself."""
    return [n.lineno for n in ast.walk(ast.parse(source))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "add_done_callback" and n.args
            and isinstance(n.args[0], ast.Attribute) and n.args[0].attr == "discard"]


def executor_calls(source: str) -> list[int]:
    """Lines that build a thread pool or call ``run_in_executor``."""
    return [n.lineno for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call)
            and (n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", ""))
            in ("run_in_executor", "ThreadPoolExecutor")]


def sites(find, allowed: set) -> list[str]:
    out = []
    for p in sorted(SRC.rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        if rel not in allowed:
            out += [f"{rel}:{line}" for line in find(p.read_text(encoding="utf-8"))]
    return out


check("the search finds a set of its own",
      own_task_sets("t = create_task(f())\n_bg.add(t)\nt.add_done_callback(_bg.discard)\n") == [3])
check("...and leaves other callbacks alone",
      own_task_sets("t.add_done_callback(lambda _t: jobs.pop(k, None))\n") == [])
check("the search finds both ways to an executor",
      executor_calls("p = ThreadPoolExecutor(1)\nloop.run_in_executor(p, f)\n") == [1, 2])

own = sites(own_task_sets, HOLDERS)
check(f"no module holds its background tasks itself (use bg_tasks.track_task): {own}", not own)
raw = sites(executor_calls, EXECUTORS)
check(f"only the helpers use an executor (use run_read / run_write / run_chroma / to_thread): {raw}",
      not raw)

# ── the context comes along ──────────────────────────────────────────────────
marker: contextvars.ContextVar = contextvars.ContextVar("marker", default="lost")


async def seen() -> dict:
    from src.database.runner import open_request_scope, run_read, run_write
    from src.vector_store.chromadb_wrapper import call_chroma, run_chroma, run_chroma_first
    marker.set("kept")
    out = {"run_read, no request": await run_read(marker.get),
           "run_write": await run_write(marker.get),
           "run_chroma": await run_chroma(marker.get),
           "run_chroma_first": await run_chroma_first(marker.get),
           "call_chroma from a writer": await run_write(call_chroma, marker.get)}
    open_request_scope()
    out["run_read in a request"] = await run_read(marker.get)
    await run_write(marker.set, "changed on the thread")
    out["what a thread sets stays there"] = marker.get()
    return out


for name, value in asyncio.run(seen()).items():
    check(f"context: {name}", value == "kept", value)
check.done()
