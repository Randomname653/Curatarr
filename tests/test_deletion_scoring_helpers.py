"""
Deletion scoring helpers (services/deletion_scoring): the Arr rating
aggregate, the judge order, the run caps and profile ranking, the rating
cache key and the per-user taste comparators, pinned on their inputs and
outputs; plus the engine's re-exports, which the deletion run and the
tests that stub its helpers rely on.
"""
from _harness import check  # noqa: I001 - first: temp stores

import numpy as np

import src.services.deletion_scoring as ds
import src.services.recommendations_engine as eng

# ── Arr rating aggregate ─────────────────────────────────────────────────────
r, br = ds._aggregate_arr_rating({"ratings": {
    "tmdb": {"value": 8.0, "votes": 1000}, "imdb": {"value": 6.0, "votes": 3000}}})
check("vote-weighted across TMDB and IMDb", round(r, 3) == 6.5 and br == {"tmdb": 8.0, "imdb": 6.0})

r, br = ds._aggregate_arr_rating({"ratings": {
    "rottenTomatoes": {"value": 85, "votes": 0}, "metacritic": {"value": 70, "votes": 0}}})
check("percent scores normalised to 0-10, equal editorial weight",
      round(r, 3) == 7.75 and br == {"rt": 8.5, "metacritic": 7.0})

r, br = ds._aggregate_arr_rating({"ratings": {
    "imdb": {"value": 7.0, "votes": 200}, "rottenTomatoes": {"value": 90, "votes": 5}}})
check("a critic score weighs like 200 votes", round(r, 3) == 8.0 and br == {"imdb": 7.0, "rt": 9.0})

r, br = ds._aggregate_arr_rating({"ratings": {"tmdb": {"value": 6.0, "votes": 0}}})
check("a zero-vote source still counts", r == 6.0 and br == {"tmdb": 6.0})

check.table("odd shapes", [
    ("legacy flat list -> vote_average", {"ratings": [7], "vote_average": 7.1}, (7.1, {"legacy": 7.1})),
    ("an empty list reads as no sources", {"ratings": [], "vote_average": 7.1}, (7.1, {})),
    ("legacy without a value", {"ratings": "x"}, (0.0, {})),
    ("Sonarr flat value", {"ratings": {"value": 8.2, "votes": 10}}, (8.2, {"flat": 8.2})),
    ("nothing rated -> vote_average", {"ratings": {"tmdb": {"value": 0}}, "vote_average": 5}, (5.0, {})),
    ("no ratings at all", {}, (0.0, {})),
    ("a non-dict source is skipped", {"ratings": {"tmdb": 7, "imdb": {"value": 7.5, "votes": 9}}},
     (7.5, {"imdb": 7.5})),
], ds._aggregate_arr_rating)

# ── judge order, caps, profiles, cache key ───────────────────────────────────
cands = [{"score": 50, "t": "a"}, {"score": 31, "owner_low": True, "t": "b"},
         {"score": 90, "t": "c"}, {"score": 10, "owner_low": True, "t": "d"}]
check("owner-rated one-star artists are judged first, then by score",
      [c["t"] for c in sorted(cands, key=ds._judge_order, reverse=True)] == ["b", "d", "c", "a"])

check.table("run caps (target cuts, judge cap)", [
    ("one slot", 1, (1, ds.JUDGE_PER_CUT)),
    ("ten slots", 10, (10, 60)),
    ("capped per run", 50, (50, ds.RUN_JUDGE_MAX)),
    ("nothing open", 0, (0, 0)),
], ds._run_caps)

check.table("a weaker profile's verdict is outranked", [
    ("small under large", "small", "large", True),
    ("large under small", "large", "small", False),
    ("same profile", "large", "large", False),
    ("unknown judged_on", None, "large", False),
    ("no run profile", "small", None, False),
    ("unknown names rank as large", "medium", "small", False),
], ds._outranked)

check.table("rating cache key mirrors the enricher's", [
    ("tmdb first", {"tmdb_id": 12, "tvdb_id": 9, "title": "X"}, "movie", "enriched:movie:12"),
    ("then tvdb", {"tvdb_id": 9, "title": "X"}, "show", "enriched:show:9"),
    ("then the title, 40 chars", {"title": "T" * 50}, "music", "enriched:music:" + "T" * 40),
    ("nothing", {}, "anime", "enriched:anime:"),
], ds._rating_cache_key)

# ── taste comparators ────────────────────────────────────────────────────────
tastes, cmp = ds._taste_comparators({"embedding": [3.0, 4.0]})
check("no corpus mean: unit vectors, the item only normalised",
      len(tastes) == 1 and np.allclose(tastes[0], [0.6, 0.8]) and np.allclose(cmp([0, 2]), [0, 1]))

tastes, cmp = ds._taste_comparators({"embedding": [1.0, 0.0], "corpus_mean": [0.0, 1.0]})
_item = np.array([1, 1]) / np.sqrt(2) - [0, 1]
check("a corpus mean centres both sides (the item after its own normalisation)",
      np.allclose(tastes[0], np.array([1, -1]) / np.sqrt(2))
      and np.allclose(cmp([1, 1]), _item / np.linalg.norm(_item)))
check("...an item of another dimension is not comparable", cmp([1.0, 0.0, 0.0]) is None)
check("...an item on the mean is not comparable", cmp([0.0, 1.0]) is None)

tastes, _ = ds._taste_comparators({"embedding": [9.0, 9.0], "cluster_centroids": [
    {"embedding": [1.0, 0.0]}, {"embedding": [0.0, 2.0]}, "junk", {"embedding": None}]})
check("clusters replace the single embedding; junk entries are skipped",
      len(tastes) == 2 and np.allclose(tastes[1], [0, 1]))
check("no usable vector -> no tastes", ds._taste_comparators({})[0] == [])

# ── re-exports and patch points ──────────────────────────────────────────────
MOVED = ("_judge_order owner_rating_floor owner_low_rated pool_size _run_caps _pooled "
         "_outranked _pool_plan _deletion_taste_basis _taste_comparators "
         "_load_household_tastes _household_fits deletion_score_factors _score_factors "
         "_with_guard _play_protection _rating_cache_key _rating_from_cached "
         "_get_cached_rating _bulk_cached_ratings _aggregate_arr_rating OWNER_LOW_RATING "
         "TARGET_CUTS JUDGE_CAP JUDGE_PER_CUT REUSE_FACTOR POOL_MAX_AGE_DAYS RUN_JUDGE_MAX "
         "_PROFILE_RANK HOUSEHOLD_TASTE_MAX_DAMPING HOUSEHOLD_TASTE_FULL_ITEMS "
         "HOUSEHOLD_TASTE_STRONG_FIT").split()
check("the engine re-exports every scoring helper as the same object",
      all(getattr(eng, n) is getattr(ds, n) for n in MOVED))

_real_nv = eng._normalize_vec
seen = []
eng._normalize_vec = lambda v: (seen.append(1), _real_nv(v))[1]
try:
    ds._taste_comparators({"embedding": [1.0, 0.0]})[1]([0.0, 1.0])
finally:
    eng._normalize_vec = _real_nv
check("a patch on the engine's _normalize_vec still reaches the comparators", len(seen) >= 2)

check.done()
