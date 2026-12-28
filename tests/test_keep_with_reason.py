"""Keep on a deletion card with a reason typed into its dialog. The dialog says
"won't suggest deleting it again for 90 days" and has a "Protect permanently"
box: the reason is what Curatarr learns from, the box alone protects for good.

    python tests/test_keep_with_reason.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

import src.services.episodic_memory as em
import src.services.protection_intent as pi
from src.database.models import (
    CuratorResolutionLog, DeletionProposal, EpisodicMemory, ProtectedMedia, User,
)
from src.routers.recommendations import reject_deletion, update_comment

OWNER = User(id=1, is_admin=True)
conn = app_db()
with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.commit()
    for pid, title, category in ((1, "Film A", "movie"), (2, "Film A", "show"),
                                 (3, "Film B", "movie"), (4, "Film C", "movie"),
                                 (5, "Film D", "movie")):
        db.add(DeletionProposal(id=pid, user_id=1, media_id=f"m{pid}", title=title,
                                category=category, reason="Pitch", status="pending",
                                service="radarr" if category == "movie" else "sonarr"))
    db.commit()


async def no_vector(*a, **k):
    return None

em._embed = no_vector


def comment(pid, text):
    return asyncio.run(update_comment(pid, text, OWNER))


def keep(pid, reason, protect):
    """What the card's Keep dialog sends (deletions.js rejectDelete)."""
    if reason:
        comment(pid, f"Keeping: {reason}")
    with conn.get_db_session() as s:
        return reject_deletion(pid, protect=protect, user=OWNER, db=s)


def protections(title):
    with conn.get_db_session() as s:
        return [(r.category, r.source, r.reason)
                for r in s.query(ProtectedMedia).filter_by(user_id=1, identifier=title)]


def proposal(pid):
    with conn.get_db_session() as s:
        p = s.get(DeletionProposal, pid)
        return p.status, p.user_comment


def kept_log(title):
    with conn.get_db_session() as s:
        return [(r.outcome, r.category)
                for r in s.query(CuratorResolutionLog).filter_by(user_id=1, title=title)]


# ── the box is not ticked ────────────────────────────────────────────────────
r = keep(1, "for the holidays", protect=False)
check("a reason without the box protects nothing", protections("Film A") == [], protections("Film A"))
check("the answer agrees", r.get("protected") is False, r)
check("the proposal is closed as kept and carries the owner's reason",
      proposal(1) == ("rejected", "Keeping: for the holidays"), proposal(1))
check("the series of the same name stays proposed", proposal(2)[0] == "pending", proposal(2))
check("the keep is logged once, under its category",
      kept_log("Film A") == [("kept", "movie")], kept_log("Film A"))
with conn.get_db_session() as db:
    learned = [m.content for m in db.query(EpisodicMemory).filter_by(user_id=1)]
check("the reason is still learned from",
      learned == ["The user decided to keep 'Film A'. Reason: for the holidays"], learned)

# ── the box is ticked ────────────────────────────────────────────────────────
r = keep(3, "a friend likes it", protect=True)
check("the box protects once, for the title's category, with the reason",
      protections("Film B") == [("movie", "manual", "a friend likes it")], protections("Film B"))
check("the answer agrees", r.get("protected") is True, r)
check("the protected keep is logged once", kept_log("Film B") == [("kept", "movie")], kept_log("Film B"))
keep(4, "", protect=True)
check("the box without a reason protects too", len(protections("Film C")) == 1, protections("Film C"))

# ── a note read as "keep" whose protection could not be written ──────────────
async def not_written(*a, **k):
    return None

pi.handle_protection_intent = not_written
r = comment(5, "Keeping: typed into the note")
check("a note does not report a proposal closed that is still open",
      r["is_kept"] is False and proposal(5)[0] == "pending", (r, proposal(5)))
check.done()
