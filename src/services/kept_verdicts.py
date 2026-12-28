"""A Reconsider that ended in KEEP closes its proposal, like a click on Keep.

It happens when the talk is left, not with the answer: until then the user
can still press Delete in it. ``settle`` runs on the writer thread.
"""
import logging
import re
from typing import Optional

from sqlalchemy.orm import Session

from src.database.connection import get_db_session
from src.database.models import ConversationMessage, DeletionProposal
from src.database.runner import run_write
from src.services import deletion_actions, keep_checks, scan_verdict
from src.services.clock import utc_now
from src.services.debate_outcome import THREAD_PREFIX, proposal_id_of
from src.services.deletion_stance import stance_polarity

logger = logging.getLogger(__name__)

# Any mention of deleting after the verdict leaves the card to the user.
_DELETE_TALK = re.compile(r"delet|remov|get rid|trash|lösch|loesch|weg damit|raus damit|weg mit", re.I)


def _still_kept(db: Session, p: DeletionProposal) -> bool:
    """Nothing said after the re-evaluation speaks for deleting."""
    later = (db.query(ConversationMessage.role, ConversationMessage.content)
             .filter(ConversationMessage.user_id == p.user_id,
                     ConversationMessage.thread_id == f"{THREAD_PREFIX}{p.id}",
                     ConversationMessage.created_at > p.scanned_at).all())
    return not any(_DELETE_TALK.search(text or "") if role == "user"
                   else stance_polarity(text) == "CONFIRMED" for role, text in later)


def settle(user_id: int, thread_id: Optional[str] = None) -> list[str]:
    """Close the user's open proposals whose last re-evaluation said KEEP:
    the one of ``thread_id``, or all of them. Returns the titles kept. A
    proposal whose keep check still runs is left to that check."""
    only = proposal_id_of(thread_id)
    if thread_id and only is None:
        return []
    busy = keep_checks.pending(user_id)
    kept = []
    with get_db_session() as db:
        q = db.query(DeletionProposal).filter(
            DeletionProposal.user_id == user_id, DeletionProposal.status == "pending",
            DeletionProposal.scan_result.isnot(None),
            DeletionProposal.scanned_at.isnot(None))   # stamped once the answer is saved
        if only is not None:
            q = q.filter(DeletionProposal.id == only)
        for p in q.all():
            if p.id in busy or scan_verdict.verdict_of(p.scan_result) != "KEEP" or not _still_kept(db, p):
                continue
            if deletion_actions._transition_if_open(db, p, "rejected", resolved_at=utc_now()):
                deletion_actions.log_kept(db, user_id, p, agreed=True)
                db.commit()
                kept.append(p.title)
    return kept


async def close_left(user_id: int, thread_id: Optional[str] = None) -> list[str]:
    """``settle`` for the routes: a failure is logged and leaves the proposal open."""
    try:
        return await run_write(settle, user_id, thread_id)
    except Exception:
        logger.exception("[deletion] closing kept proposals failed (thread=%s)", thread_id)
        return []
