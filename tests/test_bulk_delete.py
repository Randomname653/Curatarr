"""Functional tests for the bulk-delete path (Block 1).

Runs _delete_one_and_log and _run_bulk_delete_bg against a throwaway
in-memory SQLite DB with the arr/probe/LLM boundaries monkeypatched —
no network, no Ollama, no real data touched.

    python tests/test_bulk_delete.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import types
from contextlib import contextmanager

from tests.frontend_files import everything as _frontend_everything  # index.html + js/app.js

from sqlalchemy.orm import sessionmaker

import src.routers.recommendations as recs
import src.services.deletion_actions as da
import src.services.deletion_candidates as dc
import src.services.deletion_stance as ds
import src.services.episodic_memory as em
from src.database.models import Base, CuratorResolutionLog, DeletionProposal


# ── throwaway DB + patched boundaries ────────────────────────────────────────

# StaticPool: one in-memory DB for every session, on every thread (the
# delete path opens its own sessions on the DB worker threads)
from _checks import memory_engine, with_users  # noqa: E402
engine = memory_engine()
Base.metadata.create_all(engine)
with_users(engine, 1)
Session = sessionmaker(bind=engine)
_shared = Session()   # seeds and reads back


@contextmanager
def fake_db_session():
    s = Session()
    try:
        yield s
        s.commit()
    finally:
        s.close()


probe_calls = []


async def fake_probe(service):
    probe_calls.append(service)
    return service != "sonarr"          # sonarr plays unreachable


excluded = {}   # title -> the "Block re-import" choice the executor saw


async def fake_execute(p):
    excluded[p.title] = getattr(p, "add_exclusion", True)
    return p.title != "FailMe"          # one title fails at the arr


def fake_stance(db, user_id, pid, fallback_pitch=None):
    # the real one is a plain sync DB read (no LLM) — keep the fake sync too
    return (fallback_pitch or "stance", "CONFIRMED")


analyzed = []


async def fake_analyze(user_id, title, comment, media_category="show"):
    analyzed.append((title, comment))
    return False


recs.get_db_session = fake_db_session
da.get_db_session = fake_db_session
recs._probe_arr = dc._probe_arr = fake_probe
# "Unreachable" means set up but not answering: an arr with no URL at all is
# switched off and retires its proposals instead, so the
# scenario sets sonarr up, the same on every machine.
from src.config import settings  # noqa: E402
settings.SONARR_URL, settings.SONARR_API_KEY = "http://sonarr.test", "test-key"
da._execute_arr_delete = fake_execute
ds._latest_curator_stance_for_proposal = fake_stance
em.analyze_deletion_comment = fake_analyze   # runner imports it lazily

# ── seed proposals ───────────────────────────────────────────────────────────

for i, (title, svc, mb) in enumerate([
    ("Alpha", "radarr", 2048), ("Beta", "radarr", 1024),
    ("Gamma", "sonarr", 4096), ("FailMe", "radarr", 512),
], start=1):
    _shared.add(DeletionProposal(id=i, user_id=1, title=title, service=svc,
                                 media_id=i, reason="pitch", confidence=0.8,
                                 storage_mb=mb, status="pending",
                                 category="movie" if svc == "radarr" else "show"))
_shared.commit()

# ── single-item helper ───────────────────────────────────────────────────────

p1 = recs._load_proposal(1, 1)
ok = asyncio.run(recs._delete_one_and_log(1, p1))
asyncio.run(recs._commit_outcome(p1))
check("helper deletes + sets status", ok and p1.status == "deleted"
      and p1.resolved_at is not None)
check("helper writes a resolution-log row",
      _shared.query(CuratorResolutionLog).filter_by(title="Alpha").count() == 1)

# ── bulk runner ──────────────────────────────────────────────────────────────

from src.services.task_monitor import task_monitor

probe_calls.clear()
task = task_monitor.create(name="Bulk delete (test)", category="curation", total=3)
asyncio.run(recs._run_bulk_delete_bg(task, 1, [2, 3, 4, 999], "seen it, boring"))
_shared.expire_all()

b = _shared.query(DeletionProposal).get(2)
g = _shared.query(DeletionProposal).get(3)
f = _shared.query(DeletionProposal).get(4)
check("reachable item deleted", b.status == "deleted")
check("unreachable service -> limbo, file untouched", g.status == "limbo")
check("arr-level failure -> error status", f.status == "error")
check("probe ran ONCE per distinct service (not per item)",
      sorted(probe_calls) == ["radarr", "sonarr"])
check("comment learned via 'Deleted: ' fast path for processed items",
      ("Beta", "Deleted: seen it, boring") in analyzed
      and all(c.startswith("Deleted: ") for _, c in analyzed))
check("limbo item skipped comment learning",
      all(t != "Gamma" for t, _ in analyzed))
check("resolution log written for bulk-deleted item",
      _shared.query(CuratorResolutionLog).filter_by(title="Beta").count() == 1)
check("no resolution log for failed/limbo items",
      _shared.query(CuratorResolutionLog).filter(
          CuratorResolutionLog.title.in_(["Gamma", "FailMe"])).count() == 0)
check("unknown id ignored without crash", True)
check("run guard reset after run", da._bulk_delete_running is False)
check("task finished with summary log",
      task.status.value == "done"
      and "1 deleted" in task.logs[-1].message
      and "1 in limbo" in task.logs[-1].message)

# a Keep that lands after the list was loaded (during the reachability probe)
# skips the item, with the reason named in the reader's language
_shared.add(DeletionProposal(id=50, user_id=1, title="Closed Meanwhile", service="radarr",
                             media_id=5, reason="pitch", confidence=0.8,
                             storage_mb=1, status="pending", category="movie"))
_shared.commit()
from src.services.i18n import word  # noqa: E402


def _keep_50():
    with fake_db_session() as s:
        s.get(DeletionProposal, 50).status = "rejected"


async def probe_while_kept(service):
    await asyncio.to_thread(_keep_50)
    return True


dc._probe_arr = recs._probe_arr = probe_while_kept
task = task_monitor.create(name="Bulk delete (closed)", category="curation", total=1)
asyncio.run(recs._run_bulk_delete_bg(task, 1, [50], ""))
skip = next((l for l in task.logs if "Closed Meanwhile" in l.message), None)
dc._probe_arr = recs._probe_arr = fake_probe
check("a proposal closed meanwhile is skipped with its reason in English",
      skip is not None and "skipped" in skip.message and "proposal is rejected" in skip.message)
check("...and the reason is German in the German UI, not an English sentence",
      skip is not None and skip.i18n is not None and "proposal is" not in word(skip.i18n, "de")
      and "übersprungen" in word(skip.i18n, "de"))

# ── wiring asserts ───────────────────────────────────────────────────────────

from src.routers.auth import require_admin  # noqa: E402

routes = {(r.path, m): r for r in recs.router.routes for m in r.methods}
bulk_route = routes.get(("/deletions/bulk-approve", "POST"))
check("endpoint registered admin-only",
      bulk_route is not None and bulk_route.endpoint is recs.bulk_approve_deletions
      and [d.call for d in bulk_route.dependant.dependencies].count(require_admin) == 1)

helper_calls = []
_real_helper = recs._delete_one_and_log


async def spy_helper(user_id, p):
    helper_calls.append(p.title)
    return await _real_helper(user_id, p)


_shared.add(DeletionProposal(id=5, user_id=1, title="Delta", service="radarr",
                             media_id=5, reason="pitch", confidence=0.8,
                             storage_mb=256, status="pending", category="movie"))
_shared.commit()
recs._delete_one_and_log = spy_helper
try:
    out = asyncio.run(recs.approve_deletion(5, user=types.SimpleNamespace(id=1)))
finally:
    recs._delete_one_and_log = _real_helper
check("single approve uses the shared helper",
      helper_calls == ["Delta"] and out["ok"] and out["status"] == "deleted")
check("without a choice every delete blocks re-import (bulk and single)",
      excluded.get("Beta") is True and excluded.get("Delta") is True, excluded)

# ── "Block re-import" unticked ───────────────────────────────────────────────
for i, title in ((6, "Epsilon"), (7, "Zeta"), (8, "Eta")):
    _shared.add(DeletionProposal(id=i, user_id=1, title=title, service="radarr",
                                 media_id=i, reason="pitch", confidence=0.8,
                                 storage_mb=128, status="pending", category="movie"))
_shared.commit()
asyncio.run(recs.approve_deletion(6, exclude=False, user=types.SimpleNamespace(id=1)))
task = task_monitor.create(name="Bulk delete (test)", category="curation", total=1)
asyncio.run(recs._run_bulk_delete_bg(task, 1, [7], "", False))
check("unticked: the single delete and every bulk item go without an exclusion",
      excluded.get("Epsilon") is False and excluded.get("Zeta") is False, excluded)
started = []
_real_start = da.start_bulk_delete
da.start_bulk_delete = lambda *a, **k: started.append(k) or types.SimpleNamespace(id="t")
try:
    asyncio.run(recs.bulk_approve_deletions(recs.BulkApproveRequest(ids=[8], exclude=False),
                                            user=types.SimpleNamespace(id=1)))
    asyncio.run(recs.bulk_approve_deletions(recs.BulkApproveRequest(ids=[8]),
                                            user=types.SimpleNamespace(id=1)))
finally:
    da.start_bulk_delete = _real_start
check("the bulk route hands the box to the runner; left out, it is on",
      started == [{"add_exclusion": False}, {"add_exclusion": True}], started)

html = _frontend_everything()
for frag in ["del-cb", "del-bulk-btn", "del-select-all",
             "confirmDialog(", "updateDelBulkCount", "bulkDelete()"]:
    check(f"frontend has {frag}", frag in html)

check.done()
