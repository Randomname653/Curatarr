"""The deletion run's comparison space (generate_deletion_proposals).

Before the per-candidate pass the run decides where cosines are taken:

* a usable stored corpus mean (finite, and the taste vector's dimension
  when there is one) centres every vector: subtract the mean, normalise
  again; a vector of another dimension, or one that sits on the mean,
  has no place in it,
* an unusable mean (non-finite, wrong dimension) is dropped with a
  warning, and the stored cosine and drop anchors go with it: the run
  scores uncentered against the batch's own anchors,
* no mean at all: plain normalised vectors, the stored anchors kept,
* the owner's side is the taste clusters' embeddings when there are
  clusters (one without a usable embedding is left out), else the single
  taste vector; the drop centroid is mapped the same way,
* a cold start (no taste vector or cluster, no genre stats) stops the
  run before scoring; a profile that exists but could not be read stops
  it with its own reason.

The input loader's result is not changed by any of this.

    python tests/test_deletion_run_comparison_space.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import logging

import numpy as np

conn = app_db()

import src.services.recommendations_engine as eng  # noqa: E402
import src.services.soulsync_client as ss  # noqa: E402
from src.database.models import EncryptedTasteVector, TasteVectorEntry, User  # noqa: E402

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="Owner", is_admin=True))
    db.flush()
    db.add(TasteVectorEntry(user_id=1, summary_text="[MOVIE] slow dramas",
                            genre_affinity=json.dumps({})))
    db.add(EncryptedTasteVector(user_id=1, media_category="movie", salt="unencrypted",
                                encrypted_blob=json.dumps({"embedding": [1.0, 0.0, 0.0],
                                                           "version": 0})))
    db.commit()


async def _nobody_followed():
    return []


ss.watchlist_artists = _nobody_followed
ss._configured = lambda: True

# What the input loader found, overridden per run (the real loader runs first).
EXTRA: dict = {}
CTX: list = []
_real_load = eng._load_deletion_inputs


def _load(user_id, category, arr_items):
    ctx = _real_load(user_id, category, arr_items)
    ctx.update(EXTRA)
    CTX[:] = [ctx]
    return ctx


eng._load_deletion_inputs = _load

# The per-candidate pass: records the comparison space it was handed and
# returns two synthetic candidates with the given cosines.
SEEN: dict = {}
COSINES = [0.2, 0.6]


async def _prelim(ctx, category, arr_items, followed, user_cmps, drop_cmp, cmp_vec, step):
    SEEN.update(ctx=dict(ctx), user_cmps=user_cmps, drop_cmp=drop_cmp, cmp_vec=cmp_vec)
    return [{"item": {"title": f"Film {i}", "arr_id": i}, "cosine": c}
            for i, c in enumerate(COSINES)]


eng._prelim_candidates = _prelim


async def _score(ctx, category, prelim, lo, hi, tech_idx, drop_anchors, *rest):
    SEEN.update(lo=lo, hi=hi, drop_anchors=drop_anchors)
    return []


eng._score_candidates = _score


async def _kv(user_id, category, scored_candidates):
    return None   # stops the run at the considerations step


eng._apply_keep_values = _kv

RUNS: list = []
_real_record = eng._record_deletion_run


def _record(category, **kw):
    RUNS.append(kw)


eng._record_deletion_run = _record


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def run(**extra):
    EXTRA.clear()
    EXTRA.update({"taste_clusters": None, "user_vector": None, "corpus_mean": None,
                  "drop_vector": None, "cal_anchors": None, "drop_anchors": None,
                  "ts_genres": {}, "taste_unreadable": []})
    EXTRA.update(extra)
    SEEN.clear()
    RUNS.clear()
    cap = _Capture()
    eng.logger.addHandler(cap)
    old = eng.logger.level
    eng.logger.setLevel(logging.DEBUG)
    try:
        out = asyncio.run(eng.generate_deletion_proposals(
            1, [{"title": "Film 0", "arr_id": 0}], "movie"))
    finally:
        eng.logger.removeHandler(cap)
        eng.logger.setLevel(old)
    return out, cap.records


def unit(v):
    a = np.asarray(v, dtype=float)
    return a / np.linalg.norm(a)


def same(a, b):
    return a is not None and b is not None and np.allclose(a, b)


def centred(v, mean):
    c = unit(v) - np.asarray(mean, dtype=float)
    return c / np.linalg.norm(c)


# ── no corpus mean: plain normalised vectors, stored anchors kept ─────────────
out, recs = run(user_vector=[3.0, 0.0, 4.0], drop_vector=[0.0, 2.0, 0.0],
                cal_anchors=(0.1, 0.8), drop_anchors=(0.3, 0.7))
cv = SEEN["cmp_vec"]
check("plain: run stops at the considerations step", out == [] and RUNS
      and RUNS[0].get("stopped") == eng.spec("task.del.why.considerations"))
check("plain: owner side is the normalised taste vector",
      len(SEEN["user_cmps"]) == 1 and same(SEEN["user_cmps"][0], [0.6, 0.0, 0.8]))
check("plain: drop centroid normalised", same(SEEN["drop_cmp"], [0.0, 1.0, 0.0]))
check("plain: cmp_vec normalises", same(cv([0.0, 0.0, 5.0]), [0.0, 0.0, 1.0]))
check("plain: cmp_vec keeps any dimension", same(cv([1.0, 1.0]), unit([1.0, 1.0])))
check("plain: cmp_vec of None / zero / NaN is None",
      cv(None) is None and cv([0.0, 0.0, 0.0]) is None and cv([float("nan"), 1.0, 0.0]) is None)
check("plain: stored cosine anchors used", (SEEN["lo"], SEEN["hi"]) == (0.1, 0.8))
check("plain: stored drop anchors passed on", SEEN["drop_anchors"] == (0.3, 0.7))
check("plain: no unusable-mean warning",
      not any("corpus mean is unusable" in r.getMessage() for r in recs))

# ── usable corpus mean: everything centred ─────────────────────────────────────
MEAN = [0.1, 0.2, 0.0]
out, recs = run(user_vector=[1.0, 0.0, 0.0], drop_vector=[0.0, 0.0, 1.0],
                corpus_mean=MEAN, cal_anchors=(0.2, 0.9), drop_anchors=(0.4, 0.6))
cv = SEEN["cmp_vec"]
check("centred: owner side centred",
      len(SEEN["user_cmps"]) == 1 and same(SEEN["user_cmps"][0], centred([1.0, 0.0, 0.0], MEAN)))
check("centred: drop centroid centred", same(SEEN["drop_cmp"], centred([0.0, 0.0, 1.0], MEAN)))
check("centred: cmp_vec centres", same(cv([0.0, 3.0, 4.0]), centred([0.0, 3.0, 4.0], MEAN)))
check("centred: cmp_vec of another dimension is None", cv([1.0, 0.0]) is None)
check("centred: cmp_vec of None / zero / NaN is None",
      cv(None) is None and cv([0.0, 0.0, 0.0]) is None and cv([float("nan"), 1.0, 0.0]) is None)
check("centred: a vector on the mean is None",
      run(user_vector=[1.0, 0.0, 0.0], corpus_mean=[1.0, 0.0, 0.0], ts_genres={"drama": 0.8})
      and SEEN["cmp_vec"]([2.0, 0.0, 0.0]) is None and SEEN["user_cmps"] == [])
run(user_vector=[1.0, 0.0, 0.0], corpus_mean=MEAN, cal_anchors=(0.2, 0.9),
    drop_anchors=(0.4, 0.6))
check("centred: stored anchors kept", (SEEN["lo"], SEEN["hi"]) == (0.2, 0.9))
check("centred: stored drop anchors kept", SEEN["drop_anchors"] == (0.4, 0.6))
check("centred: mean without a taste vector is still used (clusters)",
      run(taste_clusters=[{"embedding": [0.0, 1.0, 0.0]}], corpus_mean=MEAN,
          cal_anchors=(0.2, 0.9))
      and same(SEEN["user_cmps"][0], centred([0.0, 1.0, 0.0], MEAN))
      and (SEEN["lo"], SEEN["hi"]) == (0.2, 0.9))

# ── unusable corpus mean: uncentered, batch anchors ────────────────────────────
batch = eng._cosine_anchors(COSINES)
for label, mean in (("non-finite", [float("nan"), 0.0, 0.0]),
                    ("wrong dimension", [0.1, 0.2])):
    out, recs = run(user_vector=[3.0, 0.0, 4.0], drop_vector=[0.0, 2.0, 0.0],
                    corpus_mean=mean, cal_anchors=(0.1, 0.8), drop_anchors=(0.3, 0.7))
    warn = [r for r in recs if "corpus mean is unusable" in r.getMessage()]
    check(f"{label} mean: one warning naming the category",
          len(warn) == 1 and warn[0].levelno == logging.WARNING
          and warn[0].getMessage().startswith("[deletions] movie: stored corpus mean is unusable"))
    check(f"{label} mean: owner side uncentered",
          len(SEEN["user_cmps"]) == 1 and same(SEEN["user_cmps"][0], [0.6, 0.0, 0.8]))
    check(f"{label} mean: drop centroid uncentered", same(SEEN["drop_cmp"], [0.0, 1.0, 0.0]))
    check(f"{label} mean: cmp_vec plain", same(SEEN["cmp_vec"]([0.0, 0.0, 2.0]), [0.0, 0.0, 1.0]))
    check(f"{label} mean: batch cosine anchors", (SEEN["lo"], SEEN["hi"]) == batch)
    check(f"{label} mean: drop anchors dropped", SEEN["drop_anchors"] is None)
    check(f"{label} mean: the loader's result is unchanged",
          SEEN["ctx"]["cal_anchors"] == (0.1, 0.8) and SEEN["ctx"]["drop_anchors"] == (0.3, 0.7)
          and CTX[0]["corpus_mean"] is mean)
out, recs = run(user_vector=None, taste_clusters=[{"embedding": [1.0, 0.0]}],
                corpus_mean=[0.1, 0.2, 0.0], cal_anchors=(0.1, 0.8),
                ts_genres={"drama": 0.8})
check("mean of another dimension than the clusters: centring drops them",
      SEEN["user_cmps"] == [] and (SEEN["lo"], SEEN["hi"]) == (0.1, 0.8))
out, recs = run(user_vector=[1.0, 0.0, 0.0], corpus_mean=[], cal_anchors=(0.1, 0.8))
check("empty stored mean: plain, anchors kept, no warning",
      same(SEEN["user_cmps"][0], [1.0, 0.0, 0.0]) and (SEEN["lo"], SEEN["hi"]) == (0.1, 0.8)
      and not any("corpus mean is unusable" in r.getMessage() for r in recs))

# ── taste clusters win over the single vector ──────────────────────────────────
run(user_vector=[1.0, 0.0, 0.0],
    taste_clusters=[{"embedding": [0.0, 2.0, 0.0]}, {"embedding": None}, {},
                    {"embedding": [0.0, 0.0, 0.0]}, {"embedding": [0.0, 0.0, 3.0]}])
check("clusters: one comparison vector per usable cluster, in order",
      len(SEEN["user_cmps"]) == 2 and same(SEEN["user_cmps"][0], [0.0, 1.0, 0.0])
      and same(SEEN["user_cmps"][1], [0.0, 0.0, 1.0]))
run(user_vector=[1.0, 0.0, 0.0], taste_clusters=[])
check("empty cluster list: the taste vector",
      len(SEEN["user_cmps"]) == 1 and same(SEEN["user_cmps"][0], [1.0, 0.0, 0.0]))
run(user_vector=[1.0, 0.0, 0.0], drop_vector=None)
check("no drop centroid: None", "drop_cmp" in SEEN and SEEN["drop_cmp"] is None)
run(user_vector=[1.0, 0.0, 0.0], drop_vector=[])
check("empty drop centroid: None", SEEN["drop_cmp"] is None)

# ── cold start ─────────────────────────────────────────────────────────────────
out, recs = run()
check("cold start: no proposals, scoring never reached", out == [] and "user_cmps" not in SEEN)
check("cold start: recorded with the no-taste reason",
      RUNS == [{"stopped": eng.spec("task.del.why.no_taste"), "degraded": ""}])
check("cold start: logged at info",
      any(r.levelno == logging.INFO and r.getMessage().startswith("[deletions] movie: skipped")
          for r in recs))
out, recs = run(taste_unreadable=["taste vector"])
check("unreadable profile: its own reason",
      out == [] and "user_cmps" not in SEEN and RUNS == [{"stopped": eng.spec(
          "task.del.why.taste_unreadable", what=eng.joined(["taste vector"])), "degraded": ""}])
check("unreadable profile: logged as a warning",
      any(r.levelno == logging.WARNING and r.getMessage().startswith("[deletions] movie: skipped")
          for r in recs))
run(taste_clusters=[{"embedding": [0.0, 0.0, 0.0]}])
check("only unusable clusters and no genres: cold start", "user_cmps" not in SEEN
      and RUNS == [{"stopped": eng.spec("task.del.why.no_taste"), "degraded": ""}])
run(ts_genres={"drama": 0.8})
check("genre stats alone: no cold start, empty owner side",
      SEEN.get("user_cmps") == [] and RUNS
      and RUNS[0].get("stopped") == eng.spec("task.del.why.considerations"))

eng._record_deletion_run = _real_record
check.done()
