"""What this household knows about the title of a free-chat turn: the stance
the curator and the user already took on it, where the user stopped watching,
what Sonarr has of it, how its season is rated, and who else watches it.
``title_knowledge`` returns it as the text that follows the title's record.
"""
import logging

from sqlalchemy.orm import Session

from src.database.models import CuratorResolutionLog, DeletionProposal, ProtectedMedia
from src.database.runner import in_session, run_read
from src.services import episode_context, pillars, shoko_meta, watch_status
from src.services.enrichment_state import log_topup_failure

logger = logging.getLogger(__name__)


async def title_knowledge(user_id: int, title: str, *, owner: bool) -> str:
    """Everything known about ``title`` here, "" when nothing is. A source
    that fails costs its own lines, never the reply.

    ``owner``: they curate for the household and read who else watches it. A
    member reads their own record only (household compare is opt-in)."""
    stance = await run_read(in_session, stance_block, user_id, title)
    if stance:
        logger.info("[chat] stance injected for %r (%d chars)", title, len(stance))
    known = stance + await _viewing_lines(user_id, title) + await season_shape_line(user_id, title)
    if owner:
        try:
            known += await run_read(in_session, household_use_block, user_id, title)
        except Exception as e:
            log_topup_failure(logger, "[chat] household use", title, e)
    return known


async def _viewing_lines(user_id: int, title: str) -> str:
    """How the user watched the series, what happens around the episode they
    stopped at, and which episodes are there."""
    lines = ""
    try:
        pattern = await run_read(watch_status.viewing_pattern, user_id, title)
        if pattern:
            lines += f"\nUSER VIEWING PATTERN for '{title}': {pattern}\n"
            stop = await run_read(watch_status.viewing_stop_point, user_id, title)
            if stop:
                around = await episode_context.stop_point_context(title, *stop)
                if around:
                    lines += f"STOP-POINT CONTEXT: {around}\n"
        try:
            available = await episode_context.series_availability(title)
            if available:
                lines += f"SERIES AVAILABILITY: {available}\n"
        except Exception as e:
            log_topup_failure(logger, "[chat] availability", title, e)
    except Exception as e:
        log_topup_failure(logger, "[chat] viewing pattern", title, e)
    return lines


def stance_block(user_id: int, title: str, db: Session) -> str:
    """What the user and the curator settled on for a title: a pending deletion
    proposal, how a talk about it ended, a protection. "" without any.

    Without it the curator gives one verdict in a deletion discussion and
    another in free chat. The title is matched as stored."""
    if not title:
        return ""

    out: list[str] = []

    try:
        proposal = db.query(DeletionProposal).filter(
            DeletionProposal.user_id == user_id,
            DeletionProposal.title == title,
            DeletionProposal.status.in_(["pending", "limbo"]),
        ).first()
        if proposal:
            confidence_pct = int(round((proposal.confidence or 0) * 100))
            size_gb = (proposal.storage_mb or 0) / 1024
            out.append(
                f"\n[YOUR PRIOR STANCE — PENDING DELETION PROPOSAL]\n"
                f"You previously suggested DELETING this title. Your reasoning was:\n"
                f"\"{proposal.reason or '(no reason recorded)'}\"\n"
                f"Confidence: {confidence_pct}% · Storage to free: {size_gb:.1f} GB (the files on disk now) · Status: {proposal.status}\n"
                f"This proposal is still pending — the user has not yet approved or rejected it.\n"
                f"Maintain consistency with your prior stance. Do NOT silently flip your opinion just because the user asks "
                f"the question again in a different context. If the user presents new arguments that genuinely change the calculus, "
                f"acknowledge what changed before adjusting your verdict.\n"
            )
    except Exception as e:
        # WARNING: without its stance the curator contradicts itself.
        logger.warning("[chat] stance check (deletion) failed: %s", e)

    # How a talk about the title ended says more than the protection it left,
    # so it replaces that block. A deleted title needs no stance.
    had_resolution = False
    try:
        resolution = (
            db.query(CuratorResolutionLog)
            .filter(
                CuratorResolutionLog.user_id == user_id,
                CuratorResolutionLog.title == title,
            )
            .order_by(CuratorResolutionLog.created_at.desc())
            .first()
        )
        if resolution and resolution.outcome == "kept":
            had_resolution = True
            stance_line = resolution.curator_stance or "(not recorded)"
            if resolution.resolution_type == "override":
                out.append(
                    f"\n[YOUR PRIOR STANCE — KEPT OVER YOUR OBJECTION]\n"
                    f"This title was kept, but you NEVER agreed it has merit — "
                    f"the user overruled you.\n"
                    f"Your standing take: \"{stance_line}\"\n"
                    f"They kept it for: {resolution.override_reason or 'an unstated personal reason'}.\n"
                    f"Hold that line. You may acknowledge it stays — you do NOT have to "
                    f"pretend you now like it. Don't suddenly praise what you called weak.\n"
                )
            else:  # consensus
                out.append(
                    f"\n[YOUR PRIOR STANCE — RESOLVED BY AGREEMENT]\n"
                    f"You and the user talked this through and landed TOGETHER on keeping it.\n"
                    f"Where you ended up: \"{stance_line}\"\n"
                    f"Stay consistent with that — this was a genuine meeting of minds.\n"
                )
    except Exception as e:
        logger.warning("[chat] stance check (resolution log) failed: %s", e)

    if not had_resolution:
        try:
            protected = db.query(ProtectedMedia).filter(
                ProtectedMedia.user_id == user_id,
                ProtectedMedia.identifier == title,
            ).first()
            if protected:
                out.append(
                    f"\n[YOUR PRIOR STANCE — PROTECTED FROM DELETION]\n"
                    f"The user has explicitly PROTECTED this title from deletion.\n"
                    f"Their reason: \"{protected.reason or '(none recorded)'}\"\n"
                    f"Do NOT suggest removing it again unless they ASK you to reconsider.\n"
                )
        except Exception as e:
            logger.warning("[chat] stance check (protected) failed: %s", e)

    return "".join(out)


async def season_shape_line(user_id: int, title: str) -> str:
    """Where the user left ``title`` against its AniDB episode ratings
    (services/shoko_meta.season_note): at one of the season's weakest
    episodes, or after a weak first one. "" when neither, or no Shoko data."""
    try:
        note = await run_read(shoko_meta.season_note, user_id, title)
    except Exception as e:  # noqa: BLE001 - the context stands without it
        log_topup_failure(logger, "[chat] season shape", title, e)
        return ""
    return f"SEASON SHAPE (AniDB episode ratings via Shoko): {note}\n" if note else ""


def household_use_block(user_id: int, title: str, db: Session) -> str:
    """The other members' use of a title (pillar III): an opinion on keeping
    or cutting it has to know who else watches it. Raw counts, like the
    deletion judge gets. "" when nobody else does."""
    lines = []
    for o in pillars._other_users_watch(db, user_id, {"title": title}, "show"):
        eps = o.get("distinct_episodes") or 0
        what = (f"{eps} distinct episodes" if eps
                else "finished it" if o.get("completed") else "started it")
        last = o["last"].date().isoformat() if o.get("last") else "unknown"
        lines.append(f"{o['name']}: {what} ({o['views']} plays, last {last})")
    if not lines:
        return ""
    return (f"\nHOUSEHOLD USE of '{title}' (other members; what the household watches "
            f"outranks the owner's taste in any keep-or-cut talk): " + "; ".join(lines) + "\n")
