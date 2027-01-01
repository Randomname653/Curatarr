"""What the household knows about a title in free chat, by what goes in and
what comes out.

The proposals, resolutions, protections and plays are real rows in a throwaway
database; Sonarr, Shoko and the viewing pattern are faked.

    python tests/test_chat_title_knowledge.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging
from contextlib import contextmanager
from datetime import datetime

import src.services.chat_title_knowledge as knowledge
import src.services.enrichment_state as enrichment_state
import src.services.episode_context as episode_context
import src.services.shoko_meta as shoko_meta
import src.services.watch_status as watch_status
from _checks import with_users
from src.database.models import (
    CuratorResolutionLog, DeletionProposal, ProtectedMedia, WatchHistoryEntry)

conn = app_db()
with_users(conn.engine, 1, 2)
MODELS = (CuratorResolutionLog, DeletionProposal, ProtectedMedia, WatchHistoryEntry)


def seed(*rows):
    with conn.get_db_session() as db:
        for model in MODELS:
            db.query(model).delete()
        db.add_all(rows)


def proposal(user=1, title="Show A", status="pending", **kw):
    fields = {"reason": "REASON-D", "confidence": 0.8, "storage_mb": 2560, **kw}
    return DeletionProposal(user_id=user, media_id=title, title=title, service="sonarr",
                            status=status, **fields)


def resolution(kind="consensus", day=1, user=1, title="Show A", outcome="kept", stance="STANCE-S", why=None):
    return CuratorResolutionLog(user_id=user, title=title, outcome=outcome, resolution_type=kind,
                                curator_stance=stance, override_reason=why,
                                created_at=datetime(2026, 1, day))


def protected(user=1, title="Show A", reason="REASON-P"):
    return ProtectedMedia(user_id=user, identifier=title, reason=reason)


@contextmanager
def logged():
    """The records the module writes meanwhile."""
    records = []
    grab = logging.Handler(logging.INFO)
    grab.emit = records.append
    level = knowledge.logger.level
    knowledge.logger.addHandler(grab)
    knowledge.logger.setLevel(logging.INFO)
    try:
        yield records
    finally:
        knowledge.logger.removeHandler(grab)
        knowledge.logger.setLevel(level)


# ── the stance ──────────────────────────────────────────────────────────────

def stance(*rows, title="Show A", page=None):
    seed(*rows)
    with conn.get_db_session() as db:
        return knowledge.stance_block(1, title, db, page)


AGREED = ("\n[YOUR PRIOR STANCE — RESOLVED BY AGREEMENT]\n"
          "You and the user talked this through and landed TOGETHER on keeping it.\n"
          "Where you ended up: \"STANCE-S\"\n"
          "Stay consistent with that — this was a genuine meeting of minds.\n")
OVERRULED = ("\n[YOUR PRIOR STANCE — KEPT OVER YOUR OBJECTION]\n"
             "This title was kept, but you NEVER agreed it has merit — the user overruled you.\n"
             "Your standing take: \"STANCE-S\"\n"
             "They kept it for: Nostalgia.\n"
             "Hold that line. You may acknowledge it stays — you do NOT have to pretend you now like it. "
             "Don't suddenly praise what you called weak.\n")
PROTECTED = ("\n[YOUR PRIOR STANCE — PROTECTED FROM DELETION]\n"
             "The user has explicitly PROTECTED this title from deletion.\n"
             "Their reason: \"REASON-P\"\n"
             "Do NOT suggest removing it again unless they ASK you to reconsider.\n")

for name, want, rows in (
        ("nothing decided", "", ()),
        ("agreed", AGREED, (resolution(),)),
        ("overruled", OVERRULED, (resolution("override", why="Nostalgia"),)),
        ("overruled without a reason", OVERRULED.replace("Nostalgia", "an unstated personal reason"),
         (resolution("override"),)),
        ("no take recorded", AGREED.replace("STANCE-S", "(not recorded)"), (resolution(stance=None),)),
        ("the newest resolution counts", OVERRULED,
         (resolution("override", day=3, why="Nostalgia"), resolution(day=2))),
        ("deleted in the end", "", (resolution(outcome="deleted"),)),
        ("deleted after it was kept", "", (resolution(day=1), resolution(day=2, outcome="deleted"))),
        ("protected", PROTECTED, (protected(),)),
        ("protected without a reason", PROTECTED.replace("REASON-P", "(none recorded)"), (protected(reason=None),)),
        ("a kept resolution replaces the protection", AGREED, (protected(), resolution())),
        ("a deleted one does not", PROTECTED, (protected(), resolution(outcome="deleted"))),
        ("a rejected proposal", "", (proposal(status="rejected"),)),
        ("another user's", "", (proposal(2), resolution(user=2), protected(2))),
        ("another title's", "", [f(title="Show B") for f in (proposal, resolution, protected)])):
    got = stance(*rows)
    check(f"stance, {name}", got == want, got)
check("stance, no title: nothing", stance(protected(title=""), title="") == "")

for status in ("pending", "limbo"):
    got = stance(proposal(status=status))
    check(f"stance, a {status} proposal: the reason, only for when the user asks",
          got.startswith("\n[YOUR PRIOR STANCE — PENDING DELETION PROPOSAL]\n") and '"REASON-D"\n' in got
          and "only if the user asks" in got and "GB" not in got and "%" not in got, got)
check("stance, a proposal: the owner hears where it waits", "'PAGE-P' page" in stance(proposal(), page="PAGE-P"))
check("stance, a proposal without a page to point at names none", " page" not in stance(proposal()))
check("stance, no proposal, no page", "PAGE-P" not in stance(resolution(), protected(), page="PAGE-P"))
got = stance(proposal(reason=None))
check("stance, a proposal without a reason", '"(no reason recorded)"' in got, got)
got = stance(proposal(), resolution(), protected())
check("stance, a proposal comes before how an earlier talk ended",
      got.startswith("\n[YOUR PRIOR STANCE — PENDING") and got.endswith(AGREED), got)


class Failing:
    """A session whose reads of one table fail."""

    def __init__(self, db, model):
        self.db, self.model = db, model

    def query(self, model):
        if model is self.model:
            raise ValueError("fake outage")
        return self.db.query(model)


for model, what, want in ((DeletionProposal, "deletion", AGREED), (CuratorResolutionLog, "resolution log", PROTECTED),
                          (ProtectedMedia, "protected", "")):
    seed(protected(), *([resolution()] if model is DeletionProposal else []))
    with conn.get_db_session() as db, logged() as records:
        got = knowledge.stance_block(1, "Show A", Failing(db, model))
    check(f"stance, the {what} read fails: the others stay", got == want, got)
    check(f"stance, the {what} read fails: a warning",
          [(r.levelno, r.getMessage()) for r in records]
          == [(logging.WARNING, f"[chat] stance check ({what}) failed: fake outage")], records)


# ── everything known, in one text ───────────────────────────────────────────

def gives(value):
    async def fake(*args):
        asked.append(args)
        return value
    return fake


def reads(value):
    def fake(*args):
        asked.append(args)
        return value
    return fake


def down(*args, **kwargs):
    raise ValueError("fake outage")


asked = []


def known(*rows, owner=False, pattern=None, stop=None, around=None, available=None, shape=None):
    """(the text, the log lines). Each source gives a value or is a fake."""
    seed(*rows)
    asked.clear()
    enrichment_state._CRASH_TRACEBACKS.clear()

    def fake(value, make):
        return value if callable(value) else make(value)
    table = [(watch_status, "viewing_pattern", fake(pattern, reads)),
             (watch_status, "viewing_stop_point", fake(stop, reads)),
             (episode_context, "stop_point_context", fake(around, gives)),
             (episode_context, "series_availability", fake(available, gives)),
             (shoko_meta, "season_note", fake(shape, reads))]
    saved = [(obj, name, getattr(obj, name)) for obj, name, _ in table]
    for obj, name, value in table:
        setattr(obj, name, value)
    try:
        with logged() as records:
            text = asyncio.run(knowledge.title_knowledge(1, "Show A", owner=owner))
    finally:
        for obj, name, value in saved:
            setattr(obj, name, value)
    return text, [r.getMessage() for r in records]


def watched(user=2):
    return WatchHistoryEntry(user_id=user, plex_user_id="p", plex_item_id="e1", title="Episode",
                             series_title="Show A", media_type="show", season=1, episode=1,
                             viewed_at=datetime(2026, 1, 2), completed=True)


P = "\nUSER VIEWING PATTERN for 'Show A': PATTERN-P\n"
S = "STOP-POINT CONTEXT: STOP-S\n"
A = "SERIES AVAILABILITY: AVAILABLE-A\n"
N = "SEASON SHAPE (AniDB episode ratings via Shoko): SHAPE-N\n"
H = ("\nHOUSEHOLD USE of 'Show A' (other members; if the user asks whether it can go, this outranks the "
     "owner's taste): user2: 1 distinct episodes (1 plays, last 2026-01-02)\n")
FULL = dict(pattern="PATTERN-P", stop=(2, 3), around="STOP-S", available="AVAILABLE-A", shape="SHAPE-N")

check("nothing known: no text, nothing logged", known(owner=True) == ("", []))
text, lines = known(protected(), watched(), owner=True, **FULL)
check("all of it, in order", text == PROTECTED + P + S + A + N + H, text)
check("the stance is logged with its size",
      lines == [f"[chat] stance injected for 'Show A' ({len(PROTECTED)} chars)"], lines)
check("every source is asked about this user and this title",
      asked == [(1, "Show A"), (1, "Show A"), ("Show A", 2, 3), ("Show A",), (1, "Show A")], asked)
check("a member does not read who else watches it", known(watched(), **FULL)[0] == P + S + A + N)
check("the owner's own plays are no household use", known(watched(1), owner=True)[0] == "")

for name, change, want, tag in (
        ("no pattern: no stop point either", {"pattern": None}, A + N, None),
        ("no stop point", {"stop": None}, P + A + N, None),
        ("a stop point nobody can describe", {"around": None}, P + A + N, None),
        ("no availability", {"available": None}, P + S + N, None),
        ("no season shape", {"shape": None}, P + S + A, None),
        ("the pattern fails: the viewing lines go", {"pattern": down}, N, "viewing pattern"),
        ("the stop point fails: the pattern stays", {"stop": down}, P + N, "viewing pattern"),
        ("its description fails: the pattern stays", {"around": down}, P + N, "viewing pattern"),
        ("availability fails: only its line goes", {"available": down}, P + S + N, "availability"),
        ("the season shape fails: only its line goes", {"shape": down}, P + S + A, "season shape")):
    text, lines = known(watched(), owner=True, **{**FULL, **change})
    check(name, text == want + H, text)
    check(f"{name}: {'logged' if tag else 'quiet'}",
          lines == ([f"[chat] {tag} top-up crashed for 'Show A': ValueError('fake outage')"] if tag else []), lines)

real = knowledge.household_use_block
knowledge.household_use_block = down
try:
    text, lines = known(protected(), owner=True, **FULL)
finally:
    knowledge.household_use_block = real
check("the household read fails: only its line goes", text == PROTECTED + P + S + A + N, text)
check("...and it is logged",
      lines[1:] == ["[chat] household use top-up crashed for 'Show A': ValueError('fake outage')"], lines)

check.done()
