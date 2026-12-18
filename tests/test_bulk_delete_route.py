"""The bulk-approve route around the bulk-delete runner: refusals (no ids,
no match, a run already going), the started answer and its task card, one
run at a time, and the guard released when the run ends.

    python tests/test_bulk_delete_route.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import types
from contextlib import contextmanager

from sqlalchemy.orm import sessionmaker

import src.routers.recommendations as recs
import src.services.deletion_actions as da
import src.services.deletion_candidates as dc
from src.database.models import Base, DeletionProposal
from src.services.i18n import UserError
from src.services.task_monitor import task_monitor
from _checks import memory_engine, with_users  # noqa: E402

GUARD = da   # the module that owns the runner and its one-run-at-a-time flag

engine = memory_engine()
Base.metadata.create_all(engine)
with_users(engine, 1, 2)
Session = sessionmaker(bind=engine)


@contextmanager
def fake_db_session():
    s = Session()
    try:
        yield s
        s.commit()
    finally:
        s.close()


recs.get_db_session = da.get_db_session = fake_db_session

with Session() as s:
    for i, (uid, status) in enumerate([(1, "pending"), (1, "limbo"), (1, "deleted"),
                                       (2, "pending")], start=1):
        s.add(DeletionProposal(id=i, user_id=uid, title=f"T{i}", service="radarr",
                               media_id=i, reason="pitch", confidence=0.8,
                               storage_mb=100, status=status, category="movie"))
    s.commit()

ADMIN = types.SimpleNamespace(id=1, is_admin=True)
runs = []


async def fake_runner(task, user_id, ids, comment, add_exclusion=True):
    runs.append((task.id, user_id, sorted(ids), comment, GUARD._bulk_delete_running))
    GUARD._bulk_delete_running = False


def refused(ids, comment=None):
    async def go():
        try:
            await recs.bulk_approve_deletions(
                recs.BulkApproveRequest(ids=ids, comment=comment), user=ADMIN)
        except UserError as e:
            return e.status_code, e.key
        return None
    return asyncio.run(go())


check.table("refusals", [
    ("no ids", [], (400, "err.recs.no_ids")),
    ("no open proposal of this user", [3, 4, 999], (404, "err.recs.no_match")),
], refused)

GUARD._bulk_delete_running = True
check("a run already going -> 409", refused([1, 2]) == (409, "err.recs.bulk_running"))
GUARD._bulk_delete_running = False

real_runner = GUARD._run_bulk_delete_bg
GUARD._run_bulk_delete_bg = recs._run_bulk_delete_bg = fake_runner


async def start():
    out = await recs.bulk_approve_deletions(
        recs.BulkApproveRequest(ids=[1, 2, 2, 3, 4], comment="  dull  "), user=ADMIN)
    held = GUARD._bulk_delete_running
    await asyncio.sleep(0)
    for _ in range(20):
        if runs:
            break
        await asyncio.sleep(0.01)
    return out, held


out, held = asyncio.run(start())
GUARD._run_bulk_delete_bg = recs._run_bulk_delete_bg = real_runner
check("started answer counts this user's open proposals",
      out["status"] == "started" and out["count"] == 2 and isinstance(out["task_id"], str))
check("guard held while the run is going", held is True)
check("runner got the task, user, deduped ids and the stripped comment, guard held",
      runs == [(out["task_id"], 1, [1, 2, 3, 4], "dull", True)])
card = next((t for t in task_monitor._tasks.values() if t.id == out["task_id"]), None)
check("task card: curation, total = count",
      card is not None and card.category == "curation" and card.total == 2)
check("guard released after the run", GUARD._bulk_delete_running is False)

# The real runner releases the guard even when the run itself fails.
GUARD._bulk_delete_running = True
broken = task_monitor.create(name="Bulk delete (route test)", category="curation", total=1)
real_probe = dc._probe_arr


async def boom(service):
    raise RuntimeError("probe exploded")


dc._probe_arr = boom
asyncio.run(GUARD._run_bulk_delete_bg(broken, 1, [1], ""))
dc._probe_arr = real_probe
check("a failed run ends its card and releases the guard",
      broken.status.value == "done" and GUARD._bulk_delete_running is False)
with Session() as s:
    check("...and touches no proposal", s.get(DeletionProposal, 1).status == "pending")

check.done()
