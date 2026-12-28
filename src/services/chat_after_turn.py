"""What becomes of a chat turn once its reply is whole (``keep_turn``): both
messages saved, a re-evaluated proposal stamped, and the background work that
reads the turn started (memories, a keep, a settled principle, the answer to a
verification question).
"""
import json
import logging
from datetime import datetime
from typing import Callable, Optional

from src.database import connection
from src.database.models import ConversationMessage, DeletionProposal, ProactiveMessage
from src.database.runner import run_read, run_write
from src.services import bg_tasks, curator_principles, episodic_memory, verification_session
from src.services.clock import utc_now
from src.services.i18n import word
from src.services.user_language import ui_language

logger = logging.getLogger(__name__)


async def keep_turn(user_id: int, thread_id: str, user_text: str, reply: str, user_at: datetime,
                    *, domain: Optional[str], scan_pid: Optional[int],
                    anchor: Callable[[], Optional[tuple]]) -> bool:
    """Save the turn and start what follows from it. False when it could not
    be saved: then nothing follows. ``scan_pid`` is the proposal this turn
    re-evaluated, ``anchor`` reads the thread's title (title, record, category)."""
    try:
        await run_write(_persist_turn, user_id, thread_id, user_text, reply, user_at)
        if scan_pid:
            await run_write(_mark_scanned, user_id, scan_pid)
    except Exception:
        logger.exception("[chat] turn not persisted (thread=%s)", thread_id)
        return False
    _schedule_post_turn(user_id, thread_id, user_text, reply, domain, anchor)
    return True


def _persist_turn(user_id: int, thread_id: str, user_text: str, reply: str,
                  user_at: datetime) -> None:
    """The user turn and its reply in ONE commit. Runs on the writer thread
    (run_write): a synchronous SQLite write on the event loop stalls every
    request while it waits on the write lock."""
    with connection.get_db_session() as db:
        db.add_all([
            ConversationMessage(user_id=user_id, role="user", content=user_text,
                                created_at=user_at, tokens_approx=len(user_text) // 4,
                                thread_id=thread_id),
            ConversationMessage(user_id=user_id, role="assistant", content=reply,
                                created_at=utc_now(), tokens_approx=len(reply) // 4,
                                thread_id=thread_id),
        ])
        db.commit()


def _mark_scanned(user_id: int, proposal_id: int) -> None:
    """Stamp the owner's proposal with the time its re-evaluation finished."""
    with connection.get_db_session() as db:
        db.query(DeletionProposal).filter(
            DeletionProposal.id == proposal_id, DeletionProposal.user_id == user_id,
        ).update({"scanned_at": utc_now()}, synchronize_session=False)
        db.commit()


def _schedule_post_turn(user_id: int, thread_id: str, user_text: str, reply: str,
                        domain: Optional[str], anchor: Callable[[], Optional[tuple]]) -> None:
    """Start the background work for a saved turn. Each step is isolated: one
    failing to schedule never skips the others, and none of them can take the
    already-streamed reply down with it. Tasks go through ``track_task``, which
    keeps them from being collected mid-run; the memory extraction is debounced
    per thread and holds its own task."""

    def _extract():
        episodic_memory.schedule_thread_extraction(user_id, thread_id, media_category=domain)

    def _verdict_or_protection():
        if thread_id.startswith("principle:"):
            # A principle-review thread settles a principle (adopt, reject,
            # refined wording); there is no media to protect in it.
            try:
                pid = int(thread_id.split(":", 1)[1])
            except (ValueError, IndexError):
                return
            bg_tasks.track_task(
                curator_principles.detect_and_apply_principle_verdict(user_id, pid, user_text, reply),
                name="principle_verdict_bg")
            return
        # The thread's title is what "we are keeping this show" speaks of.
        about = anchor()
        # Before a task even exists: a turn with no keep cue in the user's own
        # words cannot carry a keep directive.
        if not episodic_memory.protection_gate(user_text, about[0] if about else None):
            return
        bg_tasks.track_task(
            _check_protection_intent_bg(
                user_id, user_text, reply,
                anchor_title=about[0] if about else None,
                anchor_category=about[2] if about and len(about) > 2 else None,
                thread_id=thread_id,
            ),
            name="check_protection_intent_bg",
        )

    def _verification():
        bg_tasks.track_task(_check_verification_response(user_id, user_text, thread_id),
                            name="check_verification_response")

    for step in (_extract, _verdict_or_protection, _verification):
        try:
            step()
        except Exception:
            logger.exception("[chat] post-turn step %s failed (thread=%s)",
                             step.__name__, thread_id)


