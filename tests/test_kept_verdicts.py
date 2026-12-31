"""Reconsider ending in KEEP: once the talk is left, the proposal is closed
like a click on Keep (90 days, no protection). Until then it stays open, so
Delete still works in the talk.

    python tests/test_kept_verdicts.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import timedelta
from types import SimpleNamespace

conn = app_db()

import src.routers.chat as chat  # noqa: E402
import src.routers.recommendations as recs  # noqa: E402
from src.database.models import (  # noqa: E402
    ConversationMessage, CuratorResolutionLog, DeletionProposal, ProtectedMedia, User,
)
from src.prompts import deletion as prompts  # noqa: E402
from src.services import scan_verdict  # noqa: E402
from src.services.clock import utc_now  # noqa: E402

OWNER = SimpleNamespace(id=1, is_admin=True)
SCANNED = utc_now() - timedelta(minutes=10)


def result(verdict):
    return f"[SCAN RESULT]\nVERDICT: {verdict}\nOn record for keeping: Awards: Won 1 BAFTA Award."


with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.add(User(id=2, plex_user_id="2", plex_username="member"))
    db.commit()

_next = iter(range(1, 100))


def proposal(verdict="KEEP", said=(), status="pending", scanned=SCANNED, user_id=1):
    """A proposal with a Reconsider result and what was said after it: (role, text)."""
    pid = next(_next)
    with conn.get_db_session() as db:
        db.add(DeletionProposal(id=pid, user_id=user_id, media_id=f"m{pid}", title=f"Film {pid}",
                                category="movie", service="radarr", reason="Pitch", status=status,
                                scan_result=result(verdict) if verdict else None, scanned_at=scanned))
        for role, text in said:
            db.add(ConversationMessage(user_id=user_id, role=role, content=text,
                                       thread_id=f"deletion_proposal:{pid}",
                                       created_at=SCANNED + timedelta(minutes=1)))
        db.commit()
    return pid


def status(pid):
    with conn.get_db_session() as db:
        p = db.get(DeletionProposal, pid)
        return p.status, p.resolved_at is not None


def leave(pid):
    return asyncio.run(chat.leave_thread(
        SimpleNamespace(thread_id=f"deletion_proposal:{pid}"), user=OWNER))


pid = proposal()
answer = leave(pid)
check("leaving the talk closes a proposal the check took back", status(pid) == ("rejected", True), status(pid))
check("...and names it, so the chat can say so", answer.get("kept") == [f"Film {pid}"], answer)
with conn.get_db_session() as db:
    rows = db.query(CuratorResolutionLog).filter_by(title=f"Film {pid}").all()
    check("...logged once as kept, both agreeing",
          [(r.outcome, r.resolution_type) for r in rows] == [("kept", "consensus")])
    check("...and it is no protection", db.query(ProtectedMedia).count() == 0)
check("leaving again changes nothing", leave(pid).get("kept") == [])


def after_leaving(**kw):
    p = proposal(**kw)
    leave(p)
    return status(p)[0]


check.table("what leaving the talk makes of the proposal", [
    ("agreed in the talk", dict(said=[("user", "sounds valid, that is a good film")]), "rejected"),
    ("the user wants it gone", dict(said=[("user", "we delete this")]), "pending"),
    ("the user wants it gone, in German", dict(said=[("user", "dann lösch ihn")]), "pending"),
    ("the curator came back to DELETE", dict(said=[("user", "it has no fans"),
                                                   ("assistant", "True.\n\nVERDICT: DELETE")]), "pending"),
    ("verdict OWNER CALL", dict(verdict="OWNER CALL"), "pending"),
    ("verdict DELETE", dict(verdict="DELETE"), "pending"),
    ("never checked", dict(verdict=None, scanned=None), "pending"),
    ("the answer is still being written", dict(scanned=None), "pending"),
    ("already deleted", dict(status="deleted"), "deleted"),
    ("somebody else's", dict(user_id=2), "pending"),
], lambda kw: after_leaving(**kw))

stays, other = proposal(), proposal()
leave(other)
check("another talk's proposal waits for its own leaving", status(stays)[0] == "pending")
page = asyncio.run(recs.get_deletion_proposals(category=None, refresh=False, recent_only=False,
                                               recent_days=7, user=OWNER))
check("opening the Deletions list closes the ones left without Exit",
      status(stays)[0] == "rejected" and stays not in [p["id"] for p in page["proposals"]])

framing = prompts.reconsider_frame("KEEP", result("KEEP"))
check("the curator is told what a KEEP does, and that it protects nothing",
      "90 days" in framing and "not protected" in framing)
check("...in later turns too", "not protected" in scan_verdict.carried_block(result("KEEP")))
check("...and not for the other verdicts",
      "not protected" not in prompts.reconsider_frame("DELETE", result("DELETE"))
      and "not protected" not in scan_verdict.carried_block(result("OWNER CALL")))

check.done()
