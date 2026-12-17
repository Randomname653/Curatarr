"""Which custodian tasks keep working while another program holds the GPU.

A task that drives a model names its model class: the summariser fits the
CPU lane, the curator cannot load there and waits. A queue run with the
card held runs the summariser-class tasks and skips the curator-class ones
with "skipped (GPU busy)"; a game, a switched-off lane or too little memory
skips both. The lane is real here; only its probes (GPU pressure, game,
free memory) are injected.

    python tests/test_custodian_lane.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import dataclasses

conn = app_db()

import src.services.data_custodian as dc  # noqa: E402
import src.services.llm_lane as L  # noqa: E402
import src.services.scheduler as sched  # noqa: E402
from src.config import settings  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

task_monitor.persist = False
sched._record_job_run = lambda job_id: None
sched._job_overdue = lambda job_id, cadence_h: True

SUMMARIZER_TASKS = {"arr_pre_enrich", "memory_catchup", "custodian_enrich",
                    "custodian_signif", "custodian_recept", "custodian_taste",
                    "debate_outcomes", "nanogenre_names", "lyrics_profile"}


# ── 1. the roles in the real registry ───────────────────────────────────────

check("a task names the curator unless it says otherwise",
      dc.Task("x", "X", 24.0, None, needs_llm=True).llm_role == "curator")

real = dc._registry()
roles = {t.job_id: t.llm_role for t in real}
check.table("these tasks drive the summariser", [
    (job, job, "summarizer") for job in sorted(SUMMARIZER_TASKS)], roles.get)
check("no other task names the summariser",
      {j for j, r in roles.items() if r == "summarizer"} == SUMMARIZER_TASKS)
check.table("these tasks drive the curator and keep waiting", [
    (job, job, "curator") for job in
    ("arr_sync", "chat_starters", "custodian_recs", "plex_collections", "plex_followup")],
    roles.get)
check("every summariser task is model work",
      all(t.needs_llm for t in real if t.job_id in SUMMARIZER_TASKS))


# ── 2. a model-queue run of the real registry, runners recorded ─────────────

ran: list = []


def _recorder(job_id):
    async def run(**kw):
        ran.append(job_id)
        return True
    return run


model_tasks = [dataclasses.replace(t, runner=_recorder(t.job_id))
               for t in real if dc.queue_of(t) == dc.QUEUE_MODEL]
llm_ids = {t.job_id for t in model_tasks if t.needs_llm}
curator_ids = llm_ids - SUMMARIZER_TASKS


reports: list = []
dc._store_report = lambda queue, report: reports.append(report)


def run_queue(*, gaming, pressed, game=False, ram=True):
    ran.clear()
    dc._gaming = lambda: gaming
    L._pressed = lambda: pressed
    L._game = lambda: game
    L.ram_ok = lambda **kw: (ram, None)
    reports.clear()
    asyncio.run(dc._run_queue(dc.QUEUE_MODEL, model_tasks, True, False))
    actions = reports[-1]["actions"]
    skipped = {a["task"] for a in actions if a.get("result") == "skipped (GPU busy)"}
    return set(ran), skipped


check("the model queue holds summariser and curator tasks",
      SUMMARIZER_TASKS <= llm_ids and len(curator_ids) >= 5)

done, skipped = run_queue(gaming=False, pressed=False)
check("a free card runs every model task", llm_ids <= done and not skipped)

done, skipped = run_queue(gaming=True, pressed=True)
check("a held card runs the summariser tasks on the processor",
      SUMMARIZER_TASKS <= done)
check("and skips every curator task as GPU busy",
      skipped == curator_ids and not (curator_ids & done))

done, skipped = run_queue(gaming=True, pressed=True, game=True)
check("a game skips the summariser tasks too",
      skipped == llm_ids and not (llm_ids & done))

done, skipped = run_queue(gaming=True, pressed=True, ram=False)
check("too little memory for the lane skips them too",
      skipped == llm_ids and not (llm_ids & done))

old = settings.LLM_CPU_LANE
settings.LLM_CPU_LANE = False
try:
    done, skipped = run_queue(gaming=True, pressed=True)
finally:
    settings.LLM_CPU_LANE = old
check("a switched-off lane skips them too",
      skipped == llm_ids and not (llm_ids & done))

check.done()
