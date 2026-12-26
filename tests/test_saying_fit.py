"""A saying of the owner only counts for a title it is really about
(services/saying_fit): the model is asked once per saying and title, the
answer is kept, and without an answer the saying counts as before.

    python tests/test_saying_fit.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

app_db()

import asyncio  # noqa: E402

from src.services import saying_fit  # noqa: E402

asked: list = []
answers: dict = {}


async def _model(system, user, schema):
    said = user.split("OWNER SAID: ")[1].split("\n")[0]
    asked.append((said, user))
    got = answers.get(said, "yes")
    if isinstance(got, Exception):
        raise got
    if got == "slow":
        await asyncio.sleep(30)
    return {"applies": got}


def saying(text, strength=0.5):
    return {"id": 1, "content": text, "strength": strength}


def fit(items, cons, ask=_model, **kw):
    asked.clear()
    got = asyncio.run(saying_fit.fitting("show", items, cons, ask=ask, **kw))
    return [[c["content"] for c in g] for g in got]


A = {"title": "Film A", "year": 2001, "genres": "Comedy", "overview": "A crew makes a film."}
B = {"title": "Film B", "year": 2002, "genres": "Drama", "overview": "Two sisters."}
answers.update({"likes trains": "no", "likes crews": "yes", "likes work": "partly"})

check("a saying about something else is dropped, a weak fit stays",
      fit([A], [[saying("likes trains"), saying("likes crews"), saying("likes work")]])
      == [["likes crews", "likes work"]] and len(asked) == 3)
check("the model reads the title's data", "Film A (2001)" in asked[0][1] if asked else False)
check("the answers are kept: nobody is asked again",
      fit([A], [[saying("likes trains"), saying("likes crews")]]) == [["likes crews"]] and asked == [])
check("another title is another question", fit([B], [[saying("likes trains")]]) == [[]] and len(asked) == 1)
check("a title of the same name and another year too",
      fit([dict(A, year=1950)], [[saying("likes trains")]]) == [[]] and len(asked) == 1)
check("no more is asked than can count",
      fit([A], [[saying(f"s{i}") for i in range(6)]], keep=2) == [["s0", "s1"]] and len(asked) == 2)
check("the first title in the list is asked about first",
      fit([B, A], [[saying("x")], [saying("x")]]) == [["x"], ["x"]]
      and "Film B" in asked[0][1] and "Film A" in asked[1][1])

answers["gone"] = RuntimeError("model away")
check("without an answer the saying counts as before, and the run asks no further",
      fit([A, B], [[saying("gone"), saying("later")], [saying("later")]]) == [["gone", "later"], ["later"]]
      and len(asked) == 1)
answers["gone"] = "no"
check("...and it is asked again the next time", fit([A], [[saying("gone")]]) == [[]] and len(asked) == 1)
answers["odd"] = "maybe"
check("an answer that is none of the three counts as no answer",
      fit([A], [[saying("odd")]]) == [["odd"]] and fit([A], [[saying("odd")]]) == [["odd"]] and len(asked) == 1)
answers["waits"] = "slow"
check("a budget that runs out keeps what is not asked yet",
      fit([A, B], [[saying("waits")], [saying("after")]], budget_s=0.3) == [["waits"], ["after"]])
check("known answers count without asking (the judge, the chat)",
      fit([A], [[saying("likes trains"), saying("never asked")]], ask=None) == [["never asked"]] and asked == [])
check("nothing to ask, nothing done", fit([A], [[]]) == [[]] and asked == [])

# ── the judge hears only what fits ──────────────────────────────────────────
import src.services.episodic_memory as em  # noqa: E402
import src.services.media_enricher as me  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.subtitle_signals as ss  # noqa: E402
from src.services import pillars  # noqa: E402


async def _nothing(*a, **k):
    return None


async def _sayings(user_id, profile, media_category=None, top_k=3):
    return [dict(saying(t), media_category="show") for t in ("likes trains", "likes crews")]


me.ensure_verified_data = _nothing
me.fetch_wikipedia_summary = _nothing
em.retrieve_considerations = _sayings
ss.subtitle_facts = lambda *a, **k: ""
sn.tech_profile_for = lambda **k: None
facts = asyncio.run(pillars.build_evidence(dict(A), 1, "show"))["facts"]
check("the judge is not told a saying about something else",
      "OWNER SIGNAL: likes crews" in facts and "likes trains" not in facts, facts)

check.done()
