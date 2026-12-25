"""Discovery recommendations fill their list.

The discovery lane asks the curator for ten titles the member does not own
and has not seen, then hard-drops anything owned, seen or removed. The
prompt named only the member's top eight titles as off limits, and most of
the ten were already in the library: the lane kept 0-4. Now:

  * the prompt also lists the owned titles closest to the taste (the library
    lane's own ranking), the ones the model reaches for next;
  * when the filter leaves fewer than asked, ONE refill round asks for the
    shortfall with every title already named listed as taken; it passes the
    same filter, and duplicates are not added twice.

Every title invented.

    python tests/test_discovery_fill.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json

app_db()
from src.database.connection import get_db_session  # noqa: E402
from src.database.models import EncryptedTasteVector, TasteVectorEntry, User  # noqa: E402
import src.services.deletion_candidates as dc  # noqa: E402
import src.services.episodic_memory as epm  # noqa: E402
import src.services.library_memory as lm  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402

with get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="member"))
    db.flush()
    db.add(TasteVectorEntry(user_id=1, genre_affinity=json.dumps(
        {"movie": {"genre_affinity": {"Drama": 1.0}, "top_titles": ["Film A"]}})))
    db.add(EncryptedTasteVector(user_id=1, media_category="movie", salt="0",
                                encrypted_blob=json.dumps({"embedding": [1.0, 0.0]})))
    db.commit()

OWNED = [{"title": f"Owned {c}", "genres": "Drama", "plex_rating_key": f"k{c}"} for c in "BCDE"]


async def _arr(category=None):
    return OWNED


async def _owned(category=None):
    return {"titles": {lm.normalize_title(i["title"]) for i in OWNED}, "tmdb_ids": set(), "tvdb_ids": set()}


async def _none(*a, **kw):
    return []

eng._chroma_get_by_ids = lambda ids: {"kB": {"embedding": [0.9, 0.1]}, "kC": {"embedding": [0.1, 0.9]}}
dc._fetch_arr_candidates = _arr
lm.owned_index = _owned
eng._get_trending = _none
epm.retrieve_considerations = _none

prompts: list = []
answers: list = []


async def _llm(prompt, max_tokens=800, **kw):
    prompts.append(prompt)
    return json.dumps(answers.pop(0) if answers else [])

eng._call_llm = _llm


def pick(*titles):
    return [{"title": t, "reason": "r", "confidence": 0.5} for t in titles]


def run(limit=4):
    prompts.clear()
    return [r["title"] for r in asyncio.run(eng.generate_recommendations(1, category="movie", limit=limit))]

# first round: two owned, two new; refill: one owned again, one dup, two new
answers[:] = [pick("Owned B", "New 1", "Owned C", "New 2"),
              pick("Owned D", "New 1", "New 3", "New 4")]
got = run()
check("the refill tops the list up to what was asked, without owned titles or duplicates",
      got == ["New 1", "New 2", "New 3", "New 4"], got)
check("two calls: the first round and one refill", len(prompts) == 2, len(prompts))
check("the first prompt lists the owned titles closest to the taste, nearest first",
      "ALREADY IN THEIR LIBRARY" in prompts[0]
      and prompts[0].index("Owned B") < prompts[0].index("Owned C"), prompts[0][-1500:])
check("...and asks for the full number", "Suggest 4 movie titles" in prompts[0])
check("the refill asks for the shortfall and names every title already named",
      "Suggest 2 movie titles" in prompts[1]
      and all(t in prompts[1].split("ALREADY SUGGESTED OR ALREADY THEIRS")[1]
              for t in ("Owned B", "New 1", "Owned C", "New 2")), prompts[1][-1500:])

answers[:] = [pick("New 5", "New 6", "New 7", "New 8")]
got = run()
check("a full first round: no refill", got == ["New 5", "New 6", "New 7", "New 8"] and len(prompts) == 1,
      (got, len(prompts)))

answers[:] = [pick("Owned B", "New 9"), []]
got = run()
check("only one refill, even when it brings nothing", got == ["New 9"] and len(prompts) == 2,
      (got, len(prompts)))

answers[:] = [pick("New 10"), "not json"]
got = run()
check("a refill the model botches keeps the first round's picks", got == ["New 10"], got)


async def _arr_down(category=None):
    raise RuntimeError("arr unreachable")

dc._fetch_arr_candidates = _arr_down
answers[:] = [pick("New 11", "New 12", "New 13", "New 14")]
got = run()
check("an unreadable library: no owned line, the lane still works",
      got == ["New 11", "New 12", "New 13", "New 14"] and "ALREADY IN THEIR LIBRARY" not in prompts[0],
      got)

check.done()
