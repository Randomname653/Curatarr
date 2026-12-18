"""A model download and a model build are cards in Activity.

- pull_ollama_model: its own card (unit "bytes"), the bytes of all layers
  as the count, Ollama's statuses as named steps, done on "success".
- A failure (an error line, a dropped stream) closes the card with a reason.
- Cancel on the card, or on the build that asked for it, stops the download.
- build_ollama_models: one card, named steps, the downloads under it; Cancel
  between the steps leaves the rest unbuilt.
"""
from _harness import check  # noqa: F401  (first: private stores)

import asyncio
import json

import httpx

from src.services import setup_wizard as sw
from src.services.task_monitor import task_monitor, TaskStatus

run = asyncio.run
URL = "http://localhost:11434"


def _lines(*objs) -> bytes:
    return b"".join(json.dumps(o).encode() + b"\n" for o in objs)


def _with(handler, coro_fn):
    real = httpx.AsyncClient
    httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(handler))
    try:
        return run(coro_fn())
    finally:
        httpx.AsyncClient = real


def _card(name_part):
    return [t for t in task_monitor._tasks.values() if name_part in (t.name or "")][-1]


print("\n-- a download is a card --")
sw._PULL_TICK_S = 0.0
ok = _with(lambda req: httpx.Response(200, content=_lines(
    {"status": "pulling manifest"},
    {"status": "pulling aaa", "digest": "aaa", "total": 3_000_000_000, "completed": 1_000_000_000},
    {"status": "pulling bbb", "digest": "bbb", "total": 1_000_000_000, "completed": 500_000_000},
    {"status": "pulling aaa", "digest": "aaa", "total": 3_000_000_000, "completed": 3_000_000_000},
    {"status": "verifying sha256 digest"},
    {"status": "writing manifest"},
    {"status": "success"})),
    lambda: sw.pull_ollama_model(URL, "Model A"))
card = _card("Model A")
d = card.to_dict()
steps = [l["msg"] for l in d["logs"]]
check("a finished download returns True and closes its card as done",
      ok is True and card.status == TaskStatus.DONE, card.status)
check("...the count is bytes of all layers, the page shows it in GB",
      d["unit"] == "bytes" and d["total"] >= 3_500_000_000, d)
check("...Ollama's statuses become named steps, each once",
      steps[:4] == ["Asking the registry for the model", "Downloading the model files",
                    "Checking the download", "Saving the model"], steps)

resumed = task_monitor.create(name="Download E", category="models", unit="bytes")
task_monitor.start(resumed)
task_monitor.update(resumed, processed=150, total=500)
check("a resumed download: the bytes it already had are not this run's speed",
      resumed.count_p0 == 150, resumed.count_p0)
task_monitor.done(resumed)

print("\n-- failures close the card with a reason --")
ok = _with(lambda req: httpx.Response(200, content=_lines({"status": "pulling manifest"},
                                                         {"error": "file does not exist"})),
           lambda: sw.pull_ollama_model(URL, "Model B"))
card = _card("Model B")
check("an error line: False, the card failed with Ollama's words",
      ok is False and card.status == TaskStatus.ERROR and "file does not exist" in (card.error or ""), card.error)
ok = _with(lambda req: httpx.Response(200, content=_lines({"status": "pulling manifest"})),
           lambda: sw.pull_ollama_model(URL, "Model C"))
check("a stream without 'success': False, the card says the connection broke off",
      ok is False and _card("Model C").status == TaskStatus.ERROR)

print("\n-- Cancel stops the download --")


class _Parent:
    cancelled = False


parent = _Parent()


def _slow(req):
    async def body():
        yield _lines({"status": "pulling manifest"})
        parent.cancelled = True          # the build's Cancel arrives mid-download
        yield _lines({"status": "pulling aaa", "digest": "aaa", "total": 10, "completed": 5})
        yield _lines({"status": "success"})
    return httpx.Response(200, content=body())


ok = _with(_slow, lambda: sw.pull_ollama_model(URL, "Model D", parent=parent))
card = _card("Model D")
check("the build's Cancel stops its download: False, the card cancelled, no 'success' read",
      ok is False and card.cancelled and card.status == TaskStatus.SKIPPED, card.status)

print("\n-- a build is one card with named steps --")
real = {k: getattr(sw, k) for k in ("model_exists", "pull_ollama_model", "create_bake")}
baked, pulls = [], []


async def _exists(url, model):
    return model != "Base B"


async def _pull(url, model, *, parent=None):
    pulls.append((model, parent))
    return True


async def _bake(url, name, base, prompt, ctx=8192):
    baked.append(name)
    return True


sw.model_exists, sw.pull_ollama_model, sw.create_bake = _exists, _pull, _bake
try:
    res = run(sw.build_ollama_models(URL, "Base A", "Base B", base_pitcher="Base A",
                                     num_ctx=8192, embed_model="Embed A"))
    build = [t for t in task_monitor._tasks.values() if t.id.startswith("build-models-")][-1]
    msgs = [l.message for l in build.logs]
    check("the build: done, every bake built, a missing base pulled under the build's card",
          res.get("curator") and res.get("summarizer") and res.get("pitcher")
          and build.status == TaskStatus.DONE and pulls == [("Base B", build), ], (res, pulls))
    check("...steps named in order: search model, base models, each bake",
          msgs[:5] == ["Checking the search model", "Checking the base models", "Building curatarr-curator",
                       "Building curatarr-summarizer", "Building curatarr-pitcher"], msgs)

    async def _bake_then_cancel(url, name, base, prompt, ctx=8192):
        baked.append(name)
        b = [t for t in task_monitor._tasks.values() if t.id.startswith("build-models-")][-1]
        task_monitor.cancel(b.id)
        return True

    sw.create_bake = _bake_then_cancel
    baked.clear()
    res = run(sw.build_ollama_models(URL, "Base A", "Base A", embed_model="Embed A"))
    check("Cancel between the steps: the next bake is not built, the card stays cancelled",
          baked == ["curatarr-curator"] and not res.get("summarizer")
          and [t for t in task_monitor._tasks.values() if t.id.startswith("build-models-")][-1].cancelled,
          (baked, res))
finally:
    for k, v in real.items():
        setattr(sw, k, v)

check.done()
