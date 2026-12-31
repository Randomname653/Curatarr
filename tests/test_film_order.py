"""The library lane's film order (services/film_order): how widely known a film
is counts next to the taste, with places kept for pure taste and new films.

    python tests/test_film_order.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import sqlite3
import tempfile
from pathlib import Path

conn = app_db()

import src.services.film_order as fo  # noqa: E402
import src.services.imdb_ratings as ir  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402
from src.database.models import TasteVectorEntry, User  # noqa: E402
from src.services.i18n import word  # noqa: E402

YEAR = 2026
N = 200


def film(n, *, year=2000, cosine=0.5, disliked=False, basis="embedding"):
    return {"title": f"Film {n}", "year": year, "imdb_id": f"tt{n:07d}", "genres": "Drama",
            "_rec_fit": {"basis": basis, "rank": n, "pool": N, "cosine": cosine if basis == "embedding" else None,
                         "genres": [], "disliked": disliked}}


# In taste order: Film 1 fits best. Votes run the other way: Film 200 is the best known.
ranked = [film(n, year=1980 + n % 40, cosine=1 - n / N) for n in range(1, N + 1)]
votes = {f"tt{n:07d}": n * 1000 for n in range(1, N + 1)}
out = fo.film_order(ranked, votes, YEAR)
slots = [i["_rec_fit"]["slot"] for i in out[:30]]

print("order")
check("no film is lost or doubled", sorted(i["title"] for i in out) == sorted(i["title"] for i in ranked))
check("the best known come first", int(out[0]["title"].split()[1]) > 150, out[0]["title"])
check("without new films, 25 of 30 places go to the known ones and 5 to pure taste",
      (slots.count("known"), slots.count("taste")) == (25, 5), slots)
check("the places for taste hold the closest films in their order",
      [i["title"] for i in out[:30] if i["_rec_fit"]["slot"] == "taste"] == [f"Film {n}" for n in range(1, 6)])
check("the given dicts stay as they were", all("slot" not in i["_rec_fit"] for i in ranked))

old = [film(n, year=1980 + n % 40) for n in range(1, 151)]
new = [film(n, year=YEAR - n % 2, cosine=0.1) for n in range(151, 201)]
few = {i["imdb_id"]: 100_000 + n for n, i in enumerate(old)} | {i["imdb_id"]: 50 + n for n, i in enumerate(new)}
got = fo.film_order(old + new, few, YEAR)[:30]
check("new films with few votes get 5 of 30 places",
      sum(i["_rec_fit"]["slot"] == "new" for i in got) == 5 and sum(i["year"] >= YEAR - 1 for i in got) >= 5)

same = [film(n, year=1980 + n % 40) for n in range(1, N + 1)]
gap = {k: v for k, v in votes.items() if k != "tt0000100"}
order = [i["title"] for i in fo.film_order(same, gap, YEAR)]
check("a film without votes lands in the middle, not last", 50 < order.index("Film 100") < 150, order.index("Film 100"))

mixed = [film(n, disliked=n in (199, 200), cosine=1 - n / N) for n in range(1, N + 1)]
check("disliked films stay last however well known",
      {i["title"] for i in fo.film_order(mixed, votes, YEAR)[-2:]} == {"Film 199", "Film 200"})

print("fallback")
check("no votes at all: the taste order, untouched", fo.film_order(ranked, {}, YEAR) == ranked)
check("votes for less than half the films: the same",
      fo.film_order(ranked, dict(list(votes.items())[:90]), YEAR) == ranked)
plain = [{"title": "Film A", "imdb_id": "tt0000001"}, {"title": "Film B", "imdb_id": "tt0000002"}]
check("films without a taste rank keep their order", fo.film_order(plain, votes, YEAR) == plain)
for size in (1, 2, 5, 25):
    small = [film(n, year=None if n == 1 else 2000) for n in range(1, size + 1)]
    check(f"a library of {size} works", len(fo.film_order(small, votes, YEAR)) == size)
check("films ranked by genre only are ordered too",
      len(fo.film_order([film(n, basis="genres") for n in range(1, 41)], votes, YEAR)) == 40)

print("library_order")
tmp = Path(tempfile.mkdtemp())
ir.RATINGS_DB_PATH = tmp / "imdb.db"
check("without the IMDb file the taste order stands",
      asyncio.run(fo.library_order("movie", ranked, 50)) == ranked[:50])
c = sqlite3.connect(ir.RATINGS_DB_PATH)
c.execute("CREATE TABLE imdb_ratings (tconst TEXT PRIMARY KEY, rating REAL, votes INTEGER)")
c.executemany("INSERT INTO imdb_ratings VALUES (?, 7.0, ?)", votes.items())
c.commit()
c.close()
films = asyncio.run(fo.library_order("movie", ranked, 50))
check("films are reordered from the file", len(films) == 50 and films[0]["title"] == out[0]["title"])
for cat in ("show", "anime", "music"):
    check(f"{cat} keeps the taste order", asyncio.run(fo.library_order(cat, ranked, 50)) == ranked[:50])

print("both callers")
import src.routers.recommendations as rr  # noqa: E402
import src.services.deletion_candidates as dc  # noqa: E402
import src.services.because_recs as because  # noqa: E402
import src.services.rediscover_recs as rediscover  # noqa: E402
import src.services.scheduler as sched  # noqa: E402
from types import SimpleNamespace  # noqa: E402

SEEN: dict = {}
real_generate, real_score = eng.generate_recommendations, eng.score_arr_items


async def _pool(user_id, cat):
    return [{**i, "category": "movie"} for i in ranked] if cat == "movie" else []


async def _rank(user_id, cat, items, top_n=50):
    return items[:top_n]


async def _generate(user_id, category, limit, arr_library=None):
    if arr_library is not None:
        SEEN["library"] = [i["title"] for i in arr_library]
    return []


async def _because(user_id, category, unwatched, owned):
    SEEN["because"] = [i["title"] for i in unwatched]
    return []


async def _none(*a, **k):
    return []


dc.fetch_arr_unwatched, dc.fetch_arr_candidates = _pool, _none
eng.score_arr_items, eng.generate_recommendations = _rank, _generate
because.because_recs, rediscover.rediscover_recs = _because, _none
want = [i["title"] for i in films]
asyncio.run(sched._cache_recommendations(1))
check("the weekly run offers films in the mixed order", SEEN.get("library") == want)
check("... and Because you watched keeps the taste order",
      SEEN.get("because") == [i["title"] for i in ranked[:50]])
SEEN.clear()
asyncio.run(rr._get_recommendations_impl("movie", 5, False, "library", None, SimpleNamespace(id=1, is_admin=False)))
check("a library request gets the same order", SEEN.get("library") == want)
eng.generate_recommendations, eng.score_arr_items = real_generate, real_score

print("what the card and the curator are told")


def labels(fit, lang="en"):
    return {f["key"]: word(f["label"], lang) for f in
            eng.recommendation_score_factors(lane="library", fit=fit)["factors"]}


known = next(i["_rec_fit"] for i in out if i["_rec_fit"]["slot"] == "known")
check("Why? names the popularity with its real place",
      f"#{known['known_rank']} of 200" in labels(known)["popularity"], labels(known))
check("... before the taste", list(labels(known))[:2] == ["popularity", "taste"])
check("... in German too", labels(known, "de")["popularity"] != labels(known)["popularity"])
check("a taste place and a new place say so",
      {"kept_taste"} <= set(labels({**known, "slot": "taste"})) and {"kept_new"} <= set(labels({**known, "slot": "new"}))
      and "popularity" not in labels({**known, "slot": "taste"}))
check("no votes, no popularity claim", "popularity" not in labels({**known, "known_rank": None}))
check("a film ranked by taste only has the same card as before", list(labels(ranked[0]["_rec_fit"])) == ["taste", "lane"])

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="Member"))
    db.flush()
    db.add(TasteVectorEntry(user_id=1, genre_affinity=json.dumps({"movie": {"genre_affinity": {"Drama": 1.0}}})))
    db.commit()
PROMPTS: list = []


async def _llm(prompt, **k):
    PROMPTS.append(prompt)
    return "[]"


async def _nothing(*a, **k):
    return None


import src.services.media_enricher as me  # noqa: E402
import src.services.episodic_memory as epm  # noqa: E402


async def _no_values(user_id, profiles, **k):
    return [[] for _ in profiles]


eng._call_llm, me.ensure_verified_data, epm.retrieve_considerations_many = _llm, _nothing, _no_values
asyncio.run(eng.generate_recommendations(1, category="movie", arr_library=films))
asyncio.run(eng.generate_recommendations(1, category="movie", arr_library=ranked[:50]))
check("the curator is told how the list was made", "widely known" in PROMPTS[0])
check("... without any vote count", not any(str(v) in PROMPTS[0] for v in list(votes.values())[100:]))
check("... and not when the taste order was used", "widely known" not in PROMPTS[1])
PROMPTS_NEW: list = []


async def _llm_new(prompt, **k):
    PROMPTS_NEW.append(prompt)
    return "[]"


async def _no_list(*a, **k):
    return []


saved = eng._call_llm, eng._get_trending, eng._owned_near_taste
eng._call_llm, eng._get_trending, eng._owned_near_taste = _llm_new, _no_list, _no_list
asyncio.run(eng.generate_recommendations(1, category="movie"))
eng._call_llm, eng._get_trending, eng._owned_near_taste = saved
check("both prompts name the season",
      all("Seasonal context: it is" in p for p in (PROMPTS[0], PROMPTS_NEW[0])))

print("the taste behind it")
from src.database.models import EncryptedTasteVector  # noqa: E402

# Axis 0 is what every film shares; the member's taste is what is left.
VECS = {"average": [1.0, 0.0, 0.0], "near": [0.95, 0.312, 0.0], "fit": [0.8, 0.6, 0.0]}
MEAN = [0.9, 0.0, 0.0]


def taste_order(category, **blob):
    with conn.get_db_session() as db:
        db.query(EncryptedTasteVector).delete()
        db.add(EncryptedTasteVector(user_id=1, media_category=category, salt="unencrypted", encrypted_blob=json.dumps(
            {"version": 0, "embedding": [0.9734, 0.2290, 0.0], "pre_norm": 0.8732, **blob})))
        db.commit()
    got = asyncio.run(eng.score_arr_items(1, category, [{"title": t, "genres": ""} for t in VECS]))
    return [i["title"] for i in got if i["_rec_fit"]["basis"] == "embedding"]


real_get, eng._chroma_get_by_ids = eng._chroma_get_by_ids, lambda ids: {i: {"embedding": VECS[i]} for i in ids}
raw = ["near", "average", "fit"]
check("films are compared by what sets them apart, not by what all share",
      taste_order("movie", corpus_mean=MEAN) == ["fit", "near", "average"])
check("... the centre's length counts", taste_order("movie", corpus_mean=MEAN, pre_norm=None) == ["near", "fit", "average"])
check("... with groups of taste too",
      taste_order("movie", corpus_mean=MEAN, cluster_centroids=[{"embedding": [0.995, 0.0995, 0.0]}])[0] == "near")
check("without a usable mean the old comparison stands",
      taste_order("movie") == raw and taste_order("movie", corpus_mean=[0.9, 0.0]) == raw
      and taste_order("movie", corpus_mean=[float("nan"), 0.0, 0.0]) == raw)
check("series and anime are compared as before",
      taste_order("show", corpus_mean=MEAN) == raw and taste_order("anime", corpus_mean=MEAN) == raw)
eng._chroma_get_by_ids = real_get
check.done()
