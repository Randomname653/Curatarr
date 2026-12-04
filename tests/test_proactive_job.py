"""The scheduled proactive-messages job: what counts as a completed run.

    python tests/test_proactive_job.py

* A game-mode skip returned None, and ``_tracked`` stamps anything but
  False as a completed run, so the startup catch-up never re-ran it
  (job_arr_sync already returned False for the same skip).
* One member's exception aborted the loop: every member after them got no
  check that night.
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

import src.services.proactive_messages as pm  # noqa: E402
import src.services.scheduler as sched  # noqa: E402
from src.database.connection import get_db_session  # noqa: E402
from src.database.models import User  # noqa: E402
from src.services.app_state import get_state, set_state  # noqa: E402

with get_db_session() as db:
    for uid in (1, 2, 3):
        db.add(User(id=uid, plex_user_id=str(uid), plex_username=f"u{uid}",
                    is_admin=uid == 1, is_active=True))

STAMP = "job_last_run:proactive_messages"
job = sched._tracked("proactive_messages")(sched.job_proactive_messages)
seen: list = []


async def _check(uid):
    seen.append(uid)
    if uid == 1:
        raise RuntimeError("model not found")


pm.check_and_generate_messages = _check
real_gaming = sched._gaming

# ── a game running: skipped, not stamped ────────────────────────────────────
sched._gaming = lambda: True
try:
    res = asyncio.run(job())
finally:
    sched._gaming = real_gaming
check("a game-mode skip reports False", res is False, res)
check("...and is not stamped as a completed run", get_state(STAMP) in (None, ""), get_state(STAMP))

# ── one member failing: the others are still checked, run not stamped ──────
sched._gaming = lambda: False
try:
    res = asyncio.run(job())
finally:
    sched._gaming = real_gaming
check("a failing member does not skip the members after them", sorted(seen) == [1, 2, 3], seen)
check("...the run reports False", res is False, res)
check("...and is not stamped", get_state(STAMP) in (None, ""), get_state(STAMP))

# ── everyone fine: stamped ──────────────────────────────────────────────────
async def _fine(uid):
    return None

pm.check_and_generate_messages = _fine
set_state(STAMP, "")
sched._gaming = lambda: False
try:
    res = asyncio.run(job())
finally:
    sched._gaming = real_gaming
check("a clean run is stamped", bool(get_state(STAMP)), res)

check.done()
