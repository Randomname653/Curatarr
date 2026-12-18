"""The single-delete path around the executor: approve one proposal ->
outcome written.

Pins, against the app's own database: the conditional open -> new status
transition, the plain proposal copy the delete path carries (what it writes
back and what a rollback restores), the fresh block re-check (status and
ProtectedMedia, by title in any category, by TMDB id only within the
category), the outcome / status-only writes and the claim, and one
``_delete_one_and_log`` per executor answer (deleted, refused, unknown) with
the resolution-log row it prepares.

    python tests/test_deletion_orchestration.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime

conn = app_db()

from src.database.models import (  # noqa: E402
    CuratorResolutionLog, DeletionProposal, ProtectedMedia, User,
)
import src.routers.recommendations as recs  # noqa: E402
import src.services.deletion_actions as mod  # noqa: E402
import src.services.deletion_returns as dr  # noqa: E402
import src.services.deletion_stance as ds  # noqa: E402

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="Owner", is_admin=True))
    db.commit()


def seed(**kw) -> int:
    base = dict(user_id=1, title="Film", service="radarr", media_id="7",
                category="movie", status="pending", reason="pitch", storage_mb=100.0)
    base.update(kw)
    with conn.get_db_session() as db:
        row = DeletionProposal(**base)
        db.add(row)
        db.commit()
        return row.id


def row_of(pid: int) -> dict:
    with conn.get_db_session() as db:
        r = db.get(DeletionProposal, pid)
        return {"status": r.status, "resolved_at": r.resolved_at,
                "user_comment": r.user_comment, "storage_mb": r.storage_mb}


def protect(identifier: str, category=None) -> None:
    with conn.get_db_session() as db:
        db.add(ProtectedMedia(user_id=1, identifier=identifier, category=category))
        db.commit()


def clear_protections() -> None:
    with conn.get_db_session() as db:
        db.query(ProtectedMedia).delete()
        db.commit()


print("-- open statuses and the conditional transition --")
check("open statuses are pending and limbo", tuple(mod._OPEN_STATUSES) == ("pending", "limbo"))
pid = seed(title="Claim Me")
with conn.get_db_session() as db:
    p = db.get(DeletionProposal, pid)
    first = mod._transition_if_open(db, p, "deleting")
    second = mod._transition_if_open(db, p, "deleting")
    seen = p.status
check("pending -> deleting wins once", first is True)
check("...a second claim loses and sees the real status",
      second is False and seen == "deleting")
pid = seed(title="From Limbo", status="limbo")
with conn.get_db_session() as db:
    p = db.get(DeletionProposal, pid)
    moved = mod._transition_if_open(db, p, "superseded", resolved_at=datetime(2026, 1, 2))
check("limbo is open too, extra columns written with the status",
      moved and row_of(pid)["status"] == "superseded"
      and row_of(pid)["resolved_at"] == datetime(2026, 1, 2))

print("\n-- the proposal copy --")
pid = seed(title="Copy", storage_mb=250.0)
p = mod._load_proposal(1, pid)
check("loads a plain copy with no pending changes",
      p is not None and p.title == "Copy" and p.changes() == {} and p.pending_log is None)
check("another user's id does not load", mod._load_proposal(2, pid) is None)
check("a missing id does not load", mod._load_proposal(1, 999_999) is None)
p.storage_mb, p.pending_log = 512.0, {"x": 1}
check("changes() lists only what changed since the read", p.changes() == {"storage_mb": 512.0})
p._revert()
check("_revert restores the last read and drops the log row",
      p.storage_mb == 250.0 and p.changes() == {} and p.pending_log is None)
p.user_comment = "keep notes"
asyncio.run(mod.run_write(mod._on_row, p, mod._save_changes))
check("_on_row applies unsaved changes, commits, copies the row back",
      row_of(pid)["user_comment"] == "keep notes" and p.changes() == {})
p.id = 999_999
try:
    asyncio.run(mod.run_write(mod._on_row, p, mod._save_changes))
    gone = False
except RuntimeError as e:
    gone = "is gone" in str(e)
check("_on_row on a vanished row raises", gone)

print("\n-- the block re-check --")


def blocked(pid: int):
    p = mod._load_proposal(1, pid)
    return asyncio.run(mod.run_write(mod._on_row, p, mod._blocked, 1)), p


pid = seed(title="Free To Go", tmdb_id=800126)
reason, p = blocked(pid)
check("no protection, open -> None", reason is None and p.status == "pending")
pid = seed(title="Already Kept", status="rejected")
reason, _ = blocked(pid)
check("a closed proposal -> 'proposal is <status>'", reason == "proposal is rejected")
protect("the BIG film", category="show")
pid = seed(title="The Big Film")
reason, p = blocked(pid)
check("title protection matches case-insensitively in any category",
      reason == "title is protected" and p.status == "rejected")
r = row_of(pid)
check("...and closes the proposal as rejected with the auto note",
      r["status"] == "rejected" and r["user_comment"] == "Auto-rejected by ProtectedMedia entry"
      and r["resolved_at"] is not None)
clear_protections()
protect("900399", category="show")
pid = seed(title="Movie 900399", tmdb_id=900399, category="movie")
reason, _ = blocked(pid)
check("a TMDB id protection of another category does not block", reason is None)
clear_protections()
protect("900399", category=None)
reason, _ = blocked(pid)
check("a TMDB id protection without category blocks", reason == "title is protected")
clear_protections()
protect("900400", category="movie")
pid = seed(title="Movie 900400", tmdb_id=900400, category="movie")
reason, _ = blocked(pid)
check("a TMDB id protection of the same category blocks", reason == "title is protected")
clear_protections()

print("\n-- outcome writes and the claim --")
pid = seed(title="Written", status="deleting")
p = mod._load_proposal(1, pid)
p.status, p.resolved_at = "deleted", datetime(2026, 3, 4)
p.pending_log = dict(user_id=1, title="Written", category="movie", outcome="deleted",
                     resolution_type="consensus", curator_stance="pitch")
mod._DELETE_CLAIMS[pid] = 1.0
asyncio.run(mod._commit_outcome(p))
with conn.get_db_session() as db:
    logs = db.query(CuratorResolutionLog).filter_by(title="Written").count()
check("_commit_outcome writes status + resolution-log row in one go",
      row_of(pid)["status"] == "deleted" and logs == 1 and p.pending_log is None)
check("...and releases the claim", pid not in mod._DELETE_CLAIMS)
pid = seed(title="Status Only", status="deleting")
p = mod._load_proposal(1, pid)
mod._write_status(p, pid, "error", datetime(2026, 3, 5))
check("_write_status writes a row still on the 'deleting' claim",
      row_of(pid)["status"] == "error" and p.status == "error")
mod._write_status(p, pid, "deleted", datetime(2026, 3, 6))
check("...and leaves any other status alone", row_of(pid)["status"] == "error")
p.status = "error"
p._read["status"] = "error"
asyncio.run(mod.run_write(mod._write_outcome, p))
check("_write_outcome with nothing to write is a no-op", row_of(pid)["status"] == "error")

print("\n-- one delete per executor answer --")
ANSWER = {"result": True, "stance": ("curator says go", "CONFIRMED")}
claims_during = []
bans = []


async def fake_exec(p):
    claims_during.append(p.id in mod._DELETE_CLAIMS)
    return ANSWER["result"]


async def fake_ban(p):
    bans.append(p.title)


saved = (mod._execute_arr_delete, ds._latest_curator_stance_for_proposal, dr.ban_deleted_artist)
mod._execute_arr_delete = fake_exec
ds._latest_curator_stance_for_proposal = (
    lambda db, uid, pid, fallback_pitch=None: ANSWER["stance"])
dr.ban_deleted_artist = fake_ban


def run_one(**kw):
    pid = seed(**kw)
    p = mod._load_proposal(1, pid)
    ok = asyncio.run(mod._delete_one_and_log(1, p))
    log = dict(p.pending_log) if p.pending_log else None
    asyncio.run(mod._commit_outcome(p))
    return ok, p, log, row_of(pid)


try:
    ok, p, log, r = run_one(title="Deleted One")
    check("executor True -> deleted, resolved, banned, claim held during the DELETE",
          ok is True and r["status"] == "deleted" and r["resolved_at"] is not None
          and bans == ["Deleted One"] and claims_during == [True] and p.id not in mod._DELETE_CLAIMS)
    check("...resolution log: consensus with the curator's latest stance",
          log is not None and log["outcome"] == "deleted" and log["resolution_type"] == "consensus"
          and log["curator_stance"] == "curator says go" and log["override_reason"] is None
          and log["user_id"] == 1 and log["category"] == "movie")
    ANSWER["stance"] = ("now I'd keep it", "REVERSED")
    ok, p, log, r = run_one(title="Overridden")
    check("a Level-2 reversal makes the delete an override",
          ok is True and log["resolution_type"] == "override"
          and log["override_reason"] == "Deleted despite Level-2 curator reversal")
    ANSWER["result"] = False
    bans.clear()
    ok, p, log, r = run_one(title="Refused")
    check("executor False -> error, resolved, no log row, no ban",
          ok is False and r["status"] == "error" and r["resolved_at"] is not None
          and log is None and bans == [])
    ANSWER["result"] = None
    ok, p, log, r = run_one(title="Unknown")
    check("executor None -> limbo, unresolved, no log row",
          ok is False and r["status"] == "limbo" and r["resolved_at"] is None and log is None)
    ANSWER["result"] = True
    claims_during.clear()
    ok, p, log, r = run_one(title="Closed Already", status="rejected")
    check("a closed proposal is not deleted and the executor never runs",
          ok is False and r["status"] == "rejected" and claims_during == [])
    ok, p, log, r = run_one(title="Retry Limbo", status="limbo")
    check("a limbo Retry is carried as retry_delete and deletes",
          ok is True and p.retry_delete is True and r["status"] == "deleted")
finally:
    (mod._execute_arr_delete, ds._latest_curator_stance_for_proposal,
     dr.ban_deleted_artist) = saved

check.done()
