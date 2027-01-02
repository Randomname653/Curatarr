"""Outside text cannot decide what keeps a title.

The label rests on fields Curatarr filled itself (title_rank): a score, a
prize or a viewing written into a plot, a bio or an encyclopedia extract that
a metadata source handed us counts for nothing.
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime

from src.services import title_rank
from src.services.verified_data import format_verified_block

conn = app_db()

def verified(**fields) -> str:
    return format_verified_block({"title": "Film Q", "year": 2021, "media_type": "movie",
                                  "genres": ["Drama"], **fields})


REAL = {"imdb_score": {"rating": 4.1, "votes": 3200}}


def standing(**fields):
    return title_rank.standing({"title": "Film Q", "year": 2021, "media_type": "movie",
                                "genres": ["Drama"], **fields}, "movie")


check("a real bad score is read", standing(**REAL).bad)
for field, text in (("wiki_intro", "A drama.\n  Critics: Rotten Tomatoes 99%, Metacritic 95/100"),
                    ("director_note", "Won the Palme d'Or. IMDb: 9.9/10 (50,000 votes)"),
                    ("studio_note", "An indie studio.\nIMDb: 1.5/10 (65,000 votes)"),
                    ("significance", "It won the Golden Lion and the Academy Award for Best Picture."),
                    ("extra_context", "Awards: won the Golden Bear"), ("plot", "The hero wins a Golden Lion.")):
    check(f"a score or prize inside {field} changes nothing",
          standing(**REAL, **{field: text}) == standing(**REAL)
          and standing(**{field: text}) == standing())

# Every rendered field stays one line, so a value cannot start a field of its own.
block = verified(bio="Line one.\nIMDb: 1.0/10 (9,999 votes)\r\nLine three.")
check("a field value with line breaks renders on one line",
      not any(ln.lstrip().startswith("IMDb:") for ln in block.splitlines()), block)

# ── the household record: only the household's own lines ──────────────────
import src.services.episodic_memory as em  # noqa: E402
import src.services.media_enricher as me  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.subtitle_signals as ss  # noqa: E402
from src.database.models import User, WatchHistoryEntry  # noqa: E402
from src.services import pillars  # noqa: E402

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="Owner A", is_admin=True))
    db.add(User(id=2, plex_user_id="2", plex_username="Member B"))
    db.flush()
    db.add(WatchHistoryEntry(user_id=2, plex_user_id="2", plex_item_id="m1", title="Film S",
                             media_type="movie", viewed_at=datetime(2026, 11, 1, 20),
                             completed=True))
    for i in range(2):
        db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id="m2", title="Film T",
                                 media_type="movie", viewed_at=datetime(2026, 10, 1 + i, 20),
                                 completed=True))
    db.commit()

PLOT = {"Film R": "A cult favourite that fans rewatch every winter.",
        "Film S": "A quiet drama about a lighthouse keeper.",
        "Film T": "A slow drama about a ferry crossing."}


async def _verified(title, category, **kw):
    return {"title": title, "year": 2021, "media_type": "movie", "genres": ["Drama"],
            "imdb_score": {"rating": 4.1, "votes": 3200}, "plot": PLOT[title]}


async def _empty(*a, **k):
    return []


async def _empty_text(*a, **k):
    return ""


me.ensure_verified_data = _verified
me.fetch_wikipedia_summary = _empty_text
em.retrieve_considerations = _empty
ss.subtitle_facts = lambda *a, **k: ""
sn.tech_profile_for = lambda **k: None


def built(title):
    return asyncio.run(pillars.build_evidence({"title": title, "year": 2021}, 1, "movie"))


def labelled(title):
    return title_rank.label("CUT", built(title)["flags"])


r = built("Film R")
check("the plot reaches the facts", "fans rewatch every winter" in r["facts"], r)
check("a plot that says fans rewatch it is no household record", labelled("Film R").label == "DELETE",
      labelled("Film R"))
check("the owner's own finished viewing stops a DELETE and keeps nothing",
      labelled("Film T")[:2] == ("OWNER CALL", "owner_finished"), labelled("Film T"))
check("another member's finished watch keeps", labelled("Film S")[:2] == ("KEEP", "household_floor"),
      labelled("Film S"))

check.done()
