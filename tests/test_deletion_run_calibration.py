"""The deletion run's cosine calibration (generate_deletion_proposals).

After the per-candidate pass the run picks the two cosine anchors that
taste-mismatch is stretched between:

* stored anchors from the last taste rebuild (any non-empty pair) are used
  as they are, whatever the batch holds,
* without them (None or empty) the anchors come from this batch's own
  cosines (``_cosine_anchors``: p10/p90 from 20 values up, defaults below),
  candidates with no cosine left out,
* one INFO line names the category, how many candidates have a cosine out
  of how many were kept, the anchors and where they came from.

    python tests/test_deletion_run_calibration.py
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

EXTRA: dict = {}
_real_load = eng._load_deletion_inputs


def _load(user_id, category, arr_items):
    ctx = _real_load(user_id, category, arr_items)
    ctx.update(EXTRA)
    return ctx


eng._load_deletion_inputs = _load

# The per-candidate pass returns one synthetic candidate per cosine.
COSINES: list = []


async def _prelim(ctx, category, arr_items, followed, user_cmps, drop_cmp, cmp_vec, step):
    return [{"item": {"title": f"Film {i}", "arr_id": i}, "cosine": c}
            for i, c in enumerate(COSINES)]


eng._prelim_candidates = _prelim

SEEN: dict = {}


async def _score(ctx, category, prelim, lo, hi, *rest):
    SEEN.update(lo=lo, hi=hi, prelim=prelim)
    return []


eng._score_candidates = _score


async def _kv(user_id, category, scored_candidates, reach):
    return None   # stops the run at the considerations step


eng._apply_keep_values = _kv
eng._record_deletion_run = lambda category, **kw: None


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def run(cosines, cal_anchors=None):
    COSINES[:] = cosines
    EXTRA.clear()
    EXTRA.update({"taste_clusters": None, "user_vector": [1.0, 0.0, 0.0],
                  "corpus_mean": None, "drop_vector": None, "drop_anchors": None,
                  "cal_anchors": cal_anchors, "ts_genres": {}, "taste_unreadable": []})
    SEEN.clear()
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
    lines = [r for r in cap.records if "cosine anchors" in r.getMessage()]
    return out, lines


def one_info(lines, text):
    return (len(lines) == 1 and lines[0].levelno == logging.INFO
            and lines[0].getMessage() == text)


MANY = [round(0.40 + 0.01 * i, 2) for i in range(25)]          # 0.40 … 0.64
P10, P90 = float(np.percentile(MANY, 10)), float(np.percentile(MANY, 90))

# ── stored anchors: used as they are ──────────────────────────────────────────
out, lines = run(MANY + [None, None], cal_anchors=(0.25, 0.85))
check("stored: run stops at the considerations step", out == [])
check("stored: anchors passed on unchanged", (SEEN["lo"], SEEN["hi"]) == (0.25, 0.85), SEEN)
check("stored: all candidates reach scoring, also those without a cosine",
      len(SEEN["prelim"]) == 27)
check("stored: one INFO line, 'global'",
      one_info(lines, "[deletions] movie: 25/27 candidates have embeddings; "
                      "cosine anchors p10=0.250 p90=0.850 (global)"),
      [r.getMessage() for r in lines])
run([0.5], cal_anchors=[0.3, 0.6])
check("stored: a list pair is unpacked the same way", (SEEN["lo"], SEEN["hi"]) == (0.3, 0.6))
run([], cal_anchors=(0.0, 1.0))
check("stored: an empty batch keeps the stored anchors", (SEEN["lo"], SEEN["hi"]) == (0.0, 1.0))
check("stored: anchors equal to each other pass as they are",
      run([0.5], cal_anchors=(0.4, 0.4)) and (SEEN["lo"], SEEN["hi"]) == (0.4, 0.4))

# ── no stored anchors: the batch's p10/p90 ────────────────────────────────────
out, lines = run(MANY + [None, None, None])
check("batch: p10/p90 of the cosines, None left out",
      np.isclose(SEEN["lo"], P10) and np.isclose(SEEN["hi"], P90)
      and (SEEN["lo"], SEEN["hi"]) == eng._cosine_anchors(MANY), (SEEN, P10, P90))
check("batch: one INFO line, 'batch'",
      one_info(lines, f"[deletions] movie: 25/28 candidates have embeddings; "
                      f"cosine anchors p10={P10:.3f} p90={P90:.3f} (batch)"),
      [r.getMessage() for r in lines])
out, lines = run(MANY, cal_anchors=())
check("batch: an empty stored pair counts as none",
      (SEEN["lo"], SEEN["hi"]) == eng._cosine_anchors(MANY)
      and lines and lines[0].getMessage().endswith("(batch)"))
out, lines = run([0.3, None, 0.9])
check("batch: under 20 cosines → the default anchors",
      (SEEN["lo"], SEEN["hi"]) == (0.61, 0.72)
      and one_info(lines, "[deletions] movie: 2/3 candidates have embeddings; "
                          "cosine anchors p10=0.610 p90=0.720 (batch)"),
      [r.getMessage() for r in lines])
out, lines = run([])
check("batch: an empty batch → the default anchors, 0/0",
      (SEEN["lo"], SEEN["hi"]) == (0.61, 0.72)
      and one_info(lines, "[deletions] movie: 0/0 candidates have embeddings; "
                          "cosine anchors p10=0.610 p90=0.720 (batch)"))
out, lines = run([0.5] * 30)
check("batch: identical cosines → hi just above lo",
      SEEN["lo"] == 0.5 and np.isclose(SEEN["hi"], 0.501))
NAN = float("nan")
out, lines = run(MANY + [NAN])
check("batch: a NaN cosine counts as an embedding but not in the anchors",
      (SEEN["lo"], SEEN["hi"]) == eng._cosine_anchors(MANY)
      and lines and lines[0].getMessage().startswith(
          "[deletions] movie: 26/26 candidates have embeddings;"),
      [r.getMessage() for r in lines])

check.done()
