"""Daily jobs move to 04:03 at night, about an hour per run.

- a job of any hour gets there within two weeks, the shorter way round,
  with 23 to 25 hours between two runs, and then stays;
- a server that was off catches the job up, other cadences are untouched;
- the Scheduled tab names the time the job really runs.

    python tests/test_daily_jobs_at_night.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime, timedelta

app_db()

import src.services.scheduler as sched  # noqa: E402
from src.services.app_state import set_state  # noqa: E402
from src.services.clock import to_household, utc_now  # noqa: E402

H = timedelta(hours=1)


def off_target(utc):
    """Hours from the nearest 04:03 on the household's clock."""
    t = to_household(utc)
    return ((t.hour + t.minute / 60 - 4.05) + 12) % 24 - 12


def run_days(first_tick, runs=20, took=timedelta(minutes=6)):
    """Start times of a job on a half-hourly tick, stamped when it ends."""
    starts = [first_tick]
    for _ in range(runs):
        due, tick = sched._next_due(starts[-1] + took, 24), starts[-1]
        while tick <= due:
            tick += timedelta(minutes=30)
        starts.append(tick)
    return starts


print("the way into the night")
worst, gaps, stays, shorter = 0, [], True, True
for half in range(48):
    s = run_days(datetime(2026, 1, 10) + half * H / 2)
    there = next(i for i, t in enumerate(s) if 0 <= off_target(t) <= 0.5)
    worst = max(worst, there)
    gaps += [(b - a) / H for a, b in zip(s, s[1:])]
    stays &= all(0 <= off_target(t) <= 0.5 for t in s[there:])
    if 1 < abs(off_target(s[0])) < 11:
        shorter &= abs(off_target(s[1])) < abs(off_target(s[0]))
check("every hour of the day is there within two weeks", worst <= 14, worst)
check("23 to 25 hours between two runs", 23 <= min(gaps) and max(gaps) <= 25, (min(gaps), max(gaps)))
check("it takes the shorter way", shorter)
check("...and stays", stays)

print("what is due")


def stamp(hours_ago):
    set_state("job_last_run:x", (utc_now() - hours_ago * H).isoformat())


stamp(26)
check("a missed run is caught up, whatever the hour", sched._job_overdue("x", 24))
stamp(22)
check("never twice within 22 hours", not sched._job_overdue("x", 24))
check("a job that never ran is due", sched._job_overdue("never", 24))
last = datetime(2026, 1, 10, 15, 0)
check("other cadences keep their rule",
      [sched._next_due(last, h) - last for h in (0.4, 6, 12, 72, 168)]
      == [timedelta(hours=h * 1.1) for h in (0.4, 6, 12, 72, 168)])

print("the Scheduled tab")
import src.services.activity as act  # noqa: E402

done = utc_now() - 2 * H
set_state("job_last_run:cache_prune", done.isoformat())
row = next(j for g in act.scheduled_overview()["groups"] for j in g["jobs"] if j["job_id"] == "cache_prune")
shown = datetime.fromisoformat(row["next_run"].replace("Z", "+00:00")).replace(tzinfo=None)
check("shows the same time", abs((shown - sched._next_due(done, 24)).total_seconds()) < 5, row["next_run"])

check.done()