# ── the answer to a verification question ────────────────────────────────────

async def _check_verification_response(user_id: int, user_message: str, thread_id: str):
    """Take the message as the answer to a pending verification question (a
    ``ProactiveMessage`` with trigger_type "verification").

    Only a turn in the question's OWN thread (``proactive_message:{id}``) is an
    answer to it; any other thread returns before the database is touched. The
    question is claimed first (``read`` False → True, one caller wins) and
    handed back when the answer could not be processed, so it is not lost."""
    if not thread_id or not thread_id.startswith("proactive_message:"):
        return
    try:
        msg_id = int(thread_id.split(":", 1)[1])
    except (ValueError, IndexError):
        return

    pending_id = None
    try:
        def _claim():
            with connection.get_db_session() as db:
                pending = db.query(ProactiveMessage).filter(
                    ProactiveMessage.id == msg_id,
                    ProactiveMessage.user_id == user_id,
                    ProactiveMessage.trigger_type == "verification",
                    ProactiveMessage.read == False,
                ).first()
                if not pending:
                    return None

                # rowcount is 1 for the first caller only, 0 for a concurrent one.
                claimed = db.query(ProactiveMessage).filter(
                    ProactiveMessage.id == pending.id,
                    ProactiveMessage.read == False,
                ).update({"read": True}, synchronize_session=False)
                db.commit()
                if not claimed:
                    return None
                return pending.id, pending.trigger_data
        claim = await run_write(_claim)
        if claim is None:
            return
        pending_id = claim[0]
        question = json.loads(claim[1] or "{}")

        processed = await verification_session.process_verification_response(
            user_id, user_message, question)
        if not processed:
            await run_write(_revert_verification_claim, pending_id)
    except Exception as e:
        # The user's answer is dropped and the question re-armed: visible.
        logger.warning("Verification response check failed: %s", e, exc_info=True)
        if pending_id is not None:
            await run_write(_revert_verification_claim, pending_id)


def _revert_verification_claim(pending_id: int) -> None:
    """Best-effort flip of ``read`` back to False after a failed process."""
    try:
        with connection.get_db_session() as db:
            db.query(ProactiveMessage).filter(
                ProactiveMessage.id == pending_id,
            ).update({"read": False}, synchronize_session=False)
            db.commit()
        logger.info("Verification claim %d reverted — user can answer again", pending_id)
    except Exception as e:
        logger.warning("Failed to revert verification claim %d: %s", pending_id, e)


# ── a keep said in the chat ──────────────────────────────────────────────────

# The curator's own pitch and verdict wording. A missed flip is cheap, a false
# one skips a real decision, so the lists stay short.
_DELETE_STANCE_TOKENS: tuple[str, ...] = (
    "verdict: delete", "verdict:delete",
    "delete it", "delete the", "we should delete",
    "for deletion",  # pitch opener: "I have suggested X for deletion"
    "free the", "deletion stands", "the deletion",
    "doesn't deserve", "it's just bad writing", "lazy writing",
)
_KEEP_STANCE_TOKENS: tuple[str, ...] = (
    "verdict: retain", "verdict:retain",
    "we keep", "keep it", "stays in your library", "the title stays",
    "permanently protected", "stand corrected", "i fold",
    "you're right", "you are right",
)


