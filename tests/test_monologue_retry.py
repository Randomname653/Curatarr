"""A monologue that recites the owner's tastes gets exactly one named retry.

write_monologue checks the prose with _monologue_violations; a hit sends the
same prompt once more with the rejected rule named, and the retry is used
only when it is clean. Driven through the real function with only the
Ollama chat call (``pillars.ollama_client``) and the priority lane faked.
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import contextlib
import logging

from src.services import llm_priority as llp
from src.services import pillars as pl

TASTE = "The tension you consistently demand is missing here."
SIZE = "Its 86-episode footprint on your disk is the real problem."
CLEAN = "A heist comedy whose second act stalls on one joke."
CLEAN2 = "A slow courtroom drama that never questions its witness."

posts = []        # json payloads posted to /api/chat, in order
replies = []      # scripted contents (or exceptions), one per post


class _Resp:
    def __init__(self, content):
        self._content = content

    def raise_for_status(self):
        return None

    def json(self):
        return {"message": {"content": self._content}}


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None):
        posts.append({"url": url, "json": json,
                      "messages": [dict(m) for m in json["messages"]]})
        nxt = replies.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return _Resp(nxt)


lanes = []


@contextlib.asynccontextmanager
async def _fake_priority(owner="curator request", **kw):
    lanes.append(("enter", owner, kw.get("exclusive_model"), kw.get("role")))
    try:
        yield
    finally:
        lanes.append(("exit", owner))


_saved = (pl.ollama_client, llp.curator_priority)
pl.ollama_client = lambda timeout=None, **kw: _Client()
llp.curator_priority = _fake_priority

FACTS = "TITLE: Example Heist (2019)\nPLOT: A crew plans one last job."


def run(script, kind="CUT", skip_priority=True):
    posts.clear()
    lanes.clear()
    replies[:] = list(script)
    out = asyncio.run(pl.write_monologue(
        FACTS, {"verdict": kind, "bitrate_note": "2.4x the class median"},
        model="curator-test:1", skip_priority=skip_priority))
    return out, list(posts), list(replies)


def last_user(p):
    return p["messages"][-1]["content"]


log = logging.getLogger("src.services.pillars")
records = []


class _Grab(logging.Handler):
    def emit(self, record):
        records.append(record.getMessage())


_grab = _Grab(level=logging.INFO)
_old_level = log.level
log.addHandler(_grab)
log.setLevel(logging.INFO)

# -- a clean first answer is used as is ------------------------------------
out, ps, left = run([CLEAN])
check("clean prose: returned unchanged", out == CLEAN)
check("clean prose: one call, no retry", len(ps) == 1)

# -- a violation asks once more, naming the rule ----------------------------
out, ps, left = run([TASTE, CLEAN2])
check("taste recitation: the clean retry is returned", out == CLEAN2)
check("taste recitation: exactly two calls", len(ps) == 2)
first, second = (last_user(p) for p in ps)
check("the retry repeats the original prompt",
      second.startswith(first) and len(second) > len(first))
check("the retry is a single user message, not a chat turn",
      [m["role"] for m in ps[1]["messages"]] == ["user"])
check("the retry names the rejection",
      "Your previous attempt was rejected because it recites the user's "
      "tastes back at them." in second)
check("...and tells it to argue from the title alone",
      "Argue entirely from what the title itself is." in second)
check("the retry keeps model and endpoint",
      ps[1]["json"]["model"] == ps[0]["json"]["model"] == "curator-test:1"
      and ps[1]["url"] == ps[0]["url"] and ps[0]["url"].endswith("/api/chat"))

# -- both rules broken: both named in one retry ----------------------------
out, ps, left = run([TASTE + " " + SIZE, CLEAN])
check("two violations: both named in the one retry",
      len(ps) == 2 and "recites the user's tastes back at them and mentions "
      "file size / storage on a non-flag verdict." in last_user(ps[1]))

# -- the retry is the last attempt ------------------------------------------
records.clear()
out, ps, left = run([TASTE, SIZE, CLEAN, CLEAN])
check("a retry that also violates: the first text is kept", out == TASTE)
check("...after exactly one retry, never a third call",
      len(ps) == 2 and len(left) == 2)
check("...and the kept violation is logged",
      any("monologue kept with violations (recites the user's tastes back at "
          "them) after one retry" in r for r in records))

out, ps, left = run([SIZE, "   "])
check("an empty retry: the first text is kept", out == SIZE and len(ps) == 2)

out, ps, left = run([TASTE, RuntimeError("ollama down")])
check("a retry that fails: no monologue rather than a violating one",
      out == "" and len(ps) == 2)

# -- the size rule depends on the verdict -----------------------------------
out, ps, left = run([SIZE], kind="KEEP_WITH_FLAG")
check("size talk on a flag verdict: legal, no retry",
      out == SIZE and len(ps) == 1)
out, ps, left = run([SIZE, CLEAN], kind="KEEP")
check("size talk on a keep: retried", out == CLEAN and len(ps) == 2)

# -- through the priority lane ----------------------------------------------
out, ps, left = run([TASTE, CLEAN2], skip_priority=False)
check("with the priority lane: retry returned", out == CLEAN2 and len(ps) == 2)
check("each attempt takes the curator lane on its own",
      lanes == [("enter", "pillar monologue", "curator-test:1", "judge"),
                ("exit", "pillar monologue")] * 2)

log.removeHandler(_grab)
log.setLevel(_old_level)
pl.ollama_client, llp.curator_priority = _saved
check.done()
