"""Which title a free-chat turn is about, by what goes in and what comes out.

The model's title detection is a table here; the history, the proposals, the
protections and the categories are real rows in a throwaway database.

    python tests/test_chat_title_choice.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta

import src.services.chat_entity as chat_entity
import src.services.chat_title_choice as choice
from _checks import with_users
from src.database.models import (
    ArrEnrichmentStatus, ConversationMessage, DeletionProposal, EnrichmentStatus,
    ProtectedMedia, WatchHistoryEntry)

conn = app_db()
with_users(conn.engine, 1, 2)
MODELS = (ArrEnrichmentStatus, ConversationMessage, DeletionProposal, EnrichmentStatus,
          ProtectedMedia, WatchHistoryEntry)


def seed(*rows):
    with conn.get_db_session() as db:
        for model in MODELS:
            db.query(model).delete()
        db.add_all(rows)


def proposal(title, category=None, status="pending", user=1):
    return DeletionProposal(user_id=user, media_id=title, title=title, service="radarr", reason="R",
                            confidence=0.8, storage_mb=1, category=category, status=status)


def protected(title, user=1):
    return ProtectedMedia(user_id=user, identifier=title)


def reply(content, minute, thread="general", role="assistant", user=1):
    return ConversationMessage(user_id=user, role=role, content=content, thread_id=thread,
                               created_at=datetime(2026, 1, 1) + timedelta(minutes=minute))


def say(key, **values):
    return " ".join([key.rsplit(".", 1)[1], *(f"{k}={v}" for k, v in values.items())])


def choose(text, *, detect=None, library=None, artist=None, artists=(), anchored=False,
           thread="general"):
    """(the choice, the status lines, the texts the detector read)."""
    read, status = [], []

    async def fake_detect(query):
        read.append(query)
        return (*(detect or {}).get(query, (None, None)), False)[:3]

    table = [(choice, "_detect_media_in_query", fake_detect),
             (choice, "_match_library_title", library if callable(library) else lambda t: library),
             (choice, "music_artist_in", lambda t: artist),
             (chat_entity, "is_music_artist", lambda t: t in artists)]
    saved = [(obj, name, getattr(obj, name)) for obj, name, _ in table]
    for obj, name, value in table:
        setattr(obj, name, value)
    try:
        got = asyncio.run(choice.choose_title(
            text, 1, thread, anchored=anchored, say=say, status=status))
    finally:
        for obj, name, value in saved:
            setattr(obj, name, value)
    return got and (got if got.guess else got[:3]), status, read


# ── does the message name a title at all ────────────────────────────────────

ASK = 'What about "Film A"?'
seed()
check("no title in sight: no choice, nothing said, the model not asked", choose("ok, sure") == (None, [], []))
check("a hint and a title: title and year, no domain",
      choose(ASK, detect={ASK: ("Film A", 2001)}) == (("Film A", 2001, None), ["identifying"], [ASK]))
check("a hint and no title: a choice without a title",
      choose(ASK) == ((None, None, None), ["identifying"], [ASK]))
check("a library title needs no hint and brings its category",
      choose("ok, sure", detect={"ok, sure": ("film a", None)}, library=("Film A", "anime"))[0]
      == ("film a", None, "anime"))
check("the library is searched with the keyboard typo fixed",
      choose("the one from 202ß", library=lambda t: ("Film A", "movie") if "2020" in t else None)[0] is not None)
check("another title than the library's: no category",
      choose("ok, sure", detect={"ok, sure": ("Film B", None)}, library=("Film A", "anime"))[0]
      == ("Film B", None, None))
check("a household artist needs no hint, is the title when none was found, and is music",
      choose("ok, sure", artist="Artist A B", artists=("Artist A B",))[0] == ("Artist A B", None, "music"))
check("a library title beats the artist",
      choose("ok, sure", library=("Film A", "movie"), artist="Artist A B")[0] == (None, None, None))

# ── a pointer back ──────────────────────────────────────────────────────────

MORE = "Tell me about that"
seed(reply("OLD", 1), reply("x" * 9 + "y" * 1500, 2, thread=None), reply("MINE", 3, role="user"),
     reply("OTHER THREAD", 4, thread="t2"), reply("OTHER USER", 5, user=2))
tail = "y" * 1500
check("a pointer back reads the end of the newest own reply, rows without a thread included",
      choose(MORE, detect={tail: ("Film A", 2001)})
      == (("Film A", 2001, None), ["identifying", "anchoring title=Film A"], [MORE, tail]))
check("...and says nothing when that names no title",
      choose(MORE) == ((None, None, None), ["identifying"], [MORE, tail]))
check("another thread reads its own reply", choose(MORE, thread="t2")[2] == [MORE, "OTHER THREAD"])
check("a thread without a reply: the message only", choose(MORE, thread="t3")[2] == [MORE])
check("an anchored thread is not read back", choose(MORE, anchored=True)[2] == [MORE])
check("a pointer in capitals counts", choose("TELL ME ABOUT THAT")[2] == ["TELL ME ABOUT THAT", tail])
check("a title in the message is not read back",
      choose(MORE, detect={MORE: ("Film B", None)})[2] == [MORE])
check("no pointer in the message: not read back", choose("What about him?")[2] == ["What about him?"])

# ── the title with a decision on it ─────────────────────────────────────────

BOTH = 'Show E is no "Film A", what about Show E'
quoted = {BOTH: ("Film A", 2001)}
seed(proposal("Show E", "show"))
check("the decided title wins, with its category and without the other one's year",
      choose(BOTH, detect=quoted)[:2]
      == (("Show E", None, "show"), ["identifying", "redirecting title=Film A alt=Show E"]))
check("the decision's category beats the library's",
      choose(BOTH, detect=quoted, library=("Show E", "anime"))[0] == ("Show E", None, "show"))
seed(proposal("Show E", "show"), protected("Film A"))
check("not when the detected title has a decision itself",
      choose(BOTH, detect=quoted)[:2] == (("Film A", 2001, None), ["identifying"]))
seed(proposal("Show E", "show"), protected("Film A", user=2))
check("...by this user: another member's decision does not count",
      choose(BOTH, detect=quoted)[0] == ("Show E", None, "show"))
check("no detected title: no scan", choose(BOTH)[0] == (None, None, None))
seed(protected("Show E"))
check("a decided title without a known category: the library's",
      choose(BOTH, detect=quoted, library=("Show E", "anime"))[0] == ("Show E", None, "anime"))


def scan(message, *rows, exclude=None):
    seed(*rows)
    with conn.get_db_session() as db:
        return choice._find_state_bearing_title_in_message(1, message, db, exclude_title=exclude)


for name, want, args in (
        ("no message", None, ("",)),
        ("not in the message", None, ("show e", proposal("Film A", "movie"))),
        ("in any case", ("Show E", "show"), ("show e", proposal("Show E", "show"))),
        ("in limbo", ("Show E", "show"), ("show e", proposal("Show E", "show", "limbo"))),
        ("rejected", None, ("show e", proposal("Show E", "show", "rejected"))),
        ("another user's proposal", None, ("show e", proposal("Show E", "show", user=2))),
        ("another user's protection", None, ("show e", protected("Show E", user=2))),
        ("a proposal beats a protection named more often", ("Show E", "show"),
         ("show e and film a, film a", protected("Film A"), proposal("Show E", "show"))),
        ("the one named more often", ("Film A", "movie"),
         ("show e, film a, film a", proposal("Show E", "show"), proposal("Film A", "movie"))),
        ("named more often beats longer", ("Film A", "movie"),
         ("film a, film a, show e two", proposal("Film A", "movie"), proposal("Show E Two", "anime"))),
        ("the longer one", ("Show E Two", "anime"),
         ("show e two", proposal("Show E", "show"), proposal("Show E Two", "anime"))),
        ("both: the proposal", ("Show E", "show"),
         ("show e", protected("Show E"), proposal("Show E", "show")))):
    got = scan(*args)
    check(f"the scan, {name}", got == want, got)
check("the scan leaves out the detected title in any case",
      scan("show e", proposal("Show E", "show"), protected("SHOW E"), exclude="sHOW e") is None)


# ── the category of a decided title that names none ─────────────────────────

def played(media_type, n, title="Show E", series=None, user=1):
    return [WatchHistoryEntry(user_id=user, title=title, series_title=series, media_type=media_type,
                              viewed_at=datetime(2026, 1, 1),
                              plex_user_id="p", plex_item_id="i") for _ in range(n)]


def status_row(**kw):
    return EnrichmentStatus(plex_rating_key="k", **kw)


check("category: unknown everywhere", scan("show e", protected("Show E")) == ("Show E", None))
check("category: the arr's before the history",
      scan("show e", protected("Show E"), *played("show", 2),
           ArrEnrichmentStatus(arr_id=1, service="sonarr", title="Show E", category="anime")) == ("Show E", "anime"))
check("category: what this user mostly played it as, by title or series",
      scan("show e", protected("Show E"), *played("movie", 1), *played("show", 2, title="Pilot", series="Show E"),
           *played("music", 9, user=2),
           status_row(title="Show E", media_category="anime")) == ("Show E", "show"))
check("category: the enrichment status last",
      scan("show e", protected("Show E"), status_row(title="Show E", media_category="anime"))
      == ("Show E", "anime"))
check("category: also for a proposal without one",
      scan("show e", proposal("Show E"), *played("show", 1)) == ("Show E", "show"))

# ── a guess ─────────────────────────────────────────────────────────────────

GOOD = "Is the film copper tide any good?"
guessed = {GOOD: ("copper tide any good", None, True)}
seed()
check("a guess does not replace the thread's title, it goes along",
      choose(GOOD, detect=guessed, anchored=True)[0] == (None, None, None, "copper tide any good"))
check("...without a title in the thread it is no title either",
      choose(GOOD, detect=guessed)[0] == (None, None, None, "copper tide any good"))
check("a household artist in the message beats the guess",
      choose(GOOD, detect=guessed, anchored=True, artist="Copper Tide", artists=("Copper Tide",))[0]
      == ("Copper Tide", None, "music"))
seed(proposal("Copper Tide", "movie"))
check("a title with a decision on it beats the guess",
      choose(GOOD, detect=guessed, anchored=True)[0] == ("Copper Tide", None, "movie"))

check.done()
