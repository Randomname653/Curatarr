"""The Activity card's progress tells the truth, and the GPU line names the work.

Jobs counted their phases as items (a Wrap-Up's six steps, a pipeline's
five): the bar stood at 67 % for the one long phase, then jumped to done.
A second count that began again at 0 sent the bar backwards and the rate
(measured from the run's start) made the ETA far too long. These pins:

1. a handful of items is a run's phases: "steps", a pulse, no ETA;
2. nothing counted yet: a pulse, not a still 0 %;
3. the rate measures from where the count began (late total, a new count);
4. idle_s says how long nothing has moved;
5. gpu_activity maps the gate's debug labels to a few kinds.

    python tests/test_honest_progress.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import time

from src.services import gpu_activity
from src.services.task_monitor import STEP_TOTAL, TaskMonitor

m = TaskMonitor()
m.persist = False

# 1. phases
w = m.create("Wrap-up", "wrapup", total=6)
m.start(w)
m.update(w, processed=4, message="Curator is writing")
d = w.to_dict()
check("six phases are steps: a pulse and no time left, whatever the percentage",
      d["phased"] is True and d["indeterminate"] is True and d["eta_s"] is None, d)
big = m.create("Enrichment", "enrichment", total=STEP_TOTAL * 10)
m.start(big)
m.update(big, processed=5)
check("a real count is no steps and shows its bar", not big.to_dict()["phased"]
      and big.to_dict()["indeterminate"] is False)

# 2. nothing counted yet
z = m.create("Memory decay", "memory", total=500)
m.start(z)
check("a total with nothing done yet pulses (no still 0 %)", z.to_dict()["indeterminate"] is True)

# 3. the rate from where the count began
r = m.create("Embedding switch", "embedding")
m.start(r)
r.started_at -= 100            # a long lead-in before the count is known
m.update(r, total=1000)
r.count_t0 -= 10               # ten seconds of counting
m.update(r, processed=100)
check("a late total: the rate counts from the total, not from the run's start",
      9 <= r.rate <= 11, r.rate)
m.update(r, processed=0, total=200)
r.count_t0 -= 4
m.update(r, processed=40)
check("a new count from 0 is measured on its own", 9 <= r.rate <= 11, r.rate)

# 4. quiet time
q = m.create("Limbo reconcile", "maintenance", total=300)
m.start(q)
q.touched -= 200
check("idle_s: the seconds since the last sign of work", q.to_dict()["idle_s"] >= 199)
m.log(q, "Probing Radarr")
check("...and a log line is a sign of work", q.to_dict()["idle_s"] < 1)
m.done(q)
check("a finished run is never idle", q.to_dict()["idle_s"] == 0.0)

# 5. the GPU line
check("gate labels map to a few kinds (chat starters are no chat)",
      [gpu_activity.kind_of(x) for x in ("chat", "chat: identifying the title", "chat starters",
                                         "deletion pitches: anime", "pillar verdict",
                                         "recommendations", "something new")]
      == ["chat", "chat", "taste", "deletion", "deletion", "recommendations", "other"])
check("every kind and lane has its line in both languages",
      all(f'"activity.gpu.work.{k}"' in open(f"frontend/i18n/{lang}.json", encoding="utf-8").read()
          for k in gpu_activity.KINDS for lang in ("en", "de")))
gpu_activity._cache.update(at=time.monotonic(), lane="game", enrich=False)
snap = gpu_activity.snapshot()
check("the snapshot is lane, work and waiting, and no label text",
      set(snap) == {"lane", "work", "waiting"} and snap["lane"] == "game", snap)

check.done()
