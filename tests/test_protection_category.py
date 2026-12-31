"""A protection belongs to one title of one category.

TMDB numbers films and series separately, and a film and a series may share a
name. Every writer that looks for an existing protection must find the row of
its own title, or a keep lands on (or takes over) somebody else's.

    python tests/test_protection_category.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

import src.routers.recommendations as recs
import src.services.pillars as pillars
import src.services.protection_intent as pi
import src.services.recommendations_engine as eng
from src.database.connection import get_db_session
from src.database.models import DeletionProposal, ProtectedMedia, ProtectionHistory, User
from src.routers.home import keep_title

app_db()
OWNER, MEMBER = 1, 2
with get_db_session() as db:
    db.add(User(id=OWNER, plex_user_id="1", plex_username="owner", is_admin=True))
    db.add(User(id=MEMBER, plex_user_id="2", plex_username="member"))
    db.commit()


def rows(identifier, user_id=OWNER):
    """The protections of an identifier: [(category, source, verdict, title)]."""
    with get_db_session() as db:
        return sorted(((r.category or "", r.source, r.verdict, r.title)
                       for r in db.query(ProtectedMedia).filter_by(
                           user_id=user_id, identifier=identifier)), key=str)


def judge(title, tmdb_id, category, verdict):
    eng._persist_judge_protection(OWNER, {"title": title, "tmdb_id": tmdb_id}, category, verdict,
                                  {"verdict": verdict, "protecting_pillar": "CUSTODIAN",
                                   "pillar_2_custodian": "Made-up finding."})


def chat_keep(user_id, title, category, reason="keep"):
    return asyncio.run(pi.handle_protection_intent(
        user_id, f"ACTION: PROTECT_MEDIA | TITLE: {title} | REASON: {reason}", category=category))


print("\n-- the judge: one TMDB number, a film and a series --")
judge("Film A", 1399, "movie", "KEEP_WITH_FLAG")
judge("Show B", 1399, "show", "HARD_KEEP")
check("the judge's keep of the series leaves the film's protection standing",
      rows("1399") == [("movie", "judge", "KEEP_WITH_FLAG", "Film A"),
                       ("show", "judge", "HARD_KEEP", "Show B")])
with get_db_session() as db:
    changed = db.query(ProtectionHistory).count()
check("...and no change of the film's verdict is recorded", changed == 0)
judge("Film A", 1399, "movie", "HARD_KEEP")
check("judging the film again updates its own row",
      rows("1399") == [("movie", "judge", "HARD_KEEP", "Film A"),
                       ("show", "judge", "HARD_KEEP", "Show B")])

print("\n-- the chat: a film kept while the series of that name is protected --")
chat_keep(MEMBER, "Title C", "show")
msg = chat_keep(MEMBER, "Title C", "movie", reason="for the film")
check("the member is told the film is kept", bool(msg))
check("both have their row", [r[0] for r in rows("Title C", MEMBER)] == ["movie", "show"])
with get_db_session() as db:
    seen = {c: pillars._other_users_keeps(db, OWNER, {"title": "Title C", "tmdb_id": 7}, c)
            for c in ("movie", "show")}
check("the owner's deletion run sees the member's keep of either",
      seen == {"movie": ["member"], "show": ["member"]})
chat_keep(MEMBER, "Title C", "movie", reason="again")
check("the same keep said again adds no row", len(rows("Title C", MEMBER)) == 2)

print("\n-- a keep without a category --")
chat_keep(OWNER, "Title D", None)
chat_keep(OWNER, "Title D", "movie")
check("a row without a category covers every category", [r[0] for r in rows("Title D")] == [""])
chat_keep(OWNER, "Title E", "show")
chat_keep(OWNER, "Title E", None)
check("a keep that names no category updates the row there is",
      [r[0] for r in rows("Title E")] == ["show"])

print("\n-- Protect permanently on a deletion card, and Home's Keep --")
with get_db_session() as db:
    db.add(ProtectedMedia(user_id=OWNER, identifier="Title F", title="Title F",
                          category="show", source="manual"))
    p = DeletionProposal(user_id=OWNER, media_id="1", title="Title F", category="movie", service="radarr",
                         status="rejected")
    db.add(p)
    db.commit()
    for _ in range(2):
        recs._protect_from_proposal(db, OWNER, p)
        db.commit()
check("the film of a protected series' name gets its own protection, once",
      [r[0] for r in rows("Title F")] == ["movie", "show"])
first, second = keep_title(OWNER, "Title E", "movie"), keep_title(OWNER, "Title E", "movie")
check("Home's Keep does the same",
      (first["already"], second["already"]) == (False, True)
      and [r[0] for r in rows("Title E")] == ["movie", "show"])

check.done()
