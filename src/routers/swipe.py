"""Swipe API: the next cards, one answer at a time, undo, counts.

Every signed-in user swipes for themselves: answers are per user and only
shape that user's taste vector (services/swipe.py)."""
import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Query
from src.services.i18n import UserError
from pydantic import BaseModel, Field

from src.database.models import User
from src.database.runner import run_read, run_write
from src.routers.auth import get_current_user
from src.services import swipe as sw
from src.services.user_language import user_language

logger = logging.getLogger(__name__)
router = APIRouter()


def _category(category: str) -> str:
    if category not in sw.SWIPE_CATEGORIES:
        raise UserError(400, "err.swipe.bad_category")
    return category


class SwipeAnswer(BaseModel):
    category: str
    doc_id: str = Field(min_length=1, max_length=128)
    title: str = Field(default="", max_length=512)
    seen: bool
    stars: Optional[int] = Field(default=None, ge=1, le=10)
    want: bool = False                     # not seen, wants to watch it
    year: Optional[int] = Field(default=None, ge=1870, le=2100)   # disambiguates the watchlist match


def _skip_ids(skip: str) -> set:
    return {d for d in (skip or "").split(",") if d.strip()}


async def _posters(cards: list, cat: str, user_id: int) -> None:
    from src.services.rec_art import fetch_tmdb, localise_synopses
    # One round for a full stack (n <= 8): two rounds of TMDB
    # round-trips behind a limit of 4 made /next slow.
    sem = asyncio.Semaphore(8)

    async def _poster(c):
        async with sem:
            try:
                poster, synopsis = await fetch_tmdb(c["title"], cat, tmdb_id=c.get("tmdb_id"),
                                                     year=c.get("year"))
            except Exception as e:  # noqa: BLE001 - a missing poster never costs the card
                logger.warning("[swipe] poster for %r failed: %s", c["title"], e)
                poster, synopsis = None, None
            c["poster_url"] = poster
            if not c.get("synopsis") and synopsis:
                c["synopsis"] = synopsis[:600]
            c["category"] = cat
    await asyncio.gather(*(_poster(c) for c in cards))
    await localise_synopses(cards, await run_read(user_language, user_id))
    for c in cards:
        c["synopsis"] = (c.get("synopsis") or "")[:600]
        c["pitch"] = sw.pitch(c["synopsis"])


@router.get("/next")
async def next_cards(category: str = Query("show"), n: int = Query(8, ge=1, le=20),
                     seed: Optional[str] = Query(None, max_length=128),
                     skip: str = Query("", max_length=4000),
                     user: User = Depends(get_current_user)):
    """The next cards for this user, nearest to their taste first. Without a
    taste profile for the category yet: a calibration deck (reason
    "calibration", services/swipe.calibration_cards) whose seen answers build
    the first one; empty with reason "no_taste" only when there is no corpus.

    ``seed``: a doc id the user just loved - the cards are its nearest
    unanswered neighbours instead (empty, no reason, when it has none).
    ``skip``: comma-separated doc ids already waiting in the client's stack."""
    cat = _category(category)
    uid = user.id
    if seed:
        cards = await sw.chain_cards(uid, cat, seed, min(n, 5), _skip_ids(skip))
        await _posters(cards, cat, uid)
        return {"cards": cards}
    cards = await sw.next_cards(uid, cat, n, _skip_ids(skip))
    if not cards:
        if await run_read(sw._taste_queries, uid, cat):
            return {"cards": [], "reason": "done"}
        cards = await sw.calibration_cards(uid, cat, n, _skip_ids(skip))
        if not cards:
            return {"cards": [], "reason": "no_taste"}
        await _posters(cards, cat, uid)
        return {"cards": cards, "reason": "calibration",
                "first_build_after": sw.CALIBRATION_FIRST_BUILD}
    await _posters(cards, cat, uid)
    return {"cards": cards}


@router.post("/answer")
async def answer(body: SwipeAnswer, user: User = Depends(get_current_user)):
    """Store one answer. Every REBUILD_EVERY seen answers in a category
    rebuild that category's taste vector in the background (no LLM
    summaries). A want-to-watch answer also goes on the user's plex.tv
    watchlist; the response says whether that worked."""
    cat = _category(body.category)
    if not body.seen and body.stars is not None:
        raise UserError(400, "err.swipe.stars_seen")
    if body.seen and body.want:
        raise UserError(400, "err.swipe.want_unseen")
    uid = user.id
    count = await run_write(sw.save_answer, uid, cat, body.doc_id, body.title,
                            body.seen, body.stars, body.want)
    # A member calibrating (no profile yet) gets the first one sooner.
    every = sw.REBUILD_EVERY
    if body.seen and count < every and not await run_read(sw._taste_queries, uid, cat):
        every = sw.CALIBRATION_FIRST_BUILD
    rebuild = count >= every
    if rebuild:
        await run_write(sw.reset_rebuild_counter, uid, cat)
        from src.services.bg_tasks import track_task
        from src.services.taste_engine import compute_all_taste_vectors
        track_task(compute_all_taste_vectors(uid, [cat], skip_summaries=True),
                   name=f"swipe_taste_rebuild_{cat}")
    out = {"ok": True, "taste_rebuild": rebuild,
           "since_rebuild": 0 if rebuild else count, "rebuild_every": every}
    if body.seen and body.stars == 10 and body.title:
        # Loved: the member's stored picks nearest it move up now - the
        # Recommendations page and the next playlist push (services/rec_lift).
        from src.services.rec_lift import lift_near
        out["lifted"] = await lift_near(uid, cat, body.title, seed_doc_id=body.doc_id, source="swipe")
    if body.want and body.title:
        # The same write chat makes for "I want to watch X": the user's own
        # plex.tv watchlist, so it shows in their Plex apps. Never raises;
        # the answer is stored either way and the card says what happened.
        from src.services.plex_watchlist import add_to_watchlist
        res = await add_to_watchlist(uid, body.title, year=body.year, media_type=cat)
        if not res.get("ok"):
            logger.info("[swipe] %r not added to the watchlist: %s", body.title, res.get("error"))
        out["watchlist"] = {"ok": bool(res.get("ok")), "matched": res.get("matched"),
                            "error": res.get("error"), "error_i18n": res.get("error_i18n")}
    return out


@router.post("/undo")
async def undo(category: str = Query(...), user: User = Depends(get_current_user)):
    """Take back the latest answer in this category; it comes back as a card."""
    cat = _category(category)
    last = await run_write(sw.undo_last, user.id, cat)
    if last is None:
        raise UserError(404, "err.swipe.no_undo")
    out = {"ok": True, "undone": last}
    if last.get("seen") and last.get("stars") == 10 and last.get("title"):
        # A Loved taken back takes its lift back too (services/rec_lift).
        from src.services.rec_lift import unlift
        out["unlifted"] = await run_write(unlift, user.id, cat, last["title"], "swipe")
    return out


@router.get("/stats")
def swipe_stats(user: User = Depends(get_current_user)):
    """Answers per category for this user, and how far each is from its next
    taste rebuild. A plain def: FastAPI runs it on a worker thread, so the
    read stays off the event loop."""
    return {"stats": sw.stats(user.id), "since_rebuild": sw.since_rebuild(user.id),
            "rebuild_every": sw.REBUILD_EVERY}
