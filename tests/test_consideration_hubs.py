"""Keep-memories and learned principles land on the titles they are about,
not on every title.

Without this, many pending deletion proposals carried a "Matches something
you said you value" deduction, nearly all from a memory about another title:
  * a shared FUNCTION word counted as a shared concept: a keep-memory with
    a "but" in it soft-kept every title whose synopsis said "but";
  * hub memories: the standout test compared a title against all memories,
    never a memory against all titles, so two anime memories whose text sits
    near any anime description matched a third of all anime each;
  * the principles had the same hubs: one broadly worded principle made the
    top six for nearly every anime, whatever the title.

    python tests/test_consideration_hubs.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import math
import random

from sqlalchemy import text as sql

conn = app_db()

import src.services.curator_principles as cp  # noqa: E402
import src.services.embed_service as es  # noqa: E402
import src.services.episodic_memory as em  # noqa: E402
from src.database.models import CuratorPrinciple, EpisodicMemory, User  # noqa: E402

run = asyncio.run
DIM = 16
rnd = random.Random(7)


def unit(v):
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def axis(k, w=1.0):
    v = [0.0] * DIM
    v[k] = w
    return v


def add(a, b, wb=1.0):
    return [x + wb * y for x, y in zip(a, b)]


def noise():
    return unit([0.0, 0.0] + [rnd.gauss(0, 1) for _ in range(DIM - 2)])


# 40 anime titles: all share the "anime" direction (axis 0) plus their own
TITLES = [f"Title {i} — Animation — but a story from somewhere" for i in range(40)]
OWN = {t: noise() for t in TITLES}
TVEC = {t: unit(add(axis(0), OWN[t], 0.6)) for t in TITLES}
QVEC = dict(TVEC)

with conn.get_db_session() as db:
    if not db.get(User, 1):
        db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
        db.commit()


def memory(content, vec, cat="anime"):
    with conn.get_db_session() as db:
        m = EpisodicMemory(user_id=1, memory_type="explicit_statement", content=content,
                           media_category=cat, importance=0.6, embedding_json=json.dumps(vec))
        db.add(m)
        db.commit()
        return m.id


# a hub: its text sits near ANY anime description (the shared direction)
HUB = memory("The user loves a cosy series to fall asleep to.", unit(add(axis(0), axis(1), 0.2)))
# a real one: close to Title 3 and nothing else
REAL = memory("The user loves this specific cat story.", unit(add(axis(0, 0.3), OWN[TITLES[3]])))
# a memory that shares only function words with every synopsis ("but", "story",
# "from") and sits at the cluster's average distance
FUNC = memory("The user enjoyed the start, but the story from there went nowhere.",
              unit(add(axis(0, 0.35), noise())))
for i in range(6):
    memory(f"Filler note {i} about the weather.", noise())


async def _embed(text, kind="document"):
    return QVEC[text]


async def _post_embed(model, inputs, num_ctx, gpu=False):
    return [QVEC[t.split(": ", 1)[1] if ": " in t else t] for t in inputs]


em._embed, es._post_embed = _embed, _post_embed


def single(title):
    return {c["id"] for c in run(em.retrieve_considerations(1, title, media_category="anime", top_k=3))}


# ── function words ──────────────────────────────────────────────────────────
print("function words")
check("'but', 'from', 'found', 'new', 'despite' and 'world' are no concept",
      em._consideration_tokens("but from found new despite world") == set())
check("a real concept still is", em._consideration_tokens("the club picks horror films") == {"club", "picks", "horror"})
saved_stop = em._CONSIDERATION_STOP
em._CONSIDERATION_STOP = saved_stop - em._FUNCTION_WORDS
try:
    old = sum(FUNC in single(t) for t in TITLES)
finally:
    em._CONSIDERATION_STOP = saved_stop
check("with the old stop list the shared 'but'/'from' matched it everywhere", old >= 30, f"{old}/40")
hits = [c for t in TITLES for c in run(em.retrieve_considerations(1, t, media_category="anime", top_k=3))
        if c["id"] == FUNC]
check("now no title gets it through a shared word (an embedding near-miss may stay)",
      all(not c["overlap"] for c in hits) and len(hits) <= 8, f"{len(hits)}/40")

# ── hubs, before any scan ───────────────────────────────────────────────────
print("hub memories")
before = sum(HUB in single(t) for t in TITLES)
check("without a reference the hub stands out for most titles",
      before >= 30, f"{before}/40")
check("...and the real memory matches its title", REAL in single(TITLES[3]))

# a recommendation pitch's batch is no reference: single-call answers, nothing stored
pitch = run(em.retrieve_considerations_many(1, TITLES, media_category="anime", top_k=3,
                                            reference=False))
check("a pitch batch answers like the single calls", [single(t) for t in TITLES]
      == [{c["id"] for c in m} for m in pitch])
check("...and stores no reference", conn.get_db_session().__enter__().execute(
    sql("select count(*) from app_state where key='consideration_columns:1:anime'")
).scalar() == 0)

# the deletion scan's batch: the reference
many = run(em.retrieve_considerations_many(1, TITLES, media_category="anime", top_k=3))
after = sum(HUB in {c["id"] for c in m} for m in many)
check("with the scan's batch as reference the hub matches no title", after == 0, f"{after}/40")
check("the real memory still matches its own title", REAL in {c["id"] for c in many[3]})
check("...and no other", sum(REAL in {c["id"] for c in m} for m in many) == 1)
check("the single call reads the stored spread: same answer as the batch",
      [single(t) for t in TITLES] == [{c["id"] for c in m} for m in many])

stored = json.loads(conn.get_db_session().__enter__().execute(
    sql("select value from app_state where key='consideration_columns:1:anime'")
).scalar())
check("the spread is stored per memory, with the embedding model", stored.get("model")
      and str(HUB) in stored["stats"] and stored["n"] == 40)

real_profile = es.get_profile
es.get_profile = lambda: {**real_profile(), "model": "another-model"}
em._column_cache.clear()
try:
    other = sum(HUB in single(t) for t in TITLES)
finally:
    es.get_profile = real_profile
    em._column_cache.clear()
check("a spread made with another embedding model is ignored", other >= 30)

few = run(em.retrieve_considerations_many(1, TITLES[:10], media_category="movie", top_k=3))
check("a batch of fewer than 30 titles writes no reference", conn.get_db_session().__enter__().execute(
    sql("select count(*) from app_state where key='consideration_columns:1:movie'")
).scalar() == 0)

# ── principles ──────────────────────────────────────────────────────────────
print("principles")


def principle(text, vec):
    with conn.get_db_session() as db:
        p = CuratorPrinciple(user_id=1, text=text, category="anime", status="active",
                             embedding_json=json.dumps(vec))
        db.add(p)
        db.commit()


principle("Long series must earn their length.", unit(add(axis(0), axis(1), 0.1)))   # the hub
principle("Cat stories are kept for their calm.", unit(add(axis(0, 0.3), OWN[TITLES[3]])))
for i in range(6):
    principle(f"Unrelated rule {i}.", noise())
cp._principle_col_cache.clear()
app_state_key = "principle_columns:1:anime"
with conn.get_db_session() as db:
    db.execute(sql("delete from app_state where key=:k"), {"k": app_state_key})
    db.commit()


def top(title, k=1):
    return run(cp.retrieve_principles(1, category="anime", item_profile=title, top_k=k))


raw_hub = sum(top(t) == ["Long series must earn their length."] for t in TITLES)
check("by raw cosine the hub principle tops nearly every title", raw_hub >= 35, f"{raw_hub}/40")
run(em.retrieve_considerations_many(1, TITLES, media_category="anime", top_k=3))
cp._principle_col_cache.clear()
z_hub = sum(top(t) == ["Long series must earn their length."] for t in TITLES)
check("against its own spread it no longer does", z_hub <= 4, f"{z_hub}/40")
check("the cat principle tops the cat title", top(TITLES[3]) == ["Cat stories are kept for their calm."])

# ── standing proposals get this run's breakdown ─────────────────────────────
print("standing proposals")
import src.routers.recommendations as rr  # noqa: E402
import src.services.recommendations_engine as re_  # noqa: E402
from src.database.models import DeletionProposal  # noqa: E402

OLD_SF = {"total": 40, "factors": [{"key": "keep_rules", "points": -17,
                                    "label": "Matches something you said you value: a memory about another title"}],
          "guard": "household_floor"}
NEW_SF = {"total": 57, "factors": [{"key": "taste", "points": 61, "label": "Far from your watch history"}]}
with conn.get_db_session() as db:
    for mid, cat in (("5", "show"), ("6", "show"), ("5", "movie")):
        db.add(DeletionProposal(user_id=1, media_id=mid, title=f"T{mid}{cat}", service="sonarr",
                                category=cat, reason="r", confidence=0.5, status="pending",
                                score_factors=json.dumps(OLD_SF)))
    db.commit()


def sf(mid, cat):
    with conn.get_db_session() as db:
        return json.loads(db.query(DeletionProposal).filter_by(media_id=mid, category=cat).one().score_factors)


re_._record_deletion_run("show", kept={"5"})
re_._POOL_FACTORS["show"] = {"5": NEW_SF}
with conn.get_db_session() as db:
    n = rr._refresh_pool_factors(db, 1, "show")
    db.commit()
check("a standing proposal shows this run's score and factors", n == 1
      and sf("5", "show")["factors"] == NEW_SF["factors"] and sf("5", "show")["total"] == 57)
check("...and keeps what its verdict added (the guard)", sf("5", "show").get("guard") == "household_floor")
check("a proposal the pool did not keep is left alone", sf("6", "show") == OLD_SF)
check("another category is left alone", sf("5", "movie") == OLD_SF)
re_._record_deletion_run("show", stopped="a game started")
with conn.get_db_session() as db:
    check("a run that stopped refreshes nothing", rr._refresh_pool_factors(db, 1, "show") == 0)

check.done()
