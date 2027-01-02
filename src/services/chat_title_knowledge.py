"""What this household knows about the title of a free-chat turn: the stance
the curator and the user already took on it, where the user stopped watching,
what Sonarr has of it, how its season is rated, and who else watches it.
``title_knowledge`` returns it as the text that follows the title's record.
"""
import logging

from sqlalchemy.orm import Session

from src.database.models import CuratorResolutionLog, DeletionProposal, ProtectedMedia
from src.database.runner import in_session, run_read
from src.prompts import chat as prompts
from src.services import episode_context, pillars, shoko_meta, watch_status
from src.services.enrichment_state import log_topup_failure

logger = logging.getLogger(__name__)


async def title_knowledge(user_id: int, title: str, *, owner: bool, deletions_page: str | None = None) -> str:
    """Everything known about ``title`` here, "" when nothing is. A source
    that fails costs its own lines, never the reply.

    ``owner``: they curate for the household and read who else watches it. A
    member reads their own record only (household compare is opt-in).
    ``deletions_page``: its name in the menu, told to the owner for an open proposal."""
    stance = await run_read(in_session, stance_block, user_id, title, page=deletions_page if owner else None)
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


def stance_block(user_id: int, title: str, db: Session, page: str | None = None) -> str:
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
            out.append(prompts.proposal_pending(proposal.reason or "(no reason recorded)", page))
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
                out.append(prompts.kept_over_objection(
                    stance_line, resolution.override_reason or "an unstated personal reason"))
            else:  # consensus
                out.append(prompts.kept_by_agreement(stance_line))
    except Exception as e:
        logger.warning("[chat] stance check (resolution log) failed: %s", e)

    if not had_resolution:
        try:
            protected = db.query(ProtectedMedia).filter(
                ProtectedMedia.user_id == user_id,
                ProtectedMedia.identifier == title,
            ).first()
            if protected:
                out.append(prompts.protected_title(protected.reason or "(none recorded)"))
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


_REALLY_EPISODES = 3    # fewer is a try


def _others(user_id: int, item: dict, category: str, db: Session, *, really: bool = False) -> list:
    """One entry per other member who played the title; ``really``: without those who only tried it."""
    lines = []
    for o in pillars._other_users_watch(db, user_id, item, category):
        eps = o.get("distinct_episodes") or 0
        if really and not (eps >= _REALLY_EPISODES if eps else o.get("completed")):
            continue
        what = (f"{eps} distinct episodes" if eps
                else "finished it" if o.get("completed") else "started it")
        last = o["last"].date().isoformat() if o.get("last") else "unknown"
        lines.append(f"{o['name']}: {what} ({o['views']} plays, last {last})")
    return lines


def proposal_others(user_id: int, title: str, category: str, tmdb_id: int | None, db: Session, *,
                    really: bool = False) -> list:
    """Who else plays the title of a deletion proposal or asked to keep it, one entry each."""
    item = {"title": title, "tmdb_id": tmdb_id}
    lines = _others(user_id, item, category, db, really=really)
    return lines + [f"{name}: asked to keep it" for name in pillars._other_users_keeps(db, user_id, item, category)]


def proposal_household(user_id: int, title: str, category: str, tmdb_id: int | None, db: Session) -> str:
    """The line about them, as the judge sees them."""
    lines = proposal_others(user_id, title, category, tmdb_id, db)
    return prompts.household_first(title, "; ".join(lines)) if lines else prompts.household_none(title)


def household_use_block(user_id: int, title: str, db: Session) -> str:
    """The other members' use of a title (pillar III): an opinion on keeping
    or cutting it has to know who else watches it. Raw counts, like the
    deletion judge gets. "" when nobody else does."""
    lines = _others(user_id, {"title": title}, "show", db)
    if not lines:
        return ""
    return prompts.household_use(title, "; ".join(lines))
