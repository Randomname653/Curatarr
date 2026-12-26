"""A deletion run stops for a game, stops for an outage, and says why.

    python tests/test_deletion_run_resilience.py

From the pipeline audit:

* a game started mid-run: the watcher unloaded the pitcher every 30 s and
  the loop loaded it straight back into the game's VRAM, once per title.
* an Ollama that could not answer cost the full judge timeout per title, up
  to the 60-title cap — and every cause read "the model did not answer".
* Pillar III lived only in the prompt: a model that missed it could CUT a
  show another household member had watched.
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import json
from pathlib import Path


import httpx

import src.services.llm_lane as lane
import src.services.process_monitor as pm
import src.services.recommendations_engine as eng
from src.services import pillars
from src.services.llm_errors import INFRA, LLMFailure

ROOT = Path(__file__).resolve().parents[1]

# ── the lane check the loop runs before every verdict ───────────────────────

pm.is_game_running = lambda: False
check("a free GPU lets the next verdict run", eng._judge_lane() == (True, ""))

pm.is_game_running = lambda: True
from src.services.i18n import word  # noqa: E402
lane.gpu_reason = lambda: "15000/24576 MB, 80 %"
ok, why = eng._judge_lane()
check("a game closes the lane", ok is False)
check("...and says which program took what",
      "another program took the graphics card" in word(why, "en")
      and "15000/24576 MB" in word(why, "en"), why)


def _boom():
    raise RuntimeError("nvidia-smi missing")


pm.is_game_running = _boom
check("a detection failure counts as free (never silently stops every run)",
      eng._judge_lane() == (True, ""))

# ── what counts as an outage ────────────────────────────────────────────────

check("offline, load failures, timeouts and a missing model are outages",
      {LLMFailure.INFRA_OFFLINE, LLMFailure.INFRA_LOAD, LLMFailure.INFRA_TIMEOUT,
       LLMFailure.MODEL_MISSING} <= INFRA)
check("a bad answer is not an outage (it does not stop the run)",
      not ({LLMFailure.PARSE, LLMFailure.SCHEMA, LLMFailure.OUTPUT_TRUNCATED,
            LLMFailure.CONTEXT_OVERFLOW, LLMFailure.EVIDENCE} & INFRA))
check("two outages in a row stop the run", eng._OUTAGE_STOP_AFTER == 2)

# ── the run summary names the cause ─────────────────────────────────────────

eng.DELETION_RUN_SUMMARY.clear()
run = eng._record_deletion_run("movie", judged=7, flagged=2, deferred=1,
                               fail_kinds={"infra_offline": 2, "parse": 1, "schema": 0},
                               stopped="Ollama is not answering")
check("failed keeps its meaning: titles without a verdict", run["failed"] == 3)
check("zero counts are dropped", run["failed_by_kind"] == {"infra_offline": 2, "parse": 1})
check("the reason names the causes, most frequent first",
      word(run["failed_reason"], "en")
      == "Ollama is not answering (2); the model's answer was not readable (1)",
      run["failed_reason"])
check("an unknown kind still reads as a sentence",
      word(eng._failure_sentence({"unknown": 1}), "en") == "an unexpected error (1)")
eng._record_deletion_run("show", judged=0, stopped="another program took the graphics card")
allr = eng.deletion_run_summary()
check("the All tab merges the causes", allr["failed_by_kind"] == {"infra_offline": 2, "parse": 1})
from src.services.i18n import word  # noqa: E402
check("...and lists every reason a category stopped",
      "Ollama is not answering" in word(allr["stopped"], "en")
      and "another program took the graphics card" in word(allr["stopped"], "en"))
check("a run stopped before it started is recorded, with nothing judged",
      eng.deletion_run_summary("show")["judged"] == 0
      and eng.deletion_run_summary("show")["failed"] == 0)
eng.DELETION_RUN_SUMMARY.clear()

# The loop itself (yields, lane, outages, floors, the gate): test_deletion_run_judge_loop.py

# ── the pitch for a floored CUT ─────────────────────────────────────────────

PROMPTS = []
_Real = httpx.AsyncClient


def _handler(request):
    PROMPTS.append(json.loads(request.content)["messages"][-1]["content"])
    return httpx.Response(200, json={"message": {"content": "A sharp note."}})


httpx.AsyncClient = lambda **kw: _Real(**{**kw, "transport": httpx.MockTransport(_handler)})
try:
    floored = {"verdict": "STAGNANT", "_guard": "household_floor", "_guard_detail": "Guest",
               "pillar_0_ego": "x", "protecting_pillar": "NONE"}
    asyncio.run(pillars.write_monologue("TITLE: X", floored, skip_priority=True))
    check("a floored CUT is pitched as the household's title, not as 'merely fine'",
          "member of the household has genuinely watched" in PROMPTS[-1]
          and "merely 'fine'" not in PROMPTS[-1])
    asyncio.run(pillars.write_monologue("TITLE: X", {**floored, "_guard": None},
                                        skip_priority=True))
    check("an ordinary STAGNANT keeps its own stance", "merely 'fine'" in PROMPTS[-1])
finally:
    httpx.AsyncClient = _Real

# ── the banner shows it ─────────────────────────────────────────────────────

ui = (ROOT / "frontend/js/deletions.js").read_text(encoding="utf-8")
banner = ui.split("export function _renderRunBanner")[1].split("\n}\n")[0]
check("the banner shows the server's cause, escaped",
      "esc(word(run.failed_reason)" in banner)
check("...and why a run stopped early", "esc(word(run.stopped))" in banner)
check("a run that only stopped early still gets a banner",
      "run.failed || run.deferred || run.stopped" in banner)

check.done()