def _is_in_flipflop_loop(user_id: int, anchor: str, thread_id: str | None = None,
                         window: int = 6) -> bool:
    """Whether the curator changed sides on ``anchor`` (delete ↔ keep) at least
    twice in the last ``window`` replies of the thread: the negotiation is not
    settled. Only replies that name the title count. A database read, no model."""
    if not anchor:
        return False
    try:
        with connection.get_db_session() as db:
            q = (
                db.query(ConversationMessage.content)
                  .filter(
                      ConversationMessage.user_id == user_id,
                      ConversationMessage.role == "assistant",
                  )
            )
            # Per thread: parallel discussions would trigger or dilute each other.
            if thread_id:
                if thread_id == "general":
                    q = q.filter((ConversationMessage.thread_id == "general")
                                 | (ConversationMessage.thread_id.is_(None)))
                else:
                    q = q.filter(ConversationMessage.thread_id == thread_id)
            msgs = (
                q.order_by(ConversationMessage.created_at.desc())
                  .limit(window)
                  .all()
            )
        anchor_lower = anchor.lower()
        stances: list[str] = []
        for (content,) in reversed(msgs):   # chronological order
            text = (content or "").lower()
            if anchor_lower not in text:
                continue
            has_del = any(tok in text for tok in _DELETE_STANCE_TOKENS)
            has_keep = any(tok in text for tok in _KEEP_STANCE_TOKENS)
            # A pitch can mention both ("I suggested deletion. Reason: …"): it
            # recommends the deletion.
            if has_del:
                stances.append("delete")
            elif has_keep:
                stances.append("keep")
        flips = sum(1 for a, b in zip(stances, stances[1:]) if a != b)
        return flips >= 2
    except Exception as e:
        # Fail CLOSED: "unsettled" skips the detector for this turn, which is
        # cheap - the next calm turn is read normally.
        logger.warning("[protection] flip-flop probe failed — treating the "
                       "negotiation as unsettled this turn: %s", e)
        return True


async def _check_protection_intent_bg(
    user_id: int,
    user_msg: str,
    assistant_msg: str,
    anchor_title: str | None = None,
    anchor_category: str | None = None,
    thread_id: str | None = None,
):
    """Background task: detect if the user wants to protect a title from deletion.

    ``anchor_title`` is what "I'm keeping it" refers to: in a proposal's thread
    the message rarely names the title. With ``anchor_category`` and
    ``thread_id`` the detector records how the keep was reached.

    While the curator's stance on the title keeps reversing, the detector does
    not run: a "keep" it was pushed into mid-debate is no decision."""
    if anchor_title and await run_read(_is_in_flipflop_loop, user_id, anchor_title,
                                       thread_id=thread_id):
        logger.info(
            "[protection] flip-flop loop on %r — skipping detector for this turn",
            anchor_title,
        )
        return
    try:
        result = await episodic_memory.detect_and_handle_protection(
            user_id, user_msg, assistant_msg,
            anchor_title=anchor_title,
            anchor_category=anchor_category,
            thread_id=thread_id,
        )
        if result:
            logger.info("Protection intent handled for user %d: %s", user_id, result)
            # The reply was streamed before this ran, so the curator could only
            # announce the intent. What really happened (protected; watchlist
            # added or refused; downscale flagged or not) goes to the bell.
            try:
                def _note():
                    text = word(result, ui_language(user_id))   # the bell shows it as stored
                    with connection.get_db_session() as db:
                        db.add(ProactiveMessage(user_id=user_id, trigger_type="protection_intent",
                                                trigger_data=json.dumps({"anchor": anchor_title}),
                                                message=text))
                        db.commit()
                await run_write(_note)
            except Exception as _ne:  # noqa: BLE001
                # The protection itself landed; only the bell note is lost.
                logger.warning("protection note not stored: %s", _ne)
    except Exception as e:
        # WARNING with traceback: a bug here switches "keep this" off for every turn.
        logger.warning("Protection intent check failed: %s", e, exc_info=True)
